from datetime import timedelta

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.institutions.models import Institution
from apps.prescriptions.models import Order
from apps.test_support import Stage1DataMixin


class DashboardTests(Stage1DataMixin, TestCase):
    def test_one_overdue_order_marks_the_whole_school_at_any_completion_rate(self):
        today = timezone.localdate()
        self.order.deadline_date = today - timedelta(days=1)
        self.order.save()
        self.other_order.deadline_date = self.order.deadline_date
        self.other_order.status = "COMPLETED"
        self.other_order.save()
        self.client.force_login(self.committee)
        for completed in (0, 1):
            with self.subTest(completed=completed):
                if completed:
                    Order.objects.create(
                        number="A-2", institution=self.inst, authority=self.authority,
                        created_by_user=self.committee, issue_date=today, deadline_date=today,
                        status="COMPLETED",
                    )
                response = self.client.get("/")
                cards = {card["id"]: card for card in response.context["institutions"]}
                self.assertEqual(cards[self.inst.pk]["overdue_count"], 1)
                self.assertEqual(cards[self.inst.pk]["progress_percent"], 50 * completed)
                self.assertEqual(cards[self.inst.pk]["bar_color"], "red")
                self.assertNotEqual(cards[self.other_inst.pk]["bar_color"], "red")
                self.assertContains(response, 'class="progress red"')

    def test_queries_do_not_grow_with_institution_count(self):
        self.client.force_login(self.committee)
        with CaptureQueriesContext(connection) as first:
            self.assertEqual(self.client.get('/').status_code, 200)
        for n in range(22):
            Institution.objects.create(name=f'Школа {n}', short_name=f'S-{n}', address='Адрес', institution_type=self.inst.institution_type)
        with CaptureQueriesContext(connection) as second:
            self.assertEqual(self.client.get('/').status_code, 200)
        self.assertEqual(len(first), len(second))
        self.assertLessEqual(len(second), 8)

    def test_scoped_dashboard_access(self):
        self.client.force_login(self.director)
        self.assertEqual(self.client.get('/').status_code, 302)
        response = self.client.get(f'/institution/{self.inst.pk}/')
        self.assertContains(response, 'A-1')
        self.assertNotContains(response, 'B-1')
        self.assertEqual(self.client.get(f'/institution/{self.other_inst.pk}/').status_code, 302)
        for user in (self.unknown, self.unassigned):
            self.client.force_login(user)
            self.assertEqual(self.client.get('/').status_code, 403)
