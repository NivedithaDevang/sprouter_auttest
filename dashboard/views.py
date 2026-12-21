import shutil
import subprocess
import sys
from datetime import datetime
from importlib import import_module
from pathlib import Path
from zoneinfo import ZoneInfo

from django.contrib import messages
from django.http import FileResponse, Http404
from django.shortcuts import render, redirect
from django.urls import reverse
from django.views.decorators.http import require_POST


PROJECT_ROOT = Path(__file__).resolve().parents[1]
REPORTS_ROOT = PROJECT_ROOT / "reports"
INDIA_TIMEZONE = ZoneInfo("Asia/Kolkata")

try:
    create_report_directory = import_module("test_runner.reports").create_report_directory
except (ImportError, AttributeError):
    def create_report_directory():
        started_at = datetime.now(INDIA_TIMEZONE)
        execution_id = started_at.strftime("%Y%m%d_%H%M%S_%f")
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


# Display dashboard and previously generated reports
def dashboard(request):

    reports = []

    if REPORTS_ROOT.exists():

        for folder in sorted(REPORTS_ROOT.iterdir(), reverse=True):

            if folder.is_dir():

                html_files = (
                    folder / "html" / "report.html",
                    folder / "html" / f"{folder.name}.html",
                )
                pdf_file = folder / "pdf" / "report.pdf"
                screenshots_dir = folder / "screenshots"
                screenshot_paths = (
                    sorted(screenshots_dir.glob("*.png"))
                    if screenshots_dir.is_dir() and not screenshots_dir.is_symlink()
                    else []
                )

                summary_path = folder / "summary.json"
                summary = {}
                if summary_path.is_file():
                    try:
                        import json
                        summary = json.loads(summary_path.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        summary = {}

                reports.append({
                    "execution_id": folder.name,
                    "summary": summary,
                    "started_at": _format_execution_time(folder.name),
                    "html_available": any(path.is_file() for path in html_files),
                    "pdf_available": pdf_file.is_file(),
                    "screenshot_count": sum(
                        path.is_file() and not path.is_symlink()
                        for path in screenshot_paths
                    ),
                })

    return render(request, "dashboard.html", {
        "reports": reports
    })


# Start login automation
@require_POST
def run_login_tests(request):

    report_paths = create_report_directory()

    log_path = report_paths["report_dir"] / "execution.log"

    command = [
        sys.executable,
        "-m",
        "pytest",
        "automation/tests/test_login.py",
        "--browser-channel=chrome",
        "--headed",
        "-v",
        "-s",
        f"--html={report_paths['html_report']}",
        "--self-contained-html",
    ]

    try:
        with open(log_path, "w") as log_file:
            subprocess.Popen(
                command,
                cwd=PROJECT_ROOT,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )

        messages.success(
            request,
            f"Login tests started: {report_paths['report_dir'].name}"
        )

    except Exception as error:

        messages.error(
            request,
            f"Could not start login tests: {error}"
        )

    return redirect("dashboard")


def _format_execution_time(execution_id):
    try:
        started_at = datetime.strptime(
            execution_id[:15], "%Y%m%d_%H%M%S"
        ).replace(tzinfo=INDIA_TIMEZONE)
    except ValueError:
        return ""

    return started_at.strftime("%d %b %Y, %I:%M:%S %p IST")


# Open generated HTML report
def view_html_report(request, execution_id):

    report_dir = _get_execution_directory(execution_id)

    html_files = (
        report_dir / "html" / "report.html",
        report_dir / "html" / f"{execution_id}.html",
    )
    report_path = next((path for path in html_files if path.is_file()), None)

    if report_path is None:
        raise Http404("Report not found")

    return FileResponse(
        open(report_path, "rb"),
        content_type="text/html"
    )


# Open generated PDF report
def view_pdf_report(request, execution_id):

    report_dir = _get_execution_directory(execution_id)
    report_path = report_dir / "pdf" / "report.pdf"

    if not report_path.is_file():
        raise Http404("PDF report not found")

    return FileResponse(
        open(report_path, "rb"),
        content_type="application/pdf"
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
                "url": reverse(
                    "view_screenshot",
                    args=(execution_id, path.name),
                ),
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
    if (
        screenshot_path.parent != screenshots_dir.resolve()
        or not screenshot_path.is_file()
    ):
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


@require_POST
def delete_test_run(request, execution_id):
    report_dir = _get_execution_directory(execution_id)

    shutil.rmtree(report_dir)
    messages.success(
        request,
        f"Deleted login test run {execution_id} and all its artifacts."
    )
    return redirect("dashboard")