import tempfile
from pathlib import Path
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from core.api.main import app
from core.auth import get_current_user, create_access_token
from core.auth.rbac import Permission, require_permission
from core.models.models import User
from core.paths import (
    get_data_root,
    get_temp_uploads_dir,
    get_documents_dir,
    get_attachments_dir,
    is_safe_subpath,
)
from core.repositories.database import check_db_integrity
from core.api.v1.routes_data import validate_csv_content

client = TestClient(app)


def test_core_paths_resolution_and_containment(monkeypatch):
    with tempfile.TemporaryDirectory() as tmpdir:
        monkeypatch.setenv("AGENTIX_DATA_DIR", tmpdir)
        root = get_data_root()
        assert root == Path(tmpdir).resolve()
        assert get_temp_uploads_dir().exists()
        assert get_documents_dir().exists()
        assert get_attachments_dir().exists()
        assert is_safe_subpath(root, root / "documents" / "test.pdf") is True
        assert is_safe_subpath(root, root / ".." / "etc" / "passwd") is False


def test_rbac_require_permission_enforced():
    checker = require_permission(Permission.SYSTEM_ADMIN)
    viewer = User(id="v1", email="viewer@example.com", hashed_password="x", role="viewer", is_active=True)
    admin = User(id="a1", email="admin@example.com", hashed_password="x", role="admin", is_active=True)

    with pytest.raises(HTTPException) as exc:
        checker(current_user=viewer)
    assert exc.value.status_code == 403

    assert checker(current_user=admin) is admin


def test_mcp_execute_ignores_forged_client_permissions():
    viewer = User(id="v2", email="viewer2@example.com", hashed_password="x", role="viewer", is_active=True)
    app.dependency_overrides[get_current_user] = lambda: viewer
    try:
        res = client.post(
            "/api/v1/platform/mcp/execute",
            json={
                "tool_name": "clean_dataset_column",
                "arguments": {"dataset_name": "d.csv", "column_name": "age", "strategy": "mean"},
                "user_permissions": ["DATASET_WRITE", "SYSTEM_ADMIN"],
            },
        )
        assert res.status_code == 403
    finally:
        app.dependency_overrides.pop(get_current_user, None)


def test_validate_csv_content_supports_latin1_and_rejects_binary():
    with tempfile.TemporaryDirectory() as tmpdir:
        latin1_path = Path(tmpdir) / "latin1.csv"
        latin1_path.write_bytes(b"id,city\n1,S\xe3o Paulo\n2,Z\xfcrich\n")
        validate_csv_content(str(latin1_path))

        exe_path = Path(tmpdir) / "evil.csv"
        exe_path.write_bytes(b"MZ\x90\x00\x03\x00\x00\x00")
        with pytest.raises(ValueError, match="Binary"):
            validate_csv_content(str(exe_path))


def test_db_integrity_check():
    status = check_db_integrity()
    assert status["ok"] is True
