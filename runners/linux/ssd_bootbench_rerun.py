#!/usr/bin/env python3
"""Repair the pinned upstream BootBench parser and run the SM951 workload again."""

import argparse
import inspect
import json
import os
from pathlib import Path
import subprocess

from ssd_bench import Suite, now

UPSTREAM = "ee1a2b581f14442bdd97d618111e7e8007edcdf3"
ORIGINAL = """def parse_output(output):
    with open(output, 'r') as f:
        data = json.load(f)
    return data
"""


def parse_output(output):
    import json
    import re

    with open(output, encoding="utf-8") as stream:
        text = stream.read()
    start = re.search(r'(?m)^\{\s*"fio version"\s*:', text)
    if start is None:
        raise ValueError(f"No fio JSON result in {output}")
    report, _ = json.JSONDecoder().raw_decode(text, start.start())
    if not isinstance(report.get("jobs"), list) or not report["jobs"]:
        raise ValueError(f"No fio jobs in {output}")
    return report


def prepare(source, fixture):
    revision = source / "REVISION"
    if revision.read_text().splitlines()[0] != UPSTREAM:
        raise ValueError("Unexpected upstream BootBench revision")
    fixtures = parse_output(fixture)["jobs"]
    if not any(job.get("jobname") == "write_job" and job.get("error") == 5 for job in fixtures):
        raise ValueError("The saved regression case did not preserve the failed write job")
    run = source / "run.py"
    code = run.read_text()
    replacement = inspect.getsource(parse_output)
    if code.count(ORIGINAL) == 1:
        fixed = code.replace(ORIGINAL, replacement, 1)
        compile(fixed, str(run), "exec")
        namespace = {"__name__": "bootbench_parser_check"}
        exec(fixed, namespace)
        if namespace["parse_output"](fixture)["jobs"] != fixtures:
            raise ValueError("Installed parser failed the saved regression case")
        temporary = run.with_suffix(".py.new")
        temporary.write_text(fixed)
        temporary.chmod(run.stat().st_mode & 0o777)
        temporary.replace(run)
    elif replacement not in code:
        raise ValueError("Unexpected upstream parser")
    revision.write_text(UPSTREAM + "\nLocal change: recover fio JSON after diagnostic text. Workloads and search unchanged.\n")
    print("BootBench parser verified against SM951's saved 256-worker failure", flush=True)


def rerun(source, primary_status, output):
    if "end" not in json.loads(primary_status.read_text()):
        raise ValueError("Primary benchmark has no completion record")
    os.environ["PATH"] = "/usr/local/bin:" + os.environ["PATH"]
    if subprocess.check_output(["fio", "--version"], text=True).strip() != "fio-3.43":
        raise ValueError("Expected fio 3.43")
    output.mkdir(parents=True, exist_ok=False)
    suite = Suite(output, "sm951", 8, source)
    suite.snapshot("before")
    suite.log("START corrected OCP-linked BootBench rerun")
    try:
        suite.boot()
    finally:
        suite.snapshot("after")
    if not (suite.root / "bootbench.txt").is_file():
        raise ValueError("BootBench did not produce a final result")
    print(f"{now()} SM951 BootBench rerun complete", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    patch = commands.add_parser("prepare")
    patch.add_argument("--fixture", required=True, type=Path)
    run = commands.add_parser("rerun")
    run.add_argument("--primary-status", required=True, type=Path)
    run.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error("run as root")
    if args.command == "prepare":
        prepare(args.source, args.fixture)
    else:
        rerun(args.source, args.primary_status, args.output)


if __name__ == "__main__":
    main()
