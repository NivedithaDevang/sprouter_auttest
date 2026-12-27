import atexit
import fcntl
import io
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import zipfile
import ssl
import certifi

from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from django.contrib import messages
from django.core.paginator import Paginator
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import render, redirect
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from automation.config import settings as automation_settings


PROJECT_ROOT = Path(__file__).resolve().parents[1]
REPORTS_ROOT = PROJECT_ROOT / "reports"
ARCHIVE_ROOT = REPORTS_ROOT / "archive"
REPORT_RETENTION_DAYS = 30

INDIA_TIMEZONE = ZoneInfo("Asia/Kolkata")

EXECUTION_LOCK_FILE = REPORTS_ROOT / ".execution.lock"
_EXECUTION_PROCESSES = {}
_STOP_REQUESTED_EXECUTIONS = set()
_EXECUTION_HEARTBEATS = {}
_EXECUTION_PROCESSES_LOCK = threading.Lock()
DASHBOARD_HEARTBEAT_TIMEOUT_SECONDS = 30

VALID_STATUS_FILTERS = {"all", "completed", "failed", "stopped"}

BROWSER_OPTIONS = {
    "chrome": {
        "name": "Google Chrome",
        "args": ["--browser=chromium", "--browser-channel=chrome"],
    },
    "edge": {
        "name": "Microsoft Edge",
        "args": ["--browser=chromium", "--browser-channel=msedge"],
    },
}

DEFAULT_BROWSER_KEY = "chrome"
BROWSER_NAME = BROWSER_OPTIONS[DEFAULT_BROWSER_KEY]["name"]


def _get_browser_config(request):
    browser_key = request.POST.get("browser", DEFAULT_BROWSER_KEY).lower().strip()
    return BROWSER_OPTIONS.get(browser_key, BROWSER_OPTIONS[DEFAULT_BROWSER_KEY])


TEST_SUITES = {
    "login": {
        "name": "Login Tests",
        "file": "automation/tests/test_login.py",
    },
    "signup": {
        "name": "Signup Tests",
        "file": "automation/tests/test_signup.py",
    },
    "reset": {
        "name": "Reset Password Tests",
        "file": "automation/tests/test_reset_password.py",
    },
}


def create_report_directory():
    REPORTS_ROOT.mkdir(parents=True, exist_ok=True)

    started_at = datetime.now(timezone.utc)
    execution_id = started_at.strftime("%Y%m%d_%H%M%S_%fZ")

    report_dir = REPORTS_ROOT / execution_id
    html_report = report_dir / "html" / "report.html"
    pdf_report = report_dir / "pdf" / "report.pdf"

    html_report.parent.mkdir(parents=True, exist_ok=True)
    pdf_report.parent.mkdir(parents=True, exist_ok=True)

    return {
        "report_dir": report_dir,
        "html_report": html_report,
        "pdf_report": pdf_report,
    }


def _acquire_execution_lock():
    REPORTS_ROOT.mkdir(parents=True, exist_ok=True)
    lock_file = open(EXECUTION_LOCK_FILE, "a+")

    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return lock_file
    except BlockingIOError:
        lock_file.close()
        return None


def _release_execution_lock(lock_file):
    if lock_file is None:
        return

    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    finally:
        lock_file.close()


def _is_execution_running():
    REPORTS_ROOT.mkdir(parents=True, exist_ok=True)
    lock_file = open(EXECUTION_LOCK_FILE, "a+")

    try:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            return False
        except BlockingIOError:
            return True
    finally:
        lock_file.close()


