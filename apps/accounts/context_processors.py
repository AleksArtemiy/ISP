"""
Context processors приложения accounts.

Модуль добавляет в контекст Django Templates:

    - человекочитаемую роль текущего пользователя;
    - признаки доступных разделов интерфейса;
    - ограниченный список предупреждений по срокам предписаний.

Права доступа не определяются шаблонами. Для выборки данных используются
централизованные функции из ``apps.accounts.permissions``.
"""

from django.db.models import Q, Subquery
from django.urls import reverse
from django.utils import timezone

from apps.prescriptions.deadlines import warning_end, working_days_between
from apps.prescriptions.models import Order

from .permissions import (
    can_access_admin_panel,
    can_access_all_institutions,
    has_admin_role,
    has_own_institution,
    is_committee,
    is_director,
)


def user_role(request):
    """
    Добавляет в контекст роль пользователя и безопасные UI-флаги.

    Значение ``user_role`` предназначено только для отображения.
    Серверные проверки доступа выполняются отдельными permission-функциями.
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
    Возвращает предупреждения о сроках доступных пользователю предписаний.

    Правила доступа берутся из централизованной RBAC-политики:

        - Django-superuser, ADMIN и COMMITTEE видят все учреждения;
        - DIRECTOR с назначенным учреждением видит только своё;
        - неизвестная роль и DIRECTOR без учреждения не получают данные.

    Для границы "скоро истекает" используется единый календарь проекта
    ``warning_end`` (10 рабочих дней), а не 10 календарных дней.

    В БД выполняется один запрос. Две подвыборки ограничивают результат
    максимум пятью просроченными и пятью ближайшими к сроку предписаниями,
    поэтому одна категория не вытесняет другую.
    """
    if not request.user.is_authenticated:
        return {"notifications": []}

    user = request.user

    if can_access_all_institutions(user):
        qs = Order.objects.all()
    elif has_own_institution(user):
        qs = Order.objects.filter(institution_id=user.institution_id)
    else:
        return {"notifications": []}

    today = timezone.localdate()
    soon = warning_end(today)
    active = qs.exclude(status="COMPLETED")

    overdue_ids = (
        active.filter(deadline_date__lt=today)
        .order_by("deadline_date")
        .values("pk")[:5]
    )
    expiring_ids = (
        active.filter(
            deadline_date__gte=today,
            deadline_date__lte=soon,
        )
        .order_by("deadline_date")
        .values("pk")[:5]
    )

    orders = list(
        active.filter(
            Q(pk__in=Subquery(overdue_ids))
            | Q(pk__in=Subquery(expiring_ids))
        ).order_by("deadline_date")
    )

    notif_list = []
    for order in orders:
        if order.deadline_date < today:
            days = (today - order.deadline_date).days
            notif_list.append(
                {
                    "icon": "⚠️",
                    "title": "Просрочено предписание",
                    "message": (
                        f"Предписание №{order.number} "
                        f"просрочено на {days} календ. дн."
                    ),
                    "created_at": order.deadline_date.strftime("%d.%m.%Y"),
                    "url": reverse(
                        "prescriptions:order_detail",
                        args=[order.pk],
                    ),
                    # Флаг используется только для визуального выделения
                    # текущего предупреждения. Состояние прочтения в БД
                    # в рамках этого PR не хранится.
                    "is_read": False,
                }
            )
            continue

        days_left = working_days_between(
            today,
            order.deadline_date,
        )
        notif_list.append(
            {
                "icon": "⏳",
                "title": "Скоро истекает срок",
                "message": (
                    f"Предписание №{order.number} "
                    f"истекает через {days_left} раб. дн."
                ),
                "created_at": order.deadline_date.strftime("%d.%m.%Y"),
                "url": reverse(
                    "prescriptions:order_detail",
                    args=[order.pk],
                ),
                "is_read": False,
            }
        )

    return {"notifications": notif_list}
