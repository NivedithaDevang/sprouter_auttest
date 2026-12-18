import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
import zipfile

from django.test import SimpleTestCase
from django.urls import reverse

from automation.utils.redaction import (
    mask_field_value,
    redact_file,
    redact_trace_zip,
    redact_text,
    register_sensitive_values,
)
from automation.conftest import _build_test_data_html
from dashboard.run_state import acquire_run_lock


class DeleteTestRunTests(SimpleTestCase):
    def test_post_deletes_execution_folder_and_all_artifacts(self):
        with TemporaryDirectory() as temp_dir:
            reports_root = Path(temp_dir) / "reports"
            run_dir = reports_root / "20261217_150209_123456"
            (run_dir / "html").mkdir(parents=True)
            (run_dir / "screenshots").mkdir()
            (run_dir / "html" / "report.html").write_text("report")
            (run_dir / "screenshots" / "test.png").write_bytes(b"image")

            with (
                patch("dashboard.views.REPORTS_ROOT", reports_root),
                patch("dashboard.views._collect_test_cases", return_value=[]),
            ):
                response = self.client.post(
                    reverse("delete_test_run", args=[run_dir.name])
                )

            self.assertRedirects(response, reverse("dashboard"))
            self.assertFalse(run_dir.exists())

    def test_get_does_not_delete_execution_folder(self):
        with TemporaryDirectory() as temp_dir:
            reports_root = Path(temp_dir) / "reports"
            run_dir = reports_root / "test_login_1"
            run_dir.mkdir(parents=True)

            with patch("dashboard.views.REPORTS_ROOT", reports_root):
                response = self.client.get(
                    reverse("delete_test_run", args=[run_dir.name])
                )

            self.assertEqual(response.status_code, 405)
            self.assertTrue(run_dir.is_dir())


class ScreenshotGalleryTests(SimpleTestCase):
    def test_screenshot_page_lists_images_and_serves_png(self):
        with TemporaryDirectory() as temp_dir:
            reports_root = Path(temp_dir) / "reports"
            screenshots_dir = reports_root / "run-1" / "screenshots"
            screenshots_dir.mkdir(parents=True)
            screenshot_path = screenshots_dir / "login_case.png"
            screenshot_path.write_bytes(b"png data")

            with patch("dashboard.views.REPORTS_ROOT", reports_root):
                response = self.client.get(
                    reverse("view_screenshots", args=["run-1"])
                )
                image_response = self.client.get(
                    reverse(
                        "view_screenshot",
                        args=["run-1", screenshot_path.name],
                    )
                )

            self.assertContains(response, "All Screenshots")
            self.assertContains(response, "login_case")
            self.assertContains(response, reverse(
                "view_screenshot",
                args=["run-1", screenshot_path.name],
            ))
            self.assertEqual(image_response.status_code, 200)
            self.assertEqual(image_response["Content-Type"], "image/png")
            self.assertEqual(b"".join(image_response.streaming_content), b"png data")


class PDFReportTests(SimpleTestCase):
    def test_pdf_view_serves_generated_file(self):
        with TemporaryDirectory() as temp_dir:
            reports_root = Path(temp_dir) / "reports"
            pdf_path = reports_root / "run-1" / "pdf" / "report.pdf"
            pdf_path.parent.mkdir(parents=True)
            pdf_path.write_bytes(b"%PDF-1.4 test")

            with patch("dashboard.views.REPORTS_ROOT", reports_root):
                response = self.client.get(
                    reverse("view_pdf_report", args=["run-1"])
                )

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response["Content-Type"], "application/pdf")
            self.assertEqual(b"".join(response.streaming_content), b"%PDF-1.4 test")


class TraceReportTests(SimpleTestCase):
    def test_trace_view_serves_retained_trace_archive(self):
        with TemporaryDirectory() as temp_dir:
            reports_root = Path(temp_dir) / "reports"
            trace_path = reports_root / "run-1" / "traces" / "trace.zip"
            trace_path.parent.mkdir(parents=True)
            trace_path.write_bytes(b"trace data")

            with patch("dashboard.views.REPORTS_ROOT", reports_root):
                response = self.client.get(reverse("view_trace", args=["run-1"]))

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response["Content-Type"], "application/zip")
            self.assertEqual(b"".join(response.streaming_content), b"trace data")


