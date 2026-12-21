import base64
import html
import json
import logging
import os
import re
import time

from datetime import datetime, timezone
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright
from pytest_html import extras as pytest_html_extras

from automation.config.settings import DEFAULT_TIMEOUT_MS, ERROR_TIMEOUT_MS

os.environ["TZ"] = "UTC"

if hasattr(time, "tzset"):
    time.tzset()


REPORTS_ROOT = Path(__file__).resolve().parents[1] / "reports"

ENVIRONMENT = "Local"
BROWSER_NAME = "Google Chrome"
EXECUTION_MODE = "Headed"
TIMEZONE_NAME = "UTC"

MASKED_PASSWORD = "********"

EXECUTION_START_TIME = None
EXECUTION_START_MONOTONIC = None
TERMINAL_REPORTER = None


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


TABLE_HTML = (
    "<div style='margin:8px 0 12px 0;'>"
    "<table style='border-collapse:collapse;width:100%;"
    "max-width:900px;font-size:12px;'>{rows}</table></div>"
)

ROW_HTML = (
    "<tr><th style='text-align:left;padding:6px 10px;"
    "border:1px solid #ddd;background:#f7f7f7;width:220px;'>"
    "{key}</th><td style='padding:6px 10px;border:1px solid #ddd;"
    "word-break:break-word;'>{val}</td></tr>"
)

ERROR_HTML = (
    "<div style='padding:8px;margin:8px 0;"
    "border-left:4px solid #c33;'>"
    "<strong>Observed website error:</strong> {msg}</div>"
)


def _get_utc_timestamp():
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _format_utc_datetime(value):
    return value.astimezone(timezone.utc).strftime(
        "%d %b %Y, %I:%M:%S %p UTC"
    )


def _detect_browser_name(config):
    channel = str(getattr(config.option, "browser_channel", "") or "").lower()
    browsers = getattr(config.option, "browser", None) or []
    browser = str(browsers[0]).lower() if browsers else "chromium"

    if channel == "chrome":
        return "Google Chrome"
    if channel == "msedge":
        return "Microsoft Edge"
    return browser.title()


def _is_password_field(key):
    normalized_key = re.sub(
        r"[^a-z0-9]",
        "",
        str(key).lower(),
    )

    return (
        "password" in normalized_key
        or "passwd" in normalized_key
    )


def _get_sensitive_values(item):
    callspec = getattr(item, "callspec", None)

    if not callspec:
        return []

    test_data = callspec.params.get("data", {})

    if not isinstance(test_data, dict):
        return []

    sensitive_values = []

    for key, value in test_data.items():
        if _is_password_field(key) and value is not None:
            password = str(value)
            if password:
                sensitive_values.append(password)

    return sorted(
        set(sensitive_values),
        key=len,
        reverse=True,
    )


def _redact_sensitive_text(item, text):
    if not text:
        return text

    redacted_text = str(text)

    for password in _get_sensitive_values(item):
        redacted_text = redacted_text.replace(
            password,
            MASKED_PASSWORD,
        )

    return redacted_text


def _get_prop(item, target_key, default=""):
    return next(
        (
            val
            for key, val in item.user_properties
            if key == target_key
        ),
        default,
    )


def pytest_sessionstart(session):
    global EXECUTION_START_TIME
    global EXECUTION_START_MONOTONIC
    global TERMINAL_REPORTER

    EXECUTION_START_TIME = datetime.now(timezone.utc)
    EXECUTION_START_MONOTONIC = time.perf_counter()

    session.config._sprouter_start_time = EXECUTION_START_TIME
    session.config._sprouter_start_monotonic = EXECUTION_START_MONOTONIC

    TERMINAL_REPORTER = session.config.pluginmanager.get_plugin(
        "terminalreporter"
    )


def pytest_metadata(metadata):
    metadata["Environment"] = ENVIRONMENT
    metadata["Browser"] = BROWSER_NAME
    metadata["Execution Mode"] = EXECUTION_MODE
    metadata["Timezone"] = TIMEZONE_NAME


