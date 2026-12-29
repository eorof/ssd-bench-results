#!/usr/bin/env python3
"""Run one SSD benchmark job using the existing device and fio checks."""

import argparse
import csv
import json
import os
from pathlib import Path
import re
import statistics
import subprocess
import time

from ssd_bench import BenchError, DRIVES, GIB, PTS_PHASES, Suite, output, stable


def wait_for_units(units):
    if units:
        print("Waiting for preceding services: " + ", ".join(units), flush=True)
    while units:
        states = [subprocess.check_output(
            ["systemctl", "show", "-p", "ActiveState", "-p", "SubState", unit], text=True
        ) for unit in units]
        properties = [dict(line.split("=", 1) for line in state.splitlines() if line)
                      for state in states]
        if any("ActiveState" not in state or "SubState" not in state for state in properties):
            raise BenchError("Could not verify the preceding services")
        if all(state["ActiveState"] in {"inactive", "failed"}
               or (state["ActiveState"], state["SubState"]) == ("active", "exited")
               for state in properties):
            return
        time.sleep(30)


def full_span_128k(suite):
    return suite.capacity // (1024 * 1024) * (1024 * 1024)


def prefill(suite, rate):
    size = full_span_128k(suite)
    suite.discard("prefill-reset")
    options = ["loops=2", "end_fsync=1"]
    if rate:
        options.append(f"rate={rate * 1_000_000}")
    rows = suite.one("prefill-128k-2x", "write", "128k", 32, size=size, timeout=21600,
                     logs=True, extra_global=options)
    if sum(row["io_bytes"] for row in rows) != 2 * size:
        raise BenchError("Prefill did not write two aligned drive spans")


