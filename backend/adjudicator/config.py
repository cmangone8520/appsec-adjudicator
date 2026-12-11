"""Settings from the environment. A .env file in the project folder is read too; the real environment wins."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return values
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def _secret(value: str | None) -> str:
    v = (value or "").strip()
    return "" if re.fullmatch(r"(?i)|sk-\.\.\.|your[-_ ]?(key|token).*|changeme|\.\.\.", v) else v


def _int(value: str | None, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(str(value).strip())))
    except (TypeError, ValueError):
        return default


@dataclass
class Settings:
    port: int = 5230
    data_dir: Path = field(default_factory=lambda: ROOT / "data")
    static_dir: Path = field(default_factory=lambda: ROOT / "frontend" / "dist")
    dev_origins: list[str] = field(default_factory=list)
    concurrency: int = 2               # findings adjudicated at the same time
    max_import_bytes: int = 20 * 1024 * 1024
    enable_mock: bool = False          # the "mock" provider, for tests and demos
    env: dict[str, str] = field(default_factory=dict)  # provider credentials and options
    model_keys: dict[str, str] = field(default_factory=dict)  # keys that models name, from .env only
    env_file: Path | None = None       # where keys typed into the dashboard are saved
    # Names set in the environment the app was started with. Those win over .env at every start, so the
    # dashboard refuses to change them (the change would be undone at the next restart).
    launch_env: frozenset[str] = frozenset()

    # ---- request checks (see app.py) ----
    @property
    def allowed_hosts(self) -> set[str]:
        return {f"localhost:{self.port}", f"127.0.0.1:{self.port}"}

    @property
    def allowed_origins(self) -> set[str]:
        return {f"http://localhost:{self.port}", f"http://127.0.0.1:{self.port}", *self.dev_origins}

    def get(self, name: str) -> str:
        return self.env.get(name, "")

    def secret(self, name: str) -> str:
        return _secret(self.env.get(name))

    def model_key(self, name: str) -> str:
        """A key a model names: its own variable from .env, or a shared one such as OPENAI_COMPATIBLE_API_KEY
        (read from the same live place as models that use it implicitly)."""
        if name in SHARED_MODEL_KEYS:
            return self.secret(name)
        if name in ENV_KEYS:
            # Every other built-in credential goes only to its own service. A model saved before a name became
            # built in (GITHUB_PR_TOKEN, say) gets nothing rather than that credential.
            return ""
        return _secret(self.model_keys.get(name))

    def save_model_key(self, name: str, value: str | None) -> None:
        """Writes the key to .env (None removes it) and uses it straight away, without a restart."""
        from . import keys
        from .llm.base import remember_secret
        if self.env_file is None:
            raise keys.KeyError_("Keys can't be saved here: the app isn't using a .env file")
        if name in self.launch_env:
            raise keys.KeyError_(f"{name} is set in the environment the app was started with, which overrides "
                                 ".env at every start. Change it there, or choose another name for this key.")
        keys.write(self.env_file, name, value)
        live = self.env if name in ENV_KEYS else self.model_keys  # shared keys live with the other credentials
        if value is None:
            live.pop(name, None)
        else:
            live[name] = value
            remember_secret(value)


# Credentials and provider options that may come from .env. Nothing else from the environment is used.
ENV_KEYS = (
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE",
    "OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_COMPATIBLE_API_KEY",
    "GEMINI_API_KEY",
    "AWS_REGION", "AWS_PROFILE", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN",
    "GOOGLE_CLOUD_PROJECT", "CLOUD_ML_REGION",
    "ANTHROPIC_FOUNDRY_API_KEY", "ANTHROPIC_FOUNDRY_RESOURCE",
    "GITHUB_TOKEN", "GITHUB_HOST", "GITHUB_PR_TOKEN",
)


# The built-in credentials a custom model may name for its key: only the one that exists for that purpose.
SHARED_MODEL_KEYS = frozenset({"OPENAI_COMPATIBLE_API_KEY"})

# Same rule as keys.check_name: a variable a model may name for its key.
MODEL_KEY_RE = re.compile(r"^(?=[A-Z][A-Z0-9_]{1,63}$).*(KEY|TOKEN|SECRET|PASSWORD)")


def load_settings(env: dict[str, str] | None = None, env_file: Path = ROOT / ".env") -> Settings:
    process_env = dict(os.environ) if env is None else env
    # Development mode only from the real environment (scripts/dev.sh), never from .env.
    dev = process_env.get("ADJ_DEV") == "1"
    from_file = read_env_file(env_file)
    merged = {**from_file, **process_env}
    provider_env = {k: merged[k] for k in ENV_KEYS if merged.get(k)}
    # Keys for individual models: variables in .env whose names say they're secrets, except the built-in
    # credentials. Only from .env, never the process environment, so a model can't be pointed at an unrelated
    # credential the app happened to inherit (a shell's NPM_TOKEN, say) and send it elsewhere.
    model_keys = {k: v for k, v in from_file.items()
                  if k not in ENV_KEYS and MODEL_KEY_RE.match(k) and _secret(v)}
    from .llm.base import remember_secret
    for v in [*provider_env.values(), *model_keys.values()]:
        if _secret(v):
            remember_secret(_secret(v))
    # The SDKs read some of these from the process environment themselves (for example `ant auth login`
    # profiles and AWS credentials), so values from .env are exported for them.
    for k, v in provider_env.items():
        if env is None and k not in os.environ and not k.startswith("GITHUB") and _secret(v):
            os.environ[k] = v
    return Settings(
        port=_int(merged.get("PORT"), 5230, 1, 65535),
        data_dir=Path(merged.get("DATA_DIR") or ROOT / "data").expanduser().resolve(),
        dev_origins=["http://localhost:5173", "http://127.0.0.1:5173"] if dev else [],
        concurrency=_int(merged.get("CONCURRENCY"), 2, 1, 8),
        enable_mock=merged.get("ENABLE_MOCK_MODELS") == "1",
        env=provider_env,
        model_keys=model_keys,
        env_file=env_file,
        launch_env=frozenset(k for k in process_env if k in ENV_KEYS),
    )
