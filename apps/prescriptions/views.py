"""
Представления приложения prescriptions.

Модуль отвечает за:

    - просмотр отдельного предписания;
    - создание и редактирование предписаний;
    - завершение предписания;
    - обработку прикрепляемых файлов.

Разграничение доступа выполняется через централизованный модуль
apps.accounts.permissions и стабильные коды Role.code.

Основные правила доступа:

    Django-superuser:
        имеет доступ к предписаниям всех учреждений.

    COMMITTEE:
        имеет доступ к предписаниям всех учреждений.

    DIRECTOR:
        имеет доступ только к предписаниям собственного учреждения.

    Пользователь с неизвестной ролью или директор без учреждения:
        доступ не получает.

Используется принцип deny by default.

Правила целостности данных:

    created_by_user:
        определяется системой при создании предписания
        и является неизменяемым историческим полем.

    institution:
        директор может работать только с предписаниями
        собственного учреждения.

    status:
        при создании устанавливается NEW;
        при редактировании не должен неявно сбрасываться.

Транзакционная целостность:

    Создание, редактирование и завершение предписания выполняются
    внутри transaction.atomic().

    Это гарантирует, что при ошибке изменения БД откатываются
    полностью, включая:

        - Order;
        - Violation;
        - OrderViolation;
        - File.

    Файловая система не участвует в транзакциях PostgreSQL.
    Поэтому новые физические файлы дополнительно удаляются
    при ошибке операции.

Вложения выдаются только после проверки объекта; содержимое загрузок
проверяется до записи. Переходы next нормализуются на сервере.
"""

import logging
import os
import uuid

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import (
    PermissionDenied,
    ValidationError,
)
from django.core.paginator import Paginator
from django.db import transaction
from django.http import FileResponse, Http404
from django.shortcuts import (
    get_object_or_404,
    redirect,
    render,
)
from django.utils import timezone
from django.views.generic import (
    CreateView,
    DetailView,
    UpdateView,
)
from django.views.decorators.http import require_safe

from apps.accounts.permissions import (
    can_access_all_institutions,
    can_access_institution,
    has_own_institution,
    is_director,
)
from apps.audit.events import (
    Action, Result, event, file_event, invalid_form, observation, order_change, order_snapshot, status_change,
)
from apps.audit.models import AuditEvent
from apps.institutions.models import Institution

from .forms import (
    OrderForm,
    ViolationFormSet,
)
from .responsibility import responsible_directors
from .models import (
    File,
    Order,
    OrderViolation,
    Violation,
)
from .uploads import validate_uploaded_files
from .private_files import private_path, download_name
from .navigation import safe_next


logger = logging.getLogger(__name__)


def visible_violation_descriptions(user):
    queryset = Violation.objects.all()
    if not can_access_all_institutions(user):
        if not has_own_institution(user):
            return queryset.none().values_list('description', flat=True)
        queryset = queryset.filter(orderviolation__order__institution_id=user.institution_id)
    return queryset.values_list('description', flat=True).distinct()


class PrescriptionAccessMixin(LoginRequiredMixin):
    """
    Базовый mixin доступа к модулю предписаний.

    Разрешает работу с модулем:

        - Django-superuser;
        - пользователю COMMITTEE;
        - корректно настроенному DIRECTOR,
          имеющему собственное учреждение.

    Пользователь с неизвестной ролью или директор без учреждения
    получает отказ.

    Mixin не определяет доступ к конкретному объекту Order.
    Object-level authorization дополнительно выполняется
    в get_queryset() соответствующих представлений.
    """

    def dispatch(self, request, *args, **kwargs):
        """
        Проверяет базовое право пользователя работать
        с модулем предписаний.
        """

        if not request.user.is_authenticated:
            return self.handle_no_permission()

        if (
            can_access_all_institutions(request.user)
            or has_own_institution(request.user)
        ):
            return super().dispatch(
                request,
                *args,
                **kwargs,
            )

        raise PermissionDenied(
            "Недостаточно прав для работы с предписаниями."
        )


