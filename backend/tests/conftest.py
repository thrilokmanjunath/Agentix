import os
import tempfile

# Isolate every test session from the developer's real data: a fresh temp data
# dir and SQLite DB unless CI explicitly provides DATABASE_URL (Postgres job).
_TEST_DATA_DIR = tempfile.mkdtemp(prefix="agentix-tests-")
os.environ.setdefault("AGENTIX_DATA_DIR", _TEST_DATA_DIR)
os.environ.setdefault("DATABASE_URL", f"sqlite:///{os.path.join(_TEST_DATA_DIR, 'agentix-test.db')}")
# Pipelines run synchronously in tests (production uses the bounded worker in core.jobs).
os.environ.setdefault("AGENTIX_PIPELINE_INLINE", "1")

import pytest
from core.api.main import app
from core.auth import get_current_user
from core.middleware.security import SecurityMiddleware
from core.models.models import User


def mock_get_current_user():
    # Ensure tables exist (some suites drop/recreate them). Deliberately NOT
    # init_db(): its startup reapers would mark in-flight queued pipelines as
    # orphaned on every request, which never happens in a real process.
    from core.repositories.database import Base, SessionLocal, engine
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        user = db.query(User).filter_by(id="test-user-id").first()
        if not user:
            user = db.query(User).filter_by(email="test@example.com").first()
        if not user:
            user = User(
                id="test-user-id",
                email="test@example.com",
                hashed_password="hashed_password",
                role="admin",
                is_active=True,
            )
            db.add(user)
            db.commit()
            db.refresh(user)
        db.expunge(user)
        return user
    finally:
        db.close()


@pytest.fixture(autouse=True)
def reset_rate_limiters():
    from core.api.v1.routes_auth import _login_throttle

    SecurityMiddleware.reset_all_limiters()
    _login_throttle.reset_all()
    yield
    SecurityMiddleware.reset_all_limiters()
    _login_throttle.reset_all()


@pytest.fixture(autouse=True)
def override_auth(request):
    # Do not mock auth for authentic authentication test suites
    nodeid = getattr(request.node, "nodeid", "")
    if any(auth_suite in nodeid for auth_suite in ["test_routes_auth", "test_federated_jwt", "test_auth_"]):
        yield
        return

    app.dependency_overrides[get_current_user] = mock_get_current_user
    yield
    app.dependency_overrides.pop(get_current_user, None)


@pytest.fixture(autouse=True)
def reset_runtime_caches():
    """Process-level TTL caches (Ollama model list, /ai/status) must not leak
    mocked results between tests."""
    from core.hardware.models import ModelRegistry
    import core.api.v1.routes_platform as _rp

    ModelRegistry.clear_ollama_list_cache()
    _rp.invalidate_ai_status_cache()
    yield
    ModelRegistry.clear_ollama_list_cache()
    _rp.invalidate_ai_status_cache()
