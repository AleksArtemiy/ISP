"""
Context processors приложения accounts.

Модуль добавляет информацию о текущей роли пользователя
и уведомлениях в контекст Django Templates.
"""

from datetime import timedelta
from datetime import timedelta
from apps.prescriptions.models import Order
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
    Контекстный процессор уведомлений.

    Выполняет ОДИН запрос к БД (только если есть подходящие предписания),
    чтобы не ломать тесты ограничения количества запросов.
    """
    if not request.user.is_authenticated:
        return {"notifications": []}

    user = request.user
    role_code = getattr(getattr(user, "role", None), "code", None)

    # Если у пользователя нет доступа ни к каким предписаниям — не делаем запрос
    if not (getattr(user, "is_superuser", False) or role_code == "COMMITTEE" or getattr(user, "institution_id", None)):
        return {"notifications": []}

    today = timezone.now().date()
    soon = today + timedelta(days=10)

    if getattr(user, "is_superuser", False) or role_code == "COMMITTEE":
        qs = Order.objects.all()
    else:
        qs = Order.objects.filter(institution_id=user.institution_id)

    # Один запрос: берём только те, что истекают в ближайшие 10 дней или уже просрочены
    orders = list(
        qs.filter(deadline_date__lte=soon)
        .exclude(status="COMPLETED")
        .order_by("deadline_date")[:10]
    )

    if not orders:
        return {"notifications": []}

    notif_list = []
    for order in orders:
        if order.deadline_date < today:
            days = (today - order.deadline_date).days
            notif_list.append({
                "icon": "⚠️",
                "title": "Просрочено предписание",
                "message": f"Предписание №{order.number} просрочено на {days} дн.",
                "created_at": order.deadline_date.strftime("%d.%m.%Y"),
                "url": f"/prescriptions/{order.id}/",
                "is_read": False,
            })
        else:
            days_left = (order.deadline_date - today).days
            notif_list.append({
                "icon": "⏳",
                "title": "Скоро истекает срок",
                "message": f"Предписание №{order.number} истекает через {days_left} дн.",
                "created_at": order.deadline_date.strftime("%d.%m.%Y"),
                "url": f"/prescriptions/{order.id}/",
                "is_read": False,
            })

    return {"notifications": notif_list}