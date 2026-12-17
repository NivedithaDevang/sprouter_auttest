
import subprocess
import sys
from pathlib import Path

from django.contrib import messages
from django.http import FileResponse, Http404
from django.shortcuts import render, redirect
from django.views.decorators.http import require_POST

from test_runner.reports import create_report_directory


PROJECT_ROOT = Path(__file__).resolve().parents[1]
REPORTS_ROOT = PROJECT_ROOT / "reports"


# Display dashboard and previously generated reports
def dashboard(request):

    reports = []

    if REPORTS_ROOT.exists():

        for folder in sorted(REPORTS_ROOT.iterdir(), reverse=True):

            if folder.is_dir():

                html_file = folder / "html" / "report.html"
                pdf_file = folder / "pdf" / "report.pdf"

                reports.append({
                    "execution_id": folder.name,
                    "html_available": html_file.exists(),
                    "pdf_available": pdf_file.exists(),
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


# Open generated HTML report
def view_html_report(request, execution_id):

    report_path = (
        REPORTS_ROOT / execution_id / "html" / "report.html"
    ).resolve()

    if REPORTS_ROOT.resolve() not in report_path.parents:
        raise Http404("Report not found")

    if not report_path.is_file():
        raise Http404("Report not found")

    return FileResponse(
        open(report_path, "rb"),
        content_type="text/html"
    )