def mixed_sequential(suite, rounds):
    history = []
    size = full_span_128k(suite)
    offset = 0
    for round_number in range(1, rounds + 1):
        rows = suite.one(
            f"mixed-seq-128k-70read-qd32-r{round_number:02}", "rw", "128k", 32,
            mix=70, size=size - offset, offset=offset, seconds=60, logs=True,
        )
        offset = (offset + sum(row["io_bytes"] for row in rows)) % size
        offset = (offset // (1024 * 1024) * (1024 * 1024)) % size
        history.append(sum(row["MB_s"] for row in rows))
        if len(history) >= 5 and stable(history[-5:]):
            break
    steady = len(history) >= 5 and stable(history[-5:])
    (suite.root / "mixed-sequential.json").write_text(json.dumps({
        "steady": steady, "rounds": len(history), "read_percent": 70,
        "block_bytes": 131072, "queue_depth": 32, "aggregate_MB_s": history,
        "steady_window_MB_s": history[-5:] if steady else None,
    }, indent=2) + "\n")


def datasheet_random(suite, mixed):
    block = 4096
    if block % suite.sector or suite.capacity < 131072:
        raise BenchError("Drive is incompatible with aligned 4 KiB I/O")
    main_span = suite.capacity // 131072 * 131072
    prefill_segments = [(0, main_span, 131072)]
    if main_span < suite.capacity:
        prefill_segments.append((main_span, suite.capacity - main_span, suite.sector))
    for offset, size, transfer in prefill_segments:
        label = "datasheet-sequential-prefill" if not offset else "datasheet-prefill-tail"
        rows = suite.one(label, "write", str(transfer), 32, size=size, offset=offset,
                         size_alignment=transfer, timeout=21600,
                         extra_global=("end_fsync=1",), retry=False)
        if sum(row["io_bytes"] for row in rows) != size:
            raise BenchError(f"{label} did not write the requested span")
    span = suite.capacity // block * block
    mode = "randrw" if mixed else "randwrite"
    read_percent = 70 if mixed else 0
    label = f"datasheet-4k-{mode}-qd32"
    rows = suite.one(label, mode, str(block), 32, size=span, size_alignment=block,
                     mix=read_percent if mixed else None, seconds=3600, logs=True, retry=False)
    folder = next(suite.root.glob(f"*-{label}"))
    samples = {direction: [] for direction in ((0, 1) if mixed else (1,))}
    with next(folder.glob("io_iops.*.log")).open() as log:
        for _, iops, direction, *_ in csv.reader(log):
            if int(direction) in samples:
                samples[int(direction)].append(float(iops))
    tails = [values[-600:] for values in samples.values()]
    buckets = []
    if all(len(values) == 600 for values in tails):
        for start in range(0, 600, 120):
            buckets.append(sum(statistics.mean(values[start:start + 120]) for values in tails))
    report = "datasheet-mixed-70read.json" if mixed else "datasheet-randwrite.json"
    (suite.root / report).write_text(json.dumps({
        "prefill_bytes": suite.capacity, "span_bytes": span, "block_bytes": block,
        "queue_depth": 32, "runtime_seconds": 3600, "read_percent": read_percent,
        "results": rows, "aggregate_iops": sum(row["iops"] for row in rows),
        "last_10_minutes_iops": statistics.mean(buckets) if buckets else None,
        "last_10_minutes_2minute_iops": buckets,
        "last_10_minutes_stable": stable(buckets) if buckets else None,
    }, indent=2) + "\n")


def randwrite_fsync(suite):
    # Prepare the same LBA range on USB and SATA without issuing discard.
    offset, size = GIB, 16 * GIB
    suite.one("fsync-seed-16GiB", "write", "128k", 16, offset=offset, size=size,
              timeout=1800, extra_global=("end_fsync=1",), retry=False)
    time.sleep(30)
    label = "randwrite-4k-qd1-fsync"
    suite.fio(label, [("probe", [
        "rw=randwrite", "bs=4k", "iodepth=1", "numjobs=1", "ioengine=psync",
        "direct=0", "fsync=1", "end_fsync=1", "randrepeat=1", "randseed=4200",
    ])], offset=offset, size=size, seconds=300, logs=True, retry=False)
    result = suite.root / f"0002-{label}" / "result.json"
    job = json.loads(result.read_text())["jobs"][0]
    flushes = job.get("sync", {}).get("total_ios", 0)
    writes = job["write"]["total_ios"]
    if not flushes or abs(flushes - writes) > 1:
        raise BenchError(f"Expected one fsync per write, got {flushes} fsyncs for {writes} writes")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--drive", required=True)
    parser.add_argument("--identity", nargs=3, metavar=("BY_ID", "MODEL", "SERIAL"))
    parser.add_argument("--bootbench", type=Path)
    parser.add_argument("--wait-unit", action="append", default=[])
    parser.add_argument("--require-completion", action="append", default=[], type=Path)
    parser.add_argument("--rate-mb", type=int, default=0)
    parser.add_argument("--max-rounds", type=int, default=8, choices=range(5, 26))
    parser.add_argument("--pts-start", choices=PTS_PHASES)
    parser.add_argument("--require-transport", choices=("usb", "sata"))
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("job", choices=(
        "suite", "reviewer", "bootbench", "pts", "queue-depth", "prefill",
        "mixed-sequential", "prefilled-mixed-sequential", "datasheet-randwrite",
        "datasheet-mixed-70read", "randwrite-fsync",
    ))
    args = parser.parse_args()
    if os.geteuid() != 0 or not args.execute:
        parser.error("run as root with --execute")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:+-]*", args.drive):
        parser.error("invalid drive label")
    if args.identity is None and args.drive not in DRIVES:
        parser.error("a new drive requires a pinned identity")
    if args.rate_mb < 0 or (args.rate_mb and args.job != "prefill"):
        parser.error("a positive rate cap applies to standalone prefills only")
    if args.job == "bootbench" and args.bootbench is None:
        parser.error("bootbench requires --bootbench")
    if args.pts_start and args.job != "pts":
        parser.error("--pts-start requires the pts job")
    wait_for_units(args.wait_unit)
    for path in args.require_completion:
        if not json.loads(path.read_text()).get("end"):
            raise BenchError(f"Missing completion record in {path}")
    args.output.mkdir(parents=True, exist_ok=False)
    suite = Suite(args.output, args.drive, args.max_rounds, args.bootbench, args.identity)
    if args.require_transport:
        transport = output(["lsblk", "-dn", "-o", "TRAN", str(suite.device)]).strip()
        if transport != args.require_transport:
            raise BenchError(f"{suite.label}: expected {args.require_transport}, found {transport or 'unknown'}")
    if args.job in {"suite", "reviewer"}:
        suite.run("full" if args.job == "suite" else "reviewer")
        return
    suite.snapshot("before")
    try:
        if args.job == "bootbench":
            suite.boot()
            if not (suite.root / "bootbench.txt").is_file():
                raise BenchError("BootBench did not produce a final result")
        elif args.job == "prefill":
            prefill(suite, args.rate_mb)
        elif args.job == "pts":
            suite.pts(start_at=args.pts_start or PTS_PHASES[0])
        elif args.job == "queue-depth":
            from ssd_qd_compare import cpu_groups, run_drive

            run_drive(suite, cpu_groups(), {})
        elif args.job in {"datasheet-randwrite", "datasheet-mixed-70read"}:
            datasheet_random(suite, mixed=args.job == "datasheet-mixed-70read")
        elif args.job == "randwrite-fsync":
            randwrite_fsync(suite)
        else:
            if args.job == "mixed-sequential":
                prefill(suite, 0)
            mixed_sequential(suite, args.max_rounds)
    finally:
        suite.snapshot("after")


if __name__ == "__main__":
    main()
