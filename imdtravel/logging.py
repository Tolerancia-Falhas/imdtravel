import json
import logging
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

SERVICE_NAME = "imdtravel"
current_cid: ContextVar[str | None] = ContextVar("current_cid", default=None)

_logger = logging.getLogger("imdtravel")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        cid = getattr(record, "cid", None)
        if cid is None:
            cid = current_cid.get()

        event = getattr(record, "event", None)
        if event is None:
            event = "server.error" if (record.exc_info or record.levelno >= logging.ERROR) else "server.log"

        ms = getattr(record, "ms", 0)
        payload: dict[str, Any] = {
            "ts": ts,
            "svc": SERVICE_NAME,
            "cid": cid,
            "event": event,
            "ms": ms,
        }

        extra_fields = getattr(record, "fields", None)
        if isinstance(extra_fields, dict):
            for key, value in extra_fields.items():
                if value is not None:
                    payload[key] = value
        else:
            payload["level"] = record.levelname
            payload["message"] = record.getMessage()

        if record.exc_info and record.exc_info[0] is not None:
            payload.setdefault("error", record.exc_info[0].__name__)
            if record.exc_info[1] is not None:
                payload.setdefault("detail", str(record.exc_info[1]))

        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def configure_logging() -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())

    for logger_name in ("imdtravel", "uvicorn", "uvicorn.error"):
        logger = logging.getLogger(logger_name)
        logger.handlers = [handler]
        logger.setLevel(logging.INFO)
        logger.propagate = False

    access_logger = logging.getLogger("uvicorn.access")
    access_logger.handlers = []
    access_logger.disabled = True
    access_logger.propagate = False


def log_event(*, cid: str | None, event: str, ms: int, **fields: Any) -> None:
    _logger.info(
        event,
        extra={
            "cid": cid,
            "event": event,
            "ms": ms,
            "fields": fields,
        },
    )
