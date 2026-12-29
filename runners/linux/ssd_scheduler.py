#!/usr/bin/env python3
"""Persist and reschedule HP SSD benchmark jobs between workload boundaries."""

import argparse
from contextlib import contextmanager
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import time
from uuid import uuid4

from ssd_bench import BenchError, DRIVES, block_topology, check_target, now

KINDS = ("suite", "reviewer", "bootbench", "pts", "queue-depth", "prefill", "mixed-sequential",
         "prefilled-mixed-sequential", "datasheet-randwrite", "datasheet-mixed-70read")
LEGACY_UNITS = (
    "ssd-benchmark-retry.service", "ssd-qd-compare.service", "ssd-sm951-bootbench-rerun.service",
    "ssd-sm951-mixed-sequential.service",
    "ssd-s4520-datasheet-randwrite.service",
    "ssd-s4520-datasheet-mixed-70read.service",
)
PREFIX = "ssd-scheduler-job-"
WORKER = Path(__file__).resolve().with_name("ssd_bench_job.py")
PYTHON = "/usr/bin/python3"
BY_ID = Path("/dev/disk/by-id")
SYS_BLOCK = Path("/sys/class/block")
PCI_ADDRESS = re.compile(r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]")


def device_transport(device):
    try:
        path = (SYS_BLOCK / device.name).resolve(strict=True)
    except OSError:
        return "unknown"
    if any(re.fullmatch(r"usb\d+", part) for part in path.parts):
        return "usb"
    pci_hops = sum(PCI_ADDRESS.fullmatch(part) is not None for part in path.parts)
    if device.name.startswith("nvme") or pci_hops > 1:
        return "pcie"
    if pci_hops == 1 and any(re.fullmatch(r"ata\d+", part) for part in path.parts):
        return "sata"
    return "unknown"


def scan_targets():
    disks = {row["path"]: row for row in block_topology() if row["type"] == "disk"}
    for alias in sorted(BY_ID.iterdir(), key=lambda path: (
        not path.name.startswith(("ata-", "nvme-")), path.name
    )):
        device = alias.resolve()
        disk = disks.pop(str(device), None)
        if disk is None:
            continue
        identity = (alias.name, (disk["model"] or "").strip(), (disk["serial"] or "").strip())
        reason = None
        try:
            check_target(alias.name, identity)
        except BenchError as exc:
            reason = str(exc)
        yield {"by_id": identity[0], "model": identity[1], "serial": identity[2],
               "transport": device_transport(device), "eligible": reason is None, "reason": reason}


def select_identity(drive):
    if drive in DRIVES:
        check_target(drive)
        return DRIVES[drive]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:+-]*", drive):
        raise ValueError("Use a /dev/disk/by-id basename from scan")
    device = (BY_ID / drive).resolve(strict=True)
    for disk in block_topology():
        if disk["path"] == str(device):
            identity = (drive, (disk["model"] or "").strip(), (disk["serial"] or "").strip())
            check_target(drive, identity)
            return identity
    raise ValueError(f"Could not identify {drive} as a local whole drive")


def job_identity(row):
    return json.loads(row["identity"]) if row["identity"] else DRIVES[row["drive"]]


def job_transport(row):
    device = (BY_ID / job_identity(row)[0]).resolve()
    return device_transport(device)


def connect(path):
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS jobs (
        id INTEGER PRIMARY KEY, drive TEXT NOT NULL, kind TEXT NOT NULL,
        priority INTEGER NOT NULL, dependencies TEXT NOT NULL, rate INTEGER NOT NULL,
        bootbench TEXT, state TEXT NOT NULL DEFAULT 'pending', unit TEXT NOT NULL UNIQUE,
        output TEXT, started TEXT, finished TEXT, detail TEXT, identity TEXT
    )""")
    with transaction(db):
        if "identity" not in {column["name"] for column in db.execute("PRAGMA table_info(jobs)")}:
            db.execute("ALTER TABLE jobs ADD COLUMN identity TEXT")
    return db


@contextmanager
def transaction(db):
    db.execute("BEGIN IMMEDIATE")
    with db:
        yield


def job(db, job_id):
    row = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise ValueError(f"Unknown job {job_id}")
    return row


def add(db, drive, kind, priority, dependencies, rate, bootbench, identity=None):
    dependencies = list(dict.fromkeys(dependencies))
    with transaction(db):
        parents = [job(db, parent) for parent in dependencies]
        serial = (identity or DRIVES[drive])[2]
        if kind == "prefilled-mixed-sequential":
            if sum(row["kind"] == "prefill" and job_identity(row)[2] == serial for row in parents) != 1:
                raise ValueError("A prefilled measurement requires one same-drive prefill dependency")
        cursor = db.execute(
            """INSERT INTO jobs (drive, kind, priority, dependencies, rate, bootbench, unit, identity)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (drive, kind, priority, json.dumps(dependencies), rate, bootbench,
             PREFIX + uuid4().hex + ".service", json.dumps(identity) if identity else None),
        )
        return cursor.lastrowid


