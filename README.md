# Fluentd #5684 forwarding measurements

These charts and samples accompany the [review of queued file buffer descriptors](https://github.com/fluent/fluentd/pull/5684). The plotted revisions and Ruby versions are listed with each workload.

## Three-hour Linux runs

- [64 KiB chunks](long/linux-64k.png)
- [8 MiB chunks](long/linux-8m.png)
- [Raw samples for all four runs](long/raw-samples.zip)
- [Measured outage, restart and recovery events](long/events.csv)

Each chart uses the same axis limits for both revisions. Time is relative to each publisher's start. The receiver outage windows were staggered across runs. The publisher counter records successful TCP writes, which serve as the input metric. Receiver counts distinguish unique IDs, contiguous IDs and duplicate records. The sender stays up in this workload, and the restart markers refer to the receiver.

## Short runs

The [short-run index](short/README.md) describes the original Linux outage, repeated macOS and Windows comparisons, and the revised-head Linux restart, gzip and drop-oldest scenarios. It includes the raw samples and a Matplotlib script for regenerating the figures. The Linux restart trial stops and restarts the sender after the receiver begins delivering records.
