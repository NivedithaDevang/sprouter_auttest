import csv
import json
import logging
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

from django.contrib import messages
from django.core.paginator import Paginator
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from .run_state import (
    acquire_run_lock,
    is_run_lock_held,
    read_active_run,
    read_run_state,
    update_run_state,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
REPORTS_ROOT = PROJECT_ROOT / "reports"

BROWSERS = {
    "chrome": {"engine": "chromium", "channel": "chrome", "label": "Chrome"},
    "chromium": {"engine": "chromium", "channel": "", "label": "Chromium"},
    "firefox": {"engine": "firefox", "channel": "", "label": "Firefox"},
    "webkit": {"engine": "webkit", "channel": "", "label": "WebKit"},
}
SUITE_LABELS = {
    "test_login": "Login Tests",
    "test_signup": "Signup Tests",
    "test_reset_password": "Password Reset Tests",
    "test_gmail_imap": "Gmail IMAP Tests",
    "test_otp_handler": "OTP Handler Tests",
}
ACTIVE_STATUSES = {"starting", "running", "stopping"}


def _utc_now():
    return datetime.now(timezone.utc)


def _utc_iso(value=None):
    value = value or _utc_now()
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def _report_directories():
    if not REPORTS_ROOT.is_dir():
        return []
    return sorted(
        (
            path
            for path in REPORTS_ROOT.iterdir()
            if path.is_dir() and not path.is_symlink()
        ),
        reverse=True,
    )


def _load_report_state(report_dir):
    try:
        return read_run_state(report_dir)
    except (OSError, json.JSONDecodeError):
        logging.exception("Could not read test run metadata in %s", report_dir)
        return {}


def _format_execution_time(execution_id, state):
    timestamp = state.get("started_at")
    try:
        if timestamp:
            started_at = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
            if started_at.tzinfo is None:
                started_at = started_at.replace(tzinfo=timezone.utc)
        else:
            started_at = datetime.strptime(
                execution_id[:15], "%Y%m%d_%H%M%S"
            ).replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return ""
    return started_at.astimezone(timezone.utc).strftime("%d %b %Y, %H:%M:%S UTC")


def _collect_test_cases(browser_selection):
    browser = BROWSERS[browser_selection]
    command = [
        sys.executable,
        "-m",
        "pytest",
        "--collect-only",
        "-q",
        "-o",
        "addopts=",
        "--confcutdir=automation/tests",
        "--browser",
        browser["engine"],
    ]
    if browser["channel"]:
        command.extend(["--browser-channel", browser["channel"]])
    command.append("automation/tests")

    try:
        completed = subprocess.run(
            command,
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        logging.exception("Could not run pytest case discovery")
        raise RuntimeError(
            "Could not load the test checklist. Check the test configuration and dependencies."
        ) from error
    if completed.returncode:
        logging.error(
            "Pytest case discovery failed (exit %s).",
            completed.returncode,
        )
        raise RuntimeError(
            "Could not load the test checklist. Check the test configuration and dependencies."
        )

    nodeids = [
        line.strip()
        for line in completed.stdout.splitlines()
        if line.startswith("automation/tests/") and "::" in line
    ]
    if not nodeids:
        raise RuntimeError("Pytest did not discover any test cases.")
    return nodeids


def _suite_for_nodeid(nodeid):
    module = Path(nodeid.split("::", 1)[0]).stem
    return SUITE_LABELS.get(module, module.replace("test_", "").replace("_", " ").title())


def _display_case_name(nodeid, browser_engine):
    name = nodeid.rsplit("::", 1)[-1]
    if "[" in name and name.endswith("]"):
        case_id = name[name.rfind("[") + 1:-1]
        prefix = f"{browser_engine}-"
        return case_id[len(prefix):] if case_id.startswith(prefix) else case_id
    return name.removeprefix("test_").replace("_", " ").capitalize()


def _build_case_groups(nodeids, browser_engine):
    groups = {}
    for nodeid in nodeids:
        suite = _suite_for_nodeid(nodeid)
        groups.setdefault(suite, []).append({
            "nodeid": nodeid,
            "name": _display_case_name(nodeid, browser_engine),
        })
    return [{"name": name, "cases": cases} for name, cases in groups.items()]


def _get_reports():
    reports = []
    for folder in _report_directories():
        state = _load_report_state(folder)
        html_path = folder / "html" / "report.html"
        pdf_path = folder / "pdf" / "report.pdf"
        trace_paths = (
            folder / "traces" / "trace.zip",
            folder / "traces" / "combined_trace.zip",
        )
        screenshots_dir = folder / "screenshots"
        screenshots = (
            list(screenshots_dir.glob("*.png"))
            if screenshots_dir.is_dir() and not screenshots_dir.is_symlink()
            else []
        )
        reports.append({
            "execution_id": folder.name,
            "started_at": _format_execution_time(folder.name, state),
            "html_available": html_path.is_file(),
            "pdf_available": pdf_path.is_file(),
            "trace_available": any(
                path.is_file() and not path.is_symlink() for path in trace_paths
            ),
            "screenshot_count": sum(
                path.is_file() and not path.is_symlink() for path in screenshots
            ),
            "suite_name": state.get("suite_name", "Test Suite"),
            "environment_tag": state.get("environment_tag", ""),
            "status": state.get("status", "completed" if html_path.is_file() else "pending"),
            "passed": state.get("passed", 0),
            "failed": state.get("failed", 0),
            "skipped": state.get("skipped", 0),
            "duration_seconds": state.get("duration_seconds"),
            "failed_nodeids": state.get("failed_nodeids", []),
        })
    return reports


def dashboard(request):
    browser_selection = request.GET.get("browser", "chrome")
    if browser_selection not in BROWSERS:
        browser_selection = "chrome"

    case_groups = []
    case_collection_error = ""
    try:
        nodeids = _collect_test_cases(browser_selection)
        case_groups = _build_case_groups(
            nodeids,
            BROWSERS[browser_selection]["engine"],
        )
    except (RuntimeError, subprocess.TimeoutExpired) as error:
        case_collection_error = str(error)

    reports = _get_reports()
    reports_page = Paginator(reports, 10).get_page(request.GET.get("page"))
    try:
        active_run = read_active_run(REPORTS_ROOT)
    except (OSError, json.JSONDecodeError):
        logging.exception("Could not read active test run state")
        active_run = None

    return render(request, "dashboard.html", {
        "reports_page": reports_page,
        "case_groups": case_groups,
        "case_collection_error": case_collection_error,
        "browser_options": BROWSERS,
        "browser_selection": browser_selection,
        "active_run": active_run,
        "run_is_active": bool(active_run and active_run.get("status") in ACTIVE_STATUSES),
    })


def _launch_run(nodeids, browser_selection, headed, suite_name):
    if not nodeids:
        return False, "Select at least one test case to run."

    browser = BROWSERS[browser_selection]
    lock_file = acquire_run_lock(REPORTS_ROOT)
    if lock_file is None:
        return False, "A test run is already active. Wait for it to finish or stop it first."

    started_at = _utc_now()
    execution_id = started_at.strftime("%Y%m%d_%H%M%S_%f")
    report_dir = REPORTS_ROOT / execution_id
    report_dir_created = False
    try:
        report_dir.mkdir()
        report_dir_created = True
        for folder in ("html", "pdf", "screenshots", "logs", "traces"):
            (report_dir / folder).mkdir()

        environment = os.environ.get("TEST_ENVIRONMENT", "Local").strip() or "Local"
        mode = "Headed" if headed else "Headless"
        state = {
            "execution_id": execution_id,
            "suite_name": suite_name,
            "status": "starting",
            "started_at": _utc_iso(started_at),
            "environment": environment,
            "browser_selection": browser_selection,
            "browser_engine": browser["engine"],
            "browser_channel": browser["channel"],
            "browser_label": browser["label"],
            "headed": headed,
            "environment_tag": f"{environment}, {browser['label']}, {mode}",
            "nodeids": nodeids,
            "total_tests": len(nodeids),
            "passed": 0,
            "failed": 0,
            "skipped": 0,
            "progress": 0,
            "failed_nodeids": [],
        }
        update_run_state(report_dir, state)

        runner_env = {
            **os.environ,
            "DASHBOARD_LOCK_FD": str(lock_file.fileno()),
        }
        log_file = (report_dir / "execution.log").open("a", encoding="utf-8")
        try:
            subprocess.Popen(
                [sys.executable, "-m", "dashboard.runner", str(report_dir)],
                cwd=PROJECT_ROOT,
                env=runner_env,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                pass_fds=(lock_file.fileno(),),
            )
        finally:
            log_file.close()
        lock_file.close()
        return True, f"{suite_name} started: {execution_id}"
    except OSError:
        lock_file.close()
        if report_dir_created:
            update_run_state(
                report_dir,
                {"status": "failed", "error": "The test runner could not be started."},
            )
        logging.exception("Could not start test run %s", execution_id)
        return False, "Could not start the test run. Check the server log for details."


@require_POST
def run_tests(request):
    browser_selection = request.POST.get("browser", "chrome")
    mode = request.POST.get("mode", "headed")
    if browser_selection not in BROWSERS or mode not in {"headed", "headless"}:
        messages.error(request, "Choose a supported browser and execution mode.")
        return redirect("dashboard")

    if is_run_lock_held(REPORTS_ROOT):
        messages.error(
            request,
            "A test run is already active. Wait for it to finish or stop it first.",
        )
        return redirect("dashboard")

    try:
        available_nodeids = _collect_test_cases(browser_selection)
    except (RuntimeError, subprocess.TimeoutExpired) as error:
        logging.warning("Test run request rejected: %s", error)
        messages.error(request, str(error))
        return redirect("dashboard")

    if request.POST.get("run_all_suites") == "1":
        selected_nodeids = available_nodeids
        suite_name = "All Suites"
    else:
        requested = set(request.POST.getlist("test_cases"))
        selected_nodeids = [
            nodeid for nodeid in available_nodeids if nodeid in requested
        ]
        suite_names = list(dict.fromkeys(
            _suite_for_nodeid(nodeid) for nodeid in selected_nodeids
        ))
        suite_name = ", ".join(suite_names) if suite_names else "Selected Tests"

    started, message = _launch_run(
        selected_nodeids,
        browser_selection,
        mode == "headed",
        suite_name,
    )
    if started:
        messages.success(request, message)
    else:
        messages.error(request, message)
    return redirect("dashboard")


@require_POST
def stop_run(request):
    active_run = read_active_run(REPORTS_ROOT)
    if not active_run or active_run.get("status") not in ACTIVE_STATUSES:
        messages.info(request, "There is no active test run to stop.")
        return redirect("dashboard")
    report_dir = _get_execution_directory(active_run["execution_id"])
    (report_dir / "stop.requested").touch(exist_ok=True)
    update_run_state(report_dir, {"status": "stopping"})
    messages.info(request, "Stopping the active test run.")
    return redirect("dashboard")


def run_status(request):
    active_run = read_active_run(REPORTS_ROOT)
    if active_run and active_run.get("status") in ACTIVE_STATUSES:
        if not is_run_lock_held(REPORTS_ROOT):
            report_dir = _get_execution_directory(active_run["execution_id"])
            active_run = update_run_state(
                report_dir,
                {
                    "status": "failed",
                    "error": "The runner stopped before it could save a final result.",
                    "completed_at": _utc_iso(),
                },
            )
    if not active_run:
        return JsonResponse({"active": False})
    return JsonResponse({
        "active": active_run.get("status") in ACTIVE_STATUSES,
        "execution_id": active_run.get("execution_id"),
        "suite_name": active_run.get("suite_name"),
        "status": active_run.get("status"),
        "progress": active_run.get("progress", 0),
        "total_tests": active_run.get("total_tests", 0),
        "passed": active_run.get("passed", 0),
        "failed": active_run.get("failed", 0),
        "skipped": active_run.get("skipped", 0),
        "duration_seconds": active_run.get("duration_seconds"),
        "environment_tag": active_run.get("environment_tag"),
        "error": active_run.get("error", ""),
    })


@require_POST
def rerun_failed_tests(request, execution_id):
    report_dir = _get_execution_directory(execution_id)
    state = _load_report_state(report_dir)
    failed_nodeids = state.get("failed_nodeids", [])
    browser_selection = state.get("browser_selection", "chrome")
    if browser_selection not in BROWSERS:
        browser_selection = "chrome"

    try:
        available = set(_collect_test_cases(browser_selection))
    except (RuntimeError, subprocess.TimeoutExpired):
        messages.error(request, "Could not discover failed tests for a re-run.")
        return redirect("dashboard")

    nodeids = [nodeid for nodeid in failed_nodeids if nodeid in available]
    if not nodeids:
        messages.error(request, "No failed test cases are available to re-run.")
        return redirect("dashboard")

    suite_names = list(dict.fromkeys(_suite_for_nodeid(nodeid) for nodeid in nodeids))
    started, message = _launch_run(
        nodeids,
        browser_selection,
        bool(state.get("headed")),
        "Re-run Failed: " + ", ".join(suite_names),
    )
    (messages.success if started else messages.error)(request, message)
    return redirect("dashboard")


def export_results_csv(request):
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="test-results-history.csv"'
    writer = csv.writer(response)
    writer.writerow([
        "Execution ID",
        "Started at (UTC)",
        "Environment and browser",
        "Suite",
        "Run status",
        "Test case",
        "Test status",
        "Test duration (seconds)",
        "Passed",
        "Failed",
        "Skipped",
        "Run duration (seconds)",
    ])

    for report_dir in _report_directories():
        state = _load_report_state(report_dir)
        junit_path = report_dir / "junit.xml"
        test_cases = []
        if junit_path.is_file():
            try:
                root = ET.parse(junit_path).getroot()
                for case in root.findall(".//testcase"):
                    failed = case.find("failure") is not None or case.find("error") is not None
                    skipped = case.find("skipped") is not None
                    test_cases.append((
                        f"{case.get('classname', '')}::{case.get('name', '')}",
                        "failed" if failed else "skipped" if skipped else "passed",
                        case.get("time", ""),
                    ))
            except (ET.ParseError, OSError):
                logging.exception("Could not parse JUnit results for %s", report_dir)

        if not test_cases:
            test_cases.append(("", "", ""))
        for name, test_status, test_duration in test_cases:
            writer.writerow([
                report_dir.name,
                state.get("started_at", _format_execution_time(report_dir.name, state)),
                state.get("environment_tag", ""),
                state.get("suite_name", "Test Suite"),
                state.get("status", ""),
                name,
                test_status,
                test_duration,
                state.get("passed", ""),
                state.get("failed", ""),
                state.get("skipped", ""),
                state.get("duration_seconds", ""),
            ])
    return response


def _get_execution_directory(execution_id):
    reports_root = REPORTS_ROOT.resolve()
    execution_path = REPORTS_ROOT / execution_id

    if execution_path.is_symlink():
        raise Http404("Test run not found")

    execution_dir = execution_path.resolve()
    if execution_dir.parent != reports_root or not execution_dir.is_dir():
        raise Http404("Test run not found")

    return execution_dir


def view_html_report(request, execution_id):
    report_dir = _get_execution_directory(execution_id)
    report_path = report_dir / "html" / "report.html"
    if report_path.is_symlink() or not report_path.is_file():
        raise Http404("Report not found")
    from automation.utils.redaction import redact_file

    redact_file(report_path)
    return FileResponse(open(report_path, "rb"), content_type="text/html")


def view_pdf_report(request, execution_id):
    report_dir = _get_execution_directory(execution_id)
    report_path = report_dir / "pdf" / "report.pdf"
    if report_path.is_symlink() or not report_path.is_file():
        raise Http404("PDF report not found")
    return FileResponse(open(report_path, "rb"), content_type="application/pdf")


def view_trace(request, execution_id):
    report_dir = _get_execution_directory(execution_id)
    trace_path = report_dir / "traces" / "trace.zip"
    if not trace_path.is_file():
        trace_path = report_dir / "traces" / "combined_trace.zip"
    if trace_path.is_symlink() or not trace_path.is_file():
        raise Http404("Trace not found")
    return FileResponse(
        open(trace_path, "rb"),
        content_type="application/zip",
        as_attachment=True,
        filename="trace.zip",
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


@require_POST
def delete_test_run(request, execution_id):
    import shutil

    report_dir = _get_execution_directory(execution_id)
    active_run = read_active_run(REPORTS_ROOT)
    if (
        active_run
        and active_run.get("execution_id") == execution_id
        and active_run.get("status") in ACTIVE_STATUSES
    ):
        messages.error(request, "Stop the active test run before deleting its reports.")
        return redirect("dashboard")
    shutil.rmtree(report_dir)
    messages.success(request, f"Deleted test run {execution_id} and all its artifacts.")
    return redirect("dashboard")
