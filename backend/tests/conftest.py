import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from adjudicator.app import create_app
from adjudicator.config import Settings
from adjudicator.repos import Repo, Workspace, repo_dir
from adjudicator.store import Store

FIXTURES = Path(__file__).parent / "fixtures"
BASE = "http://localhost:5230"


@pytest.fixture
def workspace(tmp_path) -> Workspace:
    repos = []
    for name, role in (("shop-api", "Python web API that serves users, search and admin pages"),
                       ("gateway", "API gateway in front of shop-api; routes and authentication rules")):
        dest = tmp_path / name
        shutil.copytree(FIXTURES / name, dest)
        repos.append(Repo(name, dest, role, f"https://github.com/example/{name}.git"))
    return Workspace(repos)


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(port=5230, data_dir=tmp_path / "data", static_dir=tmp_path / "no-dist", enable_mock=True,
                    env={"OPENAI_API_KEY": "sk-test-SECRET-abcdef123456"})


@pytest.fixture
def client(settings):
    store = Store(settings.data_dir)
    app = create_app(settings, store=store)
    with TestClient(app, base_url=BASE) as c:
        c.store = store
        c.settings = settings
        yield c


def install_fixture_repos(store: Store, settings: Settings, pid: str) -> None:
    """Adds the fixture repositories to a project as if they had been cloned."""
    for name in ("shop-api", "gateway"):
        r = store.add_repo(pid, name, f"https://github.com/example/{name}.git", "", f"{name} role")
        shutil.copytree(FIXTURES / name, repo_dir(settings.data_dir, r["id"]))
        store.update_repo(r["id"], status="ready", detail="fixture")
