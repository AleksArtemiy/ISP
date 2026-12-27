"""
Представления приложения accounts.

Модуль отвечает за:

    - авторизацию пользователя;
    - завершение пользовательской сессии;
    - безопасное определение стартовой страницы после входа;
    - просмотр и редактирование собственного профиля;
    - защищённую выдачу собственного аватара.

Проверки ролей выполняются через централизованный модуль
``apps.accounts.permissions`` и стабильное поле ``Role.code``.
"""

from pathlib import Path

from django.contrib import messages
from django.contrib.auth import (
    authenticate,
    login,
    logout,
)
from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from apps.audit.events import Action, Result, invalid_form, observation, save_form

from .forms import ProfileForm
from .permissions import (
    can_access_admin_panel,
    is_committee,
    is_director,
)
from .throttling import reserve_login_attempt, release_login_attempt


def get_redirect_url(user):
    """
    Определяет безопасную стартовую страницу после успешного входа.

    Правила:
        Django-superuser / ADMIN:
            прикладная административная панель.
        COMMITTEE:
            общий дашборд Комитета образования.
        DIRECTOR:
            дашборд собственного учреждения.
        Неизвестная роль или DIRECTOR без учреждения:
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

    Для отсутствующего email, неверного пароля и неактивной учётной записи
    не раскрывается отдельная причина ошибки. До проверки пароля применяется
    общий механизм LoginThrottle.
    """
    if request.user.is_authenticated:
        redirect_url = get_redirect_url(request.user)
        if redirect_url is not None:
            return redirect(redirect_url)

        logout(request)
        messages.error(
            request,
            (
                "Учётная запись настроена некорректно. "
                "Обратитесь к администратору системы."
            ),
        )
        return render(request, "accounts/login.html")

    if request.method == "POST":
        email = request.POST.get("email", "").strip()
        password = request.POST.get("password", "")

        if not email:
            observation(request, Action.LOGIN, result=Result.DENIED, details="Не указан адрес почты")
            messages.error(
                request,
                "Пожалуйста, введите email.",
            )
            return render(request, "accounts/login.html")

        if not password:
            observation(request, Action.LOGIN, result=Result.DENIED, details="Не указан пароль")
            messages.error(
                request,
                "Пожалуйста, введите пароль.",
            )
            return render(request, "accounts/login.html")

        attempt = reserve_login_attempt(
            request,
            email,
        )
        if attempt is None:
            observation(request, Action.LOGIN, result=Result.DENIED, details="Превышен лимит попыток")
            messages.error(
                request,
                "Слишком много попыток входа. Повторите через 15 минут.",
            )
            response = render(
                request,
                "accounts/login.html",
                status=429,
            )
            response["Retry-After"] = "900"
            return response

        user = authenticate(
            request,
            username=email,
            password=password,
        )

        if user is not None:
            release_login_attempt(attempt)

        if user is None:
            observation(request, Action.LOGIN, result=Result.DENIED, details="Вход отклонён")
            messages.error(
                request,
                "Неверный email или пароль.",
            )
            return render(request, "accounts/login.html")

        redirect_url = get_redirect_url(user)
        if redirect_url is None:
            observation(request, Action.LOGIN, result=Result.DENIED, details="Учётная запись не настроена")
            messages.error(
                request,
                (
                    "Учётная запись настроена некорректно. "
                    "Обратитесь к администратору системы."
                ),
            )
            return render(request, "accounts/login.html")

        login(
            request,
            user,
        )
        return redirect(redirect_url)

    return render(request, "accounts/login.html")


@login_required
@require_POST
def logout_view(request):
    """
    Завершает пользовательскую сессию.

    Logout оставлен POST-only, чтобы внешняя ссылка или GET-запрос не могли
    завершить сессию пользователя без его явного действия.
    """
    logout(request)
    return redirect("login")


@login_required
def profile_view(request):
    """
    Показывает и редактирует профиль текущего пользователя.

    Редактируются только безопасные пользовательские поля. Роль, учреждение,
    ``is_staff`` и ``is_superuser`` не входят в форму и не могут быть изменены
    подменой POST-параметров.
    """
    user = request.user
    old_avatar_name = user.avatar.name if user.avatar else ""
    old_avatar_storage = user.avatar.storage if user.avatar else None

    form = ProfileForm(
        request.POST or None,
        request.FILES or None,
        instance=user,
    )

    if request.method == "POST" and form.is_valid():
        try:
            updated_user = save_form(request, form, profile=True)
        except Exception:
            if user.avatar and user.avatar.name != old_avatar_name and user.avatar._committed:
                user.avatar.storage.delete(user.avatar.name)
            raise
        new_avatar_name = (
            updated_user.avatar.name
            if updated_user.avatar
            else ""
        )

        if (
            "avatar" in form.changed_data
            and old_avatar_storage is not None
            and old_avatar_name
            and old_avatar_name != new_avatar_name
        ):
            old_avatar_storage.delete(old_avatar_name)

        messages.success(
            request,
            "Профиль успешно обновлён.",
        )
        return redirect("accounts:profile")

    if request.method == "POST":
        invalid_form(request)
    return render(
        request,
        "accounts/profile.html",
        {
            "form": form,
        },
    )


@login_required
@require_GET
def avatar_view(request):
    """
    Выдаёт аватар только авторизованному владельцу профиля.

    Общий ``/media/`` остаётся закрытым, поскольку в MEDIA_ROOT также лежат
    приватные документы предписаний. Разрешены только расширения, которые
    создаёт ``ProfileForm`` после повторного кодирования изображения.
    """
    avatar = request.user.avatar
    if not avatar:
        raise Http404("Аватар не задан.")

    suffix = Path(avatar.name).suffix.lower()
    content_types = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
    }
    content_type = content_types.get(suffix)
    if content_type is None:
        raise Http404("Недопустимый формат аватара.")

    try:
        file_handle = avatar.storage.open(
            avatar.name,
            "rb",
        )
    except (FileNotFoundError, OSError, ValueError) as exc:
        raise Http404("Файл аватара не найден.") from exc

    response = FileResponse(
        file_handle,
        as_attachment=False,
        filename=f"avatar{suffix}",
        content_type=content_type,
    )
    response["Cache-Control"] = "private, max-age=300"
    response["X-Content-Type-Options"] = "nosniff"
    response["Cross-Origin-Resource-Policy"] = "same-origin"
    return response


@login_required
def settings_view(request):
    """
    Показывает информационную страницу настроек.

    Параметры, для которых ещё нет серверной реализации, явно помечаются
    в шаблоне как находящиеся в разработке и не имитируют сохранение.
    """
    return render(
        request,
        "accounts/settings.html",
        {
            "user": request.user,
        },
    )
