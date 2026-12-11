"""`python -m adjudicator` starts the app on http://localhost:5230 (127.0.0.1 only)."""

import uvicorn

from . import llm
from .app import create_app
from .config import load_settings


def main() -> None:
    settings = load_settings()
    app = create_app(settings)
    creds = llm.credentials_status(settings)
    ready = [llm.PROVIDERS[k] for k, ok in creds.items() if ok and k not in ("openai-compatible", "mock")]
    print(f"AppSec Adjudicator running at http://localhost:{settings.port}  (Ctrl+C to stop)")
    print("Providers with credentials: " + (", ".join(ready) or "none yet (see README: Configure)"))
    if not settings.secret("GITHUB_TOKEN"):
        print("No GITHUB_TOKEN: only public repositories can be cloned.")
    uvicorn.run(app, host="127.0.0.1", port=settings.port, log_level="warning", server_header=False)


if __name__ == "__main__":
    main()
