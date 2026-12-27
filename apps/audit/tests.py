import logging
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from django.core.management import call_command
from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.test_profile_notifications import image_upload
from apps.prescriptions.models import Order
from apps.prescriptions.test_files import pdf_upload
from apps.test_support import Stage1DataMixin

from .models import AuditEvent

Action = AuditEvent.Action
Result = AuditEvent.Result


class AuditTests(Stage1DataMixin, TestCase):
    log_url = reverse("admin_panel:audit_log")

    def setUp(self):
        self.client.force_login(self.committee)
        self.detail = reverse("prescriptions:order_detail", args=[self.order.pk])
        self.complete = reverse("prescriptions:complete_order", args=[self.order.pk])
        storage = tempfile.TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        self.media = Path(storage.name)
        override = self.settings(MEDIA_ROOT=self.media)
        override.enable()
        self.addCleanup(override.disable)

    def payload(self, **overrides):
        return {
            "number": self.order.number, "institution": self.inst.pk, "authority": self.authority.pk,
            "issue_date": self.order.issue_date.isoformat(), "deadline_date": self.order.deadline_date.isoformat(),
            "status": "NEW", "violations-TOTAL_FORMS": 1, "violations-INITIAL_FORMS": 0,
            "violations-0-text": "Закрыть доступ в подвал", **overrides,
        }

    def events(self, response):
        return AuditEvent.objects.filter(request_id=response["X-Request-ID"])

    def test_journal_is_read_only_and_restricted(self):
        self.assertEqual(self.client.get(self.log_url).status_code, 403)
        self.client.force_login(self.director)
        self.assertEqual(self.client.get(self.log_url).status_code, 403)
        self.assertEqual(self.client.get(f"/prescriptions/{self.other_order.pk}/").status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(self.log_url).status_code, 302)
        for user in (self.admin, self.system):
            self.client.force_login(user)
            self.assertContains(self.client.get("/admin-panel/"), self.log_url)
            response = self.client.get(self.log_url)
            self.assertContains(response, "Доступ запрещён")
            self.assertIn("no-store", response["Cache-Control"])
            self.assertEqual(self.client.post(self.log_url).status_code, 405)
            self.assertEqual(self.client.get(self.log_url, {"request_id": "wrong"}).status_code, 200)
            self.assertContains(self.client.get(self.log_url, {"start": "2026-03-01", "end": "2026-02-01"}),
                                "Укажите дату окончания")

    def test_order_changes_and_filtered_log(self):
        new_deadline = self.order.deadline_date + timedelta(days=8)
        response = self.client.post(f"/prescriptions/update/{self.order.pk}/",
                                    self.payload(deadline_date=new_deadline.isoformat(), status="IN_PROGRESS"))
        self.assertEqual(response.status_code, 302)
        event = self.events(response).get(action=Action.ORDER_EDIT)
        self.assertIn(f"{self.order.deadline_date:%d.%m.%Y} → {new_deadline:%d.%m.%Y}", event.details)
        self.assertIn("Новое → В работе", self.events(response).get(action=Action.ORDER_STATUS).details)
        self.assertIn("добавлено 1", event.details)
        self.assertNotIn("Закрыть доступ", event.details)
        self.assertContains(self.client.get(self.detail), "История изменений")
        self.client.force_login(self.director)
        self.assertNotContains(self.client.get(self.detail), "История изменений")
        self.client.force_login(self.admin)
        filters = {
            "start": timezone.localdate().isoformat(), "end": timezone.localdate().isoformat(),
            "actor": str(self.committee.pk), "institution_id": self.inst.pk, "order_number": self.order.number,
            "action": Action.ORDER_EDIT, "result": Result.SUCCESS, "request_id": str(event.request_id),
        }
        response = self.client.get(self.log_url, filters)
        self.assertContains(response, "Срок исполнения")
        self.assertEqual(list(response.context["page"]), [event])
        self.assertContains(self.client.get(self.log_url, {"actor": "неизвестный"}), "Событий не найдено")

    def test_creation_upload_download_and_history(self):
        response = self.client.post("/prescriptions/create/", self.payload(
            number="НОВОЕ-1", attachments=pdf_upload("отчёт.pdf")))
        self.assertEqual(response.status_code, 302)
        order = Order.objects.get(number="НОВОЕ-1")
        self.assertCountEqual(self.events(response).values_list("action", flat=True),
                              [Action.ORDER_CREATE, Action.FILE_UPLOAD])
        url = reverse("prescriptions:file_download", args=[order.files.get().pk])
        head = self.client.head(url)
        list(head.streaming_content)
        self.assertFalse(self.events(head).exists())
        download = self.client.get(url)
        list(download.streaming_content)
        self.assertEqual(self.events(download).get().action, Action.FILE_DOWNLOAD)
        self.assertEqual(AuditEvent.order_history(order.pk).count(), 2)
        self.assertEqual(len(self.client.get(self.detail).context["history"]), 0)
        (self.media / order.files.get().file_path).unlink()
        missing = self.client.get(url)
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(self.events(missing).get().result, Result.ERROR)

    def test_report_and_automatic_changes(self):
        self.client.force_login(self.director)
        self.assertEqual(self.events(self.client.post(self.complete)).get().result, Result.DENIED)
        response = self.client.post(self.complete, {"report": pdf_upload()})
        self.assertEqual(self.events(response).get(action=Action.ORDER_STATUS).details,
                         "Статус — Новое → Выполнено")
        self.assertEqual(self.events(response).get(action=Action.FILE_UPLOAD).actor_id, self.director.pk)
        self.assertEqual(AuditEvent.order_history(self.order.pk).count(), 2)
        Order.objects.filter(pk=self.other_order.pk).update(deadline_date=timezone.localdate())
        call_command("update_order_statuses", verbosity=0)
        call_command("update_order_statuses", verbosity=0)
        change = AuditEvent.order_history(self.other_order.pk).get()
        self.assertEqual(change.actor_name, "Система")
        self.assertEqual(change.details, "Статус — Новое → Истекает")

    def test_failed_transaction_leaves_only_error_and_no_file(self):
        self.client.raise_request_exception = False
        with patch.object(Order, "save", side_effect=IntegrityError("private")):
            response = self.client.post(self.complete, {"report": pdf_upload()})
        self.assertContains(response, response["X-Request-ID"], status_code=500)
        self.assertEqual(self.events(response).get().result, Result.ERROR)
        self.assertFalse(AuditEvent.order_history(self.order.pk).exists())
        self.assertFalse(self.order.files.exists())
        self.assertFalse(list(self.media.rglob("*.pdf")))

    def test_response_error_after_commit_is_correlated_and_redacted(self):
        self.client.raise_request_exception = False
        logger = logging.getLogger("django.request")
        with patch("apps.prescriptions.views.redirect", side_effect=RuntimeError("secret-text")), \
                self.assertLogs(logger, level="ERROR") as records:
            response = self.client.post(self.complete, {"report": pdf_upload(), "password": "secret-text"},
                                        HTTP_X_REQUEST_ID="fake", QUERY_STRING="private=secret-text")
        self.assertEqual(response.status_code, 500)
        self.assertNotEqual(response["X-Request-ID"], "fake")
        self.assertCountEqual(self.events(response).values_list("result", flat=True),
                              [Result.SUCCESS, Result.SUCCESS, Result.ERROR])
        message = logging.getLogger("django").handlers[0].format(records.records[0])
        self.assertIn(response["X-Request-ID"], message)
        self.assertIn("RuntimeError", message)
        self.assertIn("views.py:", message)
        self.assertNotIn("secret-text", message)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "COMPLETED")

    def test_login_logout_and_user_changes_do_not_leak_credentials(self):
        self.client.logout()
        credentials = {"email": self.admin.email, "password": "bad-secret"}
        response = self.client.post("/login/", credentials)
        self.assertEqual(self.events(response).get().result, Result.DENIED)
        response = self.client.post("/login/", {**credentials, "password": "Valid-Stage1-Pass!42"})
        self.assertEqual(self.events(response).get().actor_id, self.admin.pk)
        password = "Fortress!Birch-9472"
        response = self.client.post(f"/admin-panel/user/{self.director.pk}/edit/", {
            "email": self.director.email, "first_name": "Анна", "last_name": "Петрова",
            "role": self.roles["COMMITTEE"].pk, "is_active": True, "password": password,
            "password_confirm": password,
        })
        self.assertEqual(response.status_code, 302)
        self.assertIn("Директор учреждения → Комитет образования", self.events(response).get().details)
        response = self.client.post(f"/admin-panel/user/{self.director.pk}/delete/")
        self.assertEqual(self.events(response).get().action, Action.USER_DISABLE)
        page = self.client.get(self.log_url)
        for secret in (password, credentials["password"], self.director.email, self.admin.email):
            self.assertNotContains(page, secret)
        response = self.client.post("/logout/")
        self.assertEqual(self.events(response).get().action, Action.LOGOUT)

    def test_profile_rollback_removes_new_avatar(self):
        self.client.raise_request_exception = False
        with patch("apps.audit.events.event", side_effect=[IntegrityError("audit error"), None]) as mocked:
            response = self.client.post("/accounts/profile/", {
                "first_name": "Алексей", "last_name": "Иванов", "email": self.committee.email,
                "avatar": image_upload(),
            })
        self.assertEqual(mocked.call_count, 2)
        self.assertEqual(response.status_code, 500)
        self.committee.refresh_from_db()
        self.assertFalse(self.committee.avatar)
        self.assertFalse(list(self.media.rglob("*.png")))
        self.assertEqual(mocked.call_args.kwargs["result"], Result.ERROR)

    def test_system_admin_role_edit_and_protected_reference_deletion(self):
        self.client.force_login(self.system)
        role = self.roles["DIRECTOR"]
        response = self.client.post(reverse("admin:accounts_role_change", args=[role.pk]), {"name": "Руководитель"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.events(response).get().action, Action.REFERENCE_EDIT)
        response = self.client.post(f"/admin-panel/authority/{self.authority.pk}/delete/")
        self.assertEqual(self.events(response).get().result, Result.DENIED)
        self.assertTrue(Order.objects.filter(authority=self.authority).exists())

    def test_journal_and_history_pagination(self):
        for day in range(31):
            response = self.client.post(f"/prescriptions/update/{self.order.pk}/", self.payload(
                deadline_date=(self.order.deadline_date + timedelta(days=day + 1)).isoformat()
            ))
            self.assertEqual(response.status_code, 302)
        history = self.client.get(self.detail, {"history": 4})
        self.assertEqual(len(history.context["history"]), 1)
        self.client.force_login(self.admin)
        page = self.client.get(self.log_url, {"action": Action.ORDER_EDIT, "page": 2})
        self.assertEqual(len(page.context["page"]), 1)
        self.assertContains(page, "action=order_edit&amp;page=1")

    def test_admin_group_change_and_access_denied(self):
        self.client.force_login(self.system)
        response = self.client.post(reverse("admin:auth_group_add"), {"name": "Проверка прав"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.events(response).get().action, Action.REFERENCE_CREATE)
        self.client.force_login(self.director)
        response = self.client.get(f"/institution/{self.other_inst.pk}/")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.events(response).get().result, Result.DENIED)
        self.assertEqual(self.events(response).get().actor_id, self.director.pk)
