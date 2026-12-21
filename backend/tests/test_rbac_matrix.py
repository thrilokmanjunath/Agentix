"""Role x route matrix for the actions that change data, models or settings.

Each case calls the route as a user of one role and checks only whether the
permission layer let it through (403 vs anything else); 404/422 from a
missing dataset still proves the role was allowed.
"""

import pytest
from fastapi.testclient import TestClient

from core.api.main import app
from core.auth import get_current_user
from core.models.models import User

ROLES = ["owner", "admin", "data_scientist", "user", "pro", "analyst", "viewer"]

# (method, path, json body, roles that must be ALLOWED)
CASES = [
    ("post", "/api/v1/platform/automl/run", {"dataset_name": "none.csv"}, {"owner", "admin", "data_scientist", "user", "pro"}),
    ("post", "/api/v1/platform/start-workflow", {"dataset_name": "none.csv"}, {"owner", "admin", "data_scientist", "user", "pro"}),
    ("post", "/api/v1/platform/predict", {"dataset_name": "none.csv", "rows": [{"a": 1}]}, {"owner", "admin", "data_scientist", "user", "pro", "analyst"}),
    ("post", "/api/v1/platform/predict", {"dataset_name": "none.csv"}, set(ROLES)),
    ("post", "/api/v1/platform/reports/export", {"dataset_name": "none.csv", "format": "csv"}, {"owner", "admin", "data_scientist", "user", "pro", "analyst"}),
    ("post", "/api/v1/platform/ai/evaluations/run", {}, {"owner", "admin", "data_scientist", "user", "pro", "analyst"}),
    ("post", "/api/v1/platform/mcp/execute", {"tool_name": "x", "arguments": {}}, {"owner", "admin", "data_scientist", "user", "pro", "analyst"}),
    ("post", "/api/v1/platform/ai/test-connection", {"provider": "ollama"}, {"owner", "admin"}),
    ("post", "/api/v1/platform/ai/models/discover", {"provider": "ollama"}, {"owner", "admin"}),
    ("delete", "/api/v1/dataset/none.csv", None, {"owner", "admin", "user", "pro"}),
    ("patch", "/api/v1/dataset/none.csv/target", {"target_column": "y"}, {"owner", "admin", "data_scientist", "user", "pro"}),
    ("get", "/api/v1/dataset/list", None, set(ROLES)),
    ("get", "/api/v1/admin/users", None, {"owner", "admin"}),
    ("get", "/api/v1/admin/audit-logs", None, {"owner", "admin"}),
]


def _as(role):
    def _user():
        return User(id=f"rbac-{role}", email=f"{role}@rbac.test", hashed_password="x", role=role, is_active=True)
    return _user


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("method,path,body,allowed", CASES, ids=[f"{c[0]} {c[1]}{' +rows' if c[2] and 'rows' in c[2] else ''}" for c in CASES])
def test_role_can_or_cannot(role, method, path, body, allowed):
    app.dependency_overrides[get_current_user] = _as(role)
    try:
        client = TestClient(app, raise_server_exceptions=False)
        kwargs = {"json": body} if body is not None else {}
        res = getattr(client, method)(path, **kwargs)
        if role in allowed:
            assert res.status_code != 403, f"{role} should be allowed on {method.upper()} {path}: {res.text[:200]}"
        else:
            assert res.status_code == 403, f"{role} must be refused on {method.upper()} {path}, got {res.status_code}"
    finally:
        app.dependency_overrides.pop(get_current_user, None)


def test_failed_logins_lock_the_account_briefly():
    from core.api.v1.routes_auth import _login_throttle
    from core.auth import get_password_hash
    from core.repositories.database import SessionLocal, init_db

    init_db()
    db = SessionLocal()
    try:
        if not db.query(User).filter_by(email="throttle@rbac.test").first():
            db.add(User(id="rbac-throttle", email="throttle@rbac.test", hashed_password=get_password_hash("Right-Pass-9"), role="user", is_active=True))
            db.commit()
    finally:
        db.close()
    _login_throttle.reset_all()
    client = TestClient(app)
    for _ in range(5):
        r = client.post("/api/v1/auth/login", data={"username": "throttle@rbac.test", "password": "wrong"})
        assert r.status_code == 401
    # After five failures the account waits, even with the right password.
    r = client.post("/api/v1/auth/login", data={"username": "throttle@rbac.test", "password": "Right-Pass-9"})
    assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0
    _login_throttle.reset_all()
    r = client.post("/api/v1/auth/login", data={"username": "throttle@rbac.test", "password": "Right-Pass-9"})
    assert r.status_code == 200
