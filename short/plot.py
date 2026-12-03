"""Render paired short-run charts from the included data directory."""
import sys
from pathlib import Path

if Path(__file__).resolve().is_relative_to("/root/vscode"):
    sys.path.insert(0, "/root/vscode/tools")
    from oss_output_guard import install_write_guard, validate_output_path

    install_write_guard()
    if __name__ == "__main__":
        from oss_process_guard import install_process_guard

        install_process_guard()
else:
    def validate_output_path(path, *, file_write=False):
        return Path(path).resolve()

import argparse
import csv
import json

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from matplotlib.ticker import FuncFormatter, MaxNLocator

INK = "#192c3a"
TEXT = "#3b4e5d"
GRID = "#dae0e4"
FD = "#126685"
RSS = "#a33d67"
QUEUE = "#6454a4"
PUBLISHED = "#496774"
DELIVERED = "#bc4f16"

EVENTS = {
    "outage_start_bracket": ("Outage start bracket", "#e8eaf0", "////"),
    "outage_observed": ("Receiver outage / pause", "#e8eaf0", None),
    "receiver_start_bracket": ("Receiver return bracket", "#e6eefb", "xxxx"),
    "drain_observed": ("Observed drain", "#e3f2ec", None),
    "sender_restart_bracket": ("Sender restart bracket", "#fbe4bc", None),
}

COUNTER_PHASES = {
    "idle": None, "post_drain": None, "final_idle": None,
    "offline_hold": "backlog", "before_restart": "backlog",
    "after_restart": "backlog", "offline_after_restart": "backlog",
}

RESOURCE = {
    "fd": "Sender FDs",
    "file_descriptors": "Sender FDs",
    "windows_handles": "Sender handles",
}


def samples(path):
    with path.open(newline="", encoding="utf-8") as file:
        return list(csv.DictReader(file))


def counters(rows, kind):
    """Accumulate counters across the independent ID ranges of forward tests."""
    if kind != "forward":
        return ([int(row["accepted"]) for row in rows],
                [int(row["observed"]) for row in rows])
    accepted = {}
    observed = {}
    total_accepted = []
    total_observed = []
    for row in rows:
        group = COUNTER_PHASES.get(row["phase"], row["phase"])
        if group is not None:
            accept_sample = int(row["accepted"])
            observe_sample = int(row["observed"])
            if accept_sample < accepted.get(group, 0) or observe_sample < observed.get(group, 0):
                raise ValueError(f"Counter went backwards in phase {group}: {row}")
            accepted[group] = accept_sample
            observed[group] = observe_sample
        total_accepted.append(sum(accepted.values()))
        total_observed.append(sum(observed.values()))
    return total_accepted, total_observed


def process_series(rows, metric):
    return (
        ([int(row[metric]) for row in rows], FD),
        ([int(row["rss_kib"]) / 1024 for row in rows], RSS),
        ([int(row["queued_chunks"]) for row in rows], QUEUE),
    )


def tracked(row_times, values, start, end):
    return [
        value for time, value in zip(row_times, values, strict=True)
        if start <= time <= end
    ]


def style_axis(axis):
    axis.set_axisbelow(True)
    axis.grid(axis="y", color=GRID, linewidth=0.55)
    axis.yaxis.set_major_locator(MaxNLocator(nbins=4))
    axis.yaxis.set_major_formatter(FuncFormatter(lambda val, _: f"{val:,.0f}"))
    axis.xaxis.set_major_locator(MaxNLocator(nbins=7))
    axis.tick_params(axis="both", labelsize=9, length=0, pad=5, color=TEXT, labelcolor=TEXT)
    axis.spines[["top", "right", "left"]].set_visible(False)
    axis.spines["bottom"].set_color(GRID)


def event_bands(axis, windows, origin):
    for name, (label, color, hatch) in EVENTS.items():
        if name not in windows:
            continue
        start, end = windows[name]
        if end > start:
            axis.axvspan(start - origin, end - origin, facecolor=color, edgecolor="#a0b0bc",
                         hatch=hatch, linewidth=0.25, zorder=0)
        else:
            axis.axvline(start - origin, color=TEXT, linestyle=":", linewidth=0.8, zorder=0)
    if "drain_observed" in windows:
        end = windows["drain_observed"][1]
        axis.axvline(end - origin, color="#388068", linestyle=":", linewidth=1.0, zorder=1)


def duration_label(run, kind):
    result = run["result"]
    if kind == "forward":
        if result["drain_finished"]:
            return f"Drain completed · {result['reported_drain_seconds']:.3f} s (harness)"
        return f"Drain timed out · {result['backlog_delivered_unique']:,} of {result['backlog_published']:,} backlog IDs"
    if kind == "restart":
        return f"{result['received_unique']:,} unique IDs · {result['duplicate_extra_records']:,} extra records"
    if kind == "drop":
        return f"{result['received_unique']:,} delivered IDs · {result['expected_dropped_records']:,} expected drops"
    return f"{result['received_unique']:,} verified IDs"


def plot_contiguous(axis, times, values, color, style, restart, origin, *, dots=True):
    options = {"color": color, "linewidth": 1.5, "zorder": 2}
    if dots:
        options.update(marker=".", markersize=2.2)
    if restart is None:
        axis.plot([time - origin for time in times], values, style, **options)
        return
    previous, following = restart
    pairs = tuple(zip(times, values, strict=True))
    for points in ([point for point in pairs if point[0] <= previous],
                   [point for point in pairs if point[0] >= following]):
        axis.plot([time - origin for time, value in points], [value for time, value in points], style,
                  **options)


