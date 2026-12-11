"""API keys for individual models, so any vendor's API (or your own) can be used.

A model names the .env variable that holds its key. Keys typed into the dashboard are written to .env, never to the
database, and the API never sends a key back: it only says whether one is set. A model can't borrow the credentials
the built-in providers and cloning use, so each of those only ever goes to its own service."""

from __future__ import annotations

import os
import re
import tempfile
import threading
from pathlib import Path

from .config import ENV_KEYS

NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
# A key's variable name must say it's a secret, so a model can't be pointed at an unrelated setting such as PATH.
# config.MODEL_KEY_RE loads the same names.
SECRET_NAME_RE = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD)")
# Shared credentials of the built-in providers. OPENAI_COMPATIBLE_API_KEY stays usable: it exists for this purpose.
RESERVED = frozenset(ENV_KEYS) - {"OPENAI_COMPATIBLE_API_KEY"}
AUTO_PREFIX = "MODEL_"
# Printable ASCII without spaces or quotes: what API keys and tokens look like, and safe in a .env line.
VALUE_RE = re.compile(r"^[!#-&(-~]{8,4000}$")

_lock = threading.Lock()


class KeyError_(ValueError):
    pass


def auto_name(model_id: str) -> str:
    return f"{AUTO_PREFIX}{re.sub(r'[^A-Z0-9]', '_', model_id.upper())}_API_KEY"


def made_for(name: str, model_id: str) -> bool:
    """Whether the app made this variable for this model. Only then may the app delete it: a look-alike name you
    chose yourself (MODEL_ACME_API_KEY, say) is yours, and stays."""
    return bool(name) and name == auto_name(model_id)


def check_name(name: str) -> str:
    name = (name or "").strip()
    if not NAME_RE.match(name):
        raise KeyError_("The key's variable name must be capital letters, digits and underscores, for example "
                        "ACME_LLM_API_KEY")
    if not SECRET_NAME_RE.search(name):
        raise KeyError_("The key's variable name must contain KEY, TOKEN, SECRET or PASSWORD, for example "
                        "ACME_LLM_API_KEY")
    if name in RESERVED:
        raise KeyError_(f"{name} belongs to a built-in provider or to cloning, so a custom model can't use it. "
                        "Choose another name, for example ACME_LLM_API_KEY.")
    return name


def check_value(value: str) -> str:
    value = (value or "").strip()
    if not VALUE_RE.match(value):
        raise KeyError_("That doesn't look like an API key: it should be 8 to 4,000 characters with no spaces "
                        "or quotes")
    return value


def _line_name(line: str) -> str:
    m = re.match(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
    return m.group(1) if m else ""


def write(env_file: Path, name: str, value: str | None) -> None:
    """Sets (or with None, removes) one variable in .env, keeping every other line. The file stays readable only by
    you, and is replaced in one step so a crash can't leave half a file."""
    with _lock:
        try:
            lines = env_file.read_text(encoding="utf-8-sig").splitlines()
        except FileNotFoundError:
            lines = []
        out = [line for line in lines if _line_name(line) != name]
        while out and not out[-1].strip():  # so adding then removing a key leaves the file as it was
            out.pop()
        if value is not None:
            if out:
                out.append("")
            out.append(f"{name}={value}")
        env_file.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=env_file.parent, prefix=".env.", suffix=".tmp")  # created with mode 600
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write("\n".join(out) + "\n")
            os.replace(tmp, env_file)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        os.chmod(env_file, 0o600)
