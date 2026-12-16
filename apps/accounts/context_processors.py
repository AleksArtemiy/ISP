"""
Context processors приложения accounts.

Модуль добавляет информацию о текущей роли пользователя
и уведомлениях в контекст Django Templates.
"""

from datetime import timedelta

from django.utils import timezone

from .permissions import (
    can_access_admin_panel,
    can_access_all_institutions,
    has_admin_role,
    is_committee,
    is_director,
)


def user_role(request):
    """
    Добавляет в контекст переменную user_role для отображения
    роли текущего пользователя в интерфейсе.
    """
    if not request.user.is_authenticated:
        return {
            "user_role": None,
        }

    if request.user.is_superuser or has_admin_role(request.user):
        role = "Администратор"

    elif is_committee(request.user):
        role = "Комитет образования"

    elif is_director(request.user):
        role = "Директор"

    else:
        role = "Пользователь"

    return {
        "user_role": role,
        "can_manage_system": can_access_admin_panel(request.user),
        "can_view_all_institutions": can_access_all_institutions(request.user),
    }


def notifications(request):
    """
    Добавляет в контекст список уведомлений:
        - просроченные предписания;
        - предписания, срок которых истекает в ближайшие 10 дней.
    """
    if not request.user.is_authenticated:
        return {"notifications": []}

    from apps.prescriptions.models import Order

    today = timezone.now().date()
    soon = today + timedelta(days=10)

    user = request.user
    if getattr(user, "is_superuser", False) or (
        getattr(user, "role", None) and user.role.code == "COMMITTEE"
    ):
        qs = Order.objects.all()
    elif getattr(user, "institution_id", None):
        qs = Order.objects.filter(institution_id=user.institution_id)
    else:
        qs = Order.objects.none()

    overdue = (
        qs.filter(deadline_date__lt=today)
        .exclude(status="COMPLETED")
        .order_by("deadline_date")[:5]
    )
    expiring = (
        qs.filter(deadline_date__gte=today, deadline_date__lte=soon)
        .exclude(status="COMPLETED")
        .order_by("deadline_date")[:5]
    )

    notif_list = []

    for order in overdue:
        days = (today - order.deadline_date).days
        notif_list.append(
            {
                "icon": "⚠️",
                "title": "Просрочено предписание",
                "message": f"Предписание №{order.number} просрочено на {days} дн.",
                "created_at": order.deadline_date.strftime("%d.%m.%Y"),
                "url": f"/prescriptions/{order.id}/",
                "is_read": False,
            }
        )

    for order in expiring:
        days_left = (order.deadline_date - today).days
        notif_list.append(
            {
                "icon": "⏳",
                "title": "Скоро истекает срок",
                "message": f"Предписание №{order.number} истекает через {days_left} дн.",
                "created_at": order.deadline_date.strftime("%d.%m.%Y"),
                "url": f"/prescriptions/{order.id}/",
                "is_read": False,
            }
        )

    return {"notifications": notif_list}