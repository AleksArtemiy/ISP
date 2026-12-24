from django.db import models
from django.db.models import Sum
from django.conf import settings
from apps.institutions.models import Institution


class FundingRequest(models.Model):
    STATUS_CHOICES = [
        ("NEW", "Новая"),
        ("APPROVED", "Одобрена"),
        ("REJECTED", "Отклонена"),
        ("PAID", "Выплачена"),
    ]

    institution = models.ForeignKey(
        Institution,
        on_delete=models.CASCADE,
        related_name="funding_requests",
        verbose_name="Учреждение",
    )
    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        verbose_name="Сумма",
    )
    purpose = models.TextField(
        verbose_name="Назначение",
        blank=True,
        default="",
    )
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="NEW",
        verbose_name="Статус",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name="Создал",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "funding_requests"
        verbose_name = "Заявка на финансирование"
        verbose_name_plural = "Заявки на финансирование"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.institution.short_name} — {self.amount} ₽ ({self.get_status_display()})"

    @staticmethod
    def recalculate_institution_funding(institution_id):
        institution = Institution.objects.get(pk=institution_id)
        total = (
            FundingRequest.objects.filter(
                institution_id=institution_id,
                status__in=["APPROVED", "PAID"],
            ).aggregate(total=Sum("amount"))["total"]
            or 0
        )
        institution.funding = total
        institution.save(update_fields=["funding"])

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        self.recalculate_institution_funding(self.institution_id)

    def delete(self, *args, **kwargs):
        inst_id = self.institution_id
        super().delete(*args, **kwargs)
        self.recalculate_institution_funding(inst_id)