def delete_physical_files(file_paths, request=None):
    """
    Удаляет новые физические файлы при откате операции.

    PostgreSQL transaction.atomic() умеет откатывать записи таблицы File,
    но не умеет возвращать состояние файловой системы.

    Поэтому файлы, созданные в рамках неуспешной операции,
    удаляются отдельно.

    Args:
        file_paths:
            Относительные пути внутри MEDIA_ROOT.

    Ошибка удаления отдельного файла не должна скрывать
    первоначальную ошибку бизнес-операции. Она записывается в лог.
    """

    for file_path in file_paths:
        full_path = private_path(file_path)

        try:
            if os.path.isfile(full_path):
                os.remove(full_path)

        except OSError as exc:
            logger.error("request_id=%s cleanup_failed error=%s",
                         getattr(request, "request_id", "-"), type(exc).__name__)


def handle_uploaded_files(order, files, user, *, request=None):
    """
    Сохраняет предварительно проверенные файлы.

    Выполняются:

        - генерация случайного имени;
        - запись файла в MEDIA_ROOT;
        - создание записи File в БД.

    Функция дополнительно вызывает validate_uploaded_files(),
    чтобы оставаться безопасной даже при вызове из другого места.

    При ошибке внутри функции все уже записанные в рамках
    текущего вызова физические файлы удаляются.

    Returns:
        list[str]:
            Список относительных путей успешно созданных файлов.

    Raises:
        ValidationError:
            При недопустимом файле или ошибке записи на диск.

        Exception:
            Ошибки БД не подавляются и должны привести
            к откату внешней transaction.atomic().
    """

    validate_uploaded_files(files)

    uploaded_paths = []

    try:
        for uploaded_file in files:
            extension = os.path.splitext(
                uploaded_file.name
            )[1].lower()

            unique_name = (
                f"{uuid.uuid4().hex}"
                f"{extension}"
            )

            date_path = timezone.now().strftime(
                "prescriptions/%Y/%m/%d"
            )

            full_directory = os.path.join(
                settings.MEDIA_ROOT,
                date_path,
            )

            os.makedirs(
                full_directory,
                exist_ok=True,
            )

            file_path = os.path.join(
                date_path,
                unique_name,
            )

            full_path = os.path.join(
                settings.MEDIA_ROOT,
                file_path,
            )

            uploaded_paths.append(file_path)
            try:
                with open(
                    full_path,
                    "wb+",
                ) as destination:
                    for chunk in uploaded_file.chunks():
                        destination.write(chunk)

            except OSError as error:
                raise ValidationError(
                    (
                        f'Не удалось сохранить файл '
                        f'"{uploaded_file.name}".'
                    )
                ) from error

            # Добавляем путь сразу после физической записи,
            # чтобы он был удалён, если последующая запись
            # File.objects.create() завершится ошибкой.

            file = File.objects.create(
                order=order,
                uploaded_by_user=user,
                original_filename=uploaded_file.name,
                file_path=file_path,
            )
            if request is not None:
                file_event(request, Action.FILE_UPLOAD, file)

    except Exception:
        delete_physical_files(uploaded_paths, request)

        raise

    return uploaded_paths


@login_required
@require_safe
def download_file(request, pk):
    files = File.objects.select_related('order__institution')
    if not can_access_all_institutions(request.user):
        if not has_own_institution(request.user):
            raise PermissionDenied('Недостаточно прав для скачивания.')
        files = files.filter(order__institution_id=request.user.institution_id)
    file = get_object_or_404(files, pk=pk)
    try:
        stream = private_path(file.file_path).open('rb')
    except (OSError, ValueError):
        request.missing_document = True
        observation(request, Action.FILE_DOWNLOAD, order=file.order, result=Result.ERROR,
                    subject=f"Файл № {file.pk}", details="Не удалось открыть документ")
        raise Http404('Файл не найден.')
    if request.method == 'GET':
        try:
            file_event(request, Action.FILE_DOWNLOAD, file)
        except Exception:
            stream.close()
            raise
    response = FileResponse(stream, as_attachment=True,
        filename=download_name(file.original_filename), content_type='application/octet-stream')
    response['X-Content-Type-Options'] = 'nosniff'
    response['Cache-Control'] = 'private, no-store'
    return response


