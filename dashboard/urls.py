from django.urls import path
from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("run-tests/", views.run_tests, name="run_tests"),
    path("run-login-tests/", views.run_tests, name="run_login_tests"),
    path("run-status/", views.run_status, name="run_status"),
    path("stop-run/", views.stop_run, name="stop_run"),
    path("results.csv", views.export_results_csv, name="export_results_csv"),
    path(
        "reports/<str:execution_id>/rerun-failed/",
        views.rerun_failed_tests,
        name="rerun_failed_tests",
    ),
    path(
        "reports/<str:execution_id>/pdf/",
        views.view_pdf_report,
        name="view_pdf_report",
    ),
    path(
        "reports/<str:execution_id>/trace/",
        views.view_trace,
        name="view_trace",
    ),
    path(
        "reports/<str:execution_id>/",
        views.view_html_report,
        name="view_html_report",
    ),
    path(
        "reports/<str:execution_id>/screenshots/",
        views.view_screenshots,
        name="view_screenshots",
    ),
    path(
        "reports/<str:execution_id>/screenshots/<str:filename>/",
        views.view_screenshot,
        name="view_screenshot",
    ),
    path(
        "reports/<str:execution_id>/delete/",
        views.delete_test_run,
        name="delete_test_run",
    ),
]