def update_pending(db, job_id, action, priority):
    with transaction(db):
        row = job(db, job_id)
        allowed = {"hold": {"pending"}, "release": {"held"},
                   "cancel": {"pending", "held"}, "priority": {"pending", "held"}}
        if row["state"] not in allowed[action]:
            raise ValueError(f"Cannot {action} job {job_id} in state {row['state']}")
        if action == "priority":
            db.execute("UPDATE jobs SET priority = ? WHERE id = ?", (priority, job_id))
        else:
            state = {"hold": "held", "release": "pending", "cancel": "cancelled"}[action]
            db.execute("UPDATE jobs SET state = ? WHERE id = ?", (state, job_id))


def unit_status(unit):
    return subprocess.run(
        ["systemctl", "show", "--no-pager", "-p", "LoadState", "-p", "ActiveState",
         "-p", "SubState", "-p", "Result", unit],
        capture_output=True, text=True,
    )


def unit_states(unit):
    result = unit_status(unit)
    state = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    if state.get("LoadState") == "not-found":
        return state
    if result.returncode or "ActiveState" not in state:
        raise RuntimeError(f"Cannot read {unit}: {result.stderr.strip()}")
    return state


def finish(db, row, state, detail):
    with db:
        db.execute("UPDATE jobs SET state = ?, finished = ?, detail = ? WHERE id = ?",
                   (state, now(), detail, row["id"]))


def reconcile(db):
    active = []
    for row in db.execute("SELECT * FROM jobs WHERE state IN ('dispatching', 'running')").fetchall():
        state = unit_states(row["unit"])
        if state.get("LoadState") == "not-found":
            finish(db, row, "interrupted", "Systemd unit missing; submit a new job to retry")
        elif state["ActiveState"] == "active" and state.get("SubState") == "exited":
            finish(db, row, "succeeded", state.get("Result"))
        elif state["ActiveState"] in {"failed", "inactive"}:
            finish(db, row, "failed", state.get("Result") or state["ActiveState"])
        else:
            active.append(row)
    return active


def compatible(candidate, active, budget):
    if not active:
        return candidate["kind"] != "prefill" or candidate["rate"] <= budget
    if candidate["kind"] != "prefill" or any(row["kind"] != "prefill" for row in active):
        return False
    if any(job_identity(row)[2] == job_identity(candidate)[2] for row in active):
        return False
    transports = [job_transport(row) for row in [candidate, *active]]
    if "unknown" in transports or transports.count("pcie") > 1:
        return False
    return candidate["rate"] + sum(row["rate"] for row in active) <= budget


def next_job(db, active, budget):
    for row in db.execute("SELECT * FROM jobs WHERE state = 'pending' ORDER BY priority DESC, id").fetchall():
        parents = [job(db, parent) for parent in json.loads(row["dependencies"])]
        if any(parent["state"] in {"failed", "interrupted", "cancelled", "blocked"} for parent in parents):
            finish(db, row, "blocked", "A dependency ended without success")
            continue
        if any(parent["state"] != "succeeded" for parent in parents):
            continue
        if row["kind"] == "prefilled-mixed-sequential":
            serial = job_identity(row)[2]
            prefill = next(parent for parent in parents if parent["kind"] == "prefill"
                           and job_identity(parent)[2] == serial)
            recent_jobs = db.execute(
                "SELECT * FROM jobs WHERE started IS NOT NULL ORDER BY started DESC, rowid DESC"
            )
            most_recent = next(candidate for candidate in recent_jobs if job_identity(candidate)[2] == serial)
            if most_recent["id"] != prefill["id"]:
                finish(db, row, "blocked", "Another same-drive job ran after prefill")
                continue
        return row if compatible(row, active, budget) else None
    return None


def reserve(db, row, output_root):
    # Re-read inside the write transaction so a concurrent hold takes effect before dispatch.
    with transaction(db):
        current = job(db, row["id"])
        if current["state"] != "pending" or current["priority"] != row["priority"]:
            return None
        output = output_root / f"{row['id']:05}-{row['drive']}-{row['kind']}-{row['unit'][len(PREFIX):len(PREFIX) + 8]}"
        db.execute("UPDATE jobs SET state = 'dispatching', output = ?, started = ? WHERE id = ?",
                   (str(output), datetime.now().astimezone().isoformat(), row["id"]))
        return output


