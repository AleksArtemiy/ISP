"""
Regression tests for PR #17 profile and notification hardening.

The tests cover the security and business-rule gaps introduced by the
profile/notifications feature without touching the developer's working DB.
Django creates and destroys a separate test database for this module.
"""

import io
import tempfile
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from PIL import Image

from apps.accounts.context_processors import notifications
from apps.accounts.forms import MAX_AVATAR_BYTES
from apps.accounts.models import User
from apps.prescriptions.deadlines import warning_end
from apps.prescriptions.models import Order
from apps.test_support import Stage1DataMixin


def image_upload(
    name="avatar.png",
    image_format="PNG",
    size=(32, 32),
):
    """Build a real in-memory image upload for profile tests."""
    output = io.BytesIO()
    mode = "RGB"
    Image.new(mode, size, "white").save(
        output,
        format=image_format,
    )
    return SimpleUploadedFile(
        name,
        output.getvalue(),
        content_type=f"image/{image_format.lower()}",
    )


class NotificationContextTests(Stage1DataMixin, TestCase):
    """RBAC, working-day and category-balance tests for notifications."""

    def setUp(self):
        self.factory = RequestFactory()

    def request_for(self, user):
        request = self.factory.get("/")
        request.user = user
        return request

    def set_deadlines(self, today):
        self.order.deadline_date = today - timedelta(days=1)
        self.order.save(update_fields=["deadline_date"])

        self.other_order.deadline_date = warning_end(today)
        self.other_order.save(update_fields=["deadline_date"])

    def test_global_roles_receive_all_institutions(self):
        today = date(2026, 12, 18)
        self.set_deadlines(today)

        with patch(
            "apps.accounts.context_processors.timezone.localdate",
            return_value=today,
        ):
            for user in (
                self.committee,
                self.admin,
                self.system,
            ):
                with self.subTest(user=user.email):
                    items = notifications(
                        self.request_for(user)
                    )["notifications"]
                    urls = {item["url"] for item in items}

                    self.assertIn(
                        reverse(
                            "prescriptions:order_detail",
                            args=[self.order.pk],
                        ),
                        urls,
                    )
                    self.assertIn(
                        reverse(
                            "prescriptions:order_detail",
                            args=[self.other_order.pk],
                        ),
                        urls,
                    )

    def test_director_receives_only_own_institution(self):
        today = date(2026, 12, 18)
        self.set_deadlines(today)

        with patch(
            "apps.accounts.context_processors.timezone.localdate",
            return_value=today,
        ):
            items = notifications(
                self.request_for(self.director)
            )["notifications"]

        urls = {item["url"] for item in items}
        self.assertIn(
            reverse(
                "prescriptions:order_detail",
                args=[self.order.pk],
            ),
            urls,
        )
        self.assertNotIn(
            reverse(
                "prescriptions:order_detail",
                args=[self.other_order.pk],
            ),
            urls,
        )

    def test_unknown_role_with_institution_and_unassigned_director_get_nothing(self):
        self.unknown.institution = self.inst
        self.unknown.save(update_fields=["institution"])

        for user in (
            self.unknown,
            self.unassigned,
        ):
            with self.subTest(user=user.email):
                self.assertEqual(
                    notifications(
                        self.request_for(user)
                    )["notifications"],
                    [],
                )

    def test_warning_window_uses_ten_working_days(self):
        # Friday + ten Monday-Friday workdays is farther than ten
        # calendar days, so this catches accidental timedelta(days=10).
        today = date(2026, 12, 18)
        deadline = warning_end(today)
        self.assertGreater(
            (deadline - today).days,
            10,
        )

        self.order.deadline_date = deadline
        self.order.save(update_fields=["deadline_date"])
        self.other_order.status = "COMPLETED"
        self.other_order.save(update_fields=["status"])

        with patch(
            "apps.accounts.context_processors.timezone.localdate",
            return_value=today,
        ):
            items = notifications(
                self.request_for(self.committee)
            )["notifications"]

        self.assertEqual(
            len(items),
            1,
        )
        self.assertIn(
            "10 раб. дн.",
            items[0]["message"],
        )

    def test_overdue_items_do_not_starve_expiring_items_and_use_one_sql_query(self):
        today = date(2026, 12, 18)
        self.order.status = "COMPLETED"
        self.order.save(update_fields=["status"])
        self.other_order.status = "COMPLETED"
        self.other_order.save(update_fields=["status"])

        for index in range(8):
            Order.objects.create(
                number=f"OD-{index}",
                institution=self.inst,
                authority=self.authority,
                created_by_user=self.committee,
                status="IN_PROGRESS",
                issue_date=today - timedelta(days=30),
                deadline_date=today - timedelta(days=index + 1),
            )

        for index in range(3):
            Order.objects.create(
                number=f"EX-{index}",
                institution=self.inst,
                authority=self.authority,
                created_by_user=self.committee,
                status="IN_PROGRESS",
                issue_date=today - timedelta(days=30),
                deadline_date=today + timedelta(days=index + 1),
            )

        # Prime the relation cache so the assertion measures the
        # notification query itself, not lazy-loading request.user.role.
        _ = self.committee.role

        with patch(
            "apps.accounts.context_processors.timezone.localdate",
            return_value=today,
        ):
            with self.assertNumQueries(1):
                items = notifications(
                    self.request_for(self.committee)
                )["notifications"]

        overdue = [
            item
            for item in items
            if item["title"] == "Просрочено предписание"
        ]
        expiring = [
            item
            for item in items
            if item["title"] == "Скоро истекает срок"
        ]

        self.assertEqual(
            len(overdue),
            5,
        )
        self.assertEqual(
            len(expiring),
            3,
        )


