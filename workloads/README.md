# Benchmark workloads

| Workload | Purpose | Implementation |
| --- | --- | --- |
| Reviewer suite | Short read/write probes, workload mixes, background-writer QoS, and sequential cache traces | [`Suite.reviewer`](../runners/linux/ssd_bench.py) |
| SNIA SSS PTS-derived core | Sequential throughput, latency, random IOPS, and sustained 4 KiB random writes | [`Suite.pts`](../runners/linux/ssd_bench.py) and [SNIA SSS PTS 2.0.2](https://www.snia.org/sites/default/files/technical-work/pts/release/SNIA-SSS-PTS-2.0.2.pdf) |
| Read queue-depth sweep | Fixed-span 128 KiB sequential and 4 KiB random read scaling | [Queue-depth runner](../runners/linux/ssd_qd_compare.py) |
| 4 KiB QD1 write and flush | Five minutes of random writes with a flush after every write following a fixed-span prefill | [`randwrite_fsync`](../runners/linux/ssd_bench_job.py) |
| Boot workloads | Pinned OCP-linked BootBench and a local boot-like proxy for paths without discard | [`Suite.boot`](../runners/linux/ssd_bench.py) and [BootBench rerun worker](../runners/linux/ssd_bootbench_rerun.py) |
| Datasheet-style extras | 128 KiB sequential 70/30 and full-span 4 KiB random workloads | [Follow-up worker](../runners/linux/ssd_bench_job.py) |

The [first report](../reports/hp-ssd-comparison.md#1-tests-sources-and-what-they-measure) specifies timing, preparation, and deviations from published methods. For future runs, record the repository revision and save the exact generated fio job files with the raw results.
