"""
URL configuration for config project.

Приватные файлы из MEDIA_ROOT не публикуются через Django даже при DEBUG.
Документы предписаний и аватары выдаются только специализированными
авторизованными представлениями.
"""

from django.contrib import admin
from django.urls import include, path

from apps.accounts.views import login_view, logout_view
from apps.audit.views import server_error
from apps.dashboard.views import committee_dashboard, institution_dashboard


handler500 = server_error

urlpatterns = [
    path("admin/", admin.site.urls),
    path("login/", login_view, name="login"),
    path("logout/", logout_view, name="logout"),
    path("", committee_dashboard, name="committee_dashboard"),
    path(
        "institution/<int:institution_id>/",
        institution_dashboard,
        name="institution_dashboard",
    ),
    path("prescriptions/", include("apps.prescriptions.urls")),
    path("accounts/", include("apps.accounts.urls")),
    path("admin-panel/", include("apps.admin_panel.urls")),
    path("dashboard/", include("apps.dashboard.urls")),
]