@login_required
def complete_order(request, pk):
    """
    Завершает выполнение предписания.

    Для завершения необходимо загрузить файл отчёта.

    Доступ:

        Django-superuser:
            любое предписание;

        COMMITTEE:
            любое предписание;

        DIRECTOR:
            только предписание собственного учреждения.

    Изменение статуса и создание записи File выполняются
    одной транзакцией PostgreSQL.

    При ошибке:

        - статус не изменяется;
        - запись File откатывается;
        - новый физический файл удаляется.
    """

    order = get_object_or_404(
        Order.objects.select_related(
            "institution",
        ),
        pk=pk,
    )

    if not can_access_institution(
        request.user,
        order.institution_id,
    ):
        raise PermissionDenied(
            "У вас нет прав на завершение этого предписания."
        )

    if request.method != "POST":
        return render(
            request,
            "prescriptions/complete_order.html",
            {
                "order": order,
            },
        )

    reports = request.FILES.getlist('report')
    if len(reports) > 1:
        observation(request, Action.ORDER_STATUS, order=order, result=Result.DENIED,
                    details="Требуется один итоговый отчёт")
        messages.error(request, 'Для завершения загрузите ровно один итоговый отчёт.')
        return render(request, 'prescriptions/complete_order.html', {'order': order})
    report_file = reports[0] if reports else None

    if not report_file:
        observation(request, Action.ORDER_STATUS, order=order, result=Result.DENIED,
                    details="Отсутствует итоговый отчёт")
        messages.error(
            request,
            "Необходимо загрузить отчёт о выполнении.",
        )

        return render(
            request,
            "prescriptions/complete_order.html",
            {
                "order": order,
            },
        )

    files = [
        report_file,
    ]

    try:
        validate_uploaded_files(
            files
        )

    except ValidationError as error:
        observation(request, Action.FILE_UPLOAD, order=order, result=Result.DENIED,
                    details="Отчёт не прошёл проверку")
        messages.error(
            request,
            str(error),
        )

        return render(
            request,
            "prescriptions/complete_order.html",
            {
                "order": order,
            },
        )

    uploaded_paths = []

    try:
        with transaction.atomic():
            order = get_object_or_404(Order.objects.select_for_update(), pk=pk)
            if not can_access_institution(request.user, order.institution_id):
                raise PermissionDenied
            previous = order.get_status_display()
            uploaded_paths = handle_uploaded_files(
                order,
                files,
                request.user,
                request=request,
            )

            order.status = "COMPLETED"

            order.save(
                update_fields=[
                    "status",
                    "updated_at",
                ]
            )
            if previous != order.get_status_display():
                event(request, Action.ORDER_STATUS, order=order, details=status_change(previous, order))

    except ValidationError as error:
        delete_physical_files(uploaded_paths, request)
        observation(request, Action.FILE_UPLOAD, order=order, result=Result.ERROR,
                    details="Не удалось сохранить итоговый отчёт")

        messages.error(
            request,
            str(error),
        )

        return render(
            request,
            "prescriptions/complete_order.html",
            {
                "order": order,
            },
        )

    except Exception:
        delete_physical_files(uploaded_paths, request)
        raise

    messages.success(
        request,
        (
            f"Предписание {order.number} выполнено, "
            "отчёт загружен."
        ),
    )

    return redirect(
        "institution_dashboard",
        institution_id=order.institution_id,
    )


class OrderDetailView(
    PrescriptionAccessMixin,
    DetailView,
):
    """
    Отображает карточку конкретного предписания.

    DIRECTOR может получить объект только собственного учреждения.

    Попытка открыть ID чужого предписания не раскрывает
    наличие такого объекта.
    """

    model = Order

    template_name = (
        "prescriptions/order_detail.html"
    )

    context_object_name = "order"

    def get_queryset(self):
        """
        Ограничивает объекты на уровне QuerySet.

        Для DIRECTOR чужое предписание отсутствует
        в доступном QuerySet и приводит к HTTP 404.
        """

        queryset = (
            super()
            .get_queryset()
            .select_related(
                "institution",
                "authority",
                "created_by_user",
            )
            .annotate(responsible=responsible_directors())
            .prefetch_related(
                "order_violations__violation",
                "files",
            )
        )

        user = self.request.user

        if can_access_all_institutions(user):
            return queryset

        if has_own_institution(user):
            return queryset.filter(
                institution_id=user.institution_id,
            )

        return queryset.none()

    def get_context_data(
        self,
        **kwargs,
    ):
        """
        Добавляет параметр next в контекст.

        Ссылки и скрытые поля используют только проверенный локальный URL.
        """

        context = super().get_context_data(
            **kwargs
        )

        context["next"] = safe_next(self.request)

        if self.request.method == "GET":
            observation(self.request, Action.ORDER_VIEW, order=self.object)
        if can_access_all_institutions(self.request.user):
            history = AuditEvent.order_history(self.object.pk)
            context["history"] = Paginator(history, 10).get_page(self.request.GET.get("history"))

        return context


