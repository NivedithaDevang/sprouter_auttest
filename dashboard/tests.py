import json
import os
import re
import signal
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
import zipfile
from django.test import SimpleTestCase
from django.urls import reverse

from automation import conftest as automation_conftest
from dashboard import views as dashboard_views
from dashboard.views import _get_browser_config, _get_test_cases


class DeleteTestRunTests(SimpleTestCase):
    def test_post_deletes_execution_folder_and_all_artifacts(self):
        with TemporaryDirectory() as temp_dir:
            reports_root = Path(temp_dir) / "reports"
            run_dir = reports_root / "20261217_150209_123456"
            (run_dir / "html").mkdir(parents=True)
            (run_dir / "screenshots").mkdir()
            (run_dir / "html" / "report.html").write_text("report")
            (run_dir / "screenshots" / "test.png").write_bytes(b"image")

            with patch("dashboard.views.REPORTS_ROOT", reports_root):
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


class BrowserSelectionTests(SimpleTestCase):
    def test_browser_options_choose_the_correct_playwright_engine_and_channel(self):
        expected = {
            "chrome": ["--browser=chromium", "--browser-channel=chrome"],
            "edge": ["--browser=chromium", "--browser-channel=msedge"],
        }

        for browser, arguments in expected.items():
            with self.subTest(browser=browser):
                request = SimpleNamespace(POST={"browser": browser})
                self.assertEqual(_get_browser_config(request)["args"], arguments)

    def test_case_collection_uses_the_selected_edge_channel(self):
        output = (
            "automation/tests/test_login.py::test_login[chromium-TC01]\n"
            "1 test collected\n"
        )
        with patch(
            "dashboard.views.subprocess.run",
            return_value=SimpleNamespace(
                returncode=0,
                stdout=output,
                stderr="",
            ),
        ) as run:
            cases = _get_test_cases("login", "edge")

        command = run.call_args.args[0]
        self.assertIn("--browser=chromium", command)
        self.assertIn("--browser-channel=msedge", command)
        self.assertEqual(
            cases[0]["nodeid"],
            "automation/tests/test_login.py::test_login[chromium-TC01]",
        )

    def test_running_selected_edge_case_uses_edge_channel(self):
        chromium_node_id = (
            "automation/tests/test_login.py::test_login[chromium-TC01]"
        )
        report_paths = {
            "report_dir": Path("/tmp/edge-run"),
            "html_report": Path("/tmp/edge-run/html/report.html"),
        }
        lock_file = object()

        with (
            patch(
                "dashboard.views._get_test_cases",
                return_value=[{"nodeid": chromium_node_id, "label": "TC01"}],
            ),
            patch("dashboard.views._acquire_execution_lock", return_value=lock_file),
            patch("dashboard.views.create_report_directory", return_value=report_paths),
            patch("dashboard.views._start_test_execution") as start_execution,
        ):
            response = self.client.post(reverse("run_login_tests"), {
                "browser": "edge",
                "run_mode": "single",
                "nodeids": [
                    "automation/tests/test_login.py::test_login[chromium-TC01]"
                ],
            })

        self.assertEqual(response.status_code, 302)
        command = start_execution.call_args.args[2]
        self.assertIn(chromium_node_id, command)
        self.assertIn("--browser=chromium", command)
        self.assertIn("--browser-channel=msedge", command)
        self.assertNotIn("--browser-channel=chrome", command)


class SuiteExecutionButtonTests(SimpleTestCase):
    suite_routes = (
        ("run_login_tests", "login", "automation/tests/test_login.py"),
        ("run_signup_tests", "signup", "automation/tests/test_signup.py"),
        (
            "run_reset_password_tests",
            "reset",
            "automation/tests/test_reset_password.py",
        ),
    )

    def _mock_runner(self):
        report_dir = Path("/tmp/dashboard-suite-run")
        report_paths = {
            "report_dir": report_dir,
            "html_report": report_dir / "html" / "report.html",
            "pdf_report": report_dir / "pdf" / "report.pdf",
        }
        return (
            patch("dashboard.views._acquire_execution_lock", return_value=object()),
            patch("dashboard.views.create_report_directory", return_value=report_paths),
            patch("dashboard.views._start_test_execution"),
        )

    def test_dashboard_exposes_working_forms_for_all_four_buttons(self):
        response = self.client.get(reverse("dashboard"))

        self.assertEqual(response.status_code, 200)
        for route_name, _, _ in self.suite_routes:
            self.assertContains(
                response,
                f'action="{reverse(route_name)}"',
            )
        self.assertContains(response, f'action="{reverse("run_all_suites")}"')

    def test_signup_and_reset_buttons_start_their_suite(self):
        for route_name, suite_key, test_file in self.suite_routes:
            with self.subTest(suite=suite_key):
                lock, report_directory, start_execution = self._mock_runner()
                with lock, report_directory, start_execution as start_mock:
                    response = self.client.post(
                        reverse(route_name),
                        {"run_mode": "all", "browser": "chrome"},
                    )

                self.assertRedirects(response, reverse("dashboard"))
                command = start_mock.call_args.args[2]
                self.assertIn(test_file, command)

    def test_run_all_button_starts_every_configured_suite(self):
        lock, report_directory, start_execution = self._mock_runner()
        with lock, report_directory, start_execution as start_mock:
            response = self.client.post(
                reverse("run_all_suites"),
                {"browser": "chrome"},
            )

        self.assertRedirects(response, reverse("dashboard"))
        command = start_mock.call_args.args[2]
        for _, _, test_file in self.suite_routes:
            self.assertIn(test_file, command)
        self.assertEqual(start_mock.call_args.args[3], "All Suites")


