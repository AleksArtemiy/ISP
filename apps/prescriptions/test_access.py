import tempfile
from pathlib import Path
from unittest.mock import patch

from django.db import IntegrityError
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.test_support import Stage1DataMixin
from .models import File, Order, OrderViolation, Violation
from .test_files import pdf_upload


class PrescriptionAccessTests(Stage1DataMixin, TestCase):
    def test_responsibility_follows_active_directors_and_preserves_the_author(self):
        self.director.last_name = "Иванова"
        self.director.first_name = "Мария"
        self.director.save()
        self.other_director.last_name = "Петров"
        self.other_director.first_name = "Иван"
        self.other_director.save()
        self.client.force_login(self.committee)
        detail = reverse("prescriptions:order_detail", args=[self.order.pk])
        edit = reverse("prescriptions:order_update", args=[self.order.pk])
        create = reverse("prescriptions:order_create")
        for url in ("/", f"/institution/{self.inst.pk}/", detail, edit):
            self.assertContains(self.client.get(url), "Иванова Мария")
        self.assertEqual(self.client.get(create).context["form"].directors_by_institution, {
            str(self.inst.pk): "Иванова Мария",
            str(self.other_inst.pk): "Петров Иван",
        })
        self.other_director.institution = self.inst
        self.other_director.save()
        self.assertContains(self.client.get(detail), "Иванова Мария, Петров Иван")
        self.director.is_active = False
        self.director.save()
        response = self.client.get(detail)
        self.assertNotContains(response, "Иванова Мария")
        self.assertContains(response, "Петров Иван")
        self.assertEqual(response.context["order"].created_by_user_id, self.committee.pk)
        self.assertContains(self.client.get(create, {"institution": self.other_inst.pk}), "Директор не назначен")

    def test_multiline_violation_roundtrip_and_director_scope(self):
        self.client.force_login(self.director)
        text = "Обеспечить устранение дефектов покрытия.\n" + "Проверить территорию учреждения. " * 12
        response = self.client.post("/prescriptions/create/", self.payload(**{"violations-0-text": text}))
        self.assertEqual(response.status_code, 302)
        order = Order.objects.get(number="CREATED")
        self.assertEqual(order.order_violations.get().violation.description, text.strip())
        form = self.client.get(f"/prescriptions/update/{order.pk}/")
        self.assertContains(form, "<textarea")
        self.assertContains(form, text.strip())
        self.assertNotContains(form, self.other_director.email)
        self.assertEqual(form.context["form"].responsible, self.director.email)

    def test_autocomplete_does_not_disclose_other_institution_violations(self):
        violation = Violation.objects.create(description='PRIVATE-B-ONLY')
        OrderViolation.objects.create(order=self.other_order, violation=violation)
        self.client.force_login(self.director)
        for path in ('/prescriptions/create/', f'/prescriptions/update/{self.order.pk}/'):
            self.assertNotContains(self.client.get(path), 'PRIVATE-B-ONLY')

    def payload(self, **extra):
        value = {'number': 'CREATED', 'institution': self.other_inst.pk, 'authority': self.authority.pk,
                 'created_by_user': self.admin.pk, 'status': 'COMPLETED', 'issue_date': '2026-01-01',
                 'deadline_date': '2026-12-01', 'violations-TOTAL_FORMS': 1,
                 'violations-INITIAL_FORMS': 0, 'violations-0-text': 'Violation'}
        value.update(extra)
        return value

    def test_read_and_write_matrix(self):
        for user, allowed in ((self.admin, True), (self.system, True), (self.committee, True),
                              (self.director, True), (self.unknown, False), (self.unassigned, False)):
            self.client.force_login(user)
            for path in ('/prescriptions/create/', f'/prescriptions/{self.order.pk}/',
                         f'/prescriptions/update/{self.order.pk}/', f'/prescriptions/complete/{self.order.pk}/'):
                self.assertEqual(self.client.get(path).status_code, 200 if allowed else 403)
        self.client.logout()
        self.assertEqual(self.client.get('/prescriptions/create/').status_code, 302)

    def test_director_cannot_access_other_order_even_by_post(self):
        self.client.force_login(self.director)
        for path in (f'/prescriptions/{self.other_order.pk}/', f'/prescriptions/update/{self.other_order.pk}/'):
            self.assertEqual(self.client.get(path).status_code, 404)
            self.assertEqual(self.client.post(path, self.payload()).status_code, 404 if '/update/' in path else 405)
        self.assertEqual(self.client.post(f'/prescriptions/complete/{self.other_order.pk}/', {'report': pdf_upload()}).status_code, 403)
        self.client.force_login(self.other_director)
        self.assertEqual(self.client.get(f'/prescriptions/{self.other_order.pk}/').status_code, 200)
        self.assertEqual(self.client.get(f'/prescriptions/{self.order.pk}/').status_code, 404)

    def test_post_tampering_on_create_and_update(self):
        self.client.force_login(self.director)
        response = self.client.post('/prescriptions/create/?institution=' + str(self.other_inst.pk), self.payload())
        self.assertEqual(response.status_code, 302)
        order = Order.objects.get(number='CREATED')
        self.assertEqual((order.institution_id, order.created_by_user_id, order.status), (self.inst.pk, self.director.pk, 'NEW'))
        self.assertEqual(self.client.post(f'/prescriptions/update/{self.order.pk}/', self.payload(number=self.order.number)).status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual((self.order.institution_id, self.order.created_by_user_id, self.order.status), (self.inst.pk, self.committee.pk, 'NEW'))

    def test_creator_immutable_for_committee(self):
        self.client.force_login(self.admin)
        response = self.client.post(f'/prescriptions/update/{self.order.pk}/', self.payload(number=self.order.number, status='NEW'))
        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual(self.order.created_by_user_id, self.committee.pk)

    def test_complete_requires_saved_valid_report_and_is_atomic(self):
        self.client.force_login(self.director)
        path = f'/prescriptions/complete/{self.order.pk}/'
        self.assertEqual(self.client.post(path).status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, 'NEW')
        with tempfile.TemporaryDirectory() as folder, override_settings(MEDIA_ROOT=folder):
            with patch.object(Order, 'save', side_effect=IntegrityError('injected')):
                with self.assertRaises(IntegrityError):
                    self.client.post(path, {'report': pdf_upload()})
            self.order.refresh_from_db()
            self.assertEqual(self.order.status, 'NEW')
            self.assertEqual(File.objects.count(), 0)
            self.assertEqual(list(Path(folder).rglob('*.pdf')), [])
            self.assertEqual(self.client.post(path, {'report': pdf_upload()}).status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, 'COMPLETED')
        self.assertEqual(self.order.files.count(), 1)

    def test_create_database_failure_leaves_no_partial_order_or_violation(self):
        self.client.force_login(self.committee)
        before = (Order.objects.count(), Violation.objects.count(), OrderViolation.objects.count())
        with patch('apps.prescriptions.views.OrderViolation.objects.create', side_effect=IntegrityError('injected')):
            with self.assertRaises(IntegrityError):
                self.client.post('/prescriptions/create/', self.payload(status='NEW'))
        self.assertEqual((Order.objects.count(), Violation.objects.count(), OrderViolation.objects.count()), before)

    def test_repeated_and_historical_duplicate_violation_texts_do_not_crash(self):
        Violation.objects.create(description='Repeat')
        Violation.objects.create(description='Repeat')
        self.client.force_login(self.committee)
        response = self.client.post('/prescriptions/create/', self.payload(status='NEW',
            **{'violations-TOTAL_FORMS': 2, 'violations-0-text': 'Repeat', 'violations-1-text': 'Repeat'}))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Order.objects.get(number='CREATED').order_violations.count(), 1)


class DashboardRegistryTests(Stage1DataMixin, TestCase):
    def test_removed_registry_url_returns_404_for_every_role(self):
        self.assertEqual(self.client.get('/prescriptions/').status_code, 404)
        for user in (self.committee, self.admin, self.system, self.director, self.unknown, self.unassigned):
            with self.subTest(user=user.email):
                self.client.force_login(user)
                self.assertEqual(self.client.get('/prescriptions/').status_code, 404)
                self.assertEqual(self.client.get('/prescriptions/?page=2').status_code, 404)

    def test_dashboard_contains_all_orders_for_live_search(self):
        self.client.force_login(self.committee)
        for n in range(25):
            Order.objects.create(number=f'A&{n}', institution=self.inst, authority=self.authority,
                created_by_user=self.committee, issue_date=self.order.issue_date, deadline_date=self.order.deadline_date)
        response = self.client.get('/')
        self.assertEqual(len(response.context['prescriptions']), 27)
        self.assertContains(response, 'id="globalSearch"')
        self.assertContains(response, 'A&amp;24')
        self.assertContains(response, self.order.number)
