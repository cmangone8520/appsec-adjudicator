"""Checks for model settings that reach the network: keys, auth headers, extra headers and query parameters for
custom endpoints. Keys live in .env (see keys.py); everything here is stored with the model and isn't secret."""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlparse

from .llm import credentials_status
from .llm.base import redact

# Providers that authenticate with an API key, and the shared .env variable each uses when a model has no own key.
SHARED_KEY = {
    "anthropic": "ANTHROPIC_API_KEY",
    "anthropic-foundry": "ANTHROPIC_FOUNDRY_API_KEY",
    "openai": "OPENAI_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "openai-compatible": "OPENAI_COMPATIBLE_API_KEY",
    "anthropic-compatible": "",
}
CUSTOM = ("openai-compatible", "anthropic-compatible")  # endpoints you choose: base URL, auth, headers, query
MAX_EXTRAS = 10

_TOKEN = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]{1,64}$")   # an HTTP header name
_QUERY_NAME = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
_VALUE = re.compile(r"^[\x20-\x7e]{0,500}$")                 # printable, no line breaks
# Set by the HTTP client or by the auth settings; an extra header must not replace them.
_FIXED_HEADERS = {"host", "content-length", "content-type", "transfer-encoding", "connection", "cookie",
                  "authorization", "proxy-authorization", "x-api-key", "api-key"}


class ConfigError(ValueError):
    pass


def check_base_url(url: str) -> str:
    """An http(s) address that parses completely (host, port), so it can be used and shown later."""
    url = (url or "").strip().rstrip("/")
    try:
        u = urlparse(url)
        ok = u.scheme in ("http", "https") and bool(u.hostname) and (u.port is None or u.port > 0)
    except ValueError:
        ok = False
    if not ok or any(c.isspace() for c in url):
        raise ConfigError("Give the API's base URL, for example https://llm.example.com/v1 or "
                          "http://localhost:11434/v1")
    return u.scheme + url[url.index(":"):]  # the scheme in lower case (HTTPS:// -> https://), the rest as typed


def check_auth_header(name: str) -> str:
    name = (name or "").strip()
    if name and not _TOKEN.match(name):
        raise ConfigError("The auth header must be a header name, for example Authorization, api-key or X-API-Key")
    if name.lower() in _FIXED_HEADERS - {"authorization", "x-api-key", "api-key"}:
        raise ConfigError(f"{name} can't carry the key")
    return name


def _no_secret(kind: str, value: str) -> None:
    if redact(value) != value:
        raise ConfigError(f"That {kind} looks like a key or token. Put keys in the API key field: it's saved to "
                          ".env, while headers and query parameters are stored with the model and shown here.")


def check_headers(headers: dict[str, str], auth_header: str) -> dict[str, str]:
    if len(headers) > MAX_EXTRAS:
        raise ConfigError(f"At most {MAX_EXTRAS} extra headers")
    out = {}
    for k, v in headers.items():
        k, v = k.strip(), str(v).strip()
        if not _TOKEN.match(k):
            raise ConfigError(f"“{k[:40]}” isn't a valid header name")
        if k.lower() in _FIXED_HEADERS or (auth_header and k.lower() == auth_header.lower()):
            raise ConfigError(f"The {k} header is set by the app. Use the API key and auth header fields instead.")
        if not _VALUE.match(v):
            raise ConfigError(f"The {k} header's value must be one line of printable text, up to 500 characters")
        _no_secret("header", v)
        out[k] = v
    return out


def check_query(query: dict[str, str]) -> dict[str, str]:
    if len(query) > MAX_EXTRAS:
        raise ConfigError(f"At most {MAX_EXTRAS} query parameters")
    out = {}
    for k, v in query.items():
        k, v = k.strip(), str(v).strip()
        if not _QUERY_NAME.match(k):
            raise ConfigError(f"“{k[:40]}” isn't a valid query parameter name")
        if not _VALUE.match(v) or len(v) > 200:
            raise ConfigError(f"The {k} parameter's value must be one line of text, up to 200 characters")
        _no_secret("query parameter", v)
        out[k] = v
    return out


def _is_loopback(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def key_status(m: dict, settings, app_keys: set[str] = frozenset()) -> dict:
    """Where the model's key comes from and whether it's set. Never the key itself."""
    p = m["provider"]
    if p not in SHARED_KEY:
        return {"uses_key": False}
    own = (m.get("options") or {}).get("api_key_env") or ""
    if own:
        return {"uses_key": True, "env": own, "own": True, "set": bool(settings.model_key(own)),
                "app_made": own in app_keys}
    shared = SHARED_KEY[p]
    is_set = bool(settings.secret(shared)) if p in CUSTOM else bool(credentials_status(settings).get(p))
    return {"uses_key": True, "env": shared, "own": False, "set": is_set}


def warnings(m: dict, settings) -> list[str]:
    out = []
    o = m.get("options") or {}
    try:
        url = urlparse(o.get("base_url") or "")
        host = url.hostname or ""
    except ValueError:  # saved before addresses were checked: say so, rather than break the Models page
        return ["The base URL can't be read. Edit the model and correct it."]
    status = key_status(m, settings)
    if m["provider"] in CUSTOM and url.scheme == "http" and status.get("set") and not _is_loopback(host):
        out.append(f"The key is sent over plain HTTP to {host}. Use https:// unless the network between "
                   "here and that server is trusted.")
    from .keys import RESERVED
    if status.get("own") and status.get("env") in RESERVED:
        out.append(f"{status['env']} is a built-in credential, so this model can't use it. Edit the model and "
                   "choose another variable for its key.")
    elif status.get("uses_key") and status.get("own") and not status.get("set"):
        out.append(f"No key found in {status['env']}. Edit the model to add it.")
    return out