class StopExecutionTests(SimpleTestCase):
    def test_stop_button_appears_for_a_running_report(self):
        with TemporaryDirectory() as temp_dir:
            reports_root = Path(temp_dir)
            report_dir = reports_root / "run-active"
            report_dir.mkdir()
            (report_dir / "status.json").write_text(
                '{"status": "running"}',
                encoding="utf-8",
            )

            with (
                patch("dashboard.views.REPORTS_ROOT", reports_root),
                patch("dashboard.views.ARCHIVE_ROOT", reports_root / "archive"),
                patch("dashboard.views._is_execution_running", return_value=True),
            ):
                response = self.client.get(reverse("dashboard"))

            self.assertContains(response, "STOP RUNNING")
            self.assertContains(
                response,
                f'action="{reverse("stop_execution", args=["run-active"])}"',
            )

    def test_stop_endpoint_signals_process_group_and_records_stopped_status(self):
        with TemporaryDirectory() as temp_dir:
            reports_root = Path(temp_dir)
            execution_id = "run-active"
            report_dir = reports_root / execution_id
            report_dir.mkdir()
            status_path = report_dir / "status.json"
            status_path.write_text(
                '{"status": "running"}',
                encoding="utf-8",
            )
            process = SimpleNamespace(
                pid=4321,
                poll=lambda: None,
                wait=lambda: -signal.SIGTERM,
            )

            with (
                patch("dashboard.views.REPORTS_ROOT", reports_root),
                patch.object(
                    dashboard_views,
                    "_EXECUTION_PROCESSES",
                    {execution_id: process},
                ),
                patch.object(
                    dashboard_views,
                    "_STOP_REQUESTED_EXECUTIONS",
                    set(),
                ) as stop_requested,
                patch("dashboard.views.os.killpg") as killpg,
                patch("dashboard.views._release_execution_lock"),
            ):
                response = self.client.post(
                    reverse("stop_execution", args=[execution_id])
                )

                self.assertRedirects(response, reverse("dashboard"))
                killpg.assert_called_once_with(4321, signal.SIGTERM)
                self.assertIn(execution_id, stop_requested)
                self.assertEqual(
                    json.loads(status_path.read_text(encoding="utf-8"))["status"],
                    "stopping",
                )

                dashboard_views._monitor_process(
                    process,
                    report_dir,
                    "Login Tests",
                    None,
                )

                self.assertEqual(
                    json.loads(status_path.read_text(encoding="utf-8"))["status"],
                    "stopped",
                )


class PytestHtmlSummaryTests(SimpleTestCase):
    def test_summary_hook_inserts_renderable_html_instead_of_an_extra_object(self):
        prefix = []
        reporter = SimpleNamespace(stats={
            "passed": [object()],
            "failed": [],
            "skipped": [],
            "error": [],
        })

        with (
            patch.object(automation_conftest, "TERMINAL_REPORTER", reporter),
            patch.object(automation_conftest, "EXECUTION_START_TIME", None),
            patch.object(automation_conftest, "BROWSER_NAME", "Google Chrome"),
            patch.object(
                automation_conftest,
                "EXECUTION_START_MONOTONIC",
                time.perf_counter(),
            ),
        ):
            automation_conftest.pytest_html_results_summary(prefix, [], [])

        self.assertEqual(len(prefix), 1)
        self.assertIsInstance(prefix[0], str)
        self.assertIn("<h2", prefix[0])
        self.assertIn("Test Execution Summary", prefix[0])
        self.assertNotIn("'format_type': 'html'", prefix[0])
        self.assertRegex(prefix[0], r"<th[^>]*>Browser</th>")
        self.assertIn(">Google Chrome</td>", prefix[0])
        self.assertNotRegex(prefix[0], r"<th[^>]*>Environment</th>")

        timestamp_format = (
            r"\d{2} [A-Z][a-z]{2} \d{4}, "
            r"\d{2}:\d{2}:\d{2} (?:AM|PM) UTC"
        )
        for label in ("Test Executed At", "Report Generated At"):
            match = re.search(
                rf"<th[^>]*>{label}</th>\s*"
                rf"<td[^>]*>({timestamp_format})</td>",
                prefix[0],
            )
            self.assertIsNotNone(match, f"{label} format did not match")

    def test_metadata_hook_removes_report_environment_fields(self):
        metadata = {
            "Environment": "Local",
            "Browser": "Google Chrome",
            "Execution Mode": "Headed",
            "Timezone": "UTC",
            "Python": "3.14",
        }

        automation_conftest.pytest_metadata(metadata)

        self.assertEqual(metadata, {"Python": "3.14"})


