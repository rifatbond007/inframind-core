"""Redact secrets and PII from free text before it leaves a collector (D9, standard 03 §3.4).

Placeholders name the kind of value removed so diagnostic text stays readable:
`[REDACTED:jwt|bearer|email|ip|secret|userinfo]`. Hostnames, ports, error codes and service names are
left alone; they are the evidence. Redaction is idempotent. The LLM stage reuses this module.
"""

from __future__ import annotations

import re
from typing import Any

# Every pattern may start only once per run of the characters it repeats, so a scan is linear in
# the line length. A match that could restart at each `eyJ` of `eyJ-eyJ-...` was quadratic.
_JWT = re.compile(r"(?<![\w-])(?=[\w-]*eyJ)[\w-]+\.[\w-]+\.[\w-]+")
_BEARER = re.compile(r"\bBearer\s+(?!\[REDACTED:)[\w.~+/=-]+", re.IGNORECASE)
# The lookbehind lets a match start only at the beginning of a run of local-part characters.
# Without it the scan restarts at every character of a long token and is quadratic, which would
# stall a collector on one huge log line (a base64 blob, say).
_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
#: Credentials in a URL: `scheme://user:password@host` and `https://<token>@host`.
_URL_USERINFO = re.compile(r"(://)(?!\[REDACTED:)[^\s/@]+@")
# What may stand between a key and its value: an optional (possibly escaped) closing quote, then
# `=` or `:`. This is what makes `"password": "x"` and `{'token': 'x'}` match like `token=x`.
_SEPARATOR = r"""(\\*["']?\s*[=:]\s*)(?!\[REDACTED:)"""
_VALUE = r"""(?:"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|\S+)"""
#: `Authorization: <scheme> <credential>`: the scheme alone is not the secret.
_AUTHORIZATION = re.compile(
    rf"(authorization){_SEPARATOR}[\"']?"
    r"(?:(?:Digest|AWS4-HMAC-SHA256)\s[^\r\n]*"
    r"|(?:Basic|Bearer|Token|ApiKey|Negotiate|NTLM)\s+[^\s\"',;]+)[\"']?",
    re.IGNORECASE,
)
# No word boundary before the key, so `client_secret=` and `AWS_SECRET_ACCESS_KEY=` match too.
_SECRET_PAIR = re.compile(
    r"(password|passwd|passphrase|pwd|secret[_-]?access[_-]?key|secret[_-]?key|secret|token"
    r"|api[_-]?key|access[_-]?key|private[_-]?key|credentials?|authorization)"
    rf"{_SEPARATOR}{_VALUE}",
    re.IGNORECASE,
)


def redact(text: str) -> str:
    """Return `text` with credentials, emails and IPv4 addresses replaced (module docstring)."""
    text = _JWT.sub("[REDACTED:jwt]", text)
    text = _BEARER.sub("[REDACTED:bearer]", text)
    text = _AUTHORIZATION.sub(r"\1\2[REDACTED:secret]", text)
    text = _URL_USERINFO.sub(r"\1[REDACTED:userinfo]@", text)
    text = _EMAIL.sub("[REDACTED:email]", text)
    text = _IPV4.sub("[REDACTED:ip]", text)
    return _SECRET_PAIR.sub(r"\1\2[REDACTED:secret]", text)


def redact_mapping(values: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of `values` with every string value (recursively) redacted; keys are kept."""
    return {key: _redact_value(value) for key, value in values.items()}


def _redact_value(value: Any) -> Any:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return redact_mapping(value)
    if isinstance(value, list | tuple):
        return [_redact_value(item) for item in value]
    return value
