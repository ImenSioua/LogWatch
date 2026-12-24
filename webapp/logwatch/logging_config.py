"""Logs applicatifs au format JSON avec trace_id (LW-40, LW-65)."""
import json
import logging
import sys
from datetime import datetime, timezone

from flask import g, has_request_context


class TraceIdFilter(logging.Filter):
    """Ajoute le trace_id de la requete courante a chaque log."""

    def filter(self, record):
        trace_id = "-"
        if has_request_context():
            trace_id = g.get("trace_id", "-")
        record.trace_id = trace_id
        return True


class JsonFormatter(logging.Formatter):
    """Une ligne = un objet JSON (timestamp, level, logger, message, context, trace_id)."""

    def format(self, record):
        payload = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc)
            .isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "context": getattr(record, "context", {}),
            "trace_id": getattr(record, "trace_id", "-"),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def setup_logging(level="INFO"):
    root = logging.getLogger()
    root.handlers.clear()
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(TraceIdFilter())
    root.addHandler(handler)
    root.setLevel(level)
