import importlib.util
import fcntl
import json
import sys
import tempfile
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location("fresh_automation", Path(__file__).resolve().parents[1] / "scripts/fresh-automation.py")
automation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(automation)


class AutomationTests(unittest.TestCase):
    def test_many_due_jobs_coalesce_and_order(self):
        jobs = {str(i): dict(period=600, offset=0, priority=i) for i in range(100)}
        now = 7 * 3600
        due = automation.due_jobs({}, now, jobs)
        self.assertEqual(len(due), 100)
        self.assertEqual(due[0][2], "0")
        state = {name: {"slot": 0} for name in jobs}
        self.assertEqual(len(automation.due_jobs(state, now, jobs)), 100)

    def test_dispatch_runs_one_per_tick_and_persists(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            calls = []
            def runner(name, cwd, args, timeout, fd):
                calls.append(name)
                return {"status": "ok"}
            registry = {name: (directory, []) for name in automation.JOBS}
            first = automation.tick(directory, now=25200, runner=runner, registry=registry)
            self.assertEqual(len(calls), 1)
            second = automation.tick(directory, now=25260, runner=runner, registry=registry)
            self.assertEqual(len(calls), 2)
            self.assertNotEqual(first["job"], second["job"])
            self.assertEqual(automation.tick(directory, now=25260, runner=runner, registry=registry)["state"], "idle")
            self.assertEqual(len(calls), 2)
            self.assertEqual(len(automation.read_state(directory)), 2)

    def test_shared_lock_defers_other_dispatcher(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            with (directory / "dispatch.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.assertEqual(automation.tick(directory, now=25200), {"state": "busy"})

    def test_collector_lock_is_respected(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            state = {"github": {"slot": 100000}}
            automation.write_state(directory, state)
            with (directory / ".ops-collect.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.assertEqual(automation.tick(directory, now=25200, registry={"operations": (directory, [])})["state"], "deferred")
            self.assertNotIn("operations", automation.read_state(directory))

    def test_cron_migration_preserves_unrelated_entries(self):
        wp = "* * * * * wp cron event run # AR_WP_CRON"
        old = wp + "\n*/10 * * * * collector " + automation.LEGACY + "\n"
        new = "* * * * * dispatcher " + automation.MARKER
        result = automation.cron_plan(old, new)
        self.assertEqual(result, wp + "\n" + new + "\n")
        self.assertEqual(automation.cron_plan(result, new), result)
        with self.assertRaises(ValueError):
            automation.cron_plan("*/5 * * * * python scripts/github-sync.py\n", new)

    def test_real_child_timeout_and_safe_result(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            with (directory / "dispatch.lock").open("a") as lock:
                result = automation.execute("github", directory, [sys.executable, "-c", "import time; time.sleep(20)"], 0.1, lock.fileno())
                self.assertEqual(result["status"], "timeout")
                result = automation.execute("github", directory, [sys.executable, "-c", "print('{\\\"state\\\":\\\"ok\\\",\\\"checked\\\":1,\\\"secret\\\":\\\"private\\\"}')"], 5, lock.fileno())
                self.assertEqual(result, {"status": "ok", "checked": 1})

    def test_collector_partial_and_missing_results(self):
        output = "\n".join(f"{app} ok db=ok logs=ok" for app in automation.APPS)
        self.assertEqual(automation.summarize("operations", output, 0)["status"], "ok")
        self.assertEqual(automation.summarize("operations", output + "\nkarel feedback export failed Error", 0)["status"], "attention")
        self.assertEqual(automation.summarize("operations", "ema ok db=ok logs=ok", 0)["status"], "attention")
        self.assertEqual(automation.summarize("github", '{"state":"attention","failed":1}', 0)["failed"], 1)


if __name__ == "__main__":
    unittest.main()