class DashboardHistoryTests(SimpleTestCase):
    def test_dashboard_paginates_history_and_shows_case_checklist(self):
        with TemporaryDirectory() as temp_dir:
            reports_root = Path(temp_dir) / "reports"
            for index in range(12):
                run_dir = reports_root / f"20261218_1500{index:02d}_123456"
                run_dir.mkdir(parents=True)
                (run_dir / "run.json").write_text(json.dumps({
                    "started_at": "2026-12-18T15:00:00Z",
                    "status": "completed",
                    "passed": 1,
                    "failed": 0,
                    "skipped": 0,
                    "duration_seconds": 4.2,
                    "environment_tag": "Local, Chrome, Headed",
                }))

            with (
                patch("dashboard.views.REPORTS_ROOT", reports_root),
                patch(
                    "dashboard.views._collect_test_cases",
                    return_value=["automation/tests/test_login.py::test_login[chromium-TC01]"],
                ),
            ):
                response = self.client.get(reverse("dashboard"), {"page": 2})

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.context["reports_page"].paginator.num_pages, 2)
            self.assertEqual(len(response.context["reports_page"].object_list), 2)
            self.assertContains(response, "Run All Suites")
            self.assertContains(response, "TC01")
            self.assertContains(response, "Local, Chrome, Headed")
            self.assertContains(response, "Started (UTC)")

    def test_csv_export_contains_per_test_result_and_utc_metadata(self):
        with TemporaryDirectory() as temp_dir:
            reports_root = Path(temp_dir) / "reports"
            report_dir = reports_root / "run-1"
            report_dir.mkdir(parents=True)
            (report_dir / "run.json").write_text(json.dumps({
                "started_at": "2026-12-18T15:00:00Z",
                "environment_tag": "Local, Chrome, Headed",
                "suite_name": "Login Tests",
                "status": "failed",
                "passed": 1,
                "failed": 1,
                "skipped": 0,
                "duration_seconds": 42.0,
            }))
            (report_dir / "junit.xml").write_text(
                '<testsuites><testsuite><testcase classname="login" '
                'name="test_login[TC01]" time="2.5"/><testcase classname="login" '
                'name="test_login[TC02]" time="3"><failure/></testcase>'
                '</testsuite></testsuites>'
            )

            with patch("dashboard.views.REPORTS_ROOT", reports_root):
                response = self.client.get(reverse("export_results_csv"))

            rows = list(csv.reader(response.content.decode("utf-8").splitlines()))
            self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
            self.assertEqual(len(rows), 3)
            self.assertIn("Started at (UTC)", rows[0])
            self.assertEqual(rows[1][6], "passed")
            self.assertEqual(rows[2][6], "failed")


class RunLockTests(SimpleTestCase):
    def test_only_one_run_can_hold_the_backend_lock(self):
        with TemporaryDirectory() as temp_dir:
            reports_root = Path(temp_dir) / "reports"
            first_lock = acquire_run_lock(reports_root)
            self.assertIsNotNone(first_lock)
            try:
                self.assertIsNone(acquire_run_lock(reports_root))
            finally:
                first_lock.close()

            second_lock = acquire_run_lock(reports_root)
            self.assertIsNotNone(second_lock)
            second_lock.close()


class RunRequestTests(SimpleTestCase):
    def test_selected_cases_are_limited_to_discovered_node_ids(self):
        selected = "automation/tests/test_login.py::test_login[firefox-TC01]"
        unselected = "automation/tests/test_login.py::test_login[firefox-TC02]"
        with (
            patch(
                "dashboard.views._collect_test_cases",
                return_value=[selected, unselected],
            ),
            patch("dashboard.views._launch_run", return_value=(True, "started")) as launch,
        ):
            response = self.client.post(reverse("run_tests"), {
                "browser": "firefox",
                "mode": "headless",
                "test_cases": [selected, "not-a-collected-test"],
            })

        self.assertEqual(response.status_code, 302)
        launch.assert_called_once_with([selected], "firefox", False, "Login Tests")

    def test_run_all_suites_passes_every_discovered_case(self):
        cases = [
            "automation/tests/test_login.py::test_login[chromium-TC01]",
            "automation/tests/test_signup.py::test_signup[chromium-individual_TC01]",
        ]
        with (
            patch("dashboard.views._collect_test_cases", return_value=cases),
            patch("dashboard.views._launch_run", return_value=(True, "started")) as launch,
        ):
            response = self.client.post(reverse("run_tests"), {
                "browser": "chrome",
                "mode": "headed",
                "run_all_suites": "1",
            })

        self.assertEqual(response.status_code, 302)
        launch.assert_called_once_with(cases, "chrome", True, "All Suites")


