# Fluentd #5684 — Linux endurance samples

The four `samples.csv` files retain every sample row and every recorded elapsed time
from the harness. They omit only `sender_pid` and `oldest_queued_mtime_ns`, the
machine-specific process ID and absolute filesystem timestamp. Remaining values
and column names are copied unchanged. Times are seconds from the first publisher
connection and its monotonic pacing clock. Scheduled samples are 60 seconds
apart, with additional samples around outages and approximately every two seconds
while the outage backlog is catching up.

The workload schedules 3 hours of publishing at a target payload rate of
3 MB/s with 1536 payload bytes per
record. A TCP publisher sends to a file-buffered Forward sender on loopback.
The Forward hop requires acknowledgments. The 64 KiB runs use a 1 s flush
interval and the 8 MiB runs use 4 s. Both use four flush threads, a 2 GiB file
buffer limit, a 32,768-chunk queue limit, and a Linux FD soft and hard limit
of 65,536. Receiver outages were staggered across the
four concurrent runs.

| Chunk limit | Revision | Commit | Ruby | Status | Scheduled receiver outage windows | Samples | Distinct sender PIDs |
| --- | --- | --- | --- | --- | --- | ---: | ---: |
| 64 KiB | Baseline | `6a48ae692184174f56388107308f8de594300ff6` | ruby 3.3.14 (2026-11-19 revision f4c37f481b) [x86_64-linux] | passed | 360–420 s, 3180–3360 s, 5880–6060 s, 8580–8760 s | 225 | 1 |
| 64 KiB | PR | `2637b3db5934c5a3f04241d982dc366f4a0d22fb` | ruby 3.3.14 (2026-11-19 revision f4c37f481b) [x86_64-linux] | passed | 120–180 s, 2700–2880 s, 5400–5580 s, 8100–8280 s | 242 | 1 |
| 8 MiB | Baseline | `6a48ae692184174f56388107308f8de594300ff6` | ruby 3.3.14 (2026-11-19 revision f4c37f481b) [x86_64-linux] | passed | 480–540 s, 3420–3600 s, 6120–6300 s, 8820–9000 s | 205 | 1 |
| 8 MiB | PR | `2637b3db5934c5a3f04241d982dc366f4a0d22fb` | ruby 3.3.14 (2026-11-19 revision f4c37f481b) [x86_64-linux] | passed | 240–300 s, 2940–3120 s, 5640–5820 s, 8340–8520 s | 205 | 1 |

- `sent` counts publisher records submitted by successful TCP writes. It is the
  available ingress proxy. This input path provides no per-record sender acceptance
  acknowledgment to the harness.
- `unique` counts distinct valid record IDs observed at the receiver.
  `contiguous_prefix` counts the uninterrupted prefix of IDs starting at zero.
  Receiver total valid deliveries equal `unique + duplicates`, where `duplicates`
  counts extra occurrences of already seen IDs. `malformed` counts invalid rows.
- `queued_chunks` and `queued_bytes` count only queued file chunks. The harness
  counts staged chunks separately. `rss_kib` is sender VmRSS from Linux `/proc`.
  `fd` counts entries found in the sender's FD directory before per-FD reads.
  `vanished_fd` counts entries that disappeared during classification.
- `events.csv` uses actual observed elapsed times. A receiver outage starts after
  the harness confirms SIGKILL, and restart readiness is when the receiver starts
  listening again. The catch-up sample meets the pre-restart sent watermark and
  has no queued chunk older than the restart. Live ingress can still leave queued
  data at that sample. The final queue-empty sample also requires every planned
  record to be received contiguously. Empty event fields indicate unavailable
  observations or fields that do not apply to the event. No sender restart was
  injected.
