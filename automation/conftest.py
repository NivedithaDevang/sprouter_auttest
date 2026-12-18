import base64
import html
import logging
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright
from pytest_html import extras as pytest_html_extras

from automation.config.settings import DEFAULT_TIMEOUT_MS, ERROR_TIMEOUT_MS
from automation.utils.redaction import (
    RedactingStream,
    RedactionFilter,
    mask_field_value,
    redact_report_artifacts,
    redact_text,
    register_environment_secrets,
    register_sensitive_values,
)
from dashboard.run_state import read_run_state, update_run_state

REPORTS_ROOT = Path(__file__).resolve().parents[1] / "reports"
_ACTIVE_CONFIG = None


class _UTCFormatter(logging.Formatter):
    converter = time.gmtime

SUITE_COLUMNS = {
    "individual": [
        "TEST CASE", "DESCRIPTION", "SELECTED CATEGORY", "FIRST NAME",
        "LAST NAME", "USERNAME", "EMAIL ADDRESS", "PASSWORD",
        "CONFIRM PASSWORD", "EXPECTED RESULT", "EXPECTED STATUS",
    ],
    "business": [
        "TEST CASE", "DESCRIPTION", "SELECTED CATEGORY", "BUSINESS NAME",
        "USERNAME", "EMAIL ADDRESS", "PASSWORD", "CONFIRM PASSWORD",
        "EXPECTED RESULT", "EXPECTED STATUS",
    ],
    "login": [
        "TEST CASE", "DESCRIPTION", "USERNAME", "PASSWORD",
        "EXPECTED STATUS", "EXPECTED MESSAGE",
    ],
    "reset_password": [
        "TEST CASE", "DESCRIPTION", "PASSWORD",
        "CONFIRM PASSWORD", "EXPECTED RESULT", "EXPECTED STATUS",
    ],
}

# HTML Templates (Kept separate from logic for readability)
TABLE_HTML = "<div style='margin:8px 0 12px 0;'><table style='border-collapse:collapse;width:100%;max-width:900px;font-size:12px;'>{rows}</table></div>"
ROW_HTML = "<tr><th style='text-align:left;padding:6px 10px;border:1px solid #ddd;background:#f7f7f7;width:220px;'>{key}</th><td style='padding:6px 10px;border:1px solid #ddd;word-break:break-word;'>{val}</td></tr>"
ERROR_HTML = "<div style='padding:8px;margin:8px 0;border-left:4px solid #c33;'><strong>Observed website error:</strong> {msg}</div>"


# Helper for reading custom test properties
def _get_prop(item, target_key, default=""):
    return next((val for key, val in item.user_properties if key == target_key), default)


# Browser Setup Fixtures
@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args):
    return {
        **browser_type_launch_args,
        "args": [*browser_type_launch_args.get("args", []), "--start-maximized"],
    }


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args):
    return {**browser_context_args, "no_viewport": True}


# Override 'context' at session scope so ALL tests record into ONE trace file
@pytest.fixture(scope="session")
def context(browser, browser_context_args, request):
    ctx = browser.new_context(**browser_context_args)
    ctx.tracing.start(screenshots=True, snapshots=True, sources=True)

    yield ctx

    trace_path = request.config.trace_dir / "trace.zip"
    ctx.tracing.stop(path=str(trace_path))
    ctx.close()
    request.config.trace_path = trace_path


# Reuse the session context while keeping each test's state clean
@pytest.fixture
def page(context):
    context.clear_cookies()

    p = context.new_page()
    p.set_default_timeout(DEFAULT_TIMEOUT_MS)
    yield p

    p.close()


# Screenshot Helpers & Fixture
def _save_screenshot(page, screenshot_dir, name):
    safe_name = re.sub(r"[^a-zA-Z0-9_-]", "_", name)
    path = screenshot_dir / f"{safe_name}.png"
    page.evaluate("window.scrollTo(0, 0)")
    page.screenshot(path=str(path), full_page=True, animations="disabled")
    return path