def _process_matches_report(process_id, report_dir):
    try:
        if os.getpgid(process_id) != process_id:
            return False
        result = subprocess.run(
            ["ps", "-p", str(process_id), "-o", "command="],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        logging.exception("Could not verify process for report %s", report_dir.name)
        return False

    expected_report = str(
        (report_dir / "html" / "report.html").resolve()
    )
    return (
        result.returncode == 0
        and "-m pytest" in result.stdout
        and expected_report in result.stdout
    )


def _find_process_for_report(report_dir):
    status_path = report_dir / "status.json"
    if status_path.is_file():
        try:
            process_id = json.loads(
                status_path.read_text(encoding="utf-8")
            ).get("process_id")
        except (OSError, ValueError):
            logging.exception(
                "Could not read process id for report %s",
                report_dir.name,
            )
            process_id = None

        if (
            isinstance(process_id, int)
            and process_id > 0
            and _process_matches_report(process_id, report_dir)
        ):
            return process_id

    try:
        result = subprocess.run(
            ["ps", "-axo", "pid=,pgid=,command="],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        logging.exception(
            "Could not search for pytest process for report %s",
            report_dir.name,
        )
        return None

    if result.returncode != 0:
        logging.error(
            "Could not search for pytest process for report %s: %s",
            report_dir.name,
            result.stderr.strip(),
        )
        return None

    expected_report = str(
        (report_dir / "html" / "report.html").resolve()
    )
    for line in result.stdout.splitlines():
        match = re.match(r"\s*(\d+)\s+(\d+)\s+(.*)", line)
        if not match:
            continue
        process_id, process_group_id = map(int, match.groups()[:2])
        command = match.group(3)
        if (
            process_id == process_group_id
            and "-m pytest" in command
            and expected_report in command
        ):
            return process_id
    return None


def _get_active_execution_id():
    with _EXECUTION_PROCESSES_LOCK:
        for execution_id, process in _EXECUTION_PROCESSES.items():
            if process.poll() is None:
                return execution_id

    if not REPORTS_ROOT.is_dir():
        return None

    for report_dir in sorted(REPORTS_ROOT.iterdir(), reverse=True):
        if (
            not report_dir.is_dir()
            or report_dir.is_symlink()
            or report_dir.name == ARCHIVE_ROOT.name
        ):
            continue
        status_path = report_dir / "status.json"
        if not status_path.is_file() or status_path.is_symlink():
            continue
        try:
            status = json.loads(status_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            logging.exception(
                "Could not read status for report run %s",
                report_dir.name,
            )
            continue
        if status.get("status") not in {"running", "stopping"}:
            continue
        if _find_process_for_report(report_dir) is not None:
            return report_dir.name
    return None


def _format_utc_timestamp(timestamp):
    if not timestamp:
        return ""

    try:
        parsed_time = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        if parsed_time.tzinfo is None:
            return timestamp
        parsed_time = parsed_time.astimezone(timezone.utc)
        return parsed_time.strftime("%d %b %Y, %I:%M:%S %p UTC")
    except (ValueError, TypeError):
        return timestamp


def _format_execution_time(execution_id):
    try:
        if execution_id.endswith("Z"):
            started_at = datetime.strptime(
                execution_id, "%Y%m%d_%H%M%S_%fZ"
            ).replace(tzinfo=timezone.utc)
        else:
            started_at = datetime.strptime(
                execution_id[:15], "%Y%m%d_%H%M%S"
            ).replace(tzinfo=INDIA_TIMEZONE)
            started_at = started_at.astimezone(timezone.utc)
    except ValueError:
        return ""

    return started_at.strftime("%d %b %Y, %I:%M:%S %p UTC")


def _fetch_google_sheet_csv(csv_url):
    request = Request(
        csv_url,
        headers={"User-Agent": "Mozilla/5.0"}
    )

    ssl_context = ssl.create_default_context(cafile=certifi.where())

    with urlopen(request, timeout=30, context=ssl_context) as response:
        return response.read()


def _download_csv_response(csv_url, filename):
    try:
        csv_content = _fetch_google_sheet_csv(csv_url)
        response = HttpResponse(
            csv_content,
            content_type="text/csv; charset=utf-8"
        )
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response
    except Exception:
        return HttpResponse(
            "Could not download CSV from Google Sheets. "
            "Please check the published CSV URL and try again.",
            status=502,
            content_type="text/plain"
        )


def _download_csv_zip(csv_files, zip_filename):
    try:
        zip_buffer = io.BytesIO()

        with zipfile.ZipFile(
            zip_buffer,
            mode="w",
            compression=zipfile.ZIP_DEFLATED
        ) as zip_file:
            for filename, csv_url in csv_files:
                csv_content = _fetch_google_sheet_csv(csv_url)
                zip_file.writestr(filename, csv_content)

        zip_buffer.seek(0)

        response = HttpResponse(
            zip_buffer.getvalue(),
            content_type="application/zip"
        )
        response["Content-Disposition"] = f'attachment; filename="{zip_filename}"'
        return response
    except Exception:
        return HttpResponse(
            "Could not download CSV files from Google Sheets. "
            "Please check the published CSV URLs and try again.",
            status=502,
            content_type="text/plain"
        )


@require_GET
def download_login_csv(request):
    return _download_csv_response(automation_settings.LOGIN_CSV_URL, "login.csv")


@require_GET
def download_signup_csv(request):
    csv_files = [
        ("individual_signup.csv", automation_settings.INDIVIDUAL_CSV_URL),
        ("business_signup.csv", automation_settings.BUSINESS_CSV_URL),
    ]
    return _download_csv_zip(csv_files, "signup_csvs.zip")


@require_GET
def download_reset_csv(request):
    return _download_csv_response(
        automation_settings.RESET_PASSWORD_CSV_URL,
        "reset_password.csv"
    )


@require_GET
def download_all_csv(request):
    csv_files = [
        ("login.csv", automation_settings.LOGIN_CSV_URL),
        ("individual_signup.csv", automation_settings.INDIVIDUAL_CSV_URL),
        ("business_signup.csv", automation_settings.BUSINESS_CSV_URL),
        ("reset_password.csv", automation_settings.RESET_PASSWORD_CSV_URL),
    ]
    return _download_csv_zip(csv_files, "sprouter_all_test_data.zip")


def _report_artifact_files(report_dir):
    artifacts = []
    for kind, suffix in (("html", "*.html"), ("pdf", "*.pdf")):
        artifact_dir = report_dir / kind
        if not artifact_dir.is_dir() or artifact_dir.is_symlink():
            continue
        artifacts.extend(
            (kind, path)
            for path in sorted(artifact_dir.glob(suffix))
            if path.is_file() and not path.is_symlink()
        )
    return artifacts


def _archive_expired_reports(now=None):
    if not REPORTS_ROOT.is_dir():
        return 0
    if ARCHIVE_ROOT.is_symlink():
        logging.error("Archive root is a symlink; refusing to archive reports")
        return 0

    cutoff = (now or datetime.now(timezone.utc)).timestamp() - timedelta(
        days=REPORT_RETENTION_DAYS
    ).total_seconds()
    archived_runs = 0

    for report_dir in REPORTS_ROOT.iterdir():
        if (
            not report_dir.is_dir()
            or report_dir.is_symlink()
            or report_dir.name == ARCHIVE_ROOT.name
        ):
            continue

        status_path = report_dir / "status.json"
        if status_path.is_file():
            try:
                status = json.loads(status_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                logging.exception(
                    "Could not read status for report run %s; skipping archive",
                    report_dir.name,
                )
                continue
            if status.get("status") in {"running", "stopping"}:
                continue

        artifacts = _report_artifact_files(report_dir)
        if not artifacts:
            continue

        try:
            if any(path.stat().st_mtime > cutoff for _, path in artifacts):
                continue
        except OSError:
            logging.exception(
                "Could not check report file age for %s; skipping archive",
                report_dir.name,
            )
            continue

        destinations = [
            (source, ARCHIVE_ROOT / kind / report_dir.name / source.name)
            for kind, source in artifacts
        ]
        if any(
            target.exists()
            or target.is_symlink()
            or target.parent.is_symlink()
            or target.parent.parent.is_symlink()
            for _, target in destinations
        ):
            logging.warning(
                "Archive destination already exists for report run %s; skipping",
                report_dir.name,
            )
            continue

        moved = []
        try:
            for source, target in destinations:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(source), str(target))
                moved.append((source, target))
        except OSError:
            logging.exception("Could not archive report run %s", report_dir.name)
            for source, target in reversed(moved):
                try:
                    source.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(target), str(source))
                except OSError:
                    logging.exception(
                        "Could not roll back archived report file %s",
                        target,
                    )
            continue
        archived_runs += 1

    return archived_runs


def _archived_execution_ids():
    execution_ids = set()
    if ARCHIVE_ROOT.is_symlink():
        logging.error("Archive root is a symlink; refusing to scan it")
        return execution_ids

    for kind in ("html", "pdf"):
        kind_dir = ARCHIVE_ROOT / kind
        if not kind_dir.is_dir() or kind_dir.is_symlink():
            continue
        for run_dir in kind_dir.iterdir():
            if (
                run_dir.is_dir()
                and not run_dir.is_symlink()
                and any(
                    path.is_file() and not path.is_symlink()
                    for path in run_dir.iterdir()
                )
            ):
                execution_ids.add(run_dir.name)
    return execution_ids


def _get_archived_artifacts(execution_id):
    if (
        not execution_id
        or Path(execution_id).name != execution_id
        or execution_id in {".", ".."}
        or ARCHIVE_ROOT.is_symlink()
    ):
        raise Http404("Archived report not found")

    artifacts = []
    for kind, suffix in (("html", "*.html"), ("pdf", "*.pdf")):
        kind_dir = ARCHIVE_ROOT / kind
        run_dir = kind_dir / execution_id
        if (
            kind_dir.is_symlink()
            or run_dir.is_symlink()
            or not run_dir.is_dir()
        ):
            continue
        resolved_run_dir = run_dir.resolve()
        if resolved_run_dir.parent != kind_dir.resolve():
            raise Http404("Archived report not found")
        artifacts.extend(
            (kind, path)
            for path in sorted(run_dir.glob(suffix))
            if path.is_file() and not path.is_symlink()
        )
    return artifacts


def _build_report_entry(execution_id, report_dir, archived=False):
    if archived:
        artifacts = _get_archived_artifacts(execution_id)
        html_available = any(kind == "html" for kind, _ in artifacts)
        pdf_available = any(kind == "pdf" for kind, _ in artifacts)
    else:
        artifacts = _report_artifact_files(report_dir)
        html_available = any(kind == "html" for kind, _ in artifacts)
        pdf_available = any(kind == "pdf" for kind, _ in artifacts)

    summary = {}
    summary_path = report_dir / "summary.json"
    if summary_path.is_file() and not summary_path.is_symlink():
        try:
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            logging.exception(
                "Could not read summary for report run %s",
                execution_id,
            )

    suite_name_path = report_dir / "suite_name.txt"
    suite_name = (
        suite_name_path.read_text(encoding="utf-8").strip()
        if suite_name_path.is_file() and not suite_name_path.is_symlink()
        else "Test Execution"
    )
    browser_path = report_dir / "browser.txt"
    browser_name = (
        browser_path.read_text(encoding="utf-8").strip()
        if browser_path.is_file() and not browser_path.is_symlink()
        else BROWSER_NAME
    )

    status_data = {}
    status_path = report_dir / "status.json"
    if status_path.is_file() and not status_path.is_symlink():
        try:
            status_data = json.loads(status_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            logging.exception(
                "Could not read status for report run %s",
                execution_id,
            )

    screenshots_dir = report_dir / "screenshots"
    traces_dir = report_dir / "traces"
    trace_file = traces_dir / "combined_trace.zip"
    screenshot_paths = (
        sorted(screenshots_dir.glob("*.png"))
        if screenshots_dir.is_dir() and not screenshots_dir.is_symlink()
        else []
    )

    return {
        "execution_id": execution_id,
        "suite_name": suite_name,
        "browser": browser_name,
        "summary": summary,
        "status": status_data.get("status", "unknown"),
        "status_message": status_data.get("message", ""),
        "started_at": _format_execution_time(execution_id),
        "generated_at": _format_utc_timestamp(
            summary.get("report_generated_at_utc")
        ),
        "html_available": html_available,
        "pdf_available": pdf_available,
        "screenshot_count": sum(
            path.is_file() and not path.is_symlink()
            for path in screenshot_paths
        ),
        "trace_available": (
            trace_file.is_file()
            and not traces_dir.is_symlink()
            and not trace_file.is_symlink()
        ),
        "archived": archived,
    }


def dashboard(request):
    _archive_expired_reports()
    is_archive_tab = request.GET.get("tab") == "bin"
    status_filter = request.GET.get("status", "all").lower().strip()
    if status_filter not in VALID_STATUS_FILTERS:
        status_filter = "all"

    archived_ids = _archived_execution_ids()
    all_reports = []

    if is_archive_tab:
        for execution_id in sorted(archived_ids, reverse=True):
            report_dir = REPORTS_ROOT / execution_id
            all_reports.append(
                _build_report_entry(execution_id, report_dir, archived=True)
            )
    elif REPORTS_ROOT.exists():
        for folder in sorted(REPORTS_ROOT.iterdir(), reverse=True):
            if (
                not folder.is_dir()
                or folder.is_symlink()
                or folder.name == ARCHIVE_ROOT.name
                or folder.name in archived_ids
            ):
                continue
            all_reports.append(_build_report_entry(folder.name, folder))

    status_counts = {
        "all": len(all_reports),
        "completed": sum(1 for r in all_reports if r["status"] == "completed"),
        "failed": sum(1 for r in all_reports if r["status"] == "failed"),
        "stopped": sum(1 for r in all_reports if r["status"] == "stopped"),
    }

    if status_filter != "all":
        filtered_reports = [
            r for r in all_reports if r["status"] == status_filter
        ]
    else:
        filtered_reports = all_reports

    paginator = Paginator(filtered_reports, 5)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)
    active_execution_id = _get_active_execution_id()

    return render(request, "dashboard.html", {
        "reports": page_obj,
        "page_obj": page_obj,
        "total_reports": status_counts["all"],
        "filtered_total": paginator.count,
        "status_filter": status_filter,
        "status_counts": status_counts,
        "active_tab": "bin" if is_archive_tab else "active",
        "is_archive_tab": is_archive_tab,
        "execution_running": (
            _is_execution_running() or active_execution_id is not None
        ),
        "active_execution_id": active_execution_id,
    })


def _get_test_cases(suite_key, browser_key=DEFAULT_BROWSER_KEY):
    suite = TEST_SUITES.get(suite_key)
    if suite is None:
        raise ValueError("Invalid test suite.")

    test_file = suite["file"]
    browser_config = BROWSER_OPTIONS.get(
        browser_key,
        BROWSER_OPTIONS[DEFAULT_BROWSER_KEY],
    )

    command = [
        sys.executable,
        "-m",
        "pytest",
        "--collect-only",
        "-q",
        "--disable-warnings",
        *browser_config["args"],
        test_file,
    ]

    result = subprocess.run(
        command,
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )

    if result.returncode != 0:
        error_output = (
            result.stderr.strip()
            or result.stdout.strip()
            or "Pytest could not collect test cases."
        )
        raise RuntimeError(error_output[-3000:])

    output = result.stdout + "\n" + result.stderr
    node_ids = []

    for line in output.splitlines():
        match = re.search(r"<Function\s+(.+?)>", line.strip())
        if match:
            function_name = match.group(1).strip()
            node_id = f"{test_file}::{function_name}"
            if node_id not in node_ids:
                node_ids.append(node_id)
            continue

        direct_match = re.match(
            r"(automation/tests/[^ ]+\.py::[^ ]+)",
            line.strip()
        )
        if direct_match:
            node_id = direct_match.group(1)
            if node_id not in node_ids:
                node_ids.append(node_id)

    if not node_ids:
        raise RuntimeError(
            "Pytest completed collection but no test cases "
            "could be identified. Check the pytest collection output."
        )

    test_cases = []

    for node_id in node_ids:
        test_name = node_id.split("::", 1)[-1]
        tc_match = re.search(r"TC\d+", test_name, re.IGNORECASE)

        if tc_match:
            case_number = tc_match.group(0).upper()
            if "individual" in test_name.lower():
                label = f"Individual - {case_number}"
            elif "business" in test_name.lower():
                label = f"Business - {case_number}"
            else:
                label = case_number
        else:
            readable_name = re.sub(r"\[[^\]]*\]", "", test_name)
            readable_name = readable_name.replace("_", " ").strip()
            label = readable_name.title()

        test_cases.append({
            "nodeid": node_id,
            "label": label,
        })

    return test_cases


@require_GET
def test_cases(request, suite):
    try:
        browser_key = request.GET.get("browser", DEFAULT_BROWSER_KEY).lower().strip()
        if browser_key not in BROWSER_OPTIONS:
            raise ValueError("Invalid browser selected.")
        cases = _get_test_cases(suite, browser_key)
        return JsonResponse({
            "suite": suite,
            "count": len(cases),
            "test_cases": cases,
        })
    except (ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        return JsonResponse({
            "error": str(error),
            "test_cases": [],
        }, status=400)


def _write_execution_status(report_dir, status, message, process_id=None):
    status_data = {
        "status": status,
        "message": message,
        "updated_at": datetime.now(timezone.utc).isoformat(
            timespec="seconds"
        ).replace("+00:00", "Z"),
        "timezone": "UTC",
    }
    if process_id is not None:
        status_data["process_id"] = process_id

    status_path = report_dir / "status.json"
    status_path.write_text(
        json.dumps(status_data, indent=2),
        encoding="utf-8"
    )


def _request_process_stop(execution_id, report_dir, process, reason):
    with _EXECUTION_PROCESSES_LOCK:
        if _EXECUTION_PROCESSES.get(execution_id) is not process:
            return "inactive"

        if process.poll() is not None:
            return "finished"

        if execution_id in _STOP_REQUESTED_EXECUTIONS:
            return "requested"

        _STOP_REQUESTED_EXECUTIONS.add(execution_id)
        try:
            _write_execution_status(
                report_dir,
                "stopping",
                reason,
                process_id=process.pid,
            )
        except OSError:
            _STOP_REQUESTED_EXECUTIONS.discard(execution_id)
            raise

        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            _STOP_REQUESTED_EXECUTIONS.discard(execution_id)
            if process.poll() is None:
                _write_execution_status(
                    report_dir,
                    "running",
                    "The stop signal could not reach the test process.",
                    process_id=process.pid,
                )
                logging.warning(
                    "Stop signal did not reach test execution %s",
                    execution_id,
                )
                return "failed"
            return "finished"
        except OSError:
            _STOP_REQUESTED_EXECUTIONS.discard(execution_id)
            if process.poll() is None:
                _write_execution_status(
                    report_dir,
                    "running",
                    "Could not send a stop signal to the test process.",
                    process_id=process.pid,
                )
            logging.exception(
                "Could not stop test execution %s",
                execution_id,
            )
            return "failed"
        return "requested"


def _monitor_dashboard_connection(execution_id, report_dir, process):
    while process.poll() is None:
        time.sleep(2)

        with _EXECUTION_PROCESSES_LOCK:
            if _EXECUTION_PROCESSES.get(execution_id) is not process:
                return
            last_heartbeat = _EXECUTION_HEARTBEATS.get(execution_id)

        if (
            last_heartbeat is not None
            and time.monotonic() - last_heartbeat
            > DASHBOARD_HEARTBEAT_TIMEOUT_SECONDS
        ):
            result = _request_process_stop(
                execution_id,
                report_dir,
                process,
                "Dashboard connection was lost. Stopping the test process.",
            )
            if result == "requested":
                logging.info(
                    "Stopped test execution %s after dashboard disconnect",
                    execution_id,
                )
            return


def _monitor_orphaned_process_group(report_dir, process_id):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            os.killpg(process_id, 0)
        except ProcessLookupError:
            _write_execution_status(
                report_dir,
                "stopped",
                "The test process was stopped by the user.",
                process_id=process_id,
            )
            return
        except OSError:
            logging.exception(
                "Could not check stopped test process %s",
                report_dir.name,
            )
            return
        time.sleep(0.25)

    try:
        os.killpg(process_id, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except OSError:
        logging.exception(
            "Could not force-stop test process %s",
            report_dir.name,
        )
        return

    _write_execution_status(
        report_dir,
        "stopped",
        "The test process was force-stopped by the user.",
        process_id=process_id,
    )


def _stop_executions_on_server_exit():
    with _EXECUTION_PROCESSES_LOCK:
        executions = list(_EXECUTION_PROCESSES.items())

    for execution_id, process in executions:
        report_dir = REPORTS_ROOT / execution_id
        result = _request_process_stop(
            execution_id,
            report_dir,
            process,
            "Dashboard server is shutting down. Stopping the test process.",
        )
        if result != "requested":
            continue

        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except OSError:
                logging.exception(
                    "Could not force-stop test execution %s",
                    execution_id,
                )
                continue
        _write_execution_status(
            report_dir,
            "stopped",
            "Test execution stopped because the dashboard server shut down.",
            process_id=process.pid,
        )


atexit.register(_stop_executions_on_server_exit)


def _monitor_process(process, report_dir, suite_name, lock_file):
    execution_id = report_dir.name
    try:
        return_code = process.wait()

        with _EXECUTION_PROCESSES_LOCK:
            was_stopped = execution_id in _STOP_REQUESTED_EXECUTIONS

            if was_stopped:
                _write_execution_status(
                    report_dir,
                    "stopped",
                    f"{suite_name} was stopped by the user.",
                    process_id=process.pid,
                )
            elif return_code == 0:
                _write_execution_status(
                    report_dir,
                    "completed",
                    f"{suite_name} completed successfully.",
                    process_id=process.pid,
                )
            else:
                _write_execution_status(
                    report_dir,
                    "failed",
                    f"{suite_name} finished with errors. Exit code: {return_code}",
                    process_id=process.pid,
                )
    finally:
        with _EXECUTION_PROCESSES_LOCK:
            _EXECUTION_PROCESSES.pop(execution_id, None)
            _STOP_REQUESTED_EXECUTIONS.discard(execution_id)
            _EXECUTION_HEARTBEATS.pop(execution_id, None)
        _release_execution_lock(lock_file)


def _start_test_execution(
    request,
    report_paths,
    command,
    suite_name,
    lock_file,
    browser_name=BROWSER_NAME,
):
    report_dir = report_paths["report_dir"]
    log_path = report_dir / "execution.log"

    try:
        (report_dir / "suite_name.txt").write_text(
            suite_name,
            encoding="utf-8"
        )

        (report_dir / "browser.txt").write_text(
            browser_name,
            encoding="utf-8"
        )

        _write_execution_status(
            report_dir,
            "running",
            f"Running {suite_name} in {browser_name}..."
        )

        log_file = open(log_path, "w", encoding="utf-8")

        try:
            process = subprocess.Popen(
                command,
                cwd=PROJECT_ROOT,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        finally:
            log_file.close()

        with _EXECUTION_PROCESSES_LOCK:
            _EXECUTION_PROCESSES[report_dir.name] = process
            _EXECUTION_HEARTBEATS[report_dir.name] = time.monotonic()

        _write_execution_status(
            report_dir,
            "running",
            f"Running {suite_name} in {browser_name}...",
            process_id=process.pid,
        )

        monitor = threading.Thread(
            target=_monitor_process,
            args=(process, report_dir, suite_name, lock_file),
            daemon=True,
        )
        monitor.start()

        heartbeat_monitor = threading.Thread(
            target=_monitor_dashboard_connection,
            args=(report_dir.name, report_dir, process),
            daemon=True,
        )
        heartbeat_monitor.start()

        messages.success(
            request,
            f"{suite_name} started in {browser_name}: {report_dir.name}"
        )

    except Exception as error:
        _write_execution_status(
            report_dir,
            "failed",
            f"Could not start {suite_name}: {error}"
        )
        _release_execution_lock(lock_file)
        messages.error(
            request,
            f"Could not start {suite_name}: {error}"
        )


def _run_suite(request, suite_key):
    suite = TEST_SUITES.get(suite_key)

    if suite is None:
        messages.error(request, "Invalid test suite selected.")
        return redirect("dashboard")

    run_mode = request.POST.get("run_mode", "all")
    test_file = suite["file"]
    suite_name = suite["name"]
    browser_config = _get_browser_config(request)
    browser_key = request.POST.get(
        "browser",
        DEFAULT_BROWSER_KEY,
    ).lower().strip()
    if browser_key not in BROWSER_OPTIONS:
        messages.error(request, "Invalid browser selected.")
        return redirect("dashboard")

    if run_mode == "single":
        selected_node_ids = list(dict.fromkeys(
            node_id.strip()
            for node_id in request.POST.getlist("nodeids")
            if node_id.strip()
        ))

        if not selected_node_ids:
            messages.error(request, "Please select at least one test case.")
            return redirect("dashboard")

        try:
            available_cases = _get_test_cases(suite_key, browser_key)
        except Exception as error:
            messages.error(request, f"Could not load test cases: {error}")
            return redirect("dashboard")

        valid_node_ids = {case["nodeid"] for case in available_cases}
        if any(node_id not in valid_node_ids for node_id in selected_node_ids):
            messages.error(
                request,
                "One or more selected test cases are invalid. "
                "Please refresh the dashboard and try again."
            )
            return redirect("dashboard")

        suite_name = f"{suite_name} - {len(selected_node_ids)} Selected Cases"
        pytest_targets = selected_node_ids

    elif run_mode == "all":
        pytest_targets = [test_file]

    else:
        messages.error(request, "Invalid execution mode.")
        return redirect("dashboard")

    lock_file = _acquire_execution_lock()

    if lock_file is None:
        messages.error(
            request,
            "Another test execution is already running. Please wait."
        )
        return redirect("dashboard")

    try:
        report_paths = create_report_directory()

        command = [
            sys.executable,
            "-m",
            "pytest",
            *pytest_targets,
            *browser_config["args"],
            "--headed",
            "-v",
            "-s",
            f"--html={report_paths['html_report']}",
            "--self-contained-html",
        ]

        _start_test_execution(
            request,
            report_paths,
            command,
            suite_name,
            lock_file,
            browser_name=browser_config["name"],
        )

    except Exception as error:
        _release_execution_lock(lock_file)
        messages.error(request, f"Could not start {suite_name}: {error}")

    return redirect("dashboard")


@require_POST
def run_login_tests(request):
    return _run_suite(request, "login")


@require_POST
def run_signup_tests(request):
    return _run_suite(request, "signup")


@require_POST
def run_reset_password_tests(request):
    return _run_suite(request, "reset")


@require_POST
def run_all_suites(request):
    lock_file = _acquire_execution_lock()

    if lock_file is None:
        messages.error(
            request,
            "Another test execution is already running. Please wait."
        )
        return redirect("dashboard")

    try:
        report_paths = create_report_directory()
        browser_key = request.POST.get(
            "browser",
            DEFAULT_BROWSER_KEY,
        ).lower().strip()
        if browser_key not in BROWSER_OPTIONS:
            raise ValueError("Invalid browser selected.")
        browser_config = BROWSER_OPTIONS[browser_key]

        test_files = [suite["file"] for suite in TEST_SUITES.values()]

        command = [
            sys.executable,
            "-m",
            "pytest",
            *test_files,
            *browser_config["args"],
            "--headed",
            "-v",
            "-s",
            f"--html={report_paths['html_report']}",
            "--self-contained-html",
        ]

        _start_test_execution(
            request,
            report_paths,
            command,
            "All Suites",
            lock_file,
            browser_name=browser_config["name"],
        )

    except Exception as error:
        _release_execution_lock(lock_file)
        messages.error(request, f"Could not start All Suites: {error}")

    return redirect("dashboard")


@require_GET
def execution_lock_status(request):
    active_execution_id = _get_active_execution_id()
    response_data = {
        "running": (
            _is_execution_running() or active_execution_id is not None
        ),
        "execution_id": active_execution_id,
    }
    if active_execution_id is not None:
        response_data["stop_url"] = reverse(
            "stop_execution",
            args=[active_execution_id],
        )
        response_data["heartbeat_url"] = reverse(
            "execution_heartbeat",
            args=[active_execution_id],
        )
    return JsonResponse(response_data)


@require_POST
def execution_heartbeat(request, execution_id):
    with _EXECUTION_PROCESSES_LOCK:
        process = _EXECUTION_PROCESSES.get(execution_id)
        if process is None or process.poll() is not None:
            return JsonResponse(
                {"error": "Execution is not active."},
                status=409,
            )
        _EXECUTION_HEARTBEATS[execution_id] = time.monotonic()
    return JsonResponse({"received": True})


@require_POST
def stop_execution(request, execution_id):
    report_dir = _get_execution_directory(execution_id)

    with _EXECUTION_PROCESSES_LOCK:
        process = _EXECUTION_PROCESSES.get(execution_id)
        is_registered_process = process is not None

    if is_registered_process:
        result = _request_process_stop(
            execution_id,
            report_dir,
            process,
            "Stop requested. Waiting for the test process to exit.",
        )
        if result == "requested":
            messages.success(request, "Stop requested for the running test.")
        elif result == "finished":
            messages.info(request, "This test run has already finished.")
        elif result == "failed":
            messages.error(request, "Could not stop the test process.")
        else:
            messages.error(request, "This test run is no longer active.")
        return redirect("dashboard")

    process_id = _find_process_for_report(report_dir)
    if process_id is None:
        messages.error(request, "This test run is no longer active.")
        return redirect("dashboard")

    _write_execution_status(
        report_dir,
        "stopping",
        "Stop requested. Waiting for the test process to exit.",
        process_id=process_id,
    )
    try:
        os.killpg(process_id, signal.SIGTERM)
    except ProcessLookupError:
        messages.info(request, "This test run has already finished.")
    except OSError as error:
        _write_execution_status(
            report_dir,
            "running",
            f"Could not stop the test process: {error}",
            process_id=process_id,
        )
        logging.exception(
            "Could not stop test execution %s",
            execution_id,
        )
        messages.error(request, f"Could not stop the test process: {error}")
    else:
        watcher = threading.Thread(
            target=_monitor_orphaned_process_group,
            args=(report_dir, process_id),
            daemon=True,
        )
        watcher.start()
        messages.success(request, "Stop requested for the running test.")

    return redirect("dashboard")


@require_GET
def execution_status(request, execution_id):
    report_dir = _get_execution_directory(execution_id)
    status_path = report_dir / "status.json"

    if not status_path.is_file():
        return JsonResponse({
            "status": "unknown",
            "message": "Execution status is not available yet."
        })

    try:
        status_data = json.loads(status_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return JsonResponse({
            "status": "unknown",
            "message": "Could not read execution status."
        }, status=500)

    return JsonResponse({
        key: status_data[key]
        for key in ("status", "message", "updated_at", "timezone")
        if key in status_data
    })


def view_html_report(request, execution_id):
    report_dir = _get_execution_directory(execution_id)
    html_files = (
        report_dir / "html" / "report.html",
        report_dir / "html" / f"{execution_id}.html",
    )
    report_path = next(
        (
            path
            for path in html_files
            if path.is_file() and not path.is_symlink()
        ),
        None,
    )

    if report_path is None:
        report_path = next(
            (
                path
                for kind, path in _get_archived_artifacts(execution_id)
                if kind == "html"
            ),
            None,
        )

    if report_path is None:
        raise Http404("Report not found")

    return FileResponse(open(report_path, "rb"), content_type="text/html")


def view_pdf_report(request, execution_id):
    report_dir = _get_execution_directory(execution_id)
    report_path = report_dir / "pdf" / "report.pdf"

    if not report_path.is_file() or report_path.is_symlink():
        report_path = next(
            (
                path
                for kind, path in _get_archived_artifacts(execution_id)
                if kind == "pdf"
            ),
            None,
        )

    if report_path is None or not report_path.is_file():
        raise Http404("PDF report not found")

    return FileResponse(open(report_path, "rb"), content_type="application/pdf")


def view_trace(request, execution_id):
    report_dir = _get_execution_directory(execution_id)
    traces_dir = report_dir / "traces"
    trace_path = traces_dir / "combined_trace.zip"

    if (
        traces_dir.is_symlink()
        or trace_path.is_symlink()
        or not trace_path.is_file()
    ):
        raise Http404("Playwright trace not found")

    trace_path = trace_path.resolve()

    if trace_path.parent != traces_dir.resolve() or not trace_path.is_file():
        raise Http404("Playwright trace not found")

    return FileResponse(
        open(trace_path, "rb"),
        as_attachment=True,
        filename=f"{execution_id}_trace.zip",
        content_type="application/zip",
    )


def view_screenshots(request, execution_id):
    report_dir = _get_execution_directory(execution_id)
    screenshots_dir = report_dir / "screenshots"

    if screenshots_dir.is_symlink():
        raise Http404("Screenshots not found")

    screenshots = []

    if screenshots_dir.is_dir():
        screenshots = [
            {
                "name": path.stem,
                "url": reverse("view_screenshot", args=(execution_id, path.name)),
            }
            for path in sorted(screenshots_dir.glob("*.png"))
            if path.is_file() and not path.is_symlink()
        ]

    return render(request, "screenshot_gallery.html", {
        "execution_id": execution_id,
        "screenshots": screenshots,
    })


def view_screenshot(request, execution_id, filename):
    report_dir = _get_execution_directory(execution_id)
    screenshots_dir = report_dir / "screenshots"
    screenshot_path = screenshots_dir / filename

    if (
        screenshots_dir.is_symlink()
        or Path(filename).name != filename
        or Path(filename).suffix.lower() != ".png"
        or screenshot_path.is_symlink()
    ):
        raise Http404("Screenshot not found")

    screenshot_path = screenshot_path.resolve()

    if screenshot_path.parent != screenshots_dir.resolve() or not screenshot_path.is_file():
        raise Http404("Screenshot not found")

    return FileResponse(open(screenshot_path, "rb"), content_type="image/png")


def _get_execution_directory(execution_id):
    reports_root = REPORTS_ROOT.resolve()
    execution_path = REPORTS_ROOT / execution_id

    if execution_path.is_symlink():
        raise Http404("Test run not found")

    execution_dir = execution_path.resolve()

    if execution_dir.parent != reports_root or not execution_dir.is_dir():
        raise Http404("Test run not found")

    return execution_dir


def _cleanup_archive_run_directories(execution_id, delete_files=False):
    if ARCHIVE_ROOT.is_symlink():
        raise Http404("Archived report not found")
    for kind in ("html", "pdf"):
        kind_dir = ARCHIVE_ROOT / kind
        archived_run_dir = kind_dir / execution_id
        if kind_dir.is_symlink() or archived_run_dir.is_symlink():
            raise Http404("Archived report not found")
        if archived_run_dir.is_dir():
            resolved_run_dir = archived_run_dir.resolve()
            if resolved_run_dir.parent != kind_dir.resolve():
                raise Http404("Archived report not found")
            if delete_files:
                shutil.rmtree(resolved_run_dir)
            else:
                archived_run_dir.rmdir()


@require_POST
def restore_archived_report(request, execution_id):
    artifacts = _get_archived_artifacts(execution_id)
    if not artifacts:
        messages.error(request, "No archived report files were found to restore.")
        return redirect(f"{reverse('dashboard')}?tab=bin")

    report_path = REPORTS_ROOT / execution_id
    if report_path.is_symlink():
        raise Http404("Test run not found")
    if report_path.exists() and not report_path.is_dir():
        raise Http404("Test run not found")
    report_path.mkdir(parents=True, exist_ok=True)
    report_dir = _get_execution_directory(execution_id)

    destinations = [
        (source, report_dir / kind / source.name)
        for kind, source in artifacts
    ]
    if any(
        destination.exists()
        or destination.is_symlink()
        or destination.parent.is_symlink()
        or destination.parent.resolve().parent != report_dir.resolve()
        for _, destination in destinations
    ):
        messages.error(
            request,
            "A report file already exists in Active Reports; nothing was restored.",
        )
        return redirect(f"{reverse('dashboard')}?tab=bin")

    moved = []
    try:
        for source, destination in destinations:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(destination))
            moved.append((source, destination))
            destination.touch()
        _cleanup_archive_run_directories(execution_id)
    except OSError:
        logging.exception("Could not restore archived report run %s", execution_id)
        for source, destination in reversed(moved):
            try:
                source.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(destination), str(source))
            except OSError:
                logging.exception(
                    "Could not roll back restored report file %s",
                    destination,
                )
        messages.error(request, "Could not restore the archived report files.")
        return redirect(f"{reverse('dashboard')}?tab=bin")

    messages.success(
        request,
        "Report restored. Its 30-day retention period starts again from now.",
    )
    return redirect("dashboard")


@require_POST
def delete_archived_report(request, execution_id):
    artifacts = _get_archived_artifacts(execution_id)
    if not artifacts:
        messages.error(request, "No archived report files were found to delete.")
        return redirect(f"{reverse('dashboard')}?tab=bin")

    report_path = REPORTS_ROOT / execution_id
    if report_path.is_symlink():
        raise Http404("Test run not found")
    if report_path.exists():
        report_dir = _get_execution_directory(execution_id)
        status_path = report_dir / "status.json"
        if status_path.is_file():
            try:
                status_data = json.loads(status_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                logging.exception(
                    "Could not read status for archived report run %s",
                    execution_id,
                )
                messages.error(request, "Could not verify the report run status.")
                return redirect(f"{reverse('dashboard')}?tab=bin")
            if status_data.get("status") in {"running", "stopping"}:
                messages.error(
                    request,
                    "A running or stopping report cannot be permanently deleted.",
                )
                return redirect(f"{reverse('dashboard')}?tab=bin")

    try:
        _cleanup_archive_run_directories(execution_id, delete_files=True)
        if report_path.exists():
            shutil.rmtree(report_path)
    except OSError:
        logging.exception("Could not permanently delete report run %s", execution_id)
        messages.error(request, "Could not permanently delete the archived report.")
        return redirect(f"{reverse('dashboard')}?tab=bin")

    messages.success(request, f"Report run {execution_id} was permanently deleted.")
    return redirect(f"{reverse('dashboard')}?tab=bin")


@require_POST
def delete_test_run(request, execution_id):
    report_dir = _get_execution_directory(execution_id)
    status_path = report_dir / "status.json"

    if status_path.is_file():
        try:
            status_data = json.loads(status_path.read_text(encoding="utf-8"))
            if status_data.get("status") in {"running", "stopping"}:
                messages.error(
                    request,
                    "This test execution is still running or stopping. "
                    "Try again after it finishes."
                )
                return redirect("dashboard")
        except (OSError, ValueError):
            pass

    shutil.rmtree(report_dir)

    messages.success(
        request,
        f"Deleted test run {execution_id} and all its artifacts."
    )

    return redirect("dashboard")


@require_GET
def download_report_bundle(request, execution_id):
    report_dir = _get_execution_directory(execution_id)
    zip_buffer = io.BytesIO()
    added = 0

    with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zip_file:
        html_files = (
            report_dir / "html" / "report.html",
            report_dir / "html" / f"{execution_id}.html",
        )
        html_path = next(
            (p for p in html_files if p.is_file() and not p.is_symlink()),
            None,
        )
        if html_path:
            zip_file.write(html_path, arcname=f"{execution_id}_report.html")
            added += 1

        pdf_path = report_dir / "pdf" / "report.pdf"
        if pdf_path.is_file() and not pdf_path.is_symlink():
            zip_file.write(pdf_path, arcname=f"{execution_id}_report.pdf")
            added += 1

    if added == 0:
        raise Http404("No HTML or PDF report found to bundle.")

    zip_buffer.seek(0)
    response = HttpResponse(zip_buffer.getvalue(), content_type="application/zip")
    response["Content-Disposition"] = (
        f'attachment; filename="{execution_id}_reports.zip"'
    )
    return response


@require_POST
def open_mail_draft(request, execution_id):
    report_dir = _get_execution_directory(execution_id)
    zip_path = report_dir / f"{execution_id}_reports.zip"

    added = 0
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zip_file:
        html_files = (
            report_dir / "html" / "report.html",
            report_dir / "html" / f"{execution_id}.html",
        )
        html_path = next(
            (p for p in html_files if p.is_file() and not p.is_symlink()),
            None,
        )
        if html_path:
            zip_file.write(html_path, arcname=f"{execution_id}_report.html")
            added += 1

        pdf_path = report_dir / "pdf" / "report.pdf"
        if pdf_path.is_file() and not pdf_path.is_symlink():
            zip_file.write(pdf_path, arcname=f"{execution_id}_report.pdf")
            added += 1

    if added == 0:
        if zip_path.exists():
            zip_path.unlink()
        return JsonResponse(
            {"error": "No HTML or PDF report found to attach."},
            status=404,
        )

    entry = _build_report_entry(execution_id, report_dir)
    summary = entry.get("summary") or {}
    subject = f"[Sprouter QA] {entry['suite_name']} - {entry['status'].upper()}"
    body = "\n".join([
        "Hello,",
        "",
        f"Please find the attached test execution report (HTML & PDF) for {entry['suite_name']}.",
        "",
        f"Status: {entry['status'].upper()}",
        f"Browser: {entry['browser']}",
        f"Executed At: {entry['started_at']}",
        f"Verdict: {summary.get('verdict', '-')}",
        f"Passed: {summary.get('passed', 0)} | Failed: {summary.get('failed', 0)} | Skipped: {summary.get('skipped', 0)}",
        f"Duration: {summary.get('duration_seconds', '-')}s",
    ])

    def _esc(text):
        return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")

    applescript = f'''
tell application "Mail"
    activate
    set newMessage to make new outgoing message with properties {{subject:"{_esc(subject)}", content:"{_esc(body)}" & return & return, visible:true}}
    tell newMessage
        make new attachment with properties {{file name:POSIX file "{_esc(str(zip_path.resolve()))}"}} at after the last paragraph
    end tell
end tell
'''

    try:
        subprocess.run(
            ["osascript", "-e", applescript],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
        return JsonResponse({"ok": True})
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError) as error:
        logging.exception("Could not open Mail draft for %s", execution_id)
        return JsonResponse(
            {"error": f"Could not open Apple Mail draft: {error}"},
            status=500,
        )