import json
import os
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

from dashboard.run_state import update_run_state


def _utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _junit_summary(junit_path: Path):
    if not junit_path.is_file():
        return {"passed": 0, "failed": 0, "skipped": 0, "total": 0}

    root = ET.parse(junit_path).getroot()
    cases = root.findall(".//testcase")
    failed = sum(
        case.find("failure") is not None or case.find("error") is not None
        for case in cases
    )
    skipped = sum(case.find("skipped") is not None for case in cases)
    total = len(cases)
    return {
        "passed": total - failed - skipped,
        "failed": failed,
        "skipped": skipped,
        "total": total,
    }


def _stop_process(process):
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return

    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()


def run(report_dir: Path):
    report_dir = report_dir.resolve()
    run_state = report_dir / "run.json"
    state = {}
    lock_fd = os.environ.get("DASHBOARD_LOCK_FD")
    start_time = time.monotonic()

    try:
        state = json.loads(run_state.read_text(encoding="utf-8"))
        update_run_state(
            report_dir,
            {"status": "running", "started_at": _utc_now(), "runner_pid": os.getpid()},
        )

        python_path = os.pathsep.join(
            str(path) for path in (report_dir.parents[1], os.environ.get("PYTHONPATH", ""))
            if str(path)
        )
        env = {
            **os.environ,
            "DASHBOARD_RUN_STATE": str(run_state),
            "PYTHONPATH": python_path,
            "TZ": "UTC",
        }
        command = [
            sys.executable,
            "-m",
            "pytest",
            "-o",
            "addopts=",
            *state["nodeids"],
            "--browser",
            state["browser_engine"],
            "--html",
            str(report_dir / "html" / "report.html"),
            "--self-contained-html",
            "--junitxml",
            str(report_dir / "junit.xml"),
            "-v",
            "-s",
            "--tb=short",
        ]
        if state.get("browser_channel"):
            command.extend(["--browser-channel", state["browser_channel"]])
        if state.get("headed"):
            command.append("--headed")

        with (report_dir / "execution.log").open("a", encoding="utf-8") as log_file:
            process = subprocess.Popen(
                command,
                cwd=report_dir.parents[1],
                env=env,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            update_run_state(report_dir, {"pytest_pid": process.pid})
            stopped = False
            while process.poll() is None:
                if (report_dir / "stop.requested").exists() and not stopped:
                    stopped = True
                    update_run_state(report_dir, {"status": "stopping"})
                    _stop_process(process)
                    break
                time.sleep(0.25)
            exit_code = process.wait()

        report_incomplete = False
        try:
            summary = _junit_summary(report_dir / "junit.xml")
        except ET.ParseError:
            if not stopped:
                raise
            report_incomplete = True
            summary = {"passed": 0, "failed": 0, "skipped": 0, "total": 0}
        if stopped and not (report_dir / "junit.xml").is_file():
            report_incomplete = True
        status = (
            "cancelled"
            if stopped
            else "completed"
            if exit_code == 0
            else "failed"
        )
        update_run_state(
            report_dir,
            {
                **summary,
                "status": status,
                "exit_code": exit_code,
                "duration_seconds": round(time.monotonic() - start_time, 2),
                "completed_at": _utc_now(),
                **(
                    {"error": "The run was stopped before the complete JUnit report was written."}
                    if report_incomplete
                    else {}
                ),
            },
        )
    except Exception as error:
        update_run_state(
            report_dir,
            {
                "status": "failed",
                "error": str(error),
                "duration_seconds": round(time.monotonic() - start_time, 2),
                "completed_at": _utc_now(),
            },
        )
        raise
    finally:
        if lock_fd is not None:
            os.close(int(lock_fd))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python -m dashboard.runner <report-directory>")
    run(Path(sys.argv[1]))