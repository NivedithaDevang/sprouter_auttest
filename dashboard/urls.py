
from django.urls import path
from . import views


urlpatterns = [

    # ==================================================
    # DASHBOARD
    # ==================================================

    path(
        "",
        views.dashboard,
        name="dashboard"
    ),


    # ==================================================
    # DYNAMIC TEST CASE API
    # ==================================================

    path(
        "test-cases/<str:suite>/",
        views.test_cases,
        name="test_cases"
    ),


    # ==================================================
    # RUN INDIVIDUAL TEST MODULES
    # ==================================================

    path(
        "run-login-tests/",
        views.run_login_tests,
        name="run_login_tests"
    ),

    path(
        "run-signup-tests/",
        views.run_signup_tests,
        name="run_signup_tests"
    ),

    path(
        "run-reset-password-tests/",
        views.run_reset_password_tests,
        name="run_reset_password_tests"
    ),


    # ==================================================
    # RUN ALL TEST SUITES
    # ==================================================

    path(
        "run-all-suites/",
        views.run_all_suites,
        name="run_all_suites"
    ),


    # ==================================================
    # EXECUTION STATUS
    # ==================================================

    path(
        "execution-status/<str:execution_id>/",
        views.execution_status,
        name="execution_status"
    ),

    path(
        "execution-lock-status/",
        views.execution_lock_status,
        name="execution_lock_status"
    ),

    path(
        "execution/<str:execution_id>/heartbeat/",
        views.execution_heartbeat,
        name="execution_heartbeat"
    ),

    path(
        "execution/<str:execution_id>/stop/",
        views.stop_execution,
        name="stop_execution"
    ),


    # ==================================================
    # TEST REPORTS
    # ==================================================

    path(
        "reports/<str:execution_id>/",
        views.view_html_report,
        name="view_html_report"
    ),

    path(
        "reports/<str:execution_id>/pdf/",
        views.view_pdf_report,
        name="view_pdf_report"
    ),

    path(
        "reports/<str:execution_id>/trace/",
        views.view_trace,
        name="view_trace"
    ),


    # ==================================================
    # SCREENSHOTS
    # ==================================================

    path(
        "reports/<str:execution_id>/screenshots/",
        views.view_screenshots,
        name="view_screenshots"
    ),

    path(
        "reports/<str:execution_id>/screenshots/<str:filename>/",
        views.view_screenshot,
        name="view_screenshot"
    ),


    # ==================================================
    # DELETE TEST EXECUTION
    # ==================================================

    path(
        "reports/<str:execution_id>/delete/",
        views.delete_test_run,
        name="delete_test_run"
    ),
    path(
        "archive/<str:execution_id>/restore/",
        views.restore_archived_report,
        name="restore_archived_report"
    ),
    path(
        "archive/<str:execution_id>/delete/",
        views.delete_archived_report,
        name="delete_archived_report"
    ),


    # ==================================================
    # CSV DOWNLOADS
    # ==================================================

    path(
        "download-csv/login/",
        views.download_login_csv,
        name="download_login_csv"
    ),

    path(
        "download-csv/signup/",
        views.download_signup_csv,
        name="download_signup_csv"
    ),

    path(
        "download-csv/reset/",
        views.download_reset_csv,
        name="download_reset_csv"
    ),

    path(
        "download-csv/all/",
        views.download_all_csv,
        name="download_all_csv"
    ),

]