class ReportRetentionTests(SimpleTestCase):
    def _patch_report_roots(self, reports_root):
        return (
            patch("dashboard.views.REPORTS_ROOT", reports_root),
            patch("dashboard.views.ARCHIVE_ROOT", reports_root / "archive"),
            patch("dashboard.views._is_execution_running", return_value=False),
        )

    def _create_run(self, reports_root, execution_id, age_days):
        report_dir = reports_root / execution_id
        html_path = report_dir / "html" / "report.html"
        pdf_path = report_dir / "pdf" / "report.pdf"
        html_path.parent.mkdir(parents=True)
        pdf_path.parent.mkdir(parents=True)
        html_path.write_text("<html>report</html>", encoding="utf-8")
        pdf_path.write_bytes(b"%PDF-1.4 test")

        old_timestamp = time.time() - age_days * 24 * 60 * 60
        os.utime(html_path, (old_timestamp, old_timestamp))
        os.utime(pdf_path, (old_timestamp, old_timestamp))
        (report_dir / "suite_name.txt").write_text("Login Tests", encoding="utf-8")
        return html_path, pdf_path

    def test_dashboard_archives_old_html_and_pdf_and_lists_them_in_bin(self):
        with TemporaryDirectory() as temp_dir:
            reports_root = Path(temp_dir) / "reports"
            html_path, pdf_path = self._create_run(
                reports_root,
                "run-old",
                age_days=31,
            )
            archive_html = reports_root / "archive" / "html" / "run-old" / "report.html"
            archive_pdf = reports_root / "archive" / "pdf" / "run-old" / "report.pdf"
            patches = self._patch_report_roots(reports_root)

            with patches[0], patches[1], patches[2]:
                response = self.client.get(reverse("dashboard"), {"tab": "bin"})

            self.assertEqual(response.status_code, 200)
            self.assertFalse(html_path.exists())
            self.assertFalse(pdf_path.exists())
            self.assertTrue(archive_html.is_file())
            self.assertTrue(archive_pdf.is_file())
            self.assertEqual(response.context["total_reports"], 1)
            self.assertTrue(response.context["is_archive_tab"])
            self.assertContains(response, "Restore")
            self.assertContains(response, "Delete Forever")

    def test_recent_report_remains_active(self):
        with TemporaryDirectory() as temp_dir:
            reports_root = Path(temp_dir) / "reports"
            html_path, pdf_path = self._create_run(
                reports_root,
                "run-recent",
                age_days=29,
            )
            patches = self._patch_report_roots(reports_root)
            with patches[0], patches[1], patches[2]:
                response = self.client.get(reverse("dashboard"))

            self.assertEqual(response.context["total_reports"], 1)
            self.assertFalse(response.context["is_archive_tab"])
            self.assertTrue(html_path.is_file())
            self.assertTrue(pdf_path.is_file())

    def test_run_is_not_archived_until_all_report_files_are_30_days_old(self):
        with TemporaryDirectory() as temp_dir:
            reports_root = Path(temp_dir) / "reports"
            html_path, pdf_path = self._create_run(
                reports_root,
                "run-mixed-age",
                age_days=31,
            )
            recent_timestamp = time.time() - 2 * 24 * 60 * 60
            os.utime(pdf_path, (recent_timestamp, recent_timestamp))
            patches = self._patch_report_roots(reports_root)

            with patches[0], patches[1], patches[2]:
                response = self.client.get(reverse("dashboard"))

            self.assertEqual(response.context["total_reports"], 1)
            self.assertTrue(html_path.is_file())
            self.assertTrue(pdf_path.is_file())
            self.assertFalse(
                (reports_root / "archive" / "html" / "run-mixed-age").exists()
            )

    def test_running_execution_is_not_archived(self):
        with TemporaryDirectory() as temp_dir:
            reports_root = Path(temp_dir) / "reports"
            html_path, pdf_path = self._create_run(
                reports_root,
                "run-active",
                age_days=31,
            )
            (reports_root / "run-active" / "status.json").write_text(
                '{"status": "running"}',
                encoding="utf-8",
            )
            patches = self._patch_report_roots(reports_root)

            with patches[0], patches[1], patches[2]:
                response = self.client.get(reverse("dashboard"))

            self.assertEqual(response.context["total_reports"], 1)
            self.assertTrue(html_path.is_file())
            self.assertTrue(pdf_path.is_file())
            self.assertFalse(
                (reports_root / "archive" / "html" / "run-active").exists()
            )

    def test_archived_pdf_report_is_available_from_the_dashboard_link(self):
        with TemporaryDirectory() as temp_dir:
            reports_root = Path(temp_dir) / "reports"
            (reports_root / "run-archived").mkdir(parents=True)
            pdf_path = (
                reports_root / "archive" / "pdf" / "run-archived" / "report.pdf"
            )
            pdf_path.parent.mkdir(parents=True)
            pdf_path.write_bytes(b"%PDF-1.4 archived")
            patches = self._patch_report_roots(reports_root)

            with patches[0], patches[1], patches[2]:
                response = self.client.get(
                    reverse("view_pdf_report", args=["run-archived"])
                )

            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                b"".join(response.streaming_content),
                b"%PDF-1.4 archived",
            )

    def test_restore_moves_archived_files_back_and_resets_their_age(self):
        with TemporaryDirectory() as temp_dir:
            reports_root = Path(temp_dir) / "reports"
            report_dir = reports_root / "run-restore"
            html_path = reports_root / "archive" / "html" / "run-restore" / "report.html"
            pdf_path = reports_root / "archive" / "pdf" / "run-restore" / "report.pdf"
            html_path.parent.mkdir(parents=True)
            pdf_path.parent.mkdir(parents=True)
            html_path.write_text("html", encoding="utf-8")
            pdf_path.write_bytes(b"pdf")
            old_timestamp = time.time() - 40 * 24 * 60 * 60
            os.utime(html_path, (old_timestamp, old_timestamp))
            os.utime(pdf_path, (old_timestamp, old_timestamp))
            patches = self._patch_report_roots(reports_root)

            with patches[0], patches[1], patches[2]:
                response = self.client.post(
                    reverse("restore_archived_report", args=["run-restore"])
                )

            restored_html = report_dir / "html" / "report.html"
            restored_pdf = report_dir / "pdf" / "report.pdf"
            self.assertRedirects(response, reverse("dashboard"))
            self.assertTrue(restored_html.is_file())
            self.assertTrue(restored_pdf.is_file())
            self.assertGreater(restored_html.stat().st_mtime, old_timestamp)
            self.assertFalse(html_path.exists())
            self.assertFalse(pdf_path.exists())

    def test_delete_forever_removes_archive_files_and_run_directory(self):
        with TemporaryDirectory() as temp_dir:
            reports_root = Path(temp_dir) / "reports"
            report_dir = reports_root / "run-delete"
            (report_dir / "screenshots").mkdir(parents=True)
            (report_dir / "screenshots" / "shot.png").write_bytes(b"image")
            archived_html = (
                reports_root / "archive" / "html" / "run-delete" / "report.html"
            )
            archived_html.parent.mkdir(parents=True)
            archived_html.write_text("html", encoding="utf-8")
            patches = self._patch_report_roots(reports_root)

            with patches[0], patches[1], patches[2]:
                response = self.client.post(
                    reverse("delete_archived_report", args=["run-delete"])
                )

            self.assertRedirects(response, f"{reverse('dashboard')}?tab=bin")
            self.assertFalse(report_dir.exists())
            self.assertFalse(archived_html.exists())

    def test_active_and_archive_tabs_paginate_independently(self):
        with TemporaryDirectory() as temp_dir:
            reports_root = Path(temp_dir) / "reports"
            for index in range(6):
                self._create_run(
                    reports_root,
                    f"active-{index}",
                    age_days=1,
                )
                archived_html = (
                    reports_root / "archive" / "html" / f"archived-{index}" / "report.html"
                )
                archived_html.parent.mkdir(parents=True)
                archived_html.write_text("archive", encoding="utf-8")
            patches = self._patch_report_roots(reports_root)

            with patches[0], patches[1], patches[2]:
                active_response = self.client.get(
                    reverse("dashboard"),
                    {"tab": "active", "page": 2},
                )
                archive_response = self.client.get(
                    reverse("dashboard"),
                    {"tab": "bin", "page": 2},
                )

            self.assertEqual(active_response.context["total_reports"], 6)
            self.assertEqual(archive_response.context["total_reports"], 6)
            self.assertEqual(len(active_response.context["reports"].object_list), 1)
            self.assertEqual(len(archive_response.context["reports"].object_list), 1)
            self.assertTrue(archive_response.context["is_archive_tab"])