def pytest_html_results_summary(prefix, summary, postfix):
    start_time = EXECUTION_START_TIME or datetime.now(timezone.utc)

    start_monotonic = (
        EXECUTION_START_MONOTONIC
        if EXECUTION_START_MONOTONIC is not None
        else time.perf_counter()
    )

    duration = round(
        time.perf_counter() - start_monotonic,
        2,
    )

    generated_time = _get_utc_timestamp()

    reporter = TERMINAL_REPORTER

    passed = len(reporter.stats.get("passed", [])) if reporter else 0
    failed = len(reporter.stats.get("failed", [])) if reporter else 0
    skipped = len(reporter.stats.get("skipped", [])) if reporter else 0
    errors = len(reporter.stats.get("error", [])) if reporter else 0

    total = passed + failed + skipped + errors

    verdict = "FAILED" if failed or errors else "PASSED"

    verdict_color = (
        "#dc2626"
        if verdict == "FAILED"
        else "#15803d"
    )

    execution_html = f"""
    <div style="
        margin: 16px 0;
        padding: 18px;
        border: 1px solid #d9e2ec;
        border-radius: 8px;
        background: #f8fafc;
        font-family: Arial, sans-serif;
    ">
        <h2 style="margin-top:0;">Test Execution Summary</h2>

        <div style="
            font-size:24px;
            font-weight:bold;
            color:{verdict_color};
            margin-bottom:15px;
        ">
            Overall Verdict: {verdict}
        </div>

        <table style="
            width:100%;
            border-collapse:collapse;
            font-size:13px;
        ">
            <tr>
                <th style="text-align:left;padding:8px;border:1px solid #ddd;">Total Tests</th>
                <td style="padding:8px;border:1px solid #ddd;">{total}</td>
            </tr>
            <tr>
                <th style="text-align:left;padding:8px;border:1px solid #ddd;">Passed</th>
                <td style="padding:8px;border:1px solid #ddd;color:#15803d;">{passed}</td>
            </tr>
            <tr>
                <th style="text-align:left;padding:8px;border:1px solid #ddd;">Failed</th>
                <td style="padding:8px;border:1px solid #ddd;color:#dc2626;">{failed}</td>
            </tr>
            <tr>
                <th style="text-align:left;padding:8px;border:1px solid #ddd;">Skipped</th>
                <td style="padding:8px;border:1px solid #ddd;">{skipped}</td>
            </tr>
            <tr>
                <th style="text-align:left;padding:8px;border:1px solid #ddd;">Errors</th>
                <td style="padding:8px;border:1px solid #ddd;">{errors}</td>
            </tr>
            <tr>
                <th style="text-align:left;padding:8px;border:1px solid #ddd;">Test Executed At</th>
                <td style="padding:8px;border:1px solid #ddd;">{_format_utc_datetime(start_time)}</td>
            </tr>
            <tr>
                <th style="text-align:left;padding:8px;border:1px solid #ddd;">Report Generated At</th>
                <td style="padding:8px;border:1px solid #ddd;">{generated_time}</td>
            </tr>
            <tr>
                <th style="text-align:left;padding:8px;border:1px solid #ddd;">Duration</th>
                <td style="padding:8px;border:1px solid #ddd;">{duration} seconds</td>
            </tr>
            <tr>
                <th style="text-align:left;padding:8px;border:1px solid #ddd;">Browser</th>
                <td style="padding:8px;border:1px solid #ddd;">{BROWSER_NAME}</td>
            </tr>
            <tr>
                <th style="text-align:left;padding:8px;border:1px solid #ddd;">Environment</th>
                <td style="padding:8px;border:1px solid #ddd;">{ENVIRONMENT}</td>
            </tr>
        </table>
    </div>
    """

    prefix.insert(0, execution_html.strip())


@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args):
    return {
        **browser_type_launch_args,
        "args": [
            *browser_type_launch_args.get("args", []),
            "--start-maximized",
        ],
    }


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args):
    return {
        **browser_context_args,
        "no_viewport": True,
    }


@pytest.fixture(scope="session")
def context(browser, browser_context_args, request):
    ctx = browser.new_context(**browser_context_args)

    ctx.tracing.start(
        screenshots=True,
        snapshots=True,
        sources=True,
    )

    yield ctx

    trace_path = request.config.trace_dir / "combined_trace.zip"
    ctx.tracing.stop(path=str(trace_path))
    ctx.close()


@pytest.fixture
def page(context):
    context.clear_cookies()

    p = context.new_page()
    p.set_default_timeout(DEFAULT_TIMEOUT_MS)

    yield p

    p.close()


def _save_screenshot(page, screenshot_dir, name):
    safe_name = re.sub(
        r"[^a-zA-Z0-9_-]",
        "_",
        name,
    )

    path = screenshot_dir / f"{safe_name}.png"

    page.evaluate("window.scrollTo(0, 0)")

    page.screenshot(
        path=str(path),
        full_page=True,
        animations="disabled",
    )

    return path


def pytest_collection_modifyitems(items):
    counts = {}

    for item in items:
        base_name = item.originalname or item.name
        counts[base_name] = counts.get(base_name, 0) + 1

        item.user_properties.append(
            (
                "screenshot_name",
                f"{base_name}_{counts[base_name]}",
            )
        )


