"""
Представления приложения accounts.

Модуль отвечает за:

    - авторизацию пользователя;
    - завершение пользовательской сессии;
    - определение стартовой страницы после входа;
    - просмотр и редактирование профиля пользователя.
"""

from django.contrib import messages
from django.contrib.auth import (
    authenticate,
    login,
    logout,
)
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST
from .permissions import can_access_admin_panel
from .throttling import reserve_login_attempt, release_login_attempt

from .permissions import (
    is_committee,
    is_director,
    is_django_admin,
)


def get_redirect_url(user):
    """
    Определяет безопасную стартовую страницу пользователя
    после успешной авторизации.

    Правила:
        Django-superuser / ADMIN:
            административная панель.
        COMMITTEE:
            общий дашборд Комитета образования.
        DIRECTOR:
            дашборд собственного учреждения.
        Неизвестная роль или директор без учреждения:
            None (отказ).

    Используется стратегия deny by default.
    """
    if not getattr(user, "is_authenticated", False):
        return None

    if can_access_admin_panel(user):
        return reverse("admin_panel:admin_panel")

    if is_committee(user):
        return reverse("committee_dashboard")

    if is_director(user):
        if user.institution_id is None:
            return None
        return reverse(
            "institution_dashboard",
            kwargs={"institution_id": user.institution_id},
        )

    return None


def login_view(request):
    """
    Выполняет авторизацию пользователя по email и паролю.
    """
    if request.user.is_authenticated:
        redirect_url = get_redirect_url(request.user)
        if redirect_url is not None:
            return redirect(redirect_url)

        logout(request)
        messages.error(
            request,
            "Учётная запись настроена некорректно. Обратитесь к администратору системы.",
        )
        return render(request, "accounts/login.html")

    if request.method == "POST":
        email = request.POST.get("email", "").strip()
        password = request.POST.get("password", "")

        if not email:
            messages.error(request, "Пожалуйста, введите email.")
            return render(request, "accounts/login.html")

        if not password:
            messages.error(request, "Пожалуйста, введите пароль.")
            return render(request, "accounts/login.html")

        attempt = reserve_login_attempt(request, email)
        if attempt is None:
            messages.error(request, "Слишком много попыток входа. Повторите через 15 минут.")
            response = render(request, "accounts/login.html", status=429)
            response["Retry-After"] = "900"
            return response

        user = authenticate(request, username=email, password=password)

        if user is not None:
            release_login_attempt(attempt)

        if user is None:
            messages.error(request, "Неверный email или пароль.")
            return render(request, "accounts/login.html")

        redirect_url = get_redirect_url(user)

        if redirect_url is None:
            messages.error(
                request,
                "Учётная запись настроена некорректно. Обратитесь к администратору системы.",
            )
            return render(request, "accounts/login.html")

        login(request, user)
        return redirect(redirect_url)

    return render(request, "accounts/login.html")


@login_required
@require_POST
def logout_view(request):
    """
    Завершает пользовательскую сессию и перенаправляет
    пользователя на страницу входа.
    """
    logout(request)
    return redirect("login")


@login_required
def profile_view(request):
    """
    Отображает и сохраняет профиль пользователя.
    """
    user = request.user

    if request.method == "POST":
        user.email = request.POST.get("email", user.email).strip()
        user.first_name = request.POST.get("first_name", user.first_name).strip()
        user.last_name = request.POST.get("last_name", user.last_name).strip()
        user.patronymic = request.POST.get("patronymic", user.patronymic or "").strip()
        user.phone = request.POST.get("phone", user.phone or "").strip()

        if request.FILES.get("avatar"):
            user.avatar = request.FILES["avatar"]

        user.save()
        messages.success(request, "Профиль успешно обновлён.")
        return redirect("accounts:profile")

    return render(request, "accounts/profile.html", {"user": user})


@login_required
def settings_view(request):
    return render(request, "accounts/settings.html", {"user": request.user})