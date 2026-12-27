import logging
import time
from uuid import uuid4

from django.db import DatabaseError

from .events import Action, Result, actor_snapshot, observation, request_subject

logger = logging.getLogger("apps.audit.requests")


class AuditMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        started = time.monotonic()
        request.request_id = uuid4()
        request.audit_actor = None
        response = self.get_response(request)
        response["X-Request-ID"] = str(request.request_id)
        match = request.resolver_match
        route = match.view_name if match else "unresolved"
        status = response.status_code
        if match or status >= 500:
            logger.info("request_id=%s route=%s status=%d duration_ms=%.1f",
                        request.request_id, route, status, (time.monotonic() - started) * 1000)
        if status >= 400 and request.audit_actor is None:
            try:
                request.audit_actor = actor_snapshot(getattr(request, "user", None))
            except DatabaseError:
                request.audit_actor = actor_snapshot(None)
                logger.error("request_id=%s actor_lookup_failed", request.request_id)
        if status >= 500:
            observation(request, Action.REQUEST, result=Result.ERROR,
                        subject=request_subject(request), details=f"Ошибка сервера HTTP {status}")
        elif status == 403 or (status == 404 and match and route != "accounts:avatar"):
            if getattr(request, "missing_document", False):
                return response
            details = "Доступ запрещён" if status == 403 else "Объект не найден или недоступен"
            observation(request, Action.ACCESS, result=Result.DENIED,
                        subject=request_subject(request), details=f"{details} · HTTP {status}")
        elif status in (400, 405, 413):
            observation(request, Action.REQUEST, result=Result.DENIED,
                        subject=request_subject(request), details=f"Запрос отклонён · HTTP {status}")
        return response

    def process_view(self, request, view_func, view_args, view_kwargs):
        if request.method == "POST" or request.resolver_match.namespace == "prescriptions":
            request.audit_actor = actor_snapshot(request.user)
        return None
