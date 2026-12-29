#!/usr/bin/env python3
"""Measure throughput saturation and worker scaling after the primary SSD suite."""

import argparse
from collections import defaultdict
import json
import os
from pathlib import Path
import random
import statistics
import subprocess
import time

from ssd_bench import BenchError, DRIVES, GIB, Suite, now, system_info

SIZES = {"seq-128k": ("read", "128k"), "random-4k": ("randread", "4k")}
DEPTHS = (1, 2, 4, 8, 16, 32)
SIZE = 16 * GIB
OFFSET = GIB
PROTOCOLS = {
    "sm951": "PCIe 3.0 x4 AHCI",
    "s4520": "SATA 6 Gb/s AHCI",
    "p41": "PCIe 3.0 x4 NVMe",
    "cisco": "USB 5 Gb/s UASP",
}


def cpu_groups():
    cores = defaultdict(list)
    for cpu in sorted(os.sched_getaffinity(0)):
        topology = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology")
        socket = (topology / "physical_package_id").read_text().strip()
        core = (topology / "core_id").read_text().strip()
        cores[socket, core].append(cpu)
    return list(cores.values())


def samples_for(series):
    return {
        str(qd): {
            "median_MB_s": statistics.median(row["MB_s"] for row in runs),
            "median_iops": statistics.median(row["iops"] for row in runs),
            "median_run_p99_us": statistics.median(row["p99_us"] for row in runs),
            "runs": runs,
        }
        for qd, runs in sorted(series.items())
    }


def plateau(samples):
    ordered = [(int(qd), row["median_MB_s"]) for qd, row in samples.items()]
    best = max(value for _, value in ordered)
    for index, (depth, rate) in enumerate(ordered[:-1]):
        if rate >= .95 * best and all(value >= .95 * best for _, value in ordered[index + 1:]):
            return depth
    return None


def jobs_for(cpus, depth, random_io):
    rw, block = SIZES[random_io]
    return [
        (f"worker-{index}", [f"rw={rw}", f"bs={block}", f"iodepth={depth}",
                             f"cpus_allowed={cpu}", "group_reporting=1"])
        for index, cpu in enumerate(cpus)
    ]


def collect(suite, tag, jobs, repetition):
    rows = suite.fio(f"{tag}-r{repetition}", jobs, seconds=10, offset=OFFSET, size=SIZE,
                     readonly=True, extra_global=("ramp_time=2",))
    folder = next(suite.root.glob(f"*-{tag}-r{repetition}"))
    if (folder / "retry" / "timing.json").is_file():
        folder /= "retry"
    report = json.loads((folder / "result.json").read_text())["jobs"]
    row = rows[0]
    return {**row, "fio_jobs": [
        {key: job.get(key) for key in ("jobname", "usr_cpu", "sys_cpu", "iodepth_level",
                                      "iodepth_submit", "iodepth_complete")} for job in report
    ]}

def run_drive(suite, cores, result):
    suite.snapshot("before-qd")
    # Use exactly the same written LBA span for every probe, regardless of preceding tests.
    suite.one("qd-fill-known-16GiB", "write", "128k", 16, size=SIZE, offset=OFFSET,
              timeout=1200, logs=True, extra_global=("end_fsync=1",))
    suite.log("60-second idle following the common test-range fill")
    time.sleep(60)
    depths = DEPTHS + ((64, 128) if suite.label == "p41" else ())
    comparisons = {}
    for name in SIZES:
        series = defaultdict(list)
        for repetition in range(1, 4):
            order = list(depths)
            random.Random(4200 + repetition).shuffle(order)
            for depth in order:
                jobs = jobs_for([cores[0][0]], depth, name)
                row = collect(suite, f"{name}-qd{depth}", jobs, repetition)
                series[depth].append(row)
        samples = samples_for(series)
        common = {qd: row for qd, row in samples.items() if int(qd) <= 32}
        comparisons[name] = {"plateau_qd": plateau(samples), "common_1_to_32_plateau_qd": plateau(common),
                             "samples": samples}
        result["curves"] = comparisons
        (suite.root / "qd-summary.json").write_text(json.dumps(result, indent=2) + "\n")

    if suite.label == "p41":
        workers = {n: [group[0] for group in cores[:n]] for n in (1, 2, 4, 8) if len(cores) >= n}
        if 8 in workers and all(len(group) >= 2 for group in cores[:8]):
            workers[16] = workers[8] + [group[1] for group in cores[:8]]
        series = defaultdict(list)
        for repetition in range(1, 4):
            order = list(workers)
            random.Random(9860 + repetition).shuffle(order)
            for n in order:
                jobs = jobs_for(workers[n], 64 // n, "random-4k")
                series[n].append(collect(suite, f"workers-{n}-qd{64 // n}", jobs, repetition))
        result["worker_count_at_aggregate_qd64"] = samples_for(series)
        result["worker_cpu_affinity"] = workers
    suite.snapshot("after-qd")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--primary-status", required=True, type=Path)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    if os.geteuid() != 0 or not args.execute:
        parser.error("run as root with --execute")
    previous = json.loads(args.primary_status.read_text())
    if "end" not in previous:
        raise SystemExit("Primary suite has no completion record. No supplemental tests started.")
    args.output.mkdir(parents=True, exist_ok=False)
    system_info(args.output)
    cores = cpu_groups()
    status = {"started": now(), "drives": {}, "physical_cores": cores}
    with (args.output / "iostat.txt").open("w") as telemetry:
        monitor = subprocess.Popen(["iostat", "-xdy", "-t", "10"], stdout=telemetry)
    try:
        for label in DRIVES:
            result = {"start": now(), "protocol": PROTOCOLS[label], "status": "running"}
            status["drives"][label] = result
            primary = previous["drives"].get(label, {}).get("status")
            if primary not in ("completed", "completed-with-skips"):
                result.update(status="skipped", reason=f"primary drive status: {primary}")
            else:
                try:
                    suite = Suite(args.output, label, 8, None)
                    run_drive(suite, cores, result)
                    result["status"] = "completed"
                except (BenchError, OSError, subprocess.SubprocessError) as exc:
                    print(f"{now()} {label} FAILED {exc}", flush=True)
                    result.update(status="failed", error=str(exc))
                finally:
                    if (args.output / label).is_dir():
                        (args.output / label / "qd-summary.json").write_text(json.dumps(result, indent=2) + "\n")
            result["end"] = now()
            (args.output / "summary.json").write_text(json.dumps(status, indent=2) + "\n")
    finally:
        monitor.terminate()
        monitor.wait()
    status["end"] = now()
    (args.output / "summary.json").write_text(json.dumps(status, indent=2) + "\n")


if __name__ == "__main__":
    main()