def dispatch(db, row, output):
    command = [
        "systemd-run", "--unit=" + row["unit"], "--property=Type=exec",
        "--property=RemainAfterExit=yes", "--property=UMask=0022",
        "--property=StandardOutput=append:" + str(output) + ".log",
        "--property=StandardError=inherit", "/usr/bin/systemd-inhibit",
        "--what=sleep:idle", "--mode=block", "--why=SSD benchmark job",
        PYTHON, "-u", str(WORKER), "--drive", row["drive"], "--output", str(output),
        "--rate-mb", str(row["rate"]), "--execute",
    ]
    if row["bootbench"]:
        command.extend(["--bootbench", row["bootbench"]])
    command.extend(["--identity", *job_identity(row)])
    result = subprocess.run(command + [row["kind"]], capture_output=True, text=True)
    if result.returncode and unit_states(row["unit"]).get("LoadState") == "not-found":
        finish(db, row, "failed", result.stderr.strip())
        return
    with db:
        db.execute("UPDATE jobs SET state = 'running' WHERE id = ?", (row["id"],))


def other_scheduler_jobs(active):
    known = {row["unit"] for row in active}
    listing = subprocess.check_output(
        ["systemctl", "list-units", "--plain", "--no-legend", PREFIX + "*.service"], text=True
    )
    return any(fields[0] not in known and fields[2] in
               {"active", "activating", "deactivating", "reloading"} and fields[3] != "exited"
               for line in listing.splitlines() if len(fields := line.split()) >= 4)


def unit_busy(unit):
    state = unit_states(unit)
    return (state.get("ActiveState") in {"active", "activating", "deactivating", "reloading"}
            and state.get("SubState") != "exited")


def run(db, output_root, budget, once):
    output_root.mkdir(parents=True, exist_ok=True)
    with Path("/run/lock/ssd-bench-scheduler.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            active = reconcile(db)
            legacy_active = any(unit_busy(unit) for unit in LEGACY_UNITS)
            if not legacy_active and not other_scheduler_jobs(active):
                candidate = next_job(db, active, budget)
                if candidate is not None:
                    output = reserve(db, candidate, output_root)
                    if output is not None:
                        dispatch(db, candidate, output)
                    continue
            if once:
                return
            time.sleep(2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("/var/lib/ssd-benchmarks/scheduler.sqlite"))
    cli = parser.add_subparsers(dest="action", required=True)
    submit = cli.add_parser("add")
    submit.add_argument("drive", help="Built-in label or a by-id basename reported by scan")
    submit.add_argument("kind", choices=KINDS)
    submit.add_argument("--after", action="append", type=int, default=[])
    submit.add_argument("--priority", type=int, default=0)
    submit.add_argument("--rate-mb", type=int)
    submit.add_argument("--bootbench", type=Path)
    cli.add_parser("list")
    cli.add_parser("scan")
    for action in ("hold", "release", "cancel", "priority"):
        control = cli.add_parser(action)
        control.add_argument("id", type=int)
        if action == "priority":
            control.add_argument("value", type=int)
    runner = cli.add_parser("run")
    runner.add_argument("--output-root", type=Path, default=Path("/var/lib/ssd-benchmarks/scheduled"))
    runner.add_argument("--budget-mb", type=int, default=1200)
    runner.add_argument("--once", action="store_true")
    runner.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error("run as root")
    if args.action == "run" and (not args.execute or args.budget_mb <= 0):
        parser.error("run requires --execute and a positive bandwidth budget")
    if args.action == "add":
        if args.rate_mb is not None and (args.kind != "prefill" or args.rate_mb <= 0):
            parser.error("a positive rate cap applies to prefill only")
        if args.kind == "bootbench" and not args.bootbench:
            parser.error("bootbench requires --bootbench")
    try:
        if args.action == "scan":
            for target in scan_targets():
                print(json.dumps(target))
            return
        db = connect(args.db)
        if args.action == "add":
            rate = (args.rate_mb or 500) if args.kind == "prefill" else 0
            source = str(args.bootbench.resolve(strict=True)) if args.bootbench else None
            identity = select_identity(args.drive)
            print(add(db, args.drive, args.kind, args.priority, args.after, rate, source, identity))
        elif args.action == "list":
            for row in db.execute("SELECT * FROM jobs ORDER BY priority DESC, id"):
                print(json.dumps(dict(row)))
        elif args.action == "run":
            run(db, args.output_root.resolve(), args.budget_mb, args.once)
        else:
            update_pending(db, args.id, args.action, getattr(args, "value", None))
    except (BenchError, OSError, RuntimeError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
