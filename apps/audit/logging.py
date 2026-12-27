import logging
import traceback
from pathlib import Path


class RequestLogFormatter(logging.Formatter):
    """Данные исключений могут включать SQL, пароли и значения полей формы."""

    def format(self, record):
        request = getattr(record, "request", None)
        if request is None:
            return super().format(record)
        match = getattr(request, "resolver_match", None)
        route = match.view_name if match else "unresolved"
        request_id = getattr(request, "request_id", "-")
        status = getattr(record, "status_code", "-")
        message = (
            f"{self.formatTime(record)} {record.levelname} {record.name} "
            f"request_id={request_id} route={route} status={status}"
        )
        if record.exc_info:
            error, _, tb = record.exc_info
            frames = traceback.extract_tb(tb)
            trace = " -> ".join(f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in frames)
            message += f" exception={error.__name__} trace={trace}"
        return message
