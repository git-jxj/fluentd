"""Run a real Fluentd forwarding outage on a GitHub-hosted runner."""
import argparse
import csv
import json
import os
from pathlib import Path
import platform
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import time

HOST = "127.0.0.1"
PAYLOAD = "0123456789abcdef" * 96
BATCH = 128
WINDOWS = sys.platform == "win32"
MACOS = sys.platform == "darwin"
RESOURCE_NAME = "windows_handles" if WINDOWS else "file_descriptors"

if WINDOWS:
    import ctypes
    from ctypes import wintypes

    class MemoryCounters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("page_faults", wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in (
                "peak_working_set", "working_set", "peak_paged_pool", "paged_pool",
                "peak_nonpaged_pool", "nonpaged_pool", "pagefile", "peak_pagefile",
            )
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.GetProcessHandleCount.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel.K32GetProcessMemoryInfo.argtypes = (
        wintypes.HANDLE, ctypes.POINTER(MemoryCounters), wintypes.DWORD,
    )

    def windows_metrics(pid):
        process_query_limited_information = 0x1000
        handle = kernel.OpenProcess(process_query_limited_information, False, pid)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            count = wintypes.DWORD()
            memory = MemoryCounters(cb=ctypes.sizeof(MemoryCounters))
            if not kernel.GetProcessHandleCount(handle, ctypes.byref(count)):
                raise ctypes.WinError(ctypes.get_last_error())
            if not kernel.K32GetProcessMemoryInfo(handle, ctypes.byref(memory), memory.cb):
                raise ctypes.WinError(ctypes.get_last_error())
            return count.value, memory.working_set // 1024
        finally:
            kernel.CloseHandle(handle)


def process_metrics(pid):
    if WINDOWS:
        return windows_metrics(pid)
    if MACOS:
        fields = subprocess.check_output(
            ["lsof", "-nP", "-a", "-p", str(pid), "-Ff"], text=True, timeout=10,
        ).splitlines()
        # lsof also reports pseudo-descriptors such as cwd, txt, and mem.
        descriptors = sum(field.startswith("f") and field[1:].isdigit() for field in fields)
        if not descriptors:
            raise RuntimeError(f"lsof did not report descriptors for PID {pid}")
        rss = subprocess.check_output(["ps", "-o", "rss=", "-p", str(pid)], text=True, timeout=10)
        return descriptors, int(rss.strip())
    proc = Path(f"/proc/{pid}")
    status = (proc / "status").read_text(encoding="utf-8").splitlines()
    rss = int(next(line.split()[1] for line in status if line.startswith("VmRSS:")))
    return len(list((proc / "fd").iterdir())), rss


def descriptor_limit():
    if WINDOWS:
        return None
    import resource

    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft < 8192:
        target = 8192 if hard == resource.RLIM_INFINITY else min(hard, 8192)
        resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
    return resource.getrlimit(resource.RLIMIT_NOFILE)


def say(message):
    print(time.strftime("%H:%M:%S"), message, flush=True)


def wait_for(condition, timeout, description):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        result = condition()
        if result:
            return result
        time.sleep(0.1)
    raise TimeoutError(description)


def unused_port():
    with socket.socket() as listener:
        listener.bind((HOST, 0))
        return listener.getsockname()[1]


def connect(port, timeout=3):
    return socket.create_connection((HOST, port), timeout=timeout)


def listening(port):
    try:
        connect(port, timeout=0.3).close()
    except (ConnectionRefusedError, TimeoutError):
        return False
    return True


class Service:
    def __init__(self, directory, source, name, port, config):
        self.port = port
        self.log = directory / f"{name}.internal.log"
        self.stdout = directory / f"{name}.stdout"
        self.stderr = directory / f"{name}.stderr"
        self.config = directory / f"{name}.conf"
        self.config.write_text(config, encoding="utf-8")
        self.env = os.environ | {"BUNDLE_GEMFILE": str(source / "Gemfile")}
        self.args = [
            shutil.which("ruby"), "-rbundler/setup", "-I", str(source / "lib"),
            str(source / "bin" / "fluentd"), "--no-supervisor",
            "-c", str(self.config), "-o", str(self.log),
        ]
        self.source = source
        self.proc = None

    def start(self):
        if listening(self.port):
            raise RuntimeError(f"port {self.port} occupied before starting")
        with self.stdout.open("ab") as out, self.stderr.open("ab") as err:
            self.proc = subprocess.Popen(
                self.args, cwd=self.source, env=self.env,
                stdin=subprocess.PIPE if WINDOWS else subprocess.DEVNULL,
                stdout=out, stderr=err, start_new_session=not WINDOWS,
            )
        say(f"start {self.config.name} pid={self.proc.pid} port={self.port}")
        wait_for(self.ready, 40, f"{self.config.name} failed to start")

    def ready(self):
        if self.proc.poll() is not None:
            raise RuntimeError(f"{self.config.name} exited {self.proc.returncode}; see {self.log}")
        return listening(self.port)

    def stop(self):
        if self.proc is None:
            return
        try:
            if self.proc.poll() is not None:
                raise RuntimeError(f"{self.config.name} exited unexpectedly with {self.proc.returncode}")
            if WINDOWS:
                # The standalone Fluentd worker supports the same stdin commands as a supervised worker.
                self.proc.stdin.write(b"GRACEFUL_STOP\n")
                self.proc.stdin.flush()
            else:
                self.proc.send_signal(signal.SIGTERM)
            code = self.proc.wait(timeout=25)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"{self.config.name} did not shut down gracefully")
        finally:
            if self.proc.poll() is None:
                self.proc.kill()
                self.proc.wait(timeout=5)
            if self.proc.stdin:
                self.proc.stdin.close()
        say(f"stop {self.config.name} pid={self.proc.pid} exit={code}")
        self.proc = None
        if code != 0:
            raise RuntimeError(f"{self.config.name} stopped with exit={code}")