class ProfileTests(Stage1DataMixin, TestCase):
    """Server-side profile validation and private avatar delivery."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.media_settings = override_settings(
            MEDIA_ROOT=self.temp.name,
        )
        self.media_settings.enable()
        self.addCleanup(self.media_settings.disable)

        self.client.force_login(self.committee)
        self.profile_url = reverse("accounts:profile")
        self.avatar_url = reverse("accounts:avatar")

    def payload(self, **overrides):
        data = {
            "first_name": self.committee.first_name or "Иван",
            "last_name": self.committee.last_name or "Иванов",
            "patronymic": self.committee.patronymic or "",
            "email": self.committee.email,
            "phone": self.committee.phone or "",
        }
        data.update(overrides)
        return data

    def test_profile_requires_authentication(self):
        self.client.logout()
        response = self.client.get(self.profile_url)
        self.assertEqual(
            response.status_code,
            302,
        )

    def test_profile_updates_allowed_fields_only(self):
        original_role_id = self.committee.role_id
        original_institution_id = self.committee.institution_id

        response = self.client.post(
            self.profile_url,
            {
                **self.payload(
                    first_name="НовоеИмя",
                    last_name="НоваяФамилия",
                    phone="+7 900 000-00-00",
                ),
                # These parameters must be ignored by ModelForm.
                "role": self.roles["ADMIN"].pk,
                "institution": self.other_inst.pk,
                "is_staff": "on",
                "is_superuser": "on",
            },
        )

        self.assertEqual(
            response.status_code,
            302,
        )

        self.committee.refresh_from_db()
        self.assertEqual(
            self.committee.first_name,
            "НовоеИмя",
        )
        self.assertEqual(
            self.committee.last_name,
            "НоваяФамилия",
        )
        self.assertEqual(
            self.committee.phone,
            "+7 900 000-00-00",
        )
        self.assertEqual(
            self.committee.role_id,
            original_role_id,
        )
        self.assertEqual(
            self.committee.institution_id,
            original_institution_id,
        )
        self.assertFalse(
            self.committee.is_staff,
        )
        self.assertFalse(
            self.committee.is_superuser,
        )

    def test_duplicate_email_is_validation_error_not_500(self):
        old_email = self.committee.email

        response = self.client.post(
            self.profile_url,
            self.payload(
                email=self.other_director.email.upper(),
            ),
        )

        self.assertEqual(
            response.status_code,
            200,
        )
        self.assertIn(
            "email",
            response.context["form"].errors,
        )
        self.assertContains(
            response,
            "Пользователь с таким email уже существует.",
        )

        self.committee.refresh_from_db()
        self.assertEqual(
            self.committee.email,
            old_email,
        )

    def test_invalid_email_is_rejected_server_side(self):
        response = self.client.post(
            self.profile_url,
            self.payload(
                email="not-an-email",
            ),
        )

        self.assertEqual(
            response.status_code,
            200,
        )
        self.assertIn(
            "email",
            response.context["form"].errors,
        )

    def test_valid_avatar_is_normalized_and_served_by_authenticated_endpoint(self):
        response = self.client.post(
            self.profile_url,
            {
                **self.payload(),
                "avatar": image_upload(),
            },
        )

        self.assertEqual(
            response.status_code,
            302,
        )

        self.committee.refresh_from_db()
        self.assertTrue(
            self.committee.avatar.name.startswith("avatars/"),
        )
        self.assertTrue(
            self.committee.avatar.name.endswith(".png"),
        )

        avatar_response = self.client.get(self.avatar_url)
        self.assertEqual(
            avatar_response.status_code,
            200,
        )
        self.assertEqual(
            avatar_response["Content-Type"],
            "image/png",
        )
        self.assertEqual(
            avatar_response["X-Content-Type-Options"],
            "nosniff",
        )
        self.assertIn(
            "private",
            avatar_response["Cache-Control"],
        )

        body = b"".join(
            avatar_response.streaming_content
        )
        with Image.open(io.BytesIO(body)) as image:
            image.verify()

    def test_html_disguised_as_image_is_rejected(self):
        response = self.client.post(
            self.profile_url,
            {
                **self.payload(),
                "avatar": SimpleUploadedFile(
                    "avatar.jpg",
                    b"<html><script>alert(1)</script></html>",
                    content_type="image/jpeg",
                ),
            },
        )

        self.assertEqual(
            response.status_code,
            200,
        )
        self.assertIn(
            "avatar",
            response.context["form"].errors,
        )

        self.committee.refresh_from_db()
        self.assertFalse(
            bool(self.committee.avatar),
        )

    def test_avatar_size_limit_is_enforced_before_image_decode(self):
        response = self.client.post(
            self.profile_url,
            {
                **self.payload(),
                "avatar": SimpleUploadedFile(
                    "too-large.png",
                    b"x" * (MAX_AVATAR_BYTES + 1),
                    content_type="image/png",
                ),
            },
        )

        self.assertEqual(
            response.status_code,
            200,
        )
        self.assertContains(
            response,
            "Размер аватара не должен превышать 5 МБ.",
        )

    def test_gif_avatar_is_rejected(self):
        response = self.client.post(
            self.profile_url,
            {
                **self.payload(),
                "avatar": image_upload(
                    name="avatar.gif",
                    image_format="GIF",
                ),
            },
        )

        self.assertEqual(
            response.status_code,
            200,
        )
        self.assertContains(
            response,
            "Разрешены только изображения JPEG, PNG и WebP.",
        )

    def test_replacing_avatar_deletes_old_file(self):
        first = self.client.post(
            self.profile_url,
            {
                **self.payload(),
                "avatar": image_upload(),
            },
        )
        self.assertEqual(
            first.status_code,
            302,
        )

        self.committee.refresh_from_db()
        old_name = self.committee.avatar.name
        old_path = Path(self.temp.name, old_name)
        self.assertTrue(
            old_path.exists(),
        )

        second = self.client.post(
            self.profile_url,
            {
                **self.payload(),
                "avatar": image_upload(
                    name="second.jpg",
                    image_format="JPEG",
                ),
            },
        )
        self.assertEqual(
            second.status_code,
            302,
        )

        self.committee.refresh_from_db()
        self.assertNotEqual(
            self.committee.avatar.name,
            old_name,
        )
        self.assertFalse(
            old_path.exists(),
        )

    def test_avatar_endpoint_requires_authentication(self):
        self.client.logout()
        response = self.client.get(self.avatar_url)
        self.assertEqual(
            response.status_code,
            302,
        )

    @override_settings(DEBUG=True)
    def test_media_root_is_not_public_even_in_debug(self):
        self.client.post(
            self.profile_url,
            {
                **self.payload(),
                "avatar": image_upload(),
            },
        )
        self.committee.refresh_from_db()

        response = self.client.get(
            f"/media/{self.committee.avatar.name}"
        )
        self.assertEqual(
            response.status_code,
            404,
        )

    def test_profile_template_uses_protected_avatar_url(self):
        self.client.post(
            self.profile_url,
            {
                **self.payload(),
                "avatar": image_upload(),
            },
        )

        response = self.client.get(self.profile_url)
        self.assertContains(
            response,
            self.avatar_url,
        )
        self.assertNotContains(
            response,
            "/media/avatars/",
        )

    def test_settings_page_does_not_fake_persistence(self):
        response = self.client.get(
            reverse("accounts:settings")
        )
        self.assertEqual(
            response.status_code,
            200,
        )
        self.assertContains(
            response,
            "В разработке",
        )
        self.assertNotContains(
            response,
            "(демо)",
        )


class ProfileFormIsolationTests(TestCase):
    """Small form-level checks that do not depend on Stage1 fixtures."""

    def test_avatar_field_does_not_expose_role_or_system_flags(self):
        from apps.accounts.forms import ProfileForm

        self.assertEqual(
            set(ProfileForm.Meta.fields),
            {
                "first_name",
                "last_name",
                "patronymic",
                "email",
                "phone",
                "avatar",
            },
        )
