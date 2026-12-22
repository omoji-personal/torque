"""Keep browser diagnostics useful without persisting session credentials."""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

_CREDENTIAL_KEYS = {"sid", "sessionid", "frontdoorurl", "accesstoken", "refreshtoken",
                    "oauthtoken", "authorization", "cookie", "password", "confirmationtoken",
                    "csrftoken", "csrf", "nonce", "sfdxauthurl", "authcode",
                    # the one-time value of a single-use sign-in address, when it turns up without its URL,
                    # its companion parameter, and the field the single-access endpoint returns it in
                    "otp", "cshc", "frontdooruri"}
# One definition covers case and separator variants in objects and text.
_KEY_PATTERN = "(?:" + "|".join("[_-]*".join(key) for key in sorted(_CREDENTIAL_KEYS)) + ")"
_SECRET_KEY = re.compile(r"[_-]*" + _KEY_PATTERN, re.I)
_QUERY_SECRET = re.compile(
    rf"(?i)([_-]*{_KEY_PATTERN}\s*(?:[=:]|%(?:25)*3d)\s*)[^\s&\"'<>]+"
)
# A JSON or Python-repr credential field ("accessToken": "..." as sf org display prints it,
# or 'accessToken': '...' from a dict's repr).
_JSON_SECRET = re.compile(
    rf'(?i)((["\'])[_-]*{_KEY_PATTERN}\2'
    r'\s*:\s*)(["\'])(?:(?!\3)[^\\]|\\.)*\3')
# A Salesforce session token by its shape: the org ID, "!" (or %21, %2521) and the token.
_SF_TOKEN = re.compile(r"00D[A-Za-z0-9]{12,15}(?:!|%(?:25)*21)[A-Za-z0-9._\-]+")
_HEADER_SECRET = re.compile(r"(?im)\b(authorization|cookie)\s*[:=]\s*[^\r\n]+")
_BEARER = re.compile(r"(?i)\bBearer\s+[^\s\"'<>]+")
_AUTH_URL = re.compile(r"(?i)force(?::|%(?:25)*3a)(?://|%(?:25)*2f%(?:25)*2f)[^\s\"'<>]+")
# A session URL is removed whole, never left as a live-looking URL with one value masked:
# any http(s) or ws(s) URL (its scheme written plainly or URL-encoded) that goes through
# frontdoor, secur/ or the single-access endpoint (services/oauth2/singleaccess), or
# carries a sid parameter anywhere, a URL-encoded one inside retURL included; and any
# frontdoor.jsp or singleaccess reference without a scheme.
_URL_CHARS = r"[^\s\"'<>]"
_SID_PARAM = r"(?:[?&;#]|%(?:25)*(?:3f|26|3b|23))sid(?:=|%(?:25)*3d)"
_SLASH = r"(?:/|%(?:25)*2f)"
_SINGLE_ACCESS = rf"services{_SLASH}oauth2{_SLASH}singleaccess"
_SESSION_URL = re.compile(
    rf"(?i)(?:https?|wss?)(?::|%(?:25)*3a)(?://|%(?:25)*2f%(?:25)*2f){_URL_CHARS}*?"
    rf"(?:frontdoor\.jsp|secur{_SLASH}|{_SINGLE_ACCESS}|{_SID_PARAM}){_URL_CHARS}*")
_BARE_SIGN_IN = re.compile(rf"(?i)frontdoor\.jsp|{_SINGLE_ACCESS}")
_TOKEN = re.compile(rf"{_URL_CHARS}+")
SESSION_URL_MARK = "[redacted session URL]"


def redact(value):
    """Redact known credential fields/patterns recursively at output boundaries."""
    if isinstance(value, dict):
        return {key: "[REDACTED]" if _SECRET_KEY.fullmatch(str(key)) else redact(item)
                for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    if not isinstance(value, str):
        return value
    if value.lstrip().startswith(("{", "[")):
        try:
            structured = json.loads(value)
        except ValueError:
            pass
        else:
            if isinstance(structured, (dict, list)):
                return json.dumps(redact(structured), ensure_ascii=False)
    value = _AUTH_URL.sub("[REDACTED]", value)
    value = _SESSION_URL.sub(SESSION_URL_MARK, value)
    if _BARE_SIGN_IN.search(value):
        value = _TOKEN.sub(lambda m: SESSION_URL_MARK if _BARE_SIGN_IN.search(m.group()) else m.group(), value)
    value = _JSON_SECRET.sub(lambda m: m.group(1) + m.group(3) + "[REDACTED]" + m.group(3), value)
    value = _SF_TOKEN.sub("[REDACTED]", value)
    value = _HEADER_SECRET.sub(lambda m: m.group(1) + ": [REDACTED]", value)
    value = _BEARER.sub("Bearer [REDACTED]", value)
    return _QUERY_SECRET.sub(lambda m: m.group(1) + "[REDACTED]", value)


def exception_detail(exc: Exception) -> str:
    return redact(f"{type(exc).__name__}: {exc}")


# Leave room for a run directory, a manifest or a screenshot under Windows'
# traditional path limit. A long parent can still require a shorter workspace.
_PATH_BUDGET = 200 if os.name == "nt" else None


def artifact_component(value: str, *, prefix_length: int = 64) -> str:
    """Encode a label as one stable, collision-resistant path component."""
    label = (re.sub(r"[^A-Za-z0-9_-]+", "-", value).strip("-") or "unnamed")[:prefix_length]
    return f"{label}-{hashlib.sha256(value.encode()).hexdigest()[:12]}"


def artifact_child(root: Path, *labels: str) -> Path:
    base = root.resolve()
    child = base
    for label in labels:
        length = 64
        if _PATH_BUDGET is not None:
            units = len(str(child).encode("utf-16-le", errors="surrogatepass")) // 2
            # One separator, a dash and the complete 12-character hash.
            length = max(1, min(length, _PATH_BUDGET - units - 14))
        child = child / artifact_component(label, prefix_length=length)
    if not child.resolve().is_relative_to(base):
        raise ValueError("Browser artifact path escapes the selected workspace")
    return child
