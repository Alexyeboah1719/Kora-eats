"""Mask sensitive values before exception text is logged, audited or returned.

Error messages can accidentally carry secrets: a DB driver error may include the
connection string, a Paystack error may echo the secret key, a JWT may appear in a
token-parsing failure, and tracebacks expose absolute home-directory paths.
mask_sensitive() scrubs those patterns while keeping the useful part of the message.
"""
import re

_PATTERNS: list[tuple[re.Pattern, str]] = [
    # scheme://user:password@host  ->  scheme://***:***@host
    (re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)[^\s/@:]+:[^\s/@]+@"), r"\1***:***@"),
    # key=value / "key": "value" style secrets — the key name may carry prefixes
    # (csrf_token=, paystack_secret_key=, X-Api-Key: ...) and suffixes.
    (re.compile(r"(?i)\b([\w.-]*(?:password|passwd|secret|token|api[_-]?key|authorization|credential|"
                r"session|private[_-]?key)[\w.-]*)(\s*[=:]\s*|\"\s*:\s*\")[^\s,;&\"']+"), r"\1\2***"),
    # Authorization: Bearer xxx / bare Bearer tokens
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"), "Bearer ***"),
    # JWTs (three base64url segments, starts with eyJ)
    (re.compile(r"\beyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\b"), "***"),
    # Paystack-style secret keys
    (re.compile(r"\b[sr]k_(live|test)_[A-Za-z0-9]{8,}\b"), "***"),
    # Resend / generic long API keys labelled in text
    (re.compile(r"(?i)\bre_[A-Za-z0-9]{16,}\b"), "***"),
    # Home-directory paths leak the OS username: /Users/alex/... or /home/alex/...
    (re.compile(r"/(?:Users|home)/[^/\s]+/"), "/***/"),
    (re.compile(r"([A-Za-z]:\\)Users\\[^\\\s]+\\"), r"\1***\\"),
]


def mask_sensitive(text: object) -> str:
    """Return `text` as a string with credentials, tokens and user paths replaced by ***."""
    s = str(text)
    for pattern, repl in _PATTERNS:
        s = pattern.sub(repl, s)
    return s