def pytest_collection_modifyitems(items):
    counts = {}
    for item in items:
        base_name = item.originalname or item.name
        counts[base_name] = counts.get(base_name, 0) + 1
        item.user_properties.append(("screenshot_name", f"{base_name}_{counts[base_name]}"))
        params = getattr(getattr(item, "callspec", None), "params", {})
        data = params.get("data")
        if isinstance(data, dict):
            register_sensitive_values(
                value
                for key, value in data.items()
                if key and re.search(r"password|passwd|passphrase", str(key), re.I)
            )


@pytest.fixture
def capture_test_screenshot(request):
    def capture(page, error_message=""):
        error_message = str(error_message or "").strip()
        if error_message:
            request.node.user_properties.append(("actual_error_message", error_message))
            page.wait_for_timeout(ERROR_TIMEOUT_MS)

        path = _save_screenshot(
            page,
            request.config.screenshot_dir,
            _get_prop(request.node, "screenshot_name", request.node.name),
        )
        request.node.user_properties.append(("screenshot_saved", True))
        return path

    return capture


# Identifies which test suite is being executed
def _get_suite_prefix(config):
    args_str = " ".join(str(arg).lower() for arg in config.args)
    markexpr = str(getattr(config.option, "markexpr", "")).lower()
    combined = f"{args_str} {markexpr}"

    suite_map = {
        "login": "test_login",
        "signup": "test_signup",
        "individual": "test_individual_signup",
        "business": "test_business_signup",
        "reset": "test_reset_password",
    }
    matched = [prefix for key, prefix in suite_map.items() if key in combined]
    return matched[0] if len(matched) == 1 else "test_all"


# Creates a unique report folder name for every execution
def _get_next_report_name(suite_prefix: str) -> str:
    REPORTS_ROOT.mkdir(parents=True, exist_ok=True)
    pattern = re.compile(rf"^{re.escape(suite_prefix)}_(\d+)$")

    existing_nums = [
        int(m.group(1))
        for entry in REPORTS_ROOT.iterdir()
        if entry.is_dir() and (m := pattern.match(entry.name))
    ]
    return f"{suite_prefix}_{max(existing_nums, default=0) + 1}"


def pytest_configure(config):
    global _ACTIVE_CONFIG

    _ACTIVE_CONFIG = config
    config._sprouter_started_at = datetime.now(timezone.utc).isoformat(
        timespec="seconds"
    ).replace("+00:00", "Z")
    html_report = getattr(config.option, "htmlpath", None)
    if html_report:
        html_report = Path(html_report).resolve()
        report_dir = html_report.parent.parent
        report_name = report_dir.name
    else:
        report_name = _get_next_report_name(_get_suite_prefix(config))
        report_dir = REPORTS_ROOT / report_name
        html_report = report_dir / "html" / "report.html"

    for folder in ("html", "pdf", "screenshots", "logs", "traces"):
        (report_dir / folder).mkdir(parents=True, exist_ok=True)

    config.screenshot_dir = report_dir / "screenshots"
    config.trace_dir = report_dir / "traces"
    config.pdf_path = report_dir / "pdf" / "report.pdf"
    config._sprouter_report_dir = report_dir
    config.option.htmlpath = str(html_report)
    config.option.self_contained_html = True
    config.dashboard_counts = {"passed": 0, "failed": 0, "skipped": 0}
    config.dashboard_finished = set()
    register_environment_secrets()
    os.environ["TZ"] = "UTC"
    if hasattr(time, "tzset"):
        time.tzset()
    sys.stdout = RedactingStream(sys.stdout)
    sys.stderr = RedactingStream(sys.stderr)

    logging.basicConfig(
        filename=report_dir / "logs" / "execution.log",
        level=logging.INFO,
        format="%(asctime)s - %(levelname)s - %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%SZ",
        force=True,
    )
    for handler in logging.getLogger().handlers:
        handler.addFilter(RedactionFilter())
        handler.setFormatter(_UTCFormatter(
            "%(asctime)s UTC - %(levelname)s - %(message)s",
            "%Y-%m-%dT%H:%M:%SZ",
        ))