def render_pair(run_directory, output, *, zoom=False):
    info = json.loads((run_directory / "run.json").read_text(encoding="utf-8"))
    kind = info["kind"]
    metric = info["metric"]
    labels = (
        RESOURCE[metric],
        "Working set (MiB)" if metric == "windows_handles" else "Sender RSS (MiB)",
        "Queued chunks",
        "Records",
    )
    revisions = ("baseline", "candidate")
    raw = [samples(run_directory / revision / "samples.csv") for revision in revisions]
    origins = [info[revision]["windows"].get("receiver_start_bracket", [0])[0] if zoom else 0
               for revision in revisions]
    times = [[float(row["seconds"]) for row in rows] for rows in raw]
    if zoom:
        max_end = max(info[revision]["windows"]["drain_observed"][1] - origin
                      for revision, origin in zip(revisions, origins, strict=True))
        xlim = (-4, max_end + 3)
    else:
        xlim = (0, max(timestamp[-1] for timestamp in times) * 1.015)
    fig, axes = plt.subplots(4, 2, figsize=(12, 8), sharex=True, sharey="row")
    fig.patch.set_facecolor("white")
    fig.subplots_adjust(left=0.104, right=0.979, top=0.815, bottom=0.135, hspace=0.20, wspace=0.12)
    fig.text(0.06, 0.962, info["title"], fontsize=21, fontweight="bold", color=INK)
    fig.text(0.06, 0.925, info["workload"], fontsize=10, color=TEXT)
    x_caption = "Seconds since final offline sample (per revision)" if zoom else "Seconds since observer created (per revision)"
    fig.supxlabel(x_caption, y=0.082, color=TEXT, fontsize=10)

    for col, revision in enumerate(revisions):
        run = info[revision]
        rows = raw[col]
        row_times = times[col]
        origin = origins[col]
        assert run["sample_count"] == len(rows)
        ruby = " ".join(run["ruby"].split()[:2])
        role = "PR" if revision == "candidate" else "Baseline"
        axes[0, col].set_title(f"{role}  {run['sha'][:7]}  ·  {ruby}\n{duration_label(run, kind)}",
                              loc="left", pad=11, fontsize=10, color=INK)
        events = run["windows"]
        split = events.get("sender_restart_bracket")
        for axis in axes[:, col]:
            style_axis(axis)
            event_bands(axis, events, origin)
        for idx, (values, color) in enumerate(process_series(rows, metric)):
            axis = axes[idx, col]
            plot_contiguous(axis, row_times, values, color, "-", split, origin)
        accepted, observed = counters(rows, kind)
        assert observed[-1] == run["result"].get("received_total", run["result"]["received_unique"])
        plot_contiguous(axes[3, col], row_times, observed, DELIVERED, "-", None, origin)
        plot_contiguous(axes[3, col], row_times, accepted, PUBLISHED, "--", None, origin, dots=False)

    if zoom:
        for idx in range(4):
            visible = []
            for col, rows in enumerate(raw):
                series = process_series(rows, metric)[idx:idx + 1] if idx < 3 else (
                    (values, None) for values in counters(rows, kind)
                )
                origin = origins[col]
                for values, _color in series:
                    visible.extend(tracked(times[col], values, xlim[0] + origin, xlim[1] + origin))
            axes[idx, 0].set_ylim(0, max(visible) * 1.10)
    else:
        for axis in axes[:, 0]:
            axis.set_ylim(bottom=0)

    for idx, label in enumerate(labels):
        axes[idx, 0].set_ylabel(label, fontsize=10, color=INK)
    axes[-1, 0].set_xlim(*xlim)
    count_label = "Published to sender" if kind == "forward" else "Accepted (input ACK)"
    seen_label = ("Delivered (all records, including duplicates)" if kind == "restart"
                  else "Delivered (unique IDs)")
    handles = [
        Line2D([0], [0], color=PUBLISHED, linestyle="--", label=count_label),
        Line2D([0], [0], color=DELIVERED, label=seen_label),
    ]
    all_windows = set().union(*(info[revision]["windows"] for revision in revisions))
    handles.extend(Patch(facecolor=color, edgecolor="#a0b0bc", hatch=hatch, label=label)
                   for name, (label, color, hatch) in EVENTS.items() if name in all_windows)
    handles.append(Line2D([0], [0], color="#388068", linestyle=":", label="Final drain sample"))
    fig.legend(handles=handles, loc="lower center", bbox_to_anchor=(0.5, 0.017),
               ncol=4, frameon=False, fontsize=8, labelcolor=TEXT)
    fig.savefig(validate_output_path(output, file_write=True), dpi=145)
    plt.close(fig)


def main(data, out):
    out = validate_output_path(out)
    out.mkdir(parents=True, exist_ok=True)
    for directory in sorted(data.iterdir()):
        if directory.is_dir():
            render_pair(directory, out / (directory.name + ".png"))
            if directory.name.startswith(("linux-six-minute", "macos-")):
                render_pair(directory, out / (directory.name + "-recovery.png"), zoom=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path("data"))
    parser.add_argument("--out", type=Path, default=Path("figures"))
    args = parser.parse_args()
    main(args.data.resolve(strict=True), args.out)
