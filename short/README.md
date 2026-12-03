# Fluentd #5684 short-run time series

The FD or handle count stays lower with the PR during the receiver outages. The Linux six-minute trial and all four macOS trials delivered their entire backlog. The Windows paced trials also drained completely. The Windows higher-burst trials all reached the drain timeout, with backlog remaining on both revisions.

These figures cover the short runs. The three-hour Linux workload has its own time series.

## Runs

| Figures and samples | Baseline | PR | Runtime and workload |
| --- | --- | --- | --- |
| `linux-six-minute` | `6a48ae6` | `bb0794c` | Ubuntu 22.04 x86-64, Ruby 3.3.14, 8,192 soft FD limit. 65,536 records sent over 180 s with the receiver down, followed by a 120 s hold, sender restart, and another 60 s hold. 64 KiB file chunks, four flush threads, 5 ms burst interval, 60 s ACK timeout. Three online bursts of 32,768 records. |
| `macos-1` through `macos-4` | `6a48ae6` | `2637b3d` | macOS 26.7.2 arm64, Ruby 3.4.12. Same record counts, outage schedule, chunk size, flush profile and ACK timeout as the six-minute Linux run. Two pairs ran baseline first and two ran PR first. [Workflow and original artifacts](https://github.com/git-jxj/fluentd/actions/runs/47015041482) |
| `windows-paced-1` through `windows-paced-3` | `6a48ae6` | `2637b3d` | Windows Server 2025 x64, Ruby 3.4.12. 6,144 backlog records sent over 40 s, 8 s holds on both sides of the sender restart, 64 KiB chunks, two flush threads, 0.8 s burst interval, 120 s ACK timeout, 240 s drain timeout. Three 2,048-record online phases at 64 records/s. [Workflow and original artifacts](https://github.com/git-jxj/fluentd/actions/runs/47015940628) |
| `windows-higher-burst-1` through `windows-higher-burst-3` | `6a48ae6` | `2637b3d` | Windows Server 2025 x64, Ruby 3.4.12. 12,288 backlog records sent over 48 s, 8 s holds on both sides of the sender restart, 64 KiB chunks, four flush threads, 5 ms burst interval, 120 s ACK timeout, 180 s drain timeout. Both revisions timed out in each pair. [Workflow and original artifacts](https://github.com/git-jxj/fluentd/actions/runs/47014105726) |
| `linux-restart`, `linux-gzip`, `linux-drop` | `6a48ae6` | `2637b3d` | Linux x86-64, Ruby 3.3.14, 8,192 soft FD limit. The restart and gzip runs used 29,184 input-acknowledged records, a target 3 MB/s payload rate, 64 KiB chunks, four flush threads, 1 GiB buffer, and a 60 s ACK timeout. The restart killed the sender while its backlog was draining. The gzip run enabled `compress gzip` on the file buffer. The drop run sent 36,330 records in seven groups with the receiver paused, using 8 MiB chunks, one thread, a 22 MiB buffer, and `overflow_action drop_oldest_chunk`. |

The three revisions are [6a48ae692184](https://github.com/fluent/fluentd/commit/6a48ae692184174f56388107308f8de594300ff6), [bb0794cf8410](https://github.com/fluent/fluentd/pull/5684/commits/bb0794cf84107839f130837eba0879a4178df674), and [2637b3db5934](https://github.com/fluent/fluentd/pull/5684/commits/2637b3db5934c5a3f04241d982dc366f4a0d22fb). The short comparisons here use the exact PR base. The separate master reference, initial Linux 5 s ACK timeout runs (including the 128-FD case), and throughput-only trials are outside this plot set.

## Reading the measurements

- Each pair shares the x and y scales. Time is relative to each harness's observer start. The additional Linux and macOS recovery views align each revision at its final offline sample. Y-axis scales in the recovery views match between the two revisions and focus on that window.
- The shaded outage interval spans the observed offline samples. Adjacent samples bracket transitions. The sender restart bracket runs from the last sample of the old process to the first sample of the new process. Sender resource lines leave a gap between these samples. The drain interval starts at the first sample after receiver launch or unpause in the forward, gzip, and drop trials. In the sender-kill trial the first readout during the drain was taken immediately before the kill, and the restart bracket overlays the drain interval. The final drain sample verified the backlog and observed an empty queue in the completed forward runs. For the Windows timeouts, the end line marks the last available sample.
- The harness drain duration printed in each column has separately timed boundaries. The six-minute Linux clock starts after the receiver is ready. The macOS and Windows clocks start before receiver launch. Stress tests took a few snapshots and did not timestamp each transition. The chart shows the observed intervals and bounds where available. The Windows samples record process handles and working set. Linux and macOS record file descriptors and RSS.
- Each `data/<run>/<revision>/samples.csv` preserves the original measurement values, timestamps and row order. The only removed column is the process ID. The original `queued_chunks` counts matching queued data files on disk, including those still present while being flushed. Displayed memory converts the CSV's KiB to MiB. Sampling was nominally every one second on Linux and two seconds on macOS, plus forced boundary samples. The Windows workflows requested 0.25 s, with actual sampling intervals visible in the files.
- In the forward runs, `accepted` advances after a batch was written to the TCP sender. `observed` counts unique delivered IDs for that input phase. The charts accumulate those phase totals across warmup, backlog and online bursts. The dashed line overlays the solid line where the counts coincide. For the three Linux stress runs, the input forward protocol acknowledged each batch, and the plot uses the raw counters. In the sender-kill case, `observed` includes retransmissions. Only the final unique-delivery and duplicate totals are available. The drop case intentionally removed 20,760 IDs per revision and delivered the remaining 15,570.

## Replot

Use Python 3.10 or newer with Matplotlib installed. From the extracted directory, run:

```sh
python plot.py --data data --out figures
```
