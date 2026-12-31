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

from django.conf import settings
from django.contrib import messages
from django.core.paginator import Paginator
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import render, redirect
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST
from automation.testdata.csvreader import read_csv_data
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


ENVIRONMENT_OPTIONS = {
    "dev": {"name": "DEV"},
    "production": {"name": "PRODUCTION"},
}
DEFAULT_ENVIRONMENT_KEY = "dev"


def _get_environment_key(request):
    return request.POST.get("environment", DEFAULT_ENVIRONMENT_KEY).strip().lower()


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

    expected_report = str((report_dir / "html" / "report.html").resolve())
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
            logging.exception("Could not read process id for report %s", report_dir.name)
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
        logging.exception("Could not search for pytest process for report %s", report_dir.name)
        return None

    if result.returncode != 0:
        logging.error(
            "Could not search for pytest process for report %s: %s",
            report_dir.name,
            result.stderr.strip(),
        )
        return None

    expected_report = str((report_dir / "html" / "report.html").resolve())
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
            logging.exception("Could not read status for report run %s", report_dir.name)
            continue
        if status.get("status") not in {"running", "stopping"}:
            continue
        if _find_process_for_report(report_dir) is not None:
            return report_dir.name
    return None


def _parse_execution_datetime(execution_id):
    try:
        if execution_id.endswith("Z"):
            return datetime.strptime(execution_id, "%Y%m%d_%H%M%S_%fZ").replace(
                tzinfo=timezone.utc
            )
        return (
            datetime.strptime(execution_id[:15], "%Y%m%d_%H%M%S")
            .replace(tzinfo=INDIA_TIMEZONE)
            .astimezone(timezone.utc)
        )
    except ValueError:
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
    started_at = _parse_execution_datetime(execution_id)
    if started_at is None:
        return ""
    return started_at.strftime("%d %b %Y, %I:%M:%S %p UTC")


def _fetch_google_sheet_csv(csv_url):
    request = Request(csv_url, headers={"User-Agent": "Mozilla/5.0"})
    ssl_context = ssl.create_default_context(cafile=certifi.where())
    with urlopen(request, timeout=30, context=ssl_context) as response:
        return response.read()


