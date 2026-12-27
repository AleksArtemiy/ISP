from django.contrib.admin.forms import AdminAuthenticationForm
from django.core.exceptions import ValidationError

from apps.audit.events import Action, Result, observation

from .throttling import release_login_attempt, reserve_login_attempt


class ThrottledAdminAuthenticationForm(AdminAuthenticationForm):
    """Use the same failure budget on Django's alternative login endpoint."""

    def clean(self):
        email = self.cleaned_data.get("username")
        if not email or not self.cleaned_data.get("password"):
            observation(self.request, Action.LOGIN, result=Result.DENIED, details="Не заполнены поля входа")
            return super().clean()
        attempt = reserve_login_attempt(self.request, email)
        if attempt is None:
            observation(self.request, Action.LOGIN, result=Result.DENIED, details="Превышен лимит попыток")
            raise ValidationError(
                "Слишком много попыток входа. Повторите через 15 минут.",
                code="rate_limited",
            )
        try:
            return super().clean()
        except ValidationError:
            observation(self.request, Action.LOGIN, result=Result.DENIED, details="Вход в Django отклонён")
            raise
        finally:
            # A valid password must not consume budget even if the account
            # lacks is_staff and the standard admin form rejects admission.
            if self.user_cache is not None:
                release_login_attempt(attempt)
