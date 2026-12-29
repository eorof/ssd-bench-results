#!/usr/bin/env python3
"""Run the HP SSD suite, keeping the system SSD outside the target allowlist."""

import argparse
import csv
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import statistics
import subprocess
import time

FIO = "/usr/local/bin/fio"
SMART = "/usr/sbin/smartctl"
GIB = 1024 ** 3
BLOCKS = (1048576, 131072, 65536, 32768, 16384, 8192, 4096, 512)
MIXES = (100, 95, 65, 50, 35, 5, 0)
PTS_PHASES = ("tp-131072", "tp-1048576", "lat", "iops", "wsat")
PERCENTILES = "50:95:99:99.9:99.99:99.999"
DRIVES = {
    "sm951": ("ata-SAMSUNG_MZHPV256HDGL-000L1_S1WTNYAG304567", "MZHPV256HDGL", "S1WTNYAG304567"),
    "s4520": ("ata-INTEL_SSDSCKKB480GZ_PHYK3481016J480B", "SSDSCKKB480GZ", "PHYK3481016J480B"),
    "p41": ("nvme-P41PL_NVMe_SOLIDIGM_512GB_BTEH31760JE7512F", "P41PL", "BTEH31760JE7512F"),
    "cisco": ("ata-R9M2SH6Q240GQF73C_STP27050556", "R9M2SH6Q240GQF73C", "STP27050556"),
}
SYSTEM_DRIVE_SERIAL = "212PC9F0QL52"
CSV_FIELDS = ["test", "job", "direction", "iops", "MB_s", "total_ios", "io_bytes",
              "mean_us", "p50_us", "p95_us", "p99_us", "p99_9_us", "p99_99_us",
              "p99_999_us", "max_us"]


class BenchError(Exception):
    pass


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def output(command, timeout=15):
    return subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=True).stdout


def record(path, command):
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=25)
        path.write_text(result.stdout + result.stderr)
        return result.returncode
    except (OSError, subprocess.TimeoutExpired) as exc:
        path.write_text(str(exc) + "\n")
        return 255


def flatten(devices):
    for device in devices:
        yield device
        yield from flatten(device.get("children", []))


def block_topology():
    return list(flatten(json.loads(output(["lsblk", "-J", "-b", "-o",
        "NAME,PATH,TYPE,MAJ:MIN,MODEL,SERIAL,SIZE,MOUNTPOINTS,LOG-SEC,DISC-MAX"
    ]))["blockdevices"]))


def check_target(label, identity=None):
    drive_id, model, serial = identity or DRIVES[label]
    if Path(drive_id).name != drive_id or not model or not serial:
        raise BenchError(f"{label}: expected a by-id basename, model and serial")
    if serial == SYSTEM_DRIVE_SERIAL:
        raise BenchError(f"{label}: HP system drive is excluded")
    alias = Path("/dev/disk/by-id") / drive_id
    try:
        device = alias.resolve(strict=True)
        metadata = device.stat()
    except OSError as exc:
        raise BenchError(f"{label}: expected device missing at {alias}") from exc
    if not stat.S_ISBLK(metadata.st_mode):
        raise BenchError(f"{alias} is not a block device")
    target = next((row for row in block_topology() if row["path"] == str(device)), None)
    if (target is None or target["type"] != "disk" or model not in (target["model"] or "")
            or (target["serial"] or "").strip() != serial):
        raise BenchError(f"{label}: unexpected target identity at {device}")
    mounts = {line.split()[2] for line in Path("/proc/self/mountinfo").read_text().splitlines()}
    swap = {Path(line.split()[0]).resolve()
            for line in Path("/proc/swaps").read_text().splitlines()[1:]}
    for row in flatten([target]):
        sysfs = Path("/sys/class/block") / row["name"]
        if (any(row["mountpoints"] or []) or row["maj:min"] in mounts
                or Path(row["path"]) in swap or any((sysfs / "holders").iterdir())):
            raise BenchError(f"{label}: mounted, held or swap device at {row['path']}")
    return alias, device, target


def stable(series):
    mean = statistics.mean(series)
    center = (len(series) - 1) / 2
    slope = (sum((index - center) * value for index, value in enumerate(series))
             / sum((index - center) ** 2 for index in range(len(series))))
    return mean > 0 and max(series) - min(series) <= .2 * mean and abs(slope) * (len(series) - 1) <= .1 * mean