def sender_config(directory, port, downstream, ack_timeout, flush_threads, flush_burst_interval):
    return f"""<system>
  root_dir "{directory.as_posix()}/sender-root"
  log_level warn
</system>
<source>
  @type tcp
  @id publisher
  bind {HOST}
  port {port}
  tag lab.delivery
  <parse>
    @type json
  </parse>
</source>
<match lab.delivery>
  @type forward
  @id file_forward
  require_ack_response true
  ack_response_timeout {ack_timeout}s
  heartbeat_type none
  <server>
    host {HOST}
    port {downstream}
  </server>
  <buffer tag>
    @type file
    path "{directory.as_posix()}/queue/chunk.*.log"
    chunk_limit_size 64k
    chunk_full_threshold 0.95
    queued_chunks_limit_size 10000
    total_limit_size 512m
    flush_mode interval
    flush_interval 1s
    flush_thread_count {flush_threads}
    flush_thread_interval 0.05
    flush_thread_burst_interval {flush_burst_interval}
    flush_at_shutdown false
    retry_forever true
    retry_type periodic
    retry_wait 1s
  </buffer>
</match>
"""


def receiver_config(directory, port):
    return f"""<system>
  root_dir "{directory.as_posix()}/receiver-root"
  log_level warn
</system>
<source>
  @type forward
  @id inbound
  bind {HOST}
  port {port}
</source>
<match lab.delivery>
  @type stdout
  use_logger false
  <format>
    @type json
  </format>
</match>
"""


class Observations:
    def __init__(self, directory, sender, sample_interval):
        self.sender = sender
        self.buffer_dir = directory / "queue"
        self.started = time.monotonic()
        self.last_sample = 0
        self.sample_interval = sample_interval
        self.samples = []
        self.file = (directory / "samples.csv").open("x", newline="", encoding="utf-8")
        keys = ["phase", "seconds", "pid", RESOURCE_NAME, "rss_kib",
                "queued_chunks", "queued_bytes", "staged_chunks", "accepted", "observed"]
        self.csv = csv.DictWriter(self.file, fieldnames=keys)
        self.csv.writeheader()
        self.file.flush()

    def queue(self):
        chunks = list(self.buffer_dir.glob("chunk.q*.log"))
        sizes = 0
        count = 0
        for path in chunks:
            try:
                sizes += path.stat().st_size
                count += 1
            except FileNotFoundError:
                pass
        return count, sizes, len(list(self.buffer_dir.glob("chunk.b*.log")))

    def sample(self, phase, accepted, observed, force=False):
        now = time.monotonic()
        if not force and now - self.last_sample < self.sample_interval:
            return
        self.last_sample = now
        pid = self.sender.proc.pid
        resources, rss = process_metrics(pid)
        queued, queued_bytes, staged = self.queue()
        record = dict(phase=phase, seconds=round(now - self.started, 3), pid=pid,
                      rss_kib=rss, queued_chunks=queued, queued_bytes=queued_bytes,
                      staged_chunks=staged, accepted=accepted, observed=observed)
        record[RESOURCE_NAME] = resources
        self.csv.writerow(record)
        self.file.flush()
        self.samples.append(record)
        return record


