from django.urls import path
from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),

    path(
        "run-login-tests/",
        views.run_login_tests,
        name="run_login_tests"
    ),
    
    path(
        "reports/<str:execution_id>/pdf/", 
        views.view_pdf_report, 
        name="view_pdf_report"),

    path(
        "reports/<str:execution_id>/",
        views.view_html_report,
        name="view_html_report"
    ),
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
    path(
        "reports/<str:execution_id>/delete/",
        views.delete_test_run,
        name="delete_test_run"
    ),
]