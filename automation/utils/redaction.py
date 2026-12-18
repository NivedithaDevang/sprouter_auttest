import logging
import os
import re
import tempfile
import zipfile
from pathlib import Path


_SENSITIVE_LABEL = re.compile(
    r"(?i)\b(password|passwd|passphrase|secret|token|api[_-]?key)\b"
    r"(\s*[:=]\s*)(['\"]?)([^\s,'\"<>]+)"
)
_SENSITIVE_KEY = re.compile(r"(?i)(password|passwd|passphrase|secret|token|api[_-]?key)")
_SENSITIVE_VALUES = set()


def register_sensitive_values(values):
    for value in values:
        if value is not None and str(value):
            _SENSITIVE_VALUES.add(str(value))


def register_environment_secrets():
    register_sensitive_values(
        value
        for key, value in os.environ.items()
        if _SENSITIVE_KEY.search(key)
    )


def redact_text(value):
    text = str(value)
    for secret in sorted(_SENSITIVE_VALUES, key=len, reverse=True):
        if secret:
            text = text.replace(secret, "[REDACTED]")
    return _SENSITIVE_LABEL.sub(r"\1\2\3[REDACTED]", text)


def mask_field_value(key, value):
    return "[REDACTED]" if _SENSITIVE_KEY.search(str(key)) else redact_text(value)


class RedactionFilter(logging.Filter):
    def filter(self, record):
        record.msg = redact_text(record.getMessage())
        record.args = ()
        if record.exc_info:
            import traceback

            record.exc_text = redact_text(
                "".join(traceback.format_exception(*record.exc_info))
            )
        return True


class RedactingStream:
    def __init__(self, stream):
        self._stream = stream

    def write(self, text):
        return self._stream.write(redact_text(text))

    def __getattr__(self, name):
        return getattr(self._stream, name)


def redact_file(path: Path):
    if not path.is_file():
        return
    content = path.read_text(encoding="utf-8", errors="replace")
    redacted = redact_text(content)
    redacted = re.sub(
        r"(?is)(<th\b[^>]*>[^<]*\b(?:password|passwd|passphrase)\b[^<]*</th>\s*"
        r"<td\b[^>]*>).*?(</td>)",
        r"\1[REDACTED]\2",
        redacted,
    )
    if redacted != content:
        path.write_text(redacted, encoding="utf-8")


def redact_trace_zip(path: Path):
    if not path.is_file():
        return
    descriptor, temporary_path = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
    )
    os.close(descriptor)
    try:
        with zipfile.ZipFile(path, "r") as source, zipfile.ZipFile(
            temporary_path, "w", compression=zipfile.ZIP_DEFLATED
        ) as target:
            for entry in source.infolist():
                data = source.read(entry.filename)
                for secret in sorted(_SENSITIVE_VALUES, key=len, reverse=True):
                    if secret:
                        data = data.replace(
                            secret.encode("utf-8"),
                            b"[REDACTED]",
                        )
                target.writestr(entry, data)
        os.replace(temporary_path, path)
    finally:
        if os.path.exists(temporary_path):
            os.unlink(temporary_path)


def redact_report_artifacts(report_dir: Path):
    for log_path in (report_dir / "execution.log", report_dir / "logs" / "execution.log"):
        redact_file(log_path)
    redact_file(report_dir / "html" / "report.html")
    redact_trace_zip(report_dir / "traces" / "trace.zip")