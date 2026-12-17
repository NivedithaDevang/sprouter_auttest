from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import SimpleTestCase
from django.urls import reverse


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