@pytest.hookimpl(tryfirst=True)
def pytest_metadata(metadata):
    state_path = os.environ.get("DASHBOARD_RUN_STATE")
    state = read_run_state(Path(state_path).parent) if state_path else {}
    metadata["Run started (UTC)"] = state.get(
        "started_at",
        getattr(_ACTIVE_CONFIG, "_sprouter_started_at", "Not available"),
    )
    metadata["Environment and browser"] = state.get(
        "environment_tag",
        os.environ.get("TEST_ENVIRONMENT", "Local"),
    )
    metadata["Timestamp timezone"] = "UTC"


def pytest_collection_finish(session):
    _update_dashboard_state(total_tests=len(session.items), progress=0)


def pytest_runtest_logreport(report):
    config = _ACTIVE_CONFIG
    if config is None:
        return

    if report.failed:
        state = _current_dashboard_state()
        failed_nodeids = set(state.get("failed_nodeids", []))
        failed_nodeids.add(report.nodeid)
        _update_dashboard_state(failed_nodeids=sorted(failed_nodeids))

    if report.when != "call":
        return

    if report.nodeid in config.dashboard_finished:
        return
    config.dashboard_finished.add(report.nodeid)

    if report.passed:
        config.dashboard_counts["passed"] += 1
    elif report.failed:
        config.dashboard_counts["failed"] += 1
    elif report.skipped:
        config.dashboard_counts["skipped"] += 1

    _update_dashboard_state(
        **config.dashboard_counts,
        progress=len(config.dashboard_finished),
    )


def _current_dashboard_state():
    state_path = os.environ.get("DASHBOARD_RUN_STATE")
    return read_run_state(Path(state_path).parent) if state_path else {}


def _update_dashboard_state(**updates):
    state_path = os.environ.get("DASHBOARD_RUN_STATE")
    if state_path:
        update_run_state(Path(state_path).parent, updates)


def _annotate_report_utc_timestamps(report_path, config):
    if not report_path.is_file():
        return
    state = _current_dashboard_state()
    completed_at = state.get("completed_at") or datetime.now(timezone.utc).isoformat(
        timespec="seconds"
    ).replace("+00:00", "Z")
    metadata = (
        "<div style='padding:10px;border-bottom:1px solid #ddd'>"
        f"<strong>Run started (UTC):</strong> "
        f"{html.escape(state.get('started_at', config._sprouter_started_at))}"
        " &nbsp; "
        f"<strong>Run completed (UTC):</strong> {html.escape(completed_at)}"
        " &nbsp; "
        f"<strong>Environment and browser:</strong> "
        f"{html.escape(state.get('environment_tag', os.environ.get('TEST_ENVIRONMENT', 'Local')))}</div>"
    )
    content = report_path.read_text(encoding="utf-8")
    content, replacements = re.subn(
        r"(?i)(<body\b[^>]*>)",
        lambda match: match.group(1) + metadata,
        content,
        count=1,
    )
    if replacements:
        report_path.write_text(content, encoding="utf-8")


