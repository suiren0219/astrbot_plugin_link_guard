from __future__ import annotations

import re

_URI_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]{0,31})://([^\s<>\"'`]+)")
_SCHEME_RE = re.compile(r"(?i)\b(mailto|tel|sms|geo|sip|sips):([^\s<>\"'`]+)")
_EMAIL_RE = re.compile(
    r"(?<![\w.+-])([\w.!#$%&'*+/=?^`{|}~-]+)@"
    r"((?:[a-z0-9\u0080-\uffff](?:[a-z0-9\u0080-\uffff-]{0,61}"
    r"[a-z0-9\u0080-\uffff])?\.)+"
    r"[a-z\u0080-\uffff]{2,63})(?![\w-])",
    re.IGNORECASE,
)
_DOMAIN_RE = re.compile(
    r"(?<![\w@])"
    r"(?:[a-z0-9\u0080-\uffff](?:[a-z0-9\u0080-\uffff-]{0,61}"
    r"[a-z0-9\u0080-\uffff])?\.)+"
    r"[a-z\u0080-\uffff]{2,63}"
    r"(?::\d{1,5})?",
    re.IGNORECASE,
)
_IPV4_RE = re.compile(r"(?<!\w)(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?(?!\w)")
_DOT_RE = re.compile(r"(?<!\[)\.(?!\])")


def _mask_dots(value: str) -> str:
    return _DOT_RE.sub("[.]", value)


def _mask_uri(match: re.Match[str]) -> str:
    scheme, target = match.groups()
    scheme = scheme.lower()
    safe_scheme = {"http": "hxxp", "https": "hxxps", "hxxp": "hxxp", "hxxps": "hxxps"}.get(scheme)
    prefix = f"{safe_scheme}://" if safe_scheme else f"{scheme}[:]//"
    return prefix + _mask_dots(target)


def _mask_special_scheme(match: re.Match[str]) -> str:
    scheme, target = match.groups()
    return f"{scheme.lower()}[:]" + target


def _mask_email(match: re.Match[str]) -> str:
    local, domain = match.groups()
    return f"{local}[at]{_mask_dots(domain)}"


def neutralize_links(text: str) -> str:
    """把常见网址、域名、IP 和邮件地址改成不可点击的文本。"""
    text = _URI_RE.sub(_mask_uri, text)
    text = _SCHEME_RE.sub(_mask_special_scheme, text)
    text = _EMAIL_RE.sub(_mask_email, text)
    text = _DOMAIN_RE.sub(lambda match: _mask_dots(match.group(0)), text)
    return _IPV4_RE.sub(lambda match: _mask_dots(match.group(0)), text)
