import logging
import re
from sentinelstack.gateway.context import get_context

_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)
_KV_SECRET_RE = re.compile(
    r"((?:password|passwd|secret|secret_key|api_key|authorization|token)\s*[=:]\s*)([^\s,;\"']+)",
    re.IGNORECASE,
)
_EXC_FORMATTER = logging.Formatter()


def redact_sensitive_text(text: str) -> str:
    """Redact bearer tokens and common secret key/value pairs from log text."""
    if not isinstance(text, str):
        return text
    redacted = _BEARER_RE.sub(r"\1[REDACTED]", text)
    redacted = _KV_SECRET_RE.sub(r"\1[REDACTED]", redacted)
    return redacted


class SensitiveDataFilter(logging.Filter):
    """Logging filter that attaches request_id and redacts sensitive substrings."""

    def filter(self, record: logging.LogRecord) -> bool:
        ctx = get_context()
        record.request_id = ctx.request_id if ctx else "-"
        if record.args:
            try:
                formatted = record.getMessage()
                record.msg = redact_sensitive_text(formatted)
                record.args = ()
            except Exception:
                if isinstance(record.msg, str):
                    record.msg = redact_sensitive_text(record.msg)
        elif isinstance(record.msg, str):
            record.msg = redact_sensitive_text(record.msg)

        if record.exc_text:
            record.exc_text = redact_sensitive_text(record.exc_text)
        elif record.exc_info:
            try:
                formatted_exc = _EXC_FORMATTER.formatException(record.exc_info)
                record.exc_text = redact_sensitive_text(formatted_exc)
                record.exc_info = None
            except Exception:
                pass
        return True
