from datetime import datetime, time

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import render
from django.template.loader import render_to_string
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from apps.admin_panel.views import admin_required
from apps.institutions.models import Institution

from .models import AuditEvent


class EventFilters(forms.Form):
    start = forms.DateField(label="С", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    end = forms.DateField(label="По", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    actor = forms.CharField(
        label="Пользователь", required=False, max_length=800,
        widget=forms.TextInput(attrs={"placeholder": "ФИО или ID"}),
    )
    institution_id = forms.ChoiceField(label="Учреждение", required=False)
    order_number = forms.CharField(label="Номер предписания", required=False, max_length=100)
    action = forms.ChoiceField(label="Действие", required=False, choices=[("", "Все"), *AuditEvent.Action.choices])
    result = forms.ChoiceField(label="Результат", required=False, choices=[("", "Все"), *AuditEvent.Result.choices])
    request_id = forms.UUIDField(
        label="Номер запроса", required=False, widget=forms.TextInput(attrs={"maxlength": 36}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["institution_id"].choices = [
            ("", "Все"), *Institution.objects.values_list("pk", "short_name"),
        ]

    def clean(self):
        data = super().clean()
        if data.get("start") and data.get("end") and data["start"] > data["end"]:
            self.add_error("end", "Укажите дату окончания не раньше даты начала.")
        return data

    def events(self):
        if not self.is_valid():
            return AuditEvent.objects.none()
        data = self.cleaned_data
        events = AuditEvent.objects.all()
        if data["start"]:
            start = timezone.make_aware(datetime.combine(data["start"], time.min))
            events = events.filter(created_at__gte=start)
        if data["end"]:
            end = timezone.make_aware(datetime.combine(data["end"], time.max))
            events = events.filter(created_at__lte=end)
        if data["actor"]:
            name = data["actor"]
            query = Q(actor_name__icontains=name)
            if name.isascii() and name.isdecimal() and len(name) < 19:
                query |= Q(actor_id=int(name))
            events = events.filter(query)
        if data["order_number"]:
            events = events.filter(order_number__icontains=data["order_number"])
        for field in ("institution_id", "action", "result", "request_id"):
            if data[field]:
                events = events.filter(**{field: data[field]})
        return events


@login_required
@admin_required
@require_GET
@never_cache
def audit_log(request):
    filters = EventFilters(request.GET)
    page = Paginator(filters.events(), 30).get_page(request.GET.get("page"))
    return render(request, "admin_panel/audit_log.html", {"filters": filters, "page": page})


def server_error(request):
    # При недоступной БД обработчики контекста тоже могут завершиться ошибкой.
    return HttpResponse(render_to_string("500.html", {"request_id": request.request_id}), status=500)
