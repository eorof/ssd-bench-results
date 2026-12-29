# HP SSD benchmark scheduling

The scheduler stores jobs and their dependencies in SQLite. Each job runs in its own systemd unit. A running workload finishes its phase while you hold, release, cancel, or reprioritize pending jobs. Interruption is recorded and partial outputs remain available. Submit a new job to retry a failed or interrupted phase with a fresh output directory.

## Starting a future queue

On the HP, use the root-owned copy under `/usr/local/lib/ssd-benchmark-scheduler`. Add the initial jobs before starting the dispatcher if their relative priority matters. For example, the following places an SM951 BootBench between S4520 and P41. These commands assume an empty scheduler database and jobs 1, 2, and 3.

```sh
cd /usr/local/lib/ssd-benchmark-scheduler
python3 ssd_scheduler.py add s4520 suite
python3 ssd_scheduler.py add sm951 bootbench --after 1 --bootbench /usr/local/lib/ssd-benchmark/bootbench
python3 ssd_scheduler.py add p41 suite --after 2
systemd-run --unit=ssd-bench-scheduler --property=Restart=on-failure \
  /usr/bin/python3 /usr/local/lib/ssd-benchmark-scheduler/ssd_scheduler.py run --execute
```

Use the ID printed by `add` with `hold ID`, `release ID`, `cancel ID`, or `priority ID NUMBER`. Higher priority goes first among eligible jobs. Use `list` to see status, results paths, and the systemd units. A failed or cancelled prerequisite blocks its dependents. A `suite` can take a BootBench source with `--bootbench PATH`. Alternatively, enqueue `reviewer`, `bootbench`, `pts`, and `queue-depth` as separate phases.

## Swapping drives

After the old jobs finish and the drives are swapped, run `python3 ssd_scheduler.py scan` on the HP. It reports each detected drive's by-id basename, model, serial, transport, and eligibility. To select a new drive, pass its exact reported basename to `add` in place of a built-in label. The job pins that model and serial and rechecks the target when it runs. Scanning never adds a job. If an old job still refers to a removed drive, cancel it and add a new job for the replacement.

## Parallel sequential prefill

A standalone `prefill` discards where available, writes two aligned drive spans of sequential data, and saves the fio results. The dispatcher can overlap different-drive prefills within its aggregate write-rate budget. Defaults are 500 MB/s per job and 1,200 MB/s aggregate. These are scheduling caps, and have not been measured on the HP. Set a lower cap with `add ... prefill --rate-mb NUMBER`, or change the aggregate with `run --budget-mb NUMBER`. Keep each planned cap within the dispatcher budget. The dispatcher reads Linux sysfs to allow at most one PCIe-drive prefill at a time, including PCIe AHCI drives. Drives with an unknown path prefill alone.

For example, enqueue the S4520 and Cisco prefills together. Use the returned S4520 prefill ID with `add s4520 prefilled-mixed-sequential --after ID` to measure that prepared state. The scheduler checks that it recorded no intervening job on that drive. Keep other activity on the prepared drive out of the gap. Use the prefill's finish time and the measurement's start time to see how long the drive waited. The dispatcher serializes all measurements, waits for the existing HP benchmark services to finish, and leaves the Kioxia system drive outside the worker's allowlist.

## Published workload gaps

| Drive | Comparison still open |
| --- | --- |
| SM951 256 GB AHCI | Tom’s Hardware includes high-queue-depth, 128 KiB sequential mixed I/O at 70% reads. The earlier HP PTS throughput measured pure reads and pure writes. The appended job uses 70% reads, QD32, sequential preconditioning, and logs whether the measured rounds converge. The review leaves exact preparation details unpublished, so compare at the workload level. [Review methodology](https://www.tomshardware.com/reviews/samsung-sm951-ssd-128gb-256gb,4119-10.html) |
| S4520 480 GB M.2 | The queued `datasheet-randwrite` and `datasheet-mixed-70read` jobs use 4 KiB random I/O at QD32 over the full aligned span. Each starts with its own sequential prefill and then measures for one hour. The mixed job records overall and final-window aggregate IOPS for comparison with the Intel and Micron 70/30 ratings. [Intel specification, Table 3](https://www.stesz.com/Upload/SOLIDIGM/S4620/Intel-D3-S4520-S4620-datasheet.pdf#page=10) · [Micron 5400 specification](https://www.micron.com/content/dam/micron/global/public/documents/products/technical-marketing-brief/5400-ssd-tech-prod-spec.pdf#page=4) |
| P41 Plus 512 GB | Repeat the peak sequential checks on a verified PCIe 4.0 ×4 link for the closest comparison to the published peak. The HP negotiates PCIe 3.0 ×4, and the scheduled tests characterize that path. [Solidigm product brief](https://www.solidigm.com/content/dam/solidigm/en/site/products/client/d6/p41/documents/P41-Plus-Product-Brief.pdf#page=2) |
| Cisco 240 GB | The host sees the drive through USB/UASP with no discard support. An isolated native SATA pass on the exact drive would help quantify the bridge's impact and check whether discard is available. Cisco lists several 240 GB SATA M.2 SKUs, and the tested device's reported model could not be tied to a published performance method. [Cisco drive options](https://www.cisco.com/c/dam/en/us/products/collateral/servers-unified-computing/ucs-c-series-rack-servers/c240m6-lff-specsheet.pdf#page=52) |

## Cisco USB and native SATA flush comparison

The `randwrite-fsync` worker overwrites a 16 GiB range starting at 1 GiB. It seeds that range with one 128 KiB sequential write pass at QD16, waits 30 seconds, then runs 300 seconds of 4 KiB random writes with one job at QD1 and random seed 4200. It uses buffered `psync` and `fsync=1` so fio issues a flush after each write, with `end_fsync=1` for the final write. Both passes omit discard.

After the USB job and any other HP benchmarks finish, connect the same SSD by native SATA and leave it unmounted. On the HP, run as root with a fresh output directory.

```sh
python3 /usr/local/lib/ssd-benchmark-scheduler/ssd_bench_job.py \
  --drive cisco --require-transport sata \
  --output /var/lib/ssd-benchmarks/20261215-225246-cisco-sata-randwrite-fsync \
  --execute randwrite-fsync
```

If native SATA presents a different by-id basename, supply `--identity BY_ID R9M2SH6Q240GQF73C STP27050556` with the exact basename. Each run saves both fio job files and the raw JSON. Compare the p50, p99, and p99.9 values in `sync.lat_ns` for flush latency, and report write completion latency and IOPS separately.