@pytest.fixture
def capture_test_screenshot(request):
    def capture(page, error_message=""):
        error_message = str(error_message or "").strip()

        if error_message:
            request.node.user_properties.append(
                ("actual_error_message", error_message)
            )
            page.wait_for_timeout(ERROR_TIMEOUT_MS)

        path = _save_screenshot(
            page,
            request.config.screenshot_dir,
            _get_prop(
                request.node,
                "screenshot_name",
                request.node.name,
            ),
        )

        request.node.user_properties.append(
            ("screenshot_saved", True)
        )

        return path

    return capture


def _get_suite_prefix(config):
    args_str = " ".join(
        str(arg).lower()
        for arg in config.args
    )

    markexpr = str(
        getattr(config.option, "markexpr", "")
    ).lower()

    combined = f"{args_str} {markexpr}"

    suite_map = {
        "login": "test_login",
        "signup": "test_signup",
        "individual": "test_individual_signup",
        "business": "test_business_signup",
        "reset": "test_reset_password",
    }

    matched = [
        prefix
        for key, prefix in suite_map.items()
        if key in combined
    ]

    return matched[0] if len(matched) == 1 else "test_all"


def _get_next_report_name(suite_prefix: str) -> str:
    REPORTS_ROOT.mkdir(
        parents=True,
        exist_ok=True,
    )

    pattern = re.compile(
        rf"^{re.escape(suite_prefix)}_(\d+)$"
    )

    existing_nums = [
        int(m.group(1))
        for entry in REPORTS_ROOT.iterdir()
        if entry.is_dir()
        and (m := pattern.match(entry.name))
    ]

    return (
        f"{suite_prefix}_"
        f"{max(existing_nums, default=0) + 1}"
    )


def pytest_configure(config):
    global BROWSER_NAME
    global EXECUTION_MODE

    BROWSER_NAME = _detect_browser_name(config)
    EXECUTION_MODE = (
        "Headed"
        if getattr(config.option, "headed", False)
        else "Headless"
    )

    if config.option.collectonly:
        return

    html_report = getattr(
        config.option,
        "htmlpath",
        None,
    )

    if html_report:
        html_report = Path(html_report).resolve()
        report_dir = html_report.parent.parent
    else:
        report_name = _get_next_report_name(
            _get_suite_prefix(config)
        )
        report_dir = REPORTS_ROOT / report_name
        html_report = report_dir / "html" / "report.html"

    for folder in (
        "html",
        "pdf",
        "screenshots",
        "logs",
        "traces",
    ):
        (report_dir / folder).mkdir(
            parents=True,
            exist_ok=True,
        )

    config.screenshot_dir = report_dir / "screenshots"
    config.trace_dir = report_dir / "traces"
    config.pdf_path = report_dir / "pdf" / "report.pdf"

    config.option.htmlpath = str(html_report)
    config.option.self_contained_html = True

    logging.Formatter.converter = time.gmtime

    logging.basicConfig(
        filename=report_dir / "logs" / "execution.log",
        level=logging.INFO,
        format="%(asctime)s UTC - %(levelname)s - %(message)s",
        force=True,
    )