def summarize(jobs):
    for job in jobs:
        for direction in ("read", "write", "trim"):
            entry = job.get(direction, {})
            if not entry.get("total_ios"):
                continue
            lat = entry["clat_ns"]
            percentiles = lat.get("percentile", {})
            row = {
                "job": job["jobname"], "direction": direction, "iops": entry["iops"],
                "MB_s": entry["bw_bytes"] / 1e6, "total_ios": entry["total_ios"],
                "io_bytes": entry["io_bytes"], "mean_us": lat["mean"] / 1000,
                "max_us": lat["max"] / 1000,
            }
            for field, quantile in zip(CSV_FIELDS[8:14], (50, 95, 99, 99.9, 99.99, 99.999)):
                key = f"{quantile:.6f}"
                if key in percentiles:
                    row[field] = percentiles[key] / 1000
            yield row


class Suite:
    def __init__(self, root, label, max_rounds, bootbench, identity=None):
        self.root = root / label
        self.root.mkdir()
        self.label = label
        self.max_rounds = max_rounds
        self.bootbench = bootbench
        self.identity = identity
        self.alias, self.device, self.target = check_target(label, identity)
        self.capacity = self.target["size"]
        self.sector = self.target["log-sec"]
        self.has_discard = self.target["disc-max"] > 0
        self.active = self.capacity * 3 // 4
        self.kernel_start = now()
        self.counter = 0
        self.skips = []
        with (self.root / "results.csv").open("w") as handle:
            csv.DictWriter(handle, fieldnames=CSV_FIELDS).writeheader()

    def log(self, message):
        print(f"{now()} {self.label} {message}", flush=True)

    def skip(self, message):
        self.skips.append(message)
        with (self.root / "skips.txt").open("a") as handle:
            handle.write(f"{now()} {message}\n")
        self.log(f"SKIP {message}")

    def check(self):
        alias, device, target = check_target(self.label, self.identity)
        if alias != self.alias or device != self.device or target["size"] != self.capacity:
            raise BenchError(f"{self.label}: device changed during the current run")

    def retry_check(self):
        for attempt in range(2):
            try:
                self.check()
                return
            except (BenchError, OSError, subprocess.SubprocessError):
                if attempt:
                    raise
                time.sleep(20)

    def snapshot(self, name):
        self.check()
        cmd = [SMART, "-x"]
        if self.label == "cisco":
            cmd += ["-d", "sat"]
        record(self.root / f"{name}.smart.txt", cmd + [str(self.alias)])
        record(self.root / f"{name}.smart.json", cmd + ["-j", str(self.alias)])
        device = self.device.name
        for section, command in {
            "udev": ["udevadm", "info", "--query=property", "--name", str(self.alias)],
            "block": ["lsblk", "-b", "-O", str(self.alias)],
            "link": ["sh", "-c", 'p=$(readlink -f "/sys/class/block/$1"); '
                     'while [ "$p" != /sys ] && [ "$p" != / ]; do '
                     'for f in current_link_speed current_link_width max_link_speed max_link_width speed; do '
                     '[ ! -r "$p/$f" ] || printf "%s %s %s\n" "${p##*/}" "$f" "$(cat "$p/$f")"; done; '
                     'p=${p%/*}; done', "link", device],
        }.items():
            if name == "before":
                record(self.root / f"{section}.txt", command)
        sysfs = Path("/sys/class/block") / device
        with (self.root / "sysfs-snapshots.jsonl").open("a") as handle:
            readings = {}
            for key in ("stat", "queue/write_cache", "queue/max_sectors_kb",
                        "queue/max_hw_sectors_kb", "device/queue_depth"):
                path = sysfs / key
                if path.exists():
                    readings[key] = path.read_text().strip()
            handle.write(json.dumps({"time": now(), "phase": name, "metrics": readings}) + "\n")

    def monitored(self, command, directory, seconds):
        self.check()
        start = time.monotonic()
        with (directory / "console.log").open("w") as log:
            worker = subprocess.Popen(command, cwd=directory, stdout=log, stderr=subprocess.STDOUT,
                                      start_new_session=True)
            try:
                while True:
                    try:
                        code = worker.wait(timeout=10)
                        break
                    except subprocess.TimeoutExpired:
                        self.check()
                        if time.monotonic() - start > seconds:
                            raise BenchError(f"{directory.name} exceeded {seconds}s")
            finally:
                if worker.poll() is None:
                    os.killpg(worker.pid, signal.SIGTERM)
                    try:
                        worker.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        os.killpg(worker.pid, signal.SIGKILL)
                        worker.wait(timeout=8)
        self.check()
        elapsed = time.monotonic() - start
        if code:
            raise BenchError(f"{directory.name}: exit {code}; see {directory / 'console.log'}")
        return elapsed

    def directory(self, label):
        self.counter += 1
        directory = self.root / f"{self.counter:04d}-{label}"
        directory.mkdir()
        return directory

    def fio(self, label, jobs, *, seconds=0, size=None, offset=0, timeout=None, logs=False,
            readonly=False, extra_global=(), size_alignment=1048576, retry=True):
        directory = self.directory(label)
        self.log(f"START {directory.name}")
        size = self.active if size is None else size
        # Round the global region down to an aligned byte count.
        size = size // size_alignment * size_alignment
        start = now()
        # fio treats unescaped colons as filename separators.
        filename = str(self.alias).replace(":", r"\:")
        config = ["[global]", f"filename={filename}", "allow_file_create=0",
                  "direct=1", "ioengine=libaio", f"size={size}", f"offset={offset}",
                  "randrepeat=0", "refill_buffers=1", "clat_percentiles=1",
                  f"percentile_list={PERCENTILES}", *extra_global]
        if seconds:
            config += ["time_based=1", f"runtime={seconds}"]
        if logs:
            config += ["log_avg_msec=1000", "log_unix_epoch=1", "write_bw_log=io",
                       "write_iops_log=io", "write_hist_log=io", "log_hist_msec=10000"]
        for name, options in jobs:
            config += ["", f"[{name}]", *options]
        (directory / "job.fio").write_text("\n".join(config) + "\n")
        command = [FIO, "--output-format=json", "--output=result.json"]
        if readonly:
            command.append("--readonly")
        original = directory
        try:
            elapsed = self.monitored(command + ["job.fio"], directory, timeout or seconds + 120)
        except BenchError as exc:
            if not retry:
                raise
            self.log(f"RETRY after 20 seconds: {exc}")
            time.sleep(20)
            self.retry_check()
            directory = original / "retry"
            directory.mkdir()
            shutil.copy2(original / "job.fio", directory)
            elapsed = self.monitored(command + ["job.fio"], directory, timeout or seconds + 120)
            self.skip(f"{original.name}: first attempt failed; retry saved separately and may have a changed starting state")
        try:
            data = json.loads((directory / "result.json").read_text())
            if not data["jobs"] or any(job.get("error", 1) for job in data["jobs"]):
                raise BenchError(f"{directory.name}: fio reported a job error")
            rows = list(summarize(data["jobs"]))
            if not rows:
                raise BenchError(f"{directory.name}: zero completed I/O")
        except (ValueError, KeyError) as exc:
            raise BenchError(f"{directory.name}: invalid fio output") from exc
        with (self.root / "results.csv").open("a") as handle:
            writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
            tag = original.name if directory == original else f"{original.name}/retry"
            writer.writerows({"test": tag, **row} for row in rows)
        (directory / "timing.json").write_text(json.dumps({
            "start": start, "end": now(), "elapsed_seconds": elapsed,
            "device": str(self.device), "expected_serial": self.target["serial"],
        }, indent=2) + "\n")
        self.log(f"DONE {directory.name} {elapsed:.1f}s")
        return rows

    def one(self, label, rw, block, depth, *, mix=None, **kwargs):
        options = [f"rw={rw}", f"bs={block}", f"iodepth={depth}"]
        if mix is not None:
            options.append(f"rwmixread={mix}")
        return self.fio(label, [("probe", options)], readonly=rw in ("read", "randread"), **kwargs)

    def discard(self, label):
        directory = self.directory(label)
        if not self.has_discard:
            self.skip(f"{label}: transport does not expose discard. Starting state is prior-use.")
            return False
        self.log(f"START {directory.name} host LBA discard")
        try:
            self.monitored(["blkdiscard", "-v", str(self.alias)], directory, 180)
        except BenchError as exc:
            self.check()
            self.skip(f"{label}: discard failed ({exc}). Starting state is prior-use.")
            return False
        return True

    def fill(self, label, block="128k", loops=1, size=None, depth=16):
        return self.one(label, "write", block, depth, size=self.capacity if size is None else size,
                        timeout=5400, logs=True, extra_global=(f"loops={loops}", "end_fsync=1"))

    def reviewer(self):
        scratch = 16 * GIB
        offset = GIB
        for block in ("128k", "1m", "4k"):
            rw = "randread" if block == "4k" else "read"
            for depth in (1, 8, 32):
                self.one(f"as-found-{rw}-{block}-qd{depth}", rw, block, depth,
                         size=scratch, offset=offset, seconds=10)
        self.discard("client-cache-reset")
        first_write_bytes = min(100_000_000_000, self.capacity)
        first_write_span = "100GB" if first_write_bytes == 100_000_000_000 else "full-drive"
        if first_write_span == "full-drive":
            self.log(f"100 GB write capped at drive capacity ({self.capacity} bytes before alignment)")
        self.fill(f"client-first-{first_write_span}", block="128k", size=first_write_bytes)
        self.snapshot(f"after-{first_write_span}")
        for block in ("128k", "1m", "4k"):
            for depth in (1, 2, 4, 8, 16, 32):
                rw = "randread" if block == "4k" else "read"
                self.one(f"written-{rw}-{block}-qd{depth}", rw, block, depth,
                         size=scratch, offset=offset, seconds=10)
                rw = "randwrite" if block == "4k" else "write"
                self.one(f"written-{rw}-{block}-qd{depth}", rw, block, depth,
                         size=scratch, offset=offset, seconds=10)
        for mix in (100, 80, 60, 40, 20, 0):
            rw = {100: "randread", 0: "randwrite"}.get(mix, "randrw")
            self.one(f"anand-random4k-qd3-read{mix}", rw, "4k", 3,
                     mix=mix if rw == "randrw" else None, size=scratch, offset=offset, seconds=30)
        for workload in ("randread", "randwrite"):
            self.one(f"sr-{workload}-4k-qd1", workload, "4k", 1, size=scratch, offset=offset, seconds=20)
        self.one("sr-random8k-70read-qd32", "randrw", "8k", 32, mix=70,
                 size=scratch, offset=offset, seconds=45)
        self.client_fill_comparison(scratch, offset)
        for rate in (0, 15):
            jobs = [("read", ["rw=randread", "bs=4k", "iodepth=1", "size=8g"])]
            if rate:
                jobs.append(("write", ["rw=write", "bs=128k", "iodepth=1", "size=8g",
                                       "offset=9g", f"rate={rate}m"]))
            self.fio(f"read-qos-seq-writes-{rate}MiBs", jobs, seconds=60, offset=offset,
                     readonly=not rate, logs=True)
        self.discard("client-long-trace-reset")
        self.one("client-sequential-cache-trace", "write", "128k", 16, size=self.capacity,
                 timeout=5400, logs=True,
                 extra_global=("io_size=" + str(self.capacity // 131072 * 131072 * 2),
                               "runtime=1200", "end_fsync=1"))
        self.snapshot("after-cache-trace")

    def client_fill_comparison(self, size, offset):
        for fill in ("low", "75pct"):
            if not self.discard(f"client-fill-{fill}-reset"):
                self.skip("Controlled occupancy comparison requires a working discard path")
                return
            fill_size = 17 * GIB if fill == "low" else self.active
            self.fill(f"client-fill-{fill}-seed", size=fill_size)
            time.sleep(60)
            for depth in (1, 2, 4):
                self.one(f"client-fill-{fill}-4k-read-qd{depth}", "randread", "4k", depth,
                         size=size, offset=offset, seconds=20)
                self.one(f"client-fill-{fill}-4k-70read-qd{depth}", "randrw", "4k", depth,
                         mix=70, size=size, offset=offset, seconds=20)
            self.fio(f"client-fill-{fill}-4k-70read-q4t4", [
                ("mixed", ["rw=randrw", "rwmixread=70", "bs=4k", "iodepth=4",
                           "numjobs=4", "group_reporting=1"]),
            ], size=size, offset=offset, seconds=20)

    def boot(self):
        if not self.has_discard:
            self.skip("OCP BootBench: required TRIM is unavailable; running standalone mixed-load proxy")
            self.fio("boot-like-no-trim", [
                ("read", ["rw=randread", "bs=32k", "iodepth=8"]),
                ("write", ["rw=randwrite", "bs=128k", "iodepth=1", "rate=15m"]),
            ], seconds=120, logs=True)
            return
        if self.bootbench is None:
            self.skip("OCP BootBench: reviewed upstream files unavailable")
            return
        directory = self.directory("ocp-bootbench-v1-workload")
        for file in ("run.py", "init_write.fio", "rrbench.fio", "REVISION"):
            shutil.copy2(self.bootbench / file, directory / file)
        # Upstream uses lstat, requiring the canonical node. The allowlist is checked throughout.
        self.log(f"START {directory.name}")
        self.monitored(["/usr/bin/python3", "-u", "run.py", str(self.device)], directory, 10800)
        report = list(directory.glob("outputs/*/final_result.txt"))
        if len(report) != 1:
            self.skip("OCP BootBench: upstream final_result.txt absent")
            return
        result = report[0].read_text().strip()
        self.log(f"BootBench result {result}")
        (self.root / "bootbench.txt").write_text(result + "\n" +
            ("NVMe workload result; not a full OCP compliance assessment.\n" if self.label == "p41"
             else "Same workload on a non-NVMe device; diagnostic only.\n"))

    def pts_table(self, name, matrix, tracked, depth, fill_block):
        self.discard(f"pts-{name}-reset")
        self.fill(f"pts-{name}-wipc-2x", fill_block, loops=2, depth=depth)
        history = {point: [] for point in tracked}
        rounds = []
        positions = {100: 0, 0: 0}
        self.snapshot(f"pts-{name}-after-wipc")
        for round_no in range(1, self.max_rounds + 1):
            rows = []
            for mix, block in matrix:
                if block < self.sector:
                    continue
                point = f"pts-{name}-r{round_no:02d}-{block}-read{mix}"
                if name.startswith("tp-"):
                    readings = self.one(point, "read" if mix else "write", block, depth,
                                        seconds=60, offset=positions[mix],
                                        size=self.active - positions[mix])
                    # Keep a continuous stream across rounds by carrying the next completed LBA.
                    bytes_done = readings[0]["io_bytes"]
                    window = (self.active - positions[mix]) // 1048576 * 1048576
                    positions[mix] = (positions[mix] + bytes_done % window) % (self.active // 1048576 * 1048576)
                    if self.active - positions[mix] < 1048576:
                        positions[mix] = 0
                else:
                    rw = {100: "randread", 0: "randwrite"}.get(mix, "randrw")
                    readings = self.one(point, rw, block, depth, seconds=60,
                                        mix=mix if rw == "randrw" else None)
                rows.extend({"round": round_no, "read_pct": mix, "block": block, **row} for row in readings)
                key = (mix, block)
                if key in history:
                    metric = "MB_s" if name.startswith("tp-") else "iops"
                    value = (readings[0]["mean_us"] if name == "lat"
                             else sum(row[metric] for row in readings))
                    history[key].append(value)
            rounds.append(rows)
            steady = round_no >= 5 and all(stable(series[-5:]) for series in history.values())
            result = {"steady": steady, "round": round_no, "cap": self.max_rounds,
                      "history": {f"{mix}/{block}": data for (mix, block), data in history.items()},
                      "measurement_window": rounds[-5:] if steady else None}
            (self.root / f"pts-{name}-steady.json").write_text(json.dumps(result, indent=2) + "\n")
            self.log(f"PTS {name} round {round_no}/{self.max_rounds}; steady={steady}")
            if steady:
                return True
        self.skip(f"PTS {name}: steady state not reached within {self.max_rounds} rounds")
        return False

    def pts(self, start_at=PTS_PHASES[0]):
        for phase in PTS_PHASES[PTS_PHASES.index(start_at):]:
            if phase.startswith("tp-"):
                block = int(phase.removeprefix("tp-"))
                points = [(100, block), (0, block)]
                self.pts_table(phase, points, points, 32, str(block))
            elif phase == "lat":
                matrix = [(mix, block) for mix in (100, 65, 0) for block in (8192, 4096, 512)]
                if self.pts_table(phase, matrix, [(0, 4096)], 1, "128k"):
                    self.one("pts-lat-4k-write-tail", "randwrite", "4k", 1, seconds=1200, logs=True)
            elif phase == "iops":
                matrix = [(mix, block) for mix in MIXES for block in BLOCKS]
                self.pts_table(phase, matrix, [(0, 4096), (65, 65536), (100, 1048576)], 16, "128k")
            elif phase == "wsat":
                self.discard("pts-wsat-reset")
                self.one("pts-wsat-4k-random-time-series", "randwrite", "4k", 16,
                         timeout=3900, logs=True,
                         extra_global=(f"io_size={self.capacity * 4 // 4096 * 4096}", "runtime=3600"))

    def run(self, profile):
        self.log(f"BEGIN {self.device} {self.capacity} bytes")
        self.snapshot("before")
        try:
            self.reviewer()
            if profile == "full":
                try:
                    self.boot()
                except BenchError as exc:
                    self.check()
                    self.skip(f"BootBench execution failed: {exc}")
                self.pts()
        finally:
            record(self.root / "kernel-during.txt",
                   ["journalctl", "-k", "-b", "--since", self.kernel_start, "--no-pager"])
            try:
                self.snapshot("after")
            except (BenchError, OSError, subprocess.SubprocessError) as exc:
                self.skip(f"Final SMART unavailable: {exc}")
        self.log(f"END with {len(self.skips)} skipped items")
        return len(self.skips)


def system_info(path):
    for name, command in {
        "os": ["sh", "-c", "date -Is; uname -a; cat /etc/os-release; uptime; cat /proc/cmdline"],
        "cpu": ["lscpu"],
        "memory": ["free", "-h"],
        "pci": ["lspci", "-nnvv"],
        "pci-tree": ["lspci", "-tvnn"],
        "usb": ["lsusb", "-t"],
        "storage": ["lsblk", "-O", "-b"],
        "mounts": ["findmnt"],
        "firmware": ["dmidecode", "-t", "0", "-t", "1", "-t", "2", "-t", "17"],
        "kernel-before": ["journalctl", "-k", "-b", "--no-pager"],
        "tool-versions": ["sh", "-c", f"{FIO} --version; {SMART} --version; /usr/sbin/nvme version"],
        "power": ["sh", "-c", "cat /sys/devices/system/cpu/cpufreq/policy0/scaling_governor "
                  "/sys/devices/system/cpu/intel_pstate/no_turbo "
                  "/sys/module/pcie_aspm/parameters/policy; "
                  "for p in /sys/class/scsi_host/host*/link_power_management_policy; "
                  'do [ ! -f "$p" ] || { echo "$p"; cat "$p"; }; done'],
    }.items():
        record(path / f"host-{name}.txt", command)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--max-rounds", type=int, default=8, choices=range(5, 26), metavar="5..25")
    parser.add_argument("--bootbench", type=Path)
    parser.add_argument("--profile", choices=("full", "reviewer"), default="full")
    parser.add_argument("--drives", nargs="+", choices=DRIVES, default=list(DRIVES))
    parser.add_argument("--execute", action="store_true", help="permit destructive jobs on the listed non-system SSDs")
    args = parser.parse_args()
    if os.geteuid() != 0 or not args.execute:
        parser.error("run as root with --execute")
    root = args.output.resolve()
    root.mkdir(parents=True, exist_ok=False)
    if args.bootbench:
        args.bootbench = args.bootbench.resolve(strict=True)
    system_info(root)
    shutil.copy2(__file__, root / "run-source.py")
    status = {"start": now(), "profile": args.profile, "max_rounds": args.max_rounds,
              "order": args.drives, "drives": {}}

    def persist():
        stage = root / "status.tmp"
        stage.write_text(json.dumps(status, indent=2) + "\n")
        stage.replace(root / "status.json")

    telemetry = (root / "host-iostat.txt").open("w")
    monitor = subprocess.Popen(["iostat", "-xdy", "-t", "10"], stdout=telemetry, stderr=subprocess.STDOUT)
    try:
        for label in args.drives:
            status["drives"][label] = {"start": now(), "status": "running"}
            persist()
            try:
                suite = Suite(root, label, args.max_rounds, args.bootbench)
                count = suite.run(args.profile)
                status["drives"][label].update(status="completed-with-skips" if count else "completed",
                                               skipped=count)
            except (BenchError, OSError, subprocess.SubprocessError) as exc:
                print(f"{now()} {label} FAILED: {exc}", flush=True)
                status["drives"][label].update(status="failed", error=str(exc))
            finally:
                status["drives"][label]["end"] = now()
                persist()
    finally:
        monitor.terminate()
        monitor.wait()
        telemetry.close()
    status["end"] = now()
    persist()


if __name__ == "__main__":
    main()
