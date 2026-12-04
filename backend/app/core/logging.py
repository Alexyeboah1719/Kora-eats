import logging

from app.core.redact import mask_sensitive


class _MaskingFormatter(logging.Formatter):
    """Formats normally, then scrubs secrets/paths from the whole line — including
    exception tracebacks, which can echo connection strings, keys and home paths."""

    def format(self, record: logging.LogRecord) -> str:
        return mask_sensitive(super().format(record))


def setup_logging(debug: bool = False) -> None:
    logging.basicConfig(
        level=logging.DEBUG if debug else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    fmt = _MaskingFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    for handler in logging.getLogger().handlers:
        handler.setFormatter(fmt)