class OrderCreateView(
    PrescriptionAccessMixin,
    CreateView,
):
    """
    Создаёт новое предписание.

    Ключевые правила:

        - автор всегда определяется сервером;
        - статус нового предписания всегда NEW;
        - DIRECTOR всегда создаёт предписание
          собственного учреждения;
        - COMMITTEE и Django-superuser могут выбрать учреждение.

    Создание Order, OrderViolation и File выполняется
    одной транзакцией БД.
    """

    model = Order

    form_class = OrderForm

    template_name = (
        "prescriptions/order_form.html"
    )

    def get_locked_institution_id(self):
        """
        Возвращает учреждение, которое должно быть
        принудительно установлено формой.

        DIRECTOR:
            всегда собственное учреждение.

        COMMITTEE / Django-superuser:
            institution может быть предварительно выбран
            через GET-параметр.

        Returns:
            int | None
        """

        user = self.request.user

        if has_own_institution(user):
            return user.institution_id

        if not can_access_all_institutions(
            user
        ):
            return None

        raw_institution_id = (
            self.request.GET.get(
                "institution"
            )
        )

        if not raw_institution_id:
            return None

        try:
            institution_id = int(
                raw_institution_id
            )

        except (
            TypeError,
            ValueError,
        ):
            return None

        exists = (
            Institution.objects
            .filter(
                pk=institution_id,
            )
            .exists()
        )

        if not exists:
            return None

        return institution_id

    def get_form_kwargs(self):
        """
        Передаёт текущего пользователя и,
        при необходимости, зафиксированное учреждение
        в OrderForm.
        """

        kwargs = super().get_form_kwargs()

        kwargs["user"] = (
            self.request.user
        )

        institution_id = (
            self.get_locked_institution_id()
        )

        if institution_id is not None:
            kwargs["institution_id"] = (
                institution_id
            )

        return kwargs

    def get_context_data(
        self,
        **kwargs,
    ):
        """
        Формирует контекст страницы создания.
        """

        context = super().get_context_data(
            **kwargs
        )

        if self.request.POST:
            context["violation_formset"] = (
                ViolationFormSet(
                    self.request.POST,
                    prefix="violations",
                )
            )

        else:
            context["violation_formset"] = (
                ViolationFormSet(
                    prefix="violations",
                )
            )

        context["title"] = (
            "Создание предписания"
        )

        context['violation_list'] = visible_violation_descriptions(self.request.user)

        context["is_director"] = (
            is_director(
                self.request.user
            )
        )

        context[
            "hide_institution_fields"
        ] = (
            self.get_locked_institution_id()
            is not None
        )

        context["next"] = safe_next(self.request)

        return context

    def form_invalid(self, form):
        invalid_form(self.request)
        return super().form_invalid(form)

    def form_valid(self, form):
        """
        Сохраняет новое предписание и связанные данные атомарно.

        Если любой шаг завершается ошибкой, PostgreSQL откатывает:

            - Order;
            - новые Violation;
            - OrderViolation;
            - записи File.

        Физические файлы также удаляются.
        """

        context = (
            self.get_context_data()
        )

        violation_formset = (
            context[
                "violation_formset"
            ]
        )

        if not violation_formset.is_valid():
            invalid_form(self.request)
            return self.render_to_response(
                self.get_context_data(
                    form=form
                )
            )

        files = (
            self.request.FILES
            .getlist(
                "attachments"
            )
        )

        # Ошибки пользовательских файлов обнаруживаем
        # до любых изменений БД.
        try:
            validate_uploaded_files(
                files
            )

        except ValidationError as error:
            observation(self.request, Action.FILE_UPLOAD, result=Result.DENIED,
                        details="Вложения не прошли проверку")
            messages.error(
                self.request,
                str(error),
            )

            return self.render_to_response(
                self.get_context_data(
                    form=form
                )
            )

        user = self.request.user

        uploaded_paths = []

        try:
            with transaction.atomic():
                order = form.save(
                    commit=False
                )

                if has_own_institution(user):
                    order.institution_id = (
                        user.institution_id
                    )

                elif not can_access_all_institutions(
                    user
                ):
                    raise PermissionDenied(
                        (
                            "Недостаточно прав для создания "
                            "предписания."
                        )
                    )

                order.created_by_user = user
                order.status = "NEW"

                order.save()
                event(self.request, Action.ORDER_CREATE, order=order,
                      details=f"Статус — {order.get_status_display()}\n"
                              f"Срок исполнения — {order.deadline_date:%d.%m.%Y}")

                # --------------------------------------------
                # Нарушения
                # --------------------------------------------

                for violation_form in (
                    violation_formset
                ):
                    violation_text = (
                        violation_form
                        .cleaned_data
                        .get(
                            "text"
                        )
                    )

                    if not violation_text:
                        continue

                    violation = Violation.objects.filter(description=violation_text).order_by('pk').first()
                    if violation is None:
                        violation = Violation.objects.create(description=violation_text)
                    if not OrderViolation.objects.filter(order=order, violation=violation).exists():
                        OrderViolation.objects.create(order=order, violation=violation)

                # --------------------------------------------
                # Вложения
                # --------------------------------------------

                if files:
                    uploaded_paths = handle_uploaded_files(
                        order,
                        files,
                        user,
                        request=self.request,
                    )

        except ValidationError as error:
            delete_physical_files(uploaded_paths, self.request)
            observation(self.request, Action.FILE_UPLOAD, result=Result.ERROR,
                        details="Не удалось сохранить вложения при создании предписания")

            messages.error(
                self.request,
                str(error),
            )

            return self.render_to_response(
                self.get_context_data(
                    form=form
                )
            )

        except Exception:
            delete_physical_files(uploaded_paths, self.request)
            raise

        messages.success(
            self.request,
            (
                f"Предписание {order.number} "
                "успешно создано!"
            ),
        )

        return redirect(safe_next(self.request))


