"""Logging setup: one JSON object per line outside dev, plain text in dev.

Messages and tracebacks are scrubbed of phone numbers and emails, because log
storage belongs to the hosting provider.
"""

import json
import logging
import sys
from datetime import UTC, datetime

from frontdesk.observability import scrub_pii

FIELDS = ("rid", "method", "route", "status", "ms")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": scrub_pii(record.getMessage()),
        }
        out.update({k: getattr(record, k) for k in FIELDS if hasattr(record, k)})
        if record.exc_info:
            out["exc"] = scrub_pii(self.formatException(record.exc_info))
        return json.dumps(out, default=str, ensure_ascii=False)


def setup_logging(json_logs: bool) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        JsonFormatter()
        if json_logs
        else logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    )
    app_log = logging.getLogger("frontdesk")
    app_log.handlers = [handler]
    app_log.setLevel(logging.INFO)
    app_log.propagate = False
    if json_logs:
        # The app writes its own request line. The server's access log would also
        # record raw paths, which contain the buyer's private conversation id.
        logging.getLogger("uvicorn.access").disabled = True
