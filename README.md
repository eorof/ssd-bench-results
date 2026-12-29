# SSD Bench Results

Reproducible fio benchmarks for SSDs and USB storage across hosts and connection types, with versioned workload definitions, measured results, and comparative reports.

The first [HP comparison](reports/hp-ssd-comparison.md) covers six configurations, including the same Cisco SSD over USB and native SATA. Browse the [run index](results/index.csv), [comparison data](results/2026/2026-12-hp-comparison/summary.csv), and [full sequential-write samples](results/2026/2026-12-hp-comparison/sequential-write-traces.csv).

| Directory | Contents |
| --- | --- |
| [workloads/](workloads/README.md) | Workload definitions, sources, and their implementation entry points |
| [runners/linux/](runners/linux/SSD_SCHEDULER.md) | Linux fio runner, standalone jobs, and systemd scheduler |
| [testbeds/](testbeds/hp-i9-10900.md) | Hardware and software context for each host |
| [results/](results/index.csv) | Run index, comparison CSVs, and archive provenance |
| [reports/](reports/hp-ssd-comparison.md) | Analysis and figures |

## Run on another Linux host

The runner uses Linux block-device metadata and expects fio at `/usr/local/bin/fio`. The scheduler uses systemd and SQLite. See the [scheduler guide](runners/linux/SSD_SCHEDULER.md) for the workflow. Benchmark writes overwrite data on the target drive. Start by discovering targets and use an expendable, unmounted drive.

```sh
sudo python3 runners/linux/ssd_scheduler.py scan
python3 runners/linux/ssd_bench_job.py --help
```

Use the discovered by-id name and identity for a new target. The source retains built-in aliases for the original HP runs. On new testbeds, record the negotiated link, fio version, device preparation, and any limits or skipped phases in the run manifest.

## Add a result

Add a testbed record for a new host. Give each configuration or run a stable ID and include the workload revision, drive model and capacity, connection, and completion status. Cisco USB and Cisco SATA share a device ID and have distinct configuration IDs. Preserve earlier attempts when retrying a phase. Store portable summaries under `results/` and record checksums for raw archives. Keep live host settings and raw host logs local.
