#!/usr/bin/env python3
"""Fresh Automation pilot: two registered background jobs, one EXON slot.
Run via a single minute cron. No daemon, AI, shell or database migration.
Unregistered jobs (including the existing WordPress cron) are not controlled.
"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
HOME = ROOT.parent
STATE = HOME / ".fresh-automation"
MARKER = "# FRESH_AUTOMATION_V1"
LEGACY = "# FRESH_OPS_COLLECT"
APPS = {"ai-engine", "ema", "linda", "boban", "eda", "karel", "viki", "fresh-chat"}
JOBS = {
    "operations": {"period": 600, "offset": 120, "timeout": 240, "priority": 0},
    "github": {"period": 900, "offset": 420, "timeout": 240, "priority": 1},
}


def commands():
    venv = HOME / "virtualenv"
    karel = HOME / "ai-coder.freshcrackers.cz"
    return {
        "operations": (ROOT, [str(venv / (ROOT.name + "/3.11/bin/python3.11_bin")),
                             "scripts/collect-operations.py", "--config", "ops-collect.json", "--apply"]),
        "github": (karel, [str(venv / (karel.name + "/3.11/bin/python")),
                           "scripts/github-sync.py", "--limit", "1", "--age-minutes", "15"]),
    }


def read_state(directory):
    path = directory / "state.json"
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("Invalid scheduler state")
    return data


def write_state(directory, data):
    fd, name = tempfile.mkstemp(prefix=".state-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, directory / "state.json")
    finally:
        if os.path.exists(name):
            os.unlink(name)


def due_jobs(state, now, jobs=JOBS):
    """Only newest eligible slot; never replay a backlog of missed intervals."""
    due = []
    for name, cfg in jobs.items():
        slot = (int(now) - cfg["offset"]) // cfg["period"]
        scheduled = slot * cfg["period"] + cfg["offset"]
        row = state.get(name, {})
        if row.get("slot", -1) < slot:
            due.append((scheduled, cfg["priority"], name, slot))
    return sorted(due)


def summarize(name, output, rc):
    if rc:
        return {"status": "failed", "exit_code": rc}
    if name == "operations":
        seen = {}
        for line in output.splitlines():
            fields = line.split()
            if len(fields) == 4 and fields[0] in APPS:
                seen[fields[0]] = fields[1:] == ["ok", "db=ok", "logs=ok"]
        count = sum(seen.values())
        return {"status": "ok" if count == len(APPS) and "feedback export failed" not in output else "attention",
                "apps_ok": count, "apps_expected": len(APPS)}
    try:
        row = json.loads(output.strip().splitlines()[-1])
        status = row.get("state")
        if status not in {"ok", "attention", "busy", "not_configured"}:
            status = "attention"
        result = {"status": status}
        for key in ("checked", "refreshed", "failed", "partial", "skipped"):
            if type(row.get(key)) is int:
                result[key] = row[key]
        return result
    except (ValueError, IndexError, AttributeError):
        return {"status": "attention"}


def execute(name, cwd, args, timeout, lock_fd):
    # The child retains the shared lock if the dispatcher is unexpectedly killed.
    with tempfile.TemporaryFile() as output:
        try:
            proc = subprocess.Popen(args, cwd=cwd, stdin=subprocess.DEVNULL,
                                    stdout=output, stderr=subprocess.STDOUT,
                                    start_new_session=True, pass_fds=(lock_fd,))
        except OSError as exc:
            return {"status": "failed", "error": type(exc).__name__}
        try:
            rc = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()
            return {"status": "timeout"}
        output.seek(0)
        return summarize(name, output.read(65536).decode("utf-8", "replace"), rc)


def tick(directory, now=None, runner=execute, registry=None):
    now = time.time() if now is None else now
    registry = commands() if registry is None else registry
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / "dispatch.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"state": "busy"}
        state = read_state(directory)
        for row in state.values():
            if row.get("status") == "running":
                row["status"] = "unknown"
        due = due_jobs(state, now)
        if not due:
            write_state(directory, state)
            return {"state": "idle"}
        _, _, name, slot = due[0]
        cwd, args = registry[name]
        # Also respect the already documented collector lock if used manually.
        # Karel's own github-sync.py has its own per-application lock.
        legacy = None
        try:
            if name == "operations":
                legacy = (cwd / ".ops-collect.lock").open("a")
                try:
                    fcntl.flock(legacy, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return {"state": "deferred", "job": name, "reason": "legacy_lock"}
            started = time.time()
            state[name] = {"slot": slot, "status": "running", "started_at": int(now)}
            write_state(directory, state)
            result = runner(name, cwd, args, JOBS[name]["timeout"], lock.fileno())
            state[name].update(result, finished_at=int(time.time()),
                               duration_seconds=round(time.time() - started, 2))
            write_state(directory, state)
            return {"job": name, **state[name]}
        finally:
            if legacy:
                legacy.close()


def cron_plan(old, line):
    """Replace only our marked entry and the prior specifically marked collector.
    Unknown direct triggers are a conflict; never delete someone else's cron.
    """
    retained = []
    for row in old.splitlines():
        stripped = row.rstrip()
        if stripped.endswith(MARKER) or stripped.endswith(LEGACY):
            continue
        if not stripped.lstrip().startswith("#") and (
                "collect-operations.py" in stripped or "github-sync.py" in stripped):
            raise ValueError("Unmanaged duplicate cron; review before migration")
        retained.append(row)
    return "\n".join(retained + [line]) + "\n"


def install():
    import shlex
    for cwd, args in commands().values():
        if not os.access(args[0], os.X_OK) or not (cwd / args[1]).is_file():
            raise ValueError("Required job/interpreter missing")
    if not (ROOT / "ops-collect.json").is_file():
        raise ValueError("Operations config missing")
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (STATE / "dispatch.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        old = subprocess.run(["crontab", "-l"], capture_output=True, text=True, check=True).stdout
        # The user already has an existing crontab; fail closed if reading fails.
        q = shlex.quote
        line = "* * * * * " + q(sys.executable) + " " + q(str(Path(__file__).resolve())) + " >> " + q(str(STATE / "dispatcher.log")) + " 2>&1 " + MARKER
        new = cron_plan(old, line)
        if new != old:
            fd, backup = tempfile.mkstemp(prefix="crontab-before-", dir=STATE)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(old)
            subprocess.run(["crontab", "-"], input=new, text=True, check=True)
            return {"state": "installed", "backup": Path(backup).name}
        return {"state": "already_installed"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--install-cron", action="store_true")
    modes.add_argument("--status", action="store_true")
    args = parser.parse_args()
    try:
        if args.install_cron:
            result = install()
        elif args.status:
            result = {"jobs": read_state(STATE), "capacity": 1, "scope": "registered_background_jobs"}
        else:
            result = tick(STATE)
        # Keep idle ticks out of the log; state contains the last run per job.
        if result.get("state") != "idle":
            print(json.dumps(result, sort_keys=True))
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(json.dumps({"state": "failed", "error": type(exc).__name__}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