def _download_csv_response(csv_url, filename):
    try:
        csv_content = _fetch_google_sheet_csv(csv_url)
        response = HttpResponse(csv_content, content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response
    except Exception:
        return HttpResponse(
            "Could not download CSV from Google Sheets. "
            "Please check the published CSV URL and try again.",
            status=502,
            content_type="text/plain",
        )


def _download_csv_zip(csv_files, zip_filename):
    try:
        zip_buffer = io.BytesIO()
        with zipfile.ZipFile(
            zip_buffer, mode="w", compression=zipfile.ZIP_DEFLATED
        ) as zip_file:
            for filename, csv_url in csv_files:
                csv_content = _fetch_google_sheet_csv(csv_url)
                zip_file.writestr(filename, csv_content)

        zip_buffer.seek(0)
        response = HttpResponse(zip_buffer.getvalue(), content_type="application/zip")
        response["Content-Disposition"] = f'attachment; filename="{zip_filename}"'
        return response
    except Exception:
        return HttpResponse(
            "Could not download CSV files from Google Sheets. "
            "Please check the published CSV URLs and try again.",
            status=502,
            content_type="text/plain",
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
        "reset_password.csv",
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


# --- SAMPLE CSV DOWNLOADS (for user upload feature) ---
@require_GET
def download_login_sample_csv(request):
    return _download_csv_response(
        settings.LOGIN_SAMPLE_CSV,
        "login_sample.csv",
    )


@require_GET
def download_signup_sample_csv(request):
    csv_files = [
        ("individual_signup_sample.csv", settings.SIGNUP_INDIVIDUAL_CSV),
        ("business_signup_sample.csv", settings.SIGNUP_BUSINESS_CSV),
    ]
    return _download_csv_zip(csv_files, "signup_sample_csvs.zip")


@require_GET
def download_reset_sample_csv(request):
    return _download_csv_response(
        settings.RESET_PASSWORD_CSV,
        "reset_password_sample.csv",
    )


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


def _purge_expired_archived_reports(now=None):
    if not ARCHIVE_ROOT.is_dir() or ARCHIVE_ROOT.is_symlink():
        return 0

    current_time = now or datetime.now(timezone.utc)
    cutoff_time = current_time - timedelta(days=REPORT_RETENTION_DAYS)
    deleted_runs = 0

    for run_dir in list(ARCHIVE_ROOT.iterdir()):
        if not run_dir.is_dir() or run_dir.is_symlink():
            continue

        executed_at = _parse_execution_datetime(run_dir.name)
        if executed_at is None:
            continue

        if executed_at <= cutoff_time:
            try:
                resolved_run_dir = run_dir.resolve()
                if resolved_run_dir.parent == ARCHIVE_ROOT.resolve():
                    shutil.rmtree(resolved_run_dir)
                    deleted_runs += 1
            except OSError:
                logging.exception(
                    "Could not permanently delete expired archived report %s",
                    run_dir.name,
                )

    return deleted_runs


def _is_valid_execution_id(execution_id):
    return bool(
        execution_id
        and Path(execution_id).name == execution_id
        and execution_id not in {".", "..", ARCHIVE_ROOT.name}
    )


def _get_execution_directory(execution_id, allow_archive=False):
    if not _is_valid_execution_id(execution_id):
        raise Http404("Test run not found")

    reports_root = REPORTS_ROOT.resolve()
    execution_path = REPORTS_ROOT / execution_id

    if execution_path.is_symlink():
        raise Http404("Test run not found")

    if execution_path.is_dir():
        execution_dir = execution_path.resolve()
        if execution_dir.parent == reports_root:
            return execution_dir

    if allow_archive and ARCHIVE_ROOT.is_dir() and not ARCHIVE_ROOT.is_symlink():
        archive_root = ARCHIVE_ROOT.resolve()
        archived_path = ARCHIVE_ROOT / execution_id
        if archived_path.is_symlink():
            raise Http404("Test run not found")
        if archived_path.is_dir():
            archived_dir = archived_path.resolve()
            if archived_dir.parent == archive_root:
                return archived_dir

    raise Http404("Test run not found")


def _build_report_entry(execution_id, report_dir, archived=False):
    artifacts = _report_artifact_files(report_dir)
    html_available = any(kind == "html" for kind, _ in artifacts)
    pdf_available = any(kind == "pdf" for kind, _ in artifacts)

    summary = {}
    summary_path = report_dir / "summary.json"
    if summary_path.is_file() and not summary_path.is_symlink():
        try:
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            logging.exception("Could not read summary for report run %s", execution_id)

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
            logging.exception("Could not read status for report run %s", execution_id)

    screenshots_dir = report_dir / "screenshots"
    screenshot_paths = (
        sorted(screenshots_dir.glob("*.png"))
        if screenshots_dir.is_dir() and not screenshots_dir.is_symlink()
        else []
    )

    executed_at = _parse_execution_datetime(execution_id)
    days_left = None
    if archived and executed_at is not None:
        expires_at = executed_at + timedelta(days=REPORT_RETENTION_DAYS)
        remaining_seconds = (expires_at - datetime.now(timezone.utc)).total_seconds()
        days_left = max(0, int(remaining_seconds // 86400))

    run_config_path = report_dir / "run_config.json"

    return {
        "execution_id": execution_id,
        "suite_name": suite_name,
        "browser": browser_name,
        "summary": summary,
        "status": status_data.get("status", "unknown"),
        "status_message": status_data.get("message", ""),
        "started_at": _format_execution_time(execution_id),
        "generated_at": _format_utc_timestamp(summary.get("report_generated_at_utc")),
        "html_available": html_available,
        "pdf_available": pdf_available,
        "screenshot_count": sum(
            path.is_file() and not path.is_symlink() for path in screenshot_paths
        ),
        "has_run_config": run_config_path.is_file() and not run_config_path.is_symlink(),
        "archived": archived,
        "days_left": days_left,
    }


def dashboard(request):
    _purge_expired_archived_reports()
    is_archive_tab = request.GET.get("tab") == "bin"
    status_filter = request.GET.get("status", "all").lower().strip()
    if status_filter not in VALID_STATUS_FILTERS:
        status_filter = "all"

    all_reports = []

    if is_archive_tab:
        if ARCHIVE_ROOT.is_dir() and not ARCHIVE_ROOT.is_symlink():
            for folder in sorted(ARCHIVE_ROOT.iterdir(), reverse=True):
                if (
                    not folder.is_dir()
                    or folder.is_symlink()
                    or _parse_execution_datetime(folder.name) is None
                ):
                    continue
                all_reports.append(_build_report_entry(folder.name, folder, archived=True))
    elif REPORTS_ROOT.exists():
        for folder in sorted(REPORTS_ROOT.iterdir(), reverse=True):
            if (
                not folder.is_dir()
                or folder.is_symlink()
                or folder.name == ARCHIVE_ROOT.name
                or _parse_execution_datetime(folder.name) is None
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
        filtered_reports = [r for r in all_reports if r["status"] == status_filter]
    else:
        filtered_reports = all_reports

    paginator = Paginator(filtered_reports, 5)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)
    active_execution_id = _get_active_execution_id()

    suite_names = [
        suite["name"].replace(" Tests", "")
        for suite in TEST_SUITES.values()
    ]
    suite_summary = (
        ", ".join(suite_names[:-1]) + f" & {suite_names[-1]}"
        if len(suite_names) > 1
        else (suite_names[0] if suite_names else "")
    )

    return render(
        request,
        "dashboard.html",
        {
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
            "total_suites": len(TEST_SUITES),
            "suite_names": suite_names,
            "suite_summary": suite_summary,
        },
    )

def _get_case_descriptions(suite_key):
    url_map = {
        "login": [("", automation_settings.LOGIN_CSV_URL)],
        "signup": [
            ("individual", automation_settings.INDIVIDUAL_CSV_URL),
            ("business", automation_settings.BUSINESS_CSV_URL),
        ],
        "reset": [("", automation_settings.RESET_PASSWORD_CSV_URL)],
    }
    descriptions = {}
    for prefix, csv_url in url_map.get(suite_key, []):
        try:
            for row in read_csv_data(csv_url):
                raw_id = row.get("TEST CASE", "").upper()
                desc = row.get("DESCRIPTION", "")
                if not raw_id or not desc:
                    continue

                tc_match = re.search(r"TC[\s_-]*0*(\d+)", raw_id)
                case_id = f"TC{int(tc_match.group(1)):02d}" if tc_match else raw_id

                key = f"{prefix}:{case_id}" if prefix else case_id
                descriptions[key] = desc
        except Exception as e:
            print(f"[{suite_key}:{prefix or 'default'}] CSV FETCH FAILED:", e)
    return descriptions


def _get_test_cases(suite_key, browser_key=DEFAULT_BROWSER_KEY):
    suite = TEST_SUITES.get(suite_key)
    if suite is None:
        raise ValueError("Invalid test suite.")

    test_file = suite["file"]
    browser_config = BROWSER_OPTIONS.get(
        browser_key, BROWSER_OPTIONS[DEFAULT_BROWSER_KEY]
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

        direct_match = re.match(r"(automation/tests/[^ ]+\.py::[^ ]+)", line.strip())
        if direct_match:
            node_id = direct_match.group(1)
            if node_id not in node_ids:
                node_ids.append(node_id)

    if not node_ids:
        raise RuntimeError(
            "Pytest completed collection but no test cases "
            "could be identified. Check the pytest collection output."
        )

    descriptions = _get_case_descriptions(suite_key)
    test_cases = []

    for node_id in node_ids:
        test_name = node_id.split("::", 1)[-1]
        tc_match = re.search(r"TC\d+", test_name, re.IGNORECASE)
        label = test_name
        case_id = test_name
        slug = f"{suite_key}-{re.sub(r'[^a-z0-9]+', '-', test_name.lower()).strip('-')}"
        desc = ""

        if tc_match:
            raw_num = tc_match.group(0).upper()
            digits = re.search(r"\d+", raw_num)
            case_key = f"TC{int(digits.group()):02d}" if digits else raw_num

            if "individual" in test_name.lower():
                desc = descriptions.get(f"individual:{case_key}", "")
                case_id = f"IND-{case_key}"
                slug = f"{suite_key}-individual-{case_key.lower()}"
                label = f"Individual - {raw_num} — {desc}" if desc else f"Individual - {raw_num}"
            elif "business" in test_name.lower():
                desc = descriptions.get(f"business:{case_key}", "")
                case_id = f"BUS-{case_key}"
                slug = f"{suite_key}-business-{case_key.lower()}"
                label = f"Business - {raw_num} — {desc}" if desc else f"Business - {raw_num}"
            else:
                desc = descriptions.get(case_key, "")
                case_id = case_key
                slug = f"{suite_key}-{case_key.lower()}"
                label = f"{raw_num} — {desc}" if desc else raw_num

        test_cases.append({
            "nodeid": node_id,
            "case_id": case_id,
            "slug": slug,
            "description": desc,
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
        return JsonResponse({"suite": suite, "count": len(cases), "test_cases": cases})
    except (ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        return JsonResponse({"error": str(error), "test_cases": []}, status=400)


def _write_execution_status(report_dir, status, message, process_id=None):
    status_data = {
        "status": status,
        "message": message,
        "updated_at": datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z"),
        "timezone": "UTC",
    }
    if process_id is not None:
        status_data["process_id"] = process_id

    status_path = report_dir / "status.json"
    status_path.write_text(json.dumps(status_data, indent=2), encoding="utf-8")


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
            _write_execution_status(report_dir, "stopping", reason, process_id=process.pid)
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
            logging.exception("Could not stop test execution %s", execution_id)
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
            and time.monotonic() - last_heartbeat > DASHBOARD_HEARTBEAT_TIMEOUT_SECONDS
        ):
            _request_process_stop(
                execution_id,
                report_dir,
                process,
                "Dashboard connection was lost. Stopping the test process.",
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
            logging.exception("Could not check stopped test process %s", report_dir.name)
            return
        time.sleep(0.25)

    try:
        os.killpg(process_id, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except OSError:
        logging.exception("Could not force-stop test process %s", report_dir.name)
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
                logging.exception("Could not force-stop test execution %s", execution_id)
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
    extra_env=None,
):
    report_dir = report_paths["report_dir"]
    log_path = report_dir / "execution.log"

    try:
        (report_dir / "suite_name.txt").write_text(suite_name, encoding="utf-8")
        (report_dir / "browser.txt").write_text(browser_name, encoding="utf-8")
        (report_dir / "run_config.json").write_text(
            json.dumps({
                "suite_name": suite_name,
                "browser_name": browser_name,
                "command": command,
                "extra_env": extra_env,
            }),
            encoding="utf-8",
        )

        _write_execution_status(
            report_dir,
            "running",
            f"Running {suite_name} in {browser_name}...",
        )

        env = os.environ.copy()
        if extra_env:
            env.update(extra_env)

        log_file = open(log_path, "w", encoding="utf-8")
        try:
            process = subprocess.Popen(
                command,
                cwd=PROJECT_ROOT,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                env=env,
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

        threading.Thread(
            target=_monitor_process,
            args=(process, report_dir, suite_name, lock_file),
            daemon=True,
        ).start()

        threading.Thread(
            target=_monitor_dashboard_connection,
            args=(report_dir.name, report_dir, process),
            daemon=True,
        ).start()

        messages.success(request, f"{suite_name} started in {browser_name}: {report_dir.name}")

    except Exception as error:
        _write_execution_status(report_dir, "failed", f"Could not start {suite_name}: {error}")
        _release_execution_lock(lock_file)
        messages.error(request, f"Could not start {suite_name}: {error}")


def _run_suite(request, suite_key):
    suite = TEST_SUITES.get(suite_key)
    if suite is None:
        messages.error(request, "Invalid test suite selected.")
        return redirect("dashboard")

    environment_key = _get_environment_key(request)
    if environment_key not in ENVIRONMENT_OPTIONS:
        messages.error(request, "Invalid environment selected.")
        return redirect("dashboard")

    run_mode = request.POST.get("run_mode", "all")
    test_file = suite["file"]
    suite_name = f"{suite['name']} [{ENVIRONMENT_OPTIONS[environment_key]['name']}]"
    browser_config = _get_browser_config(request)
    browser_key = request.POST.get("browser", DEFAULT_BROWSER_KEY).lower().strip()
    if browser_key not in BROWSER_OPTIONS:
        messages.error(request, "Invalid browser selected.")
        return redirect("dashboard")

    data_source = request.POST.get("data_source", "existing")
    extra_env = {"TARGET_ENV": environment_key}

    if run_mode == "single":
        selected_node_ids = list(
            dict.fromkeys(
                node_id.strip()
                for node_id in request.POST.getlist("nodeids")
                if node_id.strip()
            )
        )
        if not selected_node_ids:
            messages.error(request, "Please select at least one test case.")
            return redirect("dashboard")

        if data_source == "upload":
            # Build a pytest -k filter expression, e.g. "TC02" or "TC01 or TC03"
            k_terms = []
            for raw_id in selected_node_ids:
                clean_id = raw_id.split(":", 1)[-1].strip()
                if clean_id:
                    k_terms.append(clean_id)

            extra_env["CUSTOM_TEST_CASES"] = ",".join(k_terms)
            pytest_targets = [test_file]
            if k_terms:
                pytest_targets.extend(["-k", " or ".join(k_terms)])

            if len(selected_node_ids) <= 3:
                suite_name = f"{suite_name} ({', '.join(selected_node_ids)})"
            else:
                suite_name = (
                    f"{suite_name} ({', '.join(selected_node_ids[:3])} "
                    f"+{len(selected_node_ids) - 3} more)"
                )
        else:
            # Existing Google Sheet mode: keep original pytest nodeid validation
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
                    "Please refresh the dashboard and try again.",
                )
                return redirect("dashboard")

            selected_labels = []
            for node_id in selected_node_ids:
                test_name = node_id.split("::", 1)[-1]
                tc_match = re.search(r"TC\d+", test_name, re.IGNORECASE)
                if tc_match:
                    prefix = ""
                    if "individual" in test_name.lower():
                        prefix = "IND-"
                    elif "business" in test_name.lower():
                        prefix = "BUS-"
                    selected_labels.append(f"{prefix}{tc_match.group(0).upper()}")
                else:
                    selected_labels.append(test_name)

            if len(selected_labels) <= 3:
                suite_name = f"{suite_name} ({', '.join(selected_labels)})"
            else:
                suite_name = (
                    f"{suite_name} ({', '.join(selected_labels[:3])} "
                    f"+{len(selected_labels) - 3} more)"
                )

            pytest_targets = selected_node_ids

    elif run_mode == "all":
        pytest_targets = [test_file]
    else:
        messages.error(request, "Invalid execution mode.")
        return redirect("dashboard")

    # --- HANDLE OPTIONAL UPLOADED CSV ---
    if data_source == "upload":
        settings.UPLOADED_CSV_DIR.mkdir(parents=True, exist_ok=True)
        if suite_key == "signup":
            ind_file = request.FILES.get("csv_individual")
            bus_file = request.FILES.get("csv_business")

            if not ind_file and not bus_file:
                messages.error(
                    request,
                    "Please upload at least one Signup CSV (Individual or Business).",
                )
                return redirect("dashboard")

            if ind_file:
                if not ind_file.name.lower().endswith(".csv"):
                    messages.error(request, "Only .csv files are allowed.")
                    return redirect("dashboard")
                ind_path = settings.UPLOADED_CSV_DIR / f"signup_individual_{int(time.time())}.csv"
                ind_path.write_bytes(ind_file.read())
                extra_env["INDIVIDUAL_CSV_OVERRIDE"] = str(ind_path)

            if bus_file:
                if not bus_file.name.lower().endswith(".csv"):
                    messages.error(request, "Only .csv files are allowed.")
                    return redirect("dashboard")
                bus_path = settings.UPLOADED_CSV_DIR / f"signup_business_{int(time.time())}.csv"
                bus_path.write_bytes(bus_file.read())
                extra_env["BUSINESS_CSV_OVERRIDE"] = str(bus_path)
        else:
            uploaded_file = request.FILES.get("csv_file")
            if not uploaded_file:
                messages.error(request, "Please upload a CSV file.")
                return redirect("dashboard")

            if not uploaded_file.name.lower().endswith(".csv"):
                messages.error(request, "Only .csv files are allowed.")
                return redirect("dashboard")

            save_path = settings.UPLOADED_CSV_DIR / f"{suite_key}_{int(time.time())}.csv"
            save_path.write_bytes(uploaded_file.read())

            env_key = "LOGIN_CSV_OVERRIDE" if suite_key == "login" else "RESET_CSV_OVERRIDE"
            extra_env[env_key] = str(save_path)

    lock_file = _acquire_execution_lock()
    if lock_file is None:
        messages.error(request, "Another test execution is already running. Please wait.")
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
            extra_env=extra_env,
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
        messages.error(request, "Another test execution is already running. Please wait.")
        return redirect("dashboard")

    try:
        report_paths = create_report_directory()
        browser_key = request.POST.get("browser", DEFAULT_BROWSER_KEY).lower().strip()
        if browser_key not in BROWSER_OPTIONS:
            raise ValueError("Invalid browser selected.")
        browser_config = BROWSER_OPTIONS[browser_key]

        environment_key = _get_environment_key(request)
        if environment_key not in ENVIRONMENT_OPTIONS:
            raise ValueError("Invalid environment selected.")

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
            f"All Suites [{ENVIRONMENT_OPTIONS[environment_key]['name']}]",
            lock_file,
            browser_name=browser_config["name"],
            extra_env={"TARGET_ENV": environment_key},
        )
    except Exception as error:
        _release_execution_lock(lock_file)
        messages.error(request, f"Could not start All Suites: {error}")

    return redirect("dashboard")


@require_POST
def rerun_test_run(request, execution_id):
    old_report_dir = _get_execution_directory(execution_id, allow_archive=False)
    config_path = old_report_dir / "run_config.json"

    if not config_path.is_file() or config_path.is_symlink():
        messages.error(request, "Re-run configuration is not available for this report.")
        return redirect("dashboard")

    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        messages.error(request, "Could not read the saved test configuration.")
        return redirect("dashboard")

    lock_file = _acquire_execution_lock()
    if lock_file is None:
        messages.error(request, "Another test execution is already running. Please wait.")
        return redirect("dashboard")

    try:
        new_report_paths = create_report_directory()
        new_command = [
            f"--html={new_report_paths['html_report']}"
            if arg.startswith("--html=")
            else arg
            for arg in config["command"]
        ]

        _start_test_execution(
            request,
            new_report_paths,
            new_command,
            config["suite_name"],
            lock_file,
            browser_name=config.get("browser_name", BROWSER_NAME),
            extra_env=config.get("extra_env"),
        )
    except Exception as error:
        _release_execution_lock(lock_file)
        messages.error(request, f"Could not re-run {config.get('suite_name', 'tests')}: {error}")

    return redirect("dashboard")


@require_GET
def execution_lock_status(request):
    active_execution_id = _get_active_execution_id()
    response_data = {
        "running": _is_execution_running() or active_execution_id is not None,
        "execution_id": active_execution_id,
    }
    if active_execution_id is not None:
        response_data["stop_url"] = reverse("stop_execution", args=[active_execution_id])
        response_data["heartbeat_url"] = reverse("execution_heartbeat", args=[active_execution_id])
    return JsonResponse(response_data)


@require_POST
def execution_heartbeat(request, execution_id):
    with _EXECUTION_PROCESSES_LOCK:
        process = _EXECUTION_PROCESSES.get(execution_id)
        if process is None or process.poll() is not None:
            return JsonResponse({"error": "Execution is not active."}, status=409)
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
        logging.exception("Could not stop test execution %s", execution_id)
        messages.error(request, f"Could not stop the test process: {error}")
    else:
        threading.Thread(
            target=_monitor_orphaned_process_group,
            args=(report_dir, process_id),
            daemon=True,
        ).start()
        messages.success(request, "Stop requested for the running test.")

    return redirect("dashboard")


@require_GET
def execution_status(request, execution_id):
    report_dir = _get_execution_directory(execution_id, allow_archive=True)
    status_path = report_dir / "status.json"

    if not status_path.is_file():
        return JsonResponse({
            "status": "unknown",
            "message": "Execution status is not available yet.",
        })

    try:
        status_data = json.loads(status_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return JsonResponse(
            {"status": "unknown", "message": "Could not read execution status."},
            status=500,
        )

    return JsonResponse({
        key: status_data[key]
        for key in ("status", "message", "updated_at", "timezone")
        if key in status_data
    })


def view_html_report(request, execution_id):
    report_dir = _get_execution_directory(execution_id, allow_archive=True)
    html_files = (
        report_dir / "html" / "report.html",
        report_dir / "html" / f"{execution_id}.html",
    )
    report_path = next(
        (path for path in html_files if path.is_file() and not path.is_symlink()),
        None,
    )
    if report_path is None:
        raise Http404("Report not found")
    return FileResponse(open(report_path, "rb"), content_type="text/html")


def view_pdf_report(request, execution_id):
    report_dir = _get_execution_directory(execution_id, allow_archive=True)
    report_path = report_dir / "pdf" / "report.pdf"
    if not report_path.is_file() or report_path.is_symlink():
        raise Http404("PDF report not found")
    return FileResponse(open(report_path, "rb"), content_type="application/pdf")


def view_screenshots(request, execution_id):
    report_dir = _get_execution_directory(execution_id, allow_archive=True)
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

    return render(
        request,
        "screenshot_gallery.html",
        {"execution_id": execution_id, "screenshots": screenshots},
    )


def view_screenshot(request, execution_id, filename):
    report_dir = _get_execution_directory(execution_id, allow_archive=True)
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


@require_POST
def delete_test_run(request, execution_id):
    report_dir = _get_execution_directory(execution_id, allow_archive=False)
    status_path = report_dir / "status.json"

    if status_path.is_file():
        try:
            status_data = json.loads(status_path.read_text(encoding="utf-8"))
            if status_data.get("status") in {"running", "stopping"}:
                messages.error(
                    request,
                    "This test execution is still running or stopping. "
                    "Try again after it finishes.",
                )
                return redirect("dashboard")
        except (OSError, ValueError):
            pass

    if ARCHIVE_ROOT.is_symlink():
        messages.error(request, "Archive directory is invalid.")
        return redirect("dashboard")

    ARCHIVE_ROOT.mkdir(parents=True, exist_ok=True)
    destination = ARCHIVE_ROOT / execution_id

    if destination.exists() or destination.is_symlink():
        messages.error(request, "This report is already in Archive / Bin.")
        return redirect("dashboard")

    try:
        shutil.move(str(report_dir), str(destination))
    except OSError:
        logging.exception("Could not move report run %s to Archive / Bin", execution_id)
        messages.error(request, "Could not move this report to Archive / Bin.")
        return redirect("dashboard")

    messages.success(
        request,
        f"Moved test run {execution_id} to Archive / Bin. "
        "It will be permanently deleted 30 days after execution time.",
    )
    return redirect("dashboard")


@require_POST
def restore_archived_report(request, execution_id):
    if not _is_valid_execution_id(execution_id) or ARCHIVE_ROOT.is_symlink():
        raise Http404("Archived report not found")

    archived_dir = ARCHIVE_ROOT / execution_id
    if not archived_dir.is_dir() or archived_dir.is_symlink():
        messages.error(request, "Archived report was not found.")
        return redirect(f"{reverse('dashboard')}?tab=bin")

    resolved_archived = archived_dir.resolve()
    if resolved_archived.parent != ARCHIVE_ROOT.resolve():
        raise Http404("Archived report not found")

    destination = REPORTS_ROOT / execution_id
    if destination.exists() or destination.is_symlink():
        messages.error(request, "A report with this ID already exists in Active Reports.")
        return redirect(f"{reverse('dashboard')}?tab=bin")

    try:
        shutil.move(str(resolved_archived), str(destination))
    except OSError:
        logging.exception("Could not restore archived report run %s", execution_id)
        messages.error(request, "Could not restore the archived report.")
        return redirect(f"{reverse('dashboard')}?tab=bin")

    messages.success(request, f"Report run {execution_id} restored to Active Reports.")
    return redirect("dashboard")


@require_POST
def delete_archived_report(request, execution_id):
    if not _is_valid_execution_id(execution_id) or ARCHIVE_ROOT.is_symlink():
        raise Http404("Archived report not found")

    archived_dir = ARCHIVE_ROOT / execution_id
    if not archived_dir.is_dir() or archived_dir.is_symlink():
        messages.error(request, "Archived report was not found.")
        return redirect(f"{reverse('dashboard')}?tab=bin")

    resolved_archived = archived_dir.resolve()
    if resolved_archived.parent != ARCHIVE_ROOT.resolve():
        raise Http404("Archived report not found")

    try:
        shutil.rmtree(resolved_archived)
    except OSError:
        logging.exception("Could not permanently delete report run %s", execution_id)
        messages.error(request, "Could not permanently delete the archived report.")
        return redirect(f"{reverse('dashboard')}?tab=bin")

    messages.success(request, f"Report run {execution_id} was permanently deleted.")
    return redirect(f"{reverse('dashboard')}?tab=bin")


MAIL_SCRIPT = '''
on run argv
    set emailSubject to item 1 of argv
    set emailBody to item 2 of argv
    set pdfPath to POSIX file (item 3 of argv)

    tell application "Mail"
        set newMessage to make new outgoing message with properties {subject:emailSubject, content:emailBody & return & return, visible:true}
        tell newMessage
            make new attachment with properties {file name:pdfPath} at after the last paragraph
        end tell
        activate
    end tell
end run
'''


@require_POST
def email_report(request, execution_id):
    report_dir = _get_execution_directory(execution_id, allow_archive=True)
    pdf_path = report_dir / "pdf" / "report.pdf"
    report = _build_report_entry(execution_id, report_dir)
    summary = report["summary"]

    verdict = summary.get("verdict")
    if verdict not in {"PASSED", "FAILED"}:
        messages.error(request, "Only completed (passed or failed) test runs can be emailed.")
        return redirect("dashboard")

    if not pdf_path.is_file() or pdf_path.is_symlink():
        messages.error(request, "PDF report not found.")
        return redirect("dashboard")

    subject = f"Test Report: {report['suite_name']} - {verdict}"
    body = (
        "Hi,\n\n"
        "Please find attached the automation test report (PDF).\n\n"
        f"Suite: {report['suite_name']}\n"
        f"Result: {verdict}\n"
        f"Total: {summary.get('total', 0)}\n"
        f"Passed: {summary.get('passed', 0)}\n"
        f"Failed: {summary.get('failed', 0)}\n"
        f"Skipped: {summary.get('skipped', 0)}\n"
        f"Browser: {report['browser']}\n"
        f"Executed at: {report['started_at']}\n"
        f"Duration: {summary.get('duration_seconds', 0)} seconds\n\n"
        "Regards"
    )

    try:
        subprocess.run(
            ["osascript", "-e", MAIL_SCRIPT, subject, body, str(pdf_path)],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.CalledProcessError as error:
        logging.error("Mail script failed: %s", error.stderr)
        messages.error(request, "Could not open the Mail app.")
    except (OSError, subprocess.TimeoutExpired):
        logging.exception("Could not open Mail for %s", execution_id)
        messages.error(request, "Could not open the Mail app.")

    return redirect("dashboard")

def suite_detail(request, suite):
    if suite not in TEST_SUITES:
        raise Http404("Test suite not found")

    suite_info = TEST_SUITES[suite]
    active_execution_id = _get_active_execution_id()

    # Map each suite to its run URL and sample download URL
    run_urls = {
        "login": reverse("run_login_tests"),
        "signup": reverse("run_signup_tests"),
        "reset": reverse("run_reset_password_tests"),
    }
    sample_download_urls = {
        "login": reverse("download_login_sample_csv"),
        "signup": reverse("download_signup_sample_csv"),
        "reset": reverse("download_reset_sample_csv"),
    }

    return render(
        request,
        "suite_detail.html",
        {
            "suite_key": suite,
            "suite_name": suite_info["name"],
            "run_url": run_urls[suite],
            "sample_download_url": sample_download_urls[suite],
            "case_url": reverse("test_cases", args=[suite]),
            "execution_running": _is_execution_running() or active_execution_id is not None,
            "active_execution_id": active_execution_id,
            "sidebar_suites": [
                {"slug": k, "name": v["name"]} for k, v in TEST_SUITES.items()
            ],
        },
    )


def reports_list(request, archived=False):
    _purge_expired_archived_reports()
    status_filter = request.GET.get("status", "all").lower().strip()
    if status_filter not in VALID_STATUS_FILTERS:
        status_filter = "all"

    all_reports = []
    target_root = ARCHIVE_ROOT if archived else REPORTS_ROOT

    if target_root.is_dir() and not target_root.is_symlink():
        for folder in sorted(target_root.iterdir(), reverse=True):
            if (
                not folder.is_dir()
                or folder.is_symlink()
                or folder.name == ARCHIVE_ROOT.name
                or _parse_execution_datetime(folder.name) is None
            ):
                continue
            all_reports.append(_build_report_entry(folder.name, folder, archived=archived))

    status_counts = {
        "all": len(all_reports),
        "completed": sum(1 for r in all_reports if r["status"] == "completed"),
        "failed": sum(1 for r in all_reports if r["status"] == "failed"),
        "stopped": sum(1 for r in all_reports if r["status"] == "stopped"),
    }

    filtered_reports = (
        [r for r in all_reports if r["status"] == status_filter]
        if status_filter != "all"
        else all_reports
    )

    paginator = Paginator(filtered_reports, 10)
    page_obj = paginator.get_page(request.GET.get("page"))
    active_execution_id = _get_active_execution_id()

    return render(
        request,
        "reports_list.html",
        {
            "reports": page_obj,
            "page_obj": page_obj,
            "total_reports": status_counts["all"],
            "filtered_total": paginator.count,
            "status_filter": status_filter,
            "status_counts": status_counts,
            "is_archive_tab": archived,
            "active_tab": "bin" if archived else "active",
            "execution_running": _is_execution_running() or active_execution_id is not None,
            "active_execution_id": active_execution_id,
            "sidebar_suites": [
                {"slug": k, "name": v["name"]} for k, v in TEST_SUITES.items()
            ],
        },
    )