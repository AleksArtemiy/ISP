from django.contrib.auth.signals import user_logged_in, user_logged_out
from django.dispatch import receiver

from .events import Action, actor_snapshot, observation


@receiver(user_logged_in)
def login_event(sender, request, user, **kwargs):
    if hasattr(request, "request_id"):
        request.audit_actor = actor_snapshot(user)
        observation(request, Action.LOGIN)


@receiver(user_logged_out)
def logout_event(sender, request, user, **kwargs):
    if hasattr(request, "request_id") and user is not None:
        request.audit_actor = actor_snapshot(user)
        observation(request, Action.LOGOUT)
