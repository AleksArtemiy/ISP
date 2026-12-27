from django.db import models
from django.utils import timezone


class AuditEvent(models.Model):
    """Снимок события. Удаление или переименование объекта не меняет историю."""

    class Action(models.TextChoices):
        LOGIN = "login", "Вход в систему"
        LOGOUT = "logout", "Выход из системы"
        PROFILE = "profile", "Изменение профиля"
        USER_CREATE = "user_create", "Создание пользователя"
        USER_EDIT = "user_edit", "Изменение пользователя"
        USER_DISABLE = "user_disable", "Деактивация пользователя"
        USER_DELETE = "user_delete", "Удаление пользователя"
        REFERENCE_CREATE = "reference_create", "Создание записи справочника"
        REFERENCE_EDIT = "reference_edit", "Изменение справочника"
        REFERENCE_DELETE = "reference_delete", "Удаление записи справочника"
        ORDER_VIEW = "order_view", "Просмотр предписания"
        ORDER_CREATE = "order_create", "Создание предписания"
        ORDER_EDIT = "order_edit", "Изменение предписания"
        ORDER_STATUS = "order_status", "Смена статуса"
        FILE_UPLOAD = "file_upload", "Загрузка документа"
        FILE_DOWNLOAD = "file_download", "Скачивание документа"
        ACCESS = "access", "Проверка доступа"
        REQUEST = "request", "Обработка запроса"

    class Result(models.TextChoices):
        SUCCESS = "success", "Успешно"
        DENIED = "denied", "Отказано"
        ERROR = "error", "Ошибка"

    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    request_id = models.UUIDField(db_index=True)
    action = models.CharField(max_length=32, choices=Action.choices)
    result = models.CharField(max_length=12, choices=Result.choices, default=Result.SUCCESS)
    actor_id = models.BigIntegerField(null=True, db_index=True)
    actor_name = models.CharField(max_length=800)
    actor_role = models.CharField(max_length=64, blank=True)
    institution_id = models.BigIntegerField(null=True, db_index=True)
    institution_name = models.CharField(max_length=100, blank=True)
    order_id = models.BigIntegerField(null=True, db_index=True)
    order_number = models.CharField(max_length=100, blank=True)
    subject = models.CharField(max_length=300, blank=True)
    details = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        verbose_name = "Событие журнала"
        verbose_name_plural = "Журнал действий"

    @classmethod
    def order_history(cls, order_id):
        return cls.objects.filter(
            order_id=order_id,
            result=cls.Result.SUCCESS,
            action__in=(
                cls.Action.ORDER_CREATE, cls.Action.ORDER_EDIT,
                cls.Action.ORDER_STATUS, cls.Action.FILE_UPLOAD,
            ),
        )