def _build_test_data_html(item):
    callspec = getattr(
        item,
        "callspec",
        None,
    )

    if (
        not callspec
        or not isinstance(
            callspec.params.get("data"),
            dict,
        )
    ):
        return ""

    data = {}

    for key, value in callspec.params["data"].items():
        if key is None or not str(key).strip():
            continue

        normalized_key = str(key).strip().upper()

        if _is_password_field(normalized_key):
            data[normalized_key] = MASKED_PASSWORD
        else:
            data[normalized_key] = (
                "" if value is None else str(value).strip()
            )

    selected_category = _get_prop(
        item,
        "selected_category",
    )

    if selected_category and "CATEGORY" not in data:
        data["SELECTED CATEGORY"] = selected_category

    suite = next(
        (
            s
            for s in (
                "individual",
                "business",
                "login",
                "reset_password",
                "reset",
            )
            if s in item.keywords
        ),
        None,
    )

    ordered_keys = SUITE_COLUMNS.get(
        suite,
        list(data.keys()),
    )

    final_keys = list(
        dict.fromkeys(
            k
            for k in ordered_keys + list(data.keys())
            if k in data
        )
    )

    rows = []

    for key in final_keys:
        val = data[key]

        display_val = (
            html.escape(val)
            if val
            else "<em style='color:#888;'>(empty)</em>"
        )

        rows.append(
            ROW_HTML.format(
                key=html.escape(key),
                val=display_val,
            )
        )

    return TABLE_HTML.format(
        rows="".join(rows)
    )


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()

    if report.when != "call":
        return

    if report.passed:
        logging.info("%s - PASSED", item.name)
    elif report.failed:
        logging.error("%s - FAILED", item.name)
    elif report.skipped:
        logging.warning("%s - SKIPPED", item.name)

    if report.failed and report.longrepr:
        report.longrepr = _redact_sensitive_text(
            item,
            str(report.longrepr),
        )

    extras = getattr(
        report,
        "extras",
        [],
    )

    if data_html := _build_test_data_html(item):
        extras.append(
            pytest_html_extras.html(data_html)
        )

    if error_msg := _get_prop(
        item,
        "actual_error_message",
    ):
        safe_error_msg = _redact_sensitive_text(
            item,
            error_msg,
        )

        extras.append(
            pytest_html_extras.html(
                ERROR_HTML.format(
                    msg=html.escape(safe_error_msg)
                )
            )
        )

    page = item.funcargs.get("page")

    is_target_suite = any(
        k in item.keywords
        for k in (
            "signup",
            "individual",
            "business",
            "login",
            "reset_password",
            "reset",
        )
    )

    if page and (report.failed or is_target_suite):
        try:
            name = _get_prop(
                item,
                "screenshot_name",
                item.name,
            )

            if _get_prop(item, "screenshot_saved"):
                safe_name = re.sub(
                    r"[^a-zA-Z0-9_-]",
                    "_",
                    name,
                )
                path = item.config.screenshot_dir / f"{safe_name}.png"
            else:
                path = _save_screenshot(
                    page,
                    item.config.screenshot_dir,
                    name,
                )

            if path.exists():
                encoded = base64.b64encode(
                    path.read_bytes()
                ).decode("utf-8")

                extras.append(
                    pytest_html_extras.image(encoded)
                )

        except Exception as exc:
            safe_exception = _redact_sensitive_text(
                item,
                str(exc),
            )

            logging.warning(
                "Failed to attach screenshot for %s: %s",
                item.name,
                safe_exception,
            )

    report.extras = extras


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_sessionfinish(session, exitstatus):
    yield

    if session.config.option.collectonly:
        return

    terminal_reporter = session.config.pluginmanager.get_plugin(
        "terminalreporter"
    )

    stats = (
        terminal_reporter.stats
        if terminal_reporter
        else {}
    )

    summary = {
        "passed": len(stats.get("passed", [])),
        "failed": len(stats.get("failed", [])),
        "skipped": len(stats.get("skipped", [])),
        "errors": len(stats.get("error", [])),
        "exit_status": int(exitstatus),
        "environment": ENVIRONMENT,
        "browser": BROWSER_NAME,
        "execution_mode": EXECUTION_MODE,
        "timezone": TIMEZONE_NAME,
    }

    summary["total"] = (
        summary["passed"]
        + summary["failed"]
        + summary["skipped"]
        + summary["errors"]
    )

    summary["verdict"] = (
        "PASSED"
        if exitstatus == 0
        else "FAILED"
    )

    start_time = getattr(
        session.config,
        "_sprouter_start_time",
        datetime.now(timezone.utc),
    )

    start_monotonic = getattr(
        session.config,
        "_sprouter_start_monotonic",
        time.perf_counter(),
    )

    summary["test_executed_at_utc"] = (
        start_time.isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )

    summary["report_generated_at_utc"] = _get_utc_timestamp()

    summary["duration_seconds"] = round(
        time.perf_counter() - start_monotonic,
        2,
    )

    summary_path = (
        Path(session.config.screenshot_dir).parent
        / "summary.json"
    )

    summary_path.write_text(
        json.dumps(summary, indent=2),
        encoding="utf-8",
    )

    html_path = Path(
        getattr(
            session.config.option,
            "htmlpath",
            "",
        )
    ).resolve()

    pdf_path = getattr(
        session.config,
        "pdf_path",
        None,
    )

    if not html_path.is_file() or not pdf_path:
        return

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                channel="chrome"
            )

            try:
                page = browser.new_page()

                page.goto(
                    html_path.as_uri(),
                    wait_until="networkidle",
                )

                page.evaluate("""
                    () => {
                        document.querySelectorAll(
                            '.results-table-row'
                        ).forEach(row => {
                            row.classList.remove('collapsed');
                        });

                        document.querySelectorAll(
                            '.extras-row, .extra'
                        ).forEach(el => {
                            el.style.display = 'table-row';
                        });
                    }
                """)

                page.pdf(
                    path=str(pdf_path),
                    format="A4",
                    print_background=True,
                    margin={
                        "top": "12mm",
                        "right": "10mm",
                        "bottom": "12mm",
                        "left": "10mm",
                    },
                )

            finally:
                browser.close()

        logging.info(
            "PDF report generated: %s",
            pdf_path,
        )

    except Exception as exc:
        logging.warning(
            "Failed to generate PDF report: %s",
            str(exc),
        )