class OrderUpdateView(
    PrescriptionAccessMixin,
    UpdateView,
):
    """
    Редактирует существующее предписание.

    DIRECTOR получает доступ только к объектам
    собственного учреждения.

    created_by_user является неизменяемым историческим полем.

    Изменение Order, OrderViolation и создание новых File
    выполняются одной транзакцией PostgreSQL.
    """

    model = Order

    form_class = OrderForm

    template_name = (
        "prescriptions/order_form.html"
    )

    def get_queryset(self):
        """
        Реализует object-level authorization.

        COMMITTEE / Django-superuser:
            все предписания.

        DIRECTOR:
            исключительно собственное учреждение.

        Остальные:
            пустой QuerySet.
        """

        queryset = (
            super()
            .get_queryset()
            .select_related(
                "institution",
                "authority",
                "created_by_user",
            )
            .prefetch_related(
                "order_violations__violation",
                "files",
            )
        )

        user = self.request.user

        if can_access_all_institutions(user):
            return queryset

        if has_own_institution(user):
            return queryset.filter(
                institution_id=user.institution_id,
            )

        return queryset.none()

    def get_form_kwargs(self):
        """
        Передаёт текущего пользователя в OrderForm.
        """

        kwargs = super().get_form_kwargs()

        kwargs["user"] = (
            self.request.user
        )

        return kwargs

    def get_context_data(
        self,
        **kwargs,
    ):
        """
        Формирует контекст страницы редактирования.
        """

        context = super().get_context_data(
            **kwargs
        )

        if self.request.POST:
            context["violation_formset"] = (
                ViolationFormSet(
                    self.request.POST,
                    prefix="violations",
                )
            )

        else:
            initial_data = [
                {
                    "text": (
                        order_violation
                        .violation
                        .description
                    )
                }
                for order_violation
                in self.object
                .order_violations
                .all()
            ]

            context["violation_formset"] = (
                ViolationFormSet(
                    initial=initial_data,
                    prefix="violations",
                )
            )

        context["title"] = (
            "Редактирование предписания "
            f"{self.object.number}"
        )

        context['violation_list'] = visible_violation_descriptions(self.request.user)

        context["is_director"] = (
            is_director(
                self.request.user
            )
        )

        context["existing_files"] = (
            self.object.files.all()
        )

        context["hide_institution_fields"] = context["is_director"]

        context["next"] = safe_next(self.request)

        return context

    def form_invalid(self, form):
        invalid_form(self.request, order=self.object)
        return super().form_invalid(form)

    def form_valid(self, form):
        """
        Сохраняет изменения существующего предписания атомарно.

        При ошибке откатываются:

            - изменения Order;
            - удаление старых OrderViolation;
            - создание новых OrderViolation;
            - новые записи File.

        Новые физические файлы удаляются вручную.

        Исходный created_by_user всегда сохраняется.
        """

        context = (
            self.get_context_data()
        )

        violation_formset = (
            context[
                "violation_formset"
            ]
        )

        if not violation_formset.is_valid():
            invalid_form(self.request, order=self.object)
            return self.render_to_response(
                self.get_context_data(
                    form=form
                )
            )

        files = (
            self.request.FILES
            .getlist(
                "attachments"
            )
        )

        try:
            validate_uploaded_files(
                files
            )

        except ValidationError as error:
            observation(self.request, Action.FILE_UPLOAD, order=self.object, result=Result.DENIED,
                        details="Вложения не прошли проверку")
            messages.error(
                self.request,
                str(error),
            )

            return self.render_to_response(
                self.get_context_data(
                    form=form
                )
            )

        user = self.request.user

        uploaded_paths = []

        try:
            with transaction.atomic():
                stored = get_object_or_404(
                    Order.objects.select_for_update(of=("self",)).select_related("institution", "authority"),
                    pk=self.object.pk,
                )
                before = order_snapshot(stored)
                previous_violations = set(stored.order_violations.values_list("violation_id", flat=True))
                order = form.save(
                    commit=False
                )

                # --------------------------------------------
                # Автор неизменяем
                # --------------------------------------------

                order.created_by_user_id = stored.created_by_user_id

                # --------------------------------------------
                # Учреждение
                # --------------------------------------------

                if has_own_institution(user):
                    order.institution_id = (
                        user.institution_id
                    )

                    if (
                        stored.institution_id
                        != user.institution_id
                    ):
                        raise PermissionDenied(
                            (
                                "Нарушена принадлежность "
                                "предписания учреждению пользователя."
                            )
                        )
                    order.status = stored.status

                elif not can_access_all_institutions(
                    user
                ):
                    raise PermissionDenied(
                        (
                            "Недостаточно прав для редактирования "
                            "предписания."
                        )
                    )

                order.save()

                # --------------------------------------------
                # Нарушения
                # --------------------------------------------

                order.order_violations.all().delete()

                for violation_form in (
                    violation_formset
                ):
                    violation_text = (
                        violation_form
                        .cleaned_data
                        .get(
                            "text"
                        )
                    )

                    if not violation_text:
                        continue

                    violation = Violation.objects.filter(description=violation_text).order_by('pk').first()
                    if violation is None:
                        violation = Violation.objects.create(description=violation_text)
                    if not OrderViolation.objects.filter(order=order, violation=violation).exists():
                        OrderViolation.objects.create(order=order, violation=violation)

                # --------------------------------------------
                # Новые вложения
                # --------------------------------------------

                if files:
                    uploaded_paths = handle_uploaded_files(
                        order,
                        files,
                        user,
                        request=self.request,
                    )
                order_change(self.request, order, before, previous_violations)

        except ValidationError as error:
            delete_physical_files(uploaded_paths, self.request)
            observation(self.request, Action.FILE_UPLOAD, order=stored, result=Result.ERROR,
                        details="Не удалось сохранить вложения при изменении предписания")

            messages.error(
                self.request,
                str(error),
            )

            return self.render_to_response(
                self.get_context_data(
                    form=form
                )
            )

        except Exception:
            delete_physical_files(uploaded_paths, self.request)
            raise

        messages.success(
            self.request,
            (
                f"Предписание {order.number} "
                "обновлено!"
            ),
        )

        return redirect(safe_next(self.request))