class Delivery:
    def __init__(self, receiver):
        self.receiver = receiver
        self.records = set()
        self.counts = {}
        self.duplicate_counts = {}
        self.duplicate_records = set()
        self.stream = None

    def poll(self):
        if self.stream is None:
            self.stream = self.receiver.stdout.open("rb")
        while True:
            offset = self.stream.tell()
            line = self.stream.readline()
            if not line.endswith(b"\n"):
                self.stream.seek(offset)
                break
            if not line.startswith(b"{"):
                raise RuntimeError(f"non-record in receiver stdout at {offset}: {line[:120]!r}")
            record = json.loads(line)
            key = record["kind"], record["id"]
            if record["payload"] != PAYLOAD or not isinstance(key[1], int):
                raise RuntimeError(f"corrupted record {key}")
            if key in self.records:
                self.duplicate_counts[key[0]] = self.duplicate_counts.get(key[0], 0) + 1
                self.duplicate_records.add(key)
                continue
            self.records.add(key)
            self.counts[key[0]] = self.counts.get(key[0], 0) + 1

    def count(self, phase):
        return self.counts.get(phase, 0)

    def verify(self, phase, count):
        expected = {(phase, number) for number in range(count)}
        actual = {record for record in self.records if record[0] == phase}
        if expected != actual:
            raise RuntimeError(f"{phase} missing={len(expected - actual)} unexpected={len(actual - expected)}")


def publish(port, phase, count, seconds, callback):
    start = time.monotonic()
    payload = PAYLOAD.encode()
    with connect(port, timeout=60) as stream:
        for first in range(0, count, BATCH):
            end = min(first + BATCH, count)
            data = b"".join(
                b'{"kind":"%s","id":%d,"payload":"%s"}\n' % (phase.encode(), index, payload)
                for index in range(first, end)
            )
            stream.sendall(data)
            callback(end)
            delay = start + seconds * end / count - time.monotonic()
            if delay > 0:
                time.sleep(delay)
    return round(time.monotonic() - start, 3)


def monitor(phase, sample, duration):
    until = time.monotonic() + duration
    while time.monotonic() < until:
        sample(phase)
        time.sleep(max(0, min(0.5, until - time.monotonic())))


