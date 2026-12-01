"""Test fixtures. Run in the tools container (it has the superuser credentials needed
to provision fixture tenants; the app under test never uses them):

    docker compose --profile dev up -d
    scripts/run-tests.sh backend      # rebuilds the tools image first; see the stale-image check below

Every signed-in request in these tests goes through the real sign-in flow against the
local test identity provider: signed ID tokens, JWKS verification, PKCE, state and
nonce, the tenant policy, subject binding and a server-side session cookie.
"""

import hashlib
import os
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from app import config
from app.devtools import mock_login
from app.main import app
from app.tenants import admin

SEED = Path("/seed")
MS_TID_A = "aaaaaaaa-0000-4000-8000-00000000000a"

# Tenant A (the demo company), B (a different company whose document ids collide with
# A's) and C (a different company that shares A's email domain).
TENANTS = {
    "brindlewood": dict(
        name="Brindlewood Supply Co.",
        seed=SEED / "brindlewood",
        google_domain="brindlewood.example",
        ms_tenant_id=MS_TID_A,
    ),
    "hollowmere": dict(
        name="Hollowmere Packaging",
        seed=SEED / "fixtures/hollowmere",
        google_domain="hollowmere.example",
        ms_tenant_id=None,
    ),
    "brindlewood_labs": dict(
        name="Brindlewood Labs",
        seed=SEED / "fixtures/brindlewood_labs",
        google_domain="brindlewood.example",
        ms_tenant_id=None,
    ),
}
USERS = {  # email local part -> (tenant, email domain)
    "priya": ("brindlewood", "brindlewood.example"),
    "marcus": ("brindlewood", "brindlewood.example"),
    "ada": ("brindlewood", "brindlewood.example"),
    "alex": ("hollowmere", "hollowmere.example"),
    "sam": ("brindlewood_labs", "brindlewood.example"),
}
A_USERS = ["priya", "marcus", "ada"]

# The code under test is baked into the tools image; the checkout is mounted read-only at /repo.
# If they differ, the image is stale (built before the latest change): refuse to run rather than
# pass or fail against old code. Rebuild with scripts/run-tests.sh (or `docker compose --profile
# tools build tools`) and use `docker compose run --rm`, never `exec` into a long-running container.
REPO = Path("/repo")
BAKED_VS_CHECKOUT = [  # (path in the image, path in the checkout)
    (Path("/app/app"), REPO / "backend/app"),
    (Path("/app/tests"), REPO / "backend/tests"),
    (Path("/app/seed"), REPO / "seed"),
    (Path("/app/pytest.ini"), REPO / "backend/pytest.ini"),
]


def _digests(root: Path) -> dict[str, str]:
    if root.is_file():
        return {root.name: hashlib.sha256(root.read_bytes()).hexdigest()}
    if not root.is_dir():
        return {}
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        # The same exclusions as .dockerignore, so only files the build copies are compared.
        if p.is_file() and not {"__pycache__", ".pytest_cache"} & set(p.parts)
        and p.suffix != ".pyc" and not p.name.startswith(".env")
    }


def stale_files() -> list[str]:
    """Files whose baked-in copy differs from, or is missing in, the mounted checkout."""
    stale = []
    for baked, checkout in BAKED_VS_CHECKOUT:
        a, b = _digests(baked), _digests(checkout)
        where = checkout.relative_to(REPO)
        stale += [f"{where}/{f}" for f in sorted(set(a) ^ set(b))]
        stale += [f"{where}/{f}" for f in sorted(set(a) & set(b)) if a[f] != b[f]]
    return stale


def pytest_sessionstart(session):
    if not REPO.is_dir():
        pytest.exit("STALE-IMAGE CHECK: the checkout is not mounted at /repo, so this image can't be "
                    "shown to be current. Run via scripts/run-tests.sh.", returncode=4)
    stale = stale_files()
    if stale:
        shown = "\n  ".join(stale[:15]) + (f"\n  ... and {len(stale) - 15} more" if len(stale) > 15 else "")
        pytest.exit(f"STALE IMAGE: the tools image (built from {os.environ.get('INT3_SOURCE', 'unknown')}) "
                    f"differs from the checkout in {len(stale)} file(s):\n  {shown}\n"
                    "Rebuild and run: scripts/run-tests.sh backend", returncode=4)


def provision_fixtures() -> None:
    for tid, t in TENANTS.items():
        if not admin.exists(tid):
            admin.provision(
                tid,
                t["name"],
                None,
                "Admin",
                t["google_domain"],
                t["ms_tenant_id"],
                t["seed"],
            )


@pytest.fixture(scope="session")
def client():
    provision_fixtures()
    with TestClient(app, base_url="http://testserver") as c:
        yield c


_sessions: dict[str, dict] = {}


def headers_for(client, user: str) -> dict:
    """Headers for a signed-in request as `user` (session cookie, CSRF token, origin)."""
    if user not in _sessions:
        _, domain = USERS[user]
        s = mock_login.login(
            client,
            "mock-google",
            f"google-{user}",
            mock_login.google_claims(f"{user}@{domain}", domain),
        )
        _sessions[user] = {
            "Cookie": s["cookie"],
            "X-CSRF-Token": s["csrf"],
            "Origin": config.APP_ORIGIN,
        }
    return _sessions[user]


@pytest.fixture(scope="session")
def as_user(client):
    return lambda user: headers_for(client, user)


@pytest.fixture(scope="session")
def questions():
    return yaml.safe_load((SEED / "brindlewood/questions.yaml").read_text())


@pytest.fixture(scope="session")
def memberships():
    return yaml.safe_load((SEED / "brindlewood/users.yaml").read_text())["memberships"]
