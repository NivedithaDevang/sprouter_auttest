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
        "reports/<str:execution_id>/",
        views.view_html_report,
        name="view_html_report"
    ),
]