# HTML Report & Test Result Handling
def _build_test_data_html(item) -> str:
    callspec = getattr(item, "callspec", None)
    if not callspec or not isinstance(callspec.params.get("data"), dict):
        return ""

    data = {
        str(k).strip().upper(): ("" if v is None else str(v).strip())
        for k, v in callspec.params["data"].items()
        if k is not None and str(k).strip()
    }

    selected_category = _get_prop(item, "selected_category")
    if selected_category and "CATEGORY" not in data:
        data["SELECTED CATEGORY"] = selected_category

    suite = next(
        (
            s
            for s in ("individual", "business", "login", "reset_password", "reset")
            if s in item.keywords
        ),
        None,
    )
    ordered_keys = SUITE_COLUMNS.get(suite, list(data.keys()))
    final_keys = list(dict.fromkeys(k for k in ordered_keys + list(data.keys()) if k in data))

    rows = []
    for key in final_keys:
        val = data[key]
        display_val = html.escape(mask_field_value(key, val)) if val else "<em style='color:#888;'>(empty)</em>"
        rows.append(ROW_HTML.format(key=html.escape(key), val=display_val))

    return TABLE_HTML.format(rows="".join(rows))


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    for output_name in ("capstdout", "capstderr", "caplog"):
        output = getattr(report, output_name, None)
        if output:
            setattr(report, output_name, redact_text(output))
    if report.longrepr:
        report.longrepr = redact_text(report.longrepr)
    if report.when != "call" and not (
        report.when == "setup" and (report.failed or report.skipped)
    ):
        return

    # Log outcome
    if report.passed:
        logging.info("%s - PASSED", item.name)
    elif report.failed:
        logging.error("%s - FAILED", item.name)
    elif report.skipped:
        logging.warning("%s - SKIPPED", item.name)

    extras = getattr(report, "extras", [])

    # Attach test data table
    if data_html := _build_test_data_html(item):
        extras.append(pytest_html_extras.html(data_html))

    # Attach observed website error (if any)
    if error_msg := _get_prop(item, "actual_error_message"):
        extras.append(
            pytest_html_extras.html(
                ERROR_HTML.format(msg=html.escape(redact_text(error_msg)))
            )
        )

    # Attach screenshot
    page = item.funcargs.get("page")
    is_target_suite = any(
        k in item.keywords
        for k in ("signup", "individual", "business", "login", "reset_password", "reset")
    )

    if page and (report.failed or is_target_suite):
        try:
            name = _get_prop(item, "screenshot_name", item.name)
            if _get_prop(item, "screenshot_saved"):
                safe_name = re.sub(r"[^a-zA-Z0-9_-]", "_", name)
                path = item.config.screenshot_dir / f"{safe_name}.png"
            else:
                path = _save_screenshot(page, item.config.screenshot_dir, name)

            if path.exists():
                encoded = base64.b64encode(path.read_bytes()).decode("utf-8")
                extras.append(pytest_html_extras.image(encoded))
        except Exception as exc:
            logging.warning("Failed to attach screenshot for %s: %s", item.name, exc)

    report.extras = extras


# Generate PDF report from the completed HTML report
@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_sessionfinish(session, exitstatus):
    yield

    state_path = os.environ.get("DASHBOARD_RUN_STATE")
    if state_path:
        _update_dashboard_state(
            completed_at=datetime.now(timezone.utc)
            .isoformat(timespec="seconds")
            .replace("+00:00", "Z")
        )

    html_path = Path(getattr(session.config.option, "htmlpath", "")).resolve()
    _annotate_report_utc_timestamps(html_path, session.config)
    redact_report_artifacts(session.config._sprouter_report_dir)

    pdf_path = getattr(session.config, "pdf_path", None)

    if not html_path.is_file() or not pdf_path:
        return

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="chrome")
            try:
                page = browser.new_page()
                page.goto(html_path.as_uri(), wait_until="networkidle")
                # Expand collapsed pytest-html detail rows so test data & screenshots show in PDF
                page.evaluate("""
                    () => {
                        document.querySelectorAll('.results-table-row').forEach(row => {
                            row.classList.remove('collapsed');
                        });
                        document.querySelectorAll('.extras-row, .extra').forEach(el => {
                            el.style.display = 'table-row';
                        });
                    }
                """)
                page.pdf(
                    path=str(pdf_path),
                    format="A4",
                    print_background=True,
                    margin={"top": "12mm", "right": "10mm", "bottom": "12mm", "left": "10mm"},
                )
            finally:
                browser.close()
        logging.info("PDF report generated: %s", pdf_path)
    except Exception as exc:
        logging.warning("Failed to generate PDF report: %s", exc)