def run(args):
    directory = Path(args.output).resolve()
    directory.mkdir()
    source = Path(args.source).resolve(strict=True)
    actual_sha = subprocess.check_output(
        ["git", "-C", str(source), "rev-parse", "HEAD"], text=True, timeout=10,
    ).strip()
    if actual_sha != args.sha:
        raise RuntimeError(f"source is {actual_sha}, expected {args.sha}")
    ruby_env = os.environ | {"BUNDLE_GEMFILE": str(source / "Gemfile")}
    version = subprocess.check_output(
        [shutil.which("ruby"), "-rbundler/setup", "-I", str(source / "lib"), "-e",
         'require "fluent/plugin/buffer/file_chunk"; require "json"; '
         'puts RUBY_DESCRIPTION, JSON::VERSION, Fluent::Plugin::Buffer::FileChunk.instance_method(:open).source_location.first'],
        cwd=source, env=ruby_env, text=True, timeout=30,
    ).splitlines()
    expected_source = source / "lib" / "fluent" / "plugin" / "buffer" / "file_chunk.rb"
    if Path(version[2]).resolve() != expected_source:
        raise RuntimeError(f"loaded file_chunk from {version[2]}, expected {expected_source}")
    nofile = descriptor_limit()
    say(f"using {version[0]} JSON={version[1]} source={version[2]} nofile={nofile}")
    sender_port = unused_port()
    receiver_port = unused_port()
    if sender_port == receiver_port:
        raise RuntimeError("port collision")
    config = sender_config(
        directory, sender_port, receiver_port, args.ack_timeout,
        args.flush_threads, args.flush_burst_interval,
    )
    sender = Service(directory, source, "sender", sender_port, config)
    receiver = Service(directory, source, "receiver", receiver_port, receiver_config(directory, receiver_port))
    record = Observations(directory, sender, args.sample_interval)
    delivery = Delivery(receiver)

    def sample(phase, accepted=0, force=False):
        delivery.poll()
        return record.sample(phase, accepted, delivery.count(phase), force=force)

    def wait_delivery(phase, count):
        def drained():
            sample(phase, count)
            return delivery.count(phase) >= count and record.queue() == (0, 0, 0)

        try:
            wait_for(drained, args.drain_timeout, f"{phase} did not drain")
        except TimeoutError as error:
            raise RuntimeError(f"{phase}: received {delivery.count(phase)}/{count}; queue {record.queue()}") from error
        delivery.verify(phase, count)
        return sample(phase, count, force=True)

    summary = {"platform": platform.platform(), "arch": platform.machine(), "ruby": version[0], "json": version[1],
               "file_chunk_source": version[2], "sha": args.sha, "nofile_limit": nofile,
               "resource_metric": RESOURCE_NAME,
               "workload": {key: value for key, value in vars(args).items()
                            if key not in {"source", "output", "sha", "compare"}}}
    failure = None
    try:
        receiver.start()
        sender.start()
        idle = sample("idle", force=True)
        summary["idle"] = idle
        publish(sender_port, "warmup", args.warmup, 0, lambda total: sample("warmup", total))
        wait_delivery("warmup", args.warmup)
        receiver.stop()
        if listening(receiver_port):
            raise RuntimeError("receiver still listening before backlog")
        began = time.monotonic()
        summary["backlog_publish_s"] = publish(
            sender_port, "backlog", args.backlog, args.ingress_seconds,
            lambda total: sample("backlog", total),
        )
        monitor("offline_hold", lambda phase: sample(phase, args.backlog), args.hold_seconds)
        held = sample("before_restart", args.backlog, force=True)
        summary["before_restart"] = held
        if held["queued_chunks"] < args.min_chunks or held["staged_chunks"] or delivery.count("backlog"):
            raise RuntimeError(f"backlog before restart does not match outage test: {held}")
        say(f"receiver offline; queued {held['queued_chunks']} chunks / {held['queued_bytes']} bytes")
        sender.stop()
        queue_before = record.queue()
        sender.start()
        resumed = sample("after_restart", args.backlog, force=True)
        summary["after_restart"] = resumed
        if queue_before != record.queue():
            raise RuntimeError("queue size or staged count changed while receiver was offline")
        monitor("offline_after_restart", lambda phase: sample(phase, args.backlog), args.restart_hold)
        if listening(receiver_port):
            raise RuntimeError("receiver came up before explicit restart")
        offline_seconds = time.monotonic() - began
        summary["offline_s"] = round(offline_seconds, 3)
        recovery_start = time.monotonic()
        receiver.start()
        drained = wait_delivery("backlog", args.backlog)
        recovery_seconds = time.monotonic() - recovery_start
        summary.update(after_delivery=drained, recovery_s=round(recovery_seconds, 3),
                       recovery_records_per_second=round(args.backlog / recovery_seconds, 2))
        say(f"drained {args.backlog} unique intact records in {recovery_seconds:.3f}s")
        monitor("post_drain", sample, args.cooldown)
        after = sample("post_drain", force=True)
        timings = []
        summary.update(after_drain=after, benchmark=timings)
        for repetition in range(1, args.bench_reps + 1):
            name = f"benchmark_{repetition}"
            start = time.monotonic()
            publish(sender_port, name, args.bench, args.bench_seconds, lambda total: sample(name, total))
            wait_delivery(name, args.bench)
            duration = time.monotonic() - start
            timings.append({"records": args.bench, "seconds": round(duration, 3),
                            "records_per_second": round(args.bench / duration, 2)})
            say(f"{name}: {timings[-1]}")
            time.sleep(args.bench_pause)
        monitor("final_idle", sample, args.cooldown)
        expected_counts = {"warmup": args.warmup, "backlog": args.backlog}
        expected_counts.update({f"benchmark_{i}": args.bench for i in range(1, args.bench_reps + 1)})
        if delivery.counts != expected_counts:
            raise RuntimeError(f"unexpected delivery phases: {delivery.counts}")
        for name, count in expected_counts.items():
            delivery.verify(name, count)
    except Exception as error:
        failure = error
    finally:
        for service in (sender, receiver):
            try:
                service.stop()
            except Exception as error:
                say(f"cleanup: {error}")
                failure = failure or error
        record.file.close()
        if delivery.stream is not None:
            delivery.stream.close()
    for service in (sender, receiver):
        logs = "".join(path.read_text(encoding="utf-8", errors="replace")
                       for path in (service.log, service.stderr) if path.exists())
        for error in ("EMFILE", "Too many open files", "BufferOverflowError", "No space left",
                      "found broken chunk file", "failed to emit"):
            if error.casefold() in logs.casefold():
                failure = failure or RuntimeError(f"{service.config.name} logged {error}")
    backlog_only = [item for item in record.samples
                    if item["phase"] in {"offline_hold", "before_restart", "after_restart", "offline_after_restart"}
                    or item["phase"] == "backlog" and item["observed"] == 0]
    drain_samples = [item for item in record.samples if item["phase"] == "backlog" and item["observed"] > 0]
    summary.update(records_received=delivery.counts, duplicate_records_received=delivery.duplicate_counts,
                   duplicate_distinct_ids=len(delivery.duplicate_records),
                   duplicate_id_sample=sorted(delivery.duplicate_records)[:20],
                   resource_peak_offline=max((item[RESOURCE_NAME] for item in backlog_only), default=None),
                   rss_peak_offline_kib=max((item["rss_kib"] for item in backlog_only), default=None),
                   resource_peak_recovery=max((item[RESOURCE_NAME] for item in drain_samples), default=None),
                   rss_peak_recovery_kib=max((item["rss_kib"] for item in drain_samples), default=None),
                   error=str(failure) if failure else None)
    (directory / "result.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    if failure:
        raise failure
    if delivery.duplicate_counts:
        say(f"Duplicate delivery observed: {delivery.duplicate_counts}")
        return 4
    return 0


def compare(baseline, candidate):
    def read_result(directory):
        path = Path(directory) / "result.json"
        if not path.exists():
            return {"error": "missing result.json"}
        return json.loads(path.read_text(encoding="utf-8"))

    base = read_result(baseline)
    head = read_result(candidate)
    metrics = ("sha", "ruby", "records_received", "duplicate_records_received", "offline_s", "resource_metric",
               "resource_peak_offline", "resource_peak_recovery", "rss_peak_offline_kib", "rss_peak_recovery_kib",
               "recovery_s", "recovery_records_per_second", "error")
    rows = ["| Measurement | Baseline | PR head |", "| --- | --- | --- |"]
    rows.extend(f"| {name} | {base.get(name)} | {head.get(name)} |" for name in metrics)
    base_rates = [item["records_per_second"] for item in base.get("benchmark", [])]
    head_rates = [item["records_per_second"] for item in head.get("benchmark", [])]
    if base_rates and head_rates:
        base_rate, head_rate = statistics.median(base_rates), statistics.median(head_rates)
        rows.append(f"| Steady-state min records/s | {min(base_rates):.2f} | {min(head_rates):.2f} |")
        rows.append(f"| Steady-state median records/s | {base_rate:.2f} | {head_rate:.2f} |")
        rows.append(f"| Steady-state max records/s | {max(base_rates):.2f} | {max(head_rates):.2f} |")
        rows.append(f"| PR head relative to baseline | | {(head_rate / base_rate - 1):+.2%} |")
    report = "\n".join(rows)
    print(report)
    if summary_path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary_path, "a", encoding="utf-8") as summary:
            summary.write(report + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source")
    parser.add_argument("--sha")
    parser.add_argument("--output")
    parser.add_argument("--compare", nargs=2, metavar=("BASELINE", "HEAD"))
    parser.add_argument("--ack-timeout", type=int, default=60)
    parser.add_argument("--flush-threads", type=int, default=4)
    parser.add_argument("--flush-burst-interval", type=float, default=0.005)
    parser.add_argument("--warmup", type=int, default=1024)
    parser.add_argument("--backlog", type=int, default=65536)
    parser.add_argument("--min-chunks", type=int, default=1400)
    parser.add_argument("--ingress-seconds", type=float, default=180)
    parser.add_argument("--hold-seconds", type=float, default=120)
    parser.add_argument("--restart-hold", type=float, default=60)
    parser.add_argument("--drain-timeout", type=float, default=200)
    parser.add_argument("--cooldown", type=float, default=12)
    parser.add_argument("--bench", type=int, default=32768)
    parser.add_argument("--bench-seconds", type=float, default=0)
    parser.add_argument("--bench-reps", type=int, default=3)
    parser.add_argument("--bench-pause", type=float, default=1.5)
    parser.add_argument("--sample-interval", type=float, default=2)
    args = parser.parse_args()
    if args.compare:
        compare(*args.compare)
    else:
        if not all((args.source, args.sha, args.output)):
            parser.error("--source, --sha, and --output are required to run a revision")
        sys.exit(run(args))
