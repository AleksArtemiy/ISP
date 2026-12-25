from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import render, redirect, get_object_or_404
from django.core.exceptions import PermissionDenied

from apps.institutions.models import Institution
from apps.accounts.permissions import can_access_all_institutions
from .models import FundingRequest


@login_required
def funding_list(request):
    user = request.user
    if can_access_all_institutions(user):
        requests_qs = FundingRequest.objects.select_related("institution", "created_by")
    elif getattr(user, "institution_id", None):
        requests_qs = FundingRequest.objects.filter(
            institution_id=user.institution_id
        ).select_related("institution", "created_by")
    else:
        raise PermissionDenied("Недостаточно прав для просмотра финансирования.")

    return render(request, "funding/funding_list.html", {"requests": requests_qs})


@login_required
def funding_create(request):
    user = request.user
    next_url = request.GET.get("next") or request.POST.get("next") or ""

    # Определяем учреждение
    if can_access_all_institutions(user):
        institutions = Institution.objects.all()
        institution_id = request.GET.get("institution") or request.POST.get("institution")
    elif getattr(user, "institution_id", None):
        institutions = Institution.objects.filter(pk=user.institution_id)
        institution_id = user.institution_id
    else:
        raise PermissionDenied("Недостаточно прав для создания заявки.")

    if request.method == "POST":
        amount = request.POST.get("amount")
        purpose = request.POST.get("purpose", "").strip()

        institution = get_object_or_404(institutions, pk=institution_id)

        try:
            amount = float(amount)
            if amount <= 0:
                raise ValueError
        except (TypeError, ValueError):
            messages.error(request, "Введите корректную сумму.")
            return render(
                request,
                "funding/funding_form.html",
                {"institutions": institutions, "next": next_url},
            )

        FundingRequest.objects.create(
            institution=institution,
            amount=amount,
            purpose=purpose,
            created_by=user,
            status="NEW",
        )
        messages.success(request, "Заявка на финансирование отправлена.")

        if next_url and next_url.startswith("/"):
            return redirect(next_url)
        return redirect("funding:funding_list")

    selected_institution = institution_id or (
        institutions.first().id if institutions.exists() else ""
    )

    return render(
        request,
        "funding/funding_form.html",
        {
            "institutions": institutions,
            "selected_institution": str(selected_institution),
            "next": next_url,
        },
    )


@login_required
def funding_change_status(request, pk):
    if request.method != "POST":
        return redirect("funding:funding_list")

    if not can_access_all_institutions(request.user):
        raise PermissionDenied("Только Комитет может менять статус заявки.")

    req = get_object_or_404(FundingRequest, pk=pk)
    new_status = request.POST.get("status")

    if new_status in dict(FundingRequest.STATUS_CHOICES):
        req.status = new_status
        req.save(update_fields=["status", "updated_at"])
        FundingRequest.recalculate_institution_funding(req.institution_id)
        messages.success(request, "Статус заявки обновлён.")

    next_url = request.POST.get("next") or ""
    if next_url.startswith("/"):
        return redirect(next_url)
    return redirect("funding:funding_list")