class StopAndRerunTests(SimpleTestCase):
    def test_stop_request_marks_the_active_run_for_termination(self):
        with TemporaryDirectory() as temp_dir:
            reports_root = Path(temp_dir) / "reports"
            report_dir = reports_root / "run-1"
            report_dir.mkdir(parents=True)
            state = {
                "execution_id": "run-1",
                "status": "running",
                "suite_name": "Login Tests",
            }
            (report_dir / "run.json").write_text(json.dumps(state))
            (reports_root / ".active-run.json").write_text(json.dumps(state))

            with patch("dashboard.views.REPORTS_ROOT", reports_root):
                response = self.client.post(reverse("stop_run"))

            self.assertEqual(response.status_code, 302)
            self.assertTrue((report_dir / "stop.requested").is_file())
            self.assertEqual(
                json.loads((report_dir / "run.json").read_text())["status"],
                "stopping",
            )

    def test_failed_tests_are_revalidated_before_a_rerun(self):
        failed_nodeid = "automation/tests/test_login.py::test_login[firefox-TC03]"
        with TemporaryDirectory() as temp_dir:
            reports_root = Path(temp_dir) / "reports"
            report_dir = reports_root / "run-1"
            report_dir.mkdir(parents=True)
            (report_dir / "run.json").write_text(json.dumps({
                "browser_selection": "firefox",
                "headed": False,
                "failed_nodeids": [failed_nodeid, "not-a-collected-test"],
            }))

            with (
                patch("dashboard.views.REPORTS_ROOT", reports_root),
                patch(
                    "dashboard.views._collect_test_cases",
                    return_value=[failed_nodeid],
                ),
                patch("dashboard.views._launch_run", return_value=(True, "started")) as launch,
            ):
                response = self.client.post(
                    reverse("rerun_failed_tests", args=["run-1"])
                )

            self.assertEqual(response.status_code, 302)
            launch.assert_called_once_with(
                [failed_nodeid],
                "firefox",
                False,
                "Re-run Failed: Login Tests",
            )


class PasswordRedactionTests(SimpleTestCase):
    def test_password_values_are_redacted_from_fields_text_and_artifacts(self):
        secret = "dashboard-test-secret-8472"
        register_sensitive_values([secret])
        self.assertEqual(mask_field_value("PASSWORD", secret), "[REDACTED]")
        self.assertNotIn(secret, redact_text(f"password={secret}"))

        with TemporaryDirectory() as temp_dir:
            html_path = Path(temp_dir) / "report.html"
            html_path.write_text(
                f"<table><tr><th>PASSWORD</th><td>{secret}</td></tr></table>",
                encoding="utf-8",
            )
            redact_file(html_path)
            self.assertNotIn(secret, html_path.read_text(encoding="utf-8"))

            trace_path = Path(temp_dir) / "trace.zip"
            with zipfile.ZipFile(trace_path, "w") as trace:
                trace.writestr("trace.txt", f"input value: {secret}")
            redact_trace_zip(trace_path)
            with zipfile.ZipFile(trace_path) as trace:
                self.assertNotIn(secret, trace.read("trace.txt").decode("utf-8"))

    def test_pytest_html_test_data_masks_password_fields(self):
        secret = "report-only-password-5931"
        item = SimpleNamespace(
            callspec=SimpleNamespace(params={"data": {
                "TEST CASE": "TC01",
                "PASSWORD": secret,
            }}),
            user_properties=[],
            keywords=set(),
        )
        report_html = _build_test_data_html(item)
        self.assertNotIn(secret, report_html)
        self.assertIn("[REDACTED]", report_html)
