import logging
import re
from uuid import uuid4

from django.db import DatabaseError, transaction

from apps.accounts.models import Role, User
from apps.institutions.models import Institution
from apps.prescriptions.models import Order
from apps.prescriptions.private_files import download_name

from .models import AuditEvent

Action = AuditEvent.Action
Result = AuditEvent.Result
logger = logging.getLogger(__name__)

ROUTE_LABELS = {
    "admin_panel:audit_log": "Журнал действий",
    "admin_panel:admin_panel": "Панель администратора",
    "prescriptions:order_create": "Создание предписания",
    "prescriptions:order_update": "Редактирование предписания",
    "prescriptions:order_detail": "Карточка предписания",
    "prescriptions:complete_order": "Завершение предписания",
    "prescriptions:file_download": "Скачивание документа",
    "accounts:profile": "Профиль",
    "accounts:login": "Вход в систему",
    "login": "Вход в систему",
    "committee_dashboard": "Дашборд Комитета",
    "institution_dashboard": "Дашборд учреждения",
}


def request_subject(request):
    match = request.resolver_match
    if not match:
        return "Запрос к приложению"
    label = ROUTE_LABELS.get(match.view_name, match.view_name)
    if match.namespace == "admin_panel" and match.url_name and match.url_name.startswith("admin_"):
        label = "Панель администратора"
    if "pk" in match.kwargs:
        return f"{label} · ID {match.kwargs['pk']}"
    return label


def _label(value):
    return re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", str(value)).strip()


def actor_snapshot(user):
    if not user or not user.is_authenticated:
        return {"actor_name": "Гость"}
    if user.is_staff or user.is_superuser:
        return {"actor_name": "Системный администратор", "actor_role": "Django", "actor_id": user.pk}
    actor = {
        "actor_id": user.pk,
        "actor_name": _label(user.get_full_name()) or f"Пользователь № {user.pk}",
        "actor_role": user.role.get_code_display() if user.role_id else "",
    }
    if user.institution_id:
        actor.update(institution_id=user.institution_id, institution_name=_label(user.institution.short_name))
    return actor


def event(request, action, *, order=None, institution=None, subject="", details="", result=Result.SUCCESS):
    """Вызывать внутри транзакции изменения, после успешного сохранения."""
    data = {}
    if order is not None:
        data.update(order_id=order.pk, order_number=_label(order.number))
        institution = order.institution
    if institution is not None:
        data.update(institution_id=institution.pk, institution_name=_label(institution.short_name))
    if request.audit_actor is None:
        request.audit_actor = actor_snapshot(request.user)
    return AuditEvent.objects.create(
        request_id=request.request_id,
        action=action,
        result=result,
        subject=_label(subject),
        details=details,
        **(request.audit_actor | data),
    )


def observation(request, action, **kwargs):
    """При сбое БД сохраняем диагностический след в серверном журнале."""
    try:
        event(request, action, **kwargs)
    except DatabaseError as exc:
        logger.error("request_id=%s audit_write_failed action=%s error=%s",
                     request.request_id, action, type(exc).__name__)


def subject_for(obj):
    if isinstance(obj, User):
        if obj.is_staff or obj.is_superuser:
            return f"Системная учётная запись № {obj.pk}"
        return f"Пользователь № {obj.pk} · {obj.get_full_name()}"
    return f"{obj._meta.verbose_name} № {obj.pk} · {obj}"


def _form_changes(form, obj):
    changes = []
    for field in form.changed_data:
        if field == "password_confirm":
            continue
        label = form.fields[field].label
        if field == "role":
            previous = Role.objects.filter(pk=form.initial.get("role")).first()
            old = previous.get_code_display() if previous else "Без роли"
            new = obj.role.get_code_display() if obj.role_id else "Без роли"
            changes.append(f"Роль — {old} → {new}")
        elif field == "is_active":
            changes.append("Доступ включён" if obj.is_active else "Доступ отключён")
        elif field == "institution":
            previous = Institution.objects.filter(pk=form.initial.get("institution")).first()
            old = _label(previous) if previous else "Не назначено"
            new = _label(obj.institution) if obj.institution_id else "Не назначено"
            changes.append(f"Учреждение — {old} → {new}")
        elif field == "password":
            changes.append("Пароль изменён")
        else:
            changes.append(label)
    return ", ".join(changes)


@transaction.atomic
def save_form(request, form, *, profile=False):
    creating = form.instance.pk is None
    obj = form.save()
    if isinstance(obj, User):
        action = Action.USER_CREATE if creating else Action.USER_EDIT
        if profile:
            action = Action.PROFILE
        institution = obj.institution
    else:
        action = Action.REFERENCE_CREATE if creating else Action.REFERENCE_EDIT
        institution = obj if isinstance(obj, Institution) else None
    if creating:
        details = f"Роль — {obj.role.get_code_display()}" if isinstance(obj, User) and obj.role_id else ""
    elif form.changed_data:
        details = _form_changes(form, obj)
    else:
        return obj
    event(request, action, subject=subject_for(obj), institution=institution, details=details)
    return obj


def invalid_form(request, *, order=None):
    observation(request, Action.REQUEST, result=Result.DENIED, order=order,
                subject=request_subject(request), details="Форма не прошла проверку")


def order_snapshot(order):
    return {
        "Номер": _label(order.number),
        "Учреждение": f"{_label(order.institution.short_name)} (ID {order.institution_id})",
        "Надзорный орган": f"{_label(order.authority.name)} (ID {order.authority_id})",
        "Дата выдачи": order.issue_date.strftime("%d.%m.%Y"),
        "Срок исполнения": order.deadline_date.strftime("%d.%m.%Y"),
        "Статус": order.get_status_display(),
    }


def status_change(previous, order):
    return f"Статус — {previous} → {order.get_status_display()}"


def order_change(request, order, before, previous_violations):
    after = order_snapshot(order)
    changes = [
        f"{field} — {value} → {after[field]}"
        for field, value in before.items() if field != "Статус" and value != after[field]
    ]
    current = set(order.order_violations.values_list("violation_id", flat=True))
    if current != previous_violations:
        changes.append(
            f"Нарушения — добавлено {len(current - previous_violations)}, "
            f"исключено {len(previous_violations - current)}"
        )
    if before["Статус"] != after["Статус"]:
        event(request, Action.ORDER_STATUS, order=order, details=status_change(before["Статус"], order))
    if changes:
        event(request, Action.ORDER_EDIT, order=order, details="\n".join(changes))


def file_event(request, action, file):
    name = download_name(file.original_filename)
    return event(request, action, order=file.order, subject=f"Файл № {file.pk} · {name}")


def automatic_status_changes(orders, status):
    request_id = uuid4()
    new_status = dict(Order.STATUS_CHOICES)[status]
    AuditEvent.objects.bulk_create([
        AuditEvent(
            request_id=request_id, actor_name="Система", action=Action.ORDER_STATUS,
            order_id=order.pk, order_number=_label(order.number),
            institution_id=order.institution_id, institution_name=_label(order.institution.short_name),
            details=f"Статус — {order.get_status_display()} → {new_status}",
        )
        for order in orders
    ])
    transaction.on_commit(lambda: logger.info(
        "request_id=%s task=update_order_statuses status=%s changed=%d", request_id, status, len(orders)
    ))
