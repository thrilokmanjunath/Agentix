import io
import json
import sqlite3
import zipfile
from pathlib import Path
from fastapi.testclient import TestClient

from core.api.main import app
from core.auth import get_current_user
from core.models.models import User
from core.security import credential_store
from core.system.backup import check_integrity, create_backup, restore_backup


def _make_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arcname, data in entries.items():
            zf.writestr(arcname, data)
    return buf.getvalue()


def test_backup_excludes_keychain_secrets_and_restores_roundtrip(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTIX_DATA_DIR", str(tmp_path))

    # Populate a real SQLite DB in AppData + document + non-secret config
    db_path = tmp_path / "agentix.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)")
    conn.execute("INSERT INTO notes (id, body) VALUES (1, 'important-record')")
    conn.commit()
    conn.close()

    docs_dir = tmp_path / "documents"
    docs_dir.mkdir(parents=True, exist_ok=True)
    doc_file = docs_dir / "policy.txt"
    doc_file.write_text("Agentix persistence verification document", encoding="utf-8")

    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    cfg_file = cfg_dir / "ai_runtime_config.json"
    cfg_file.write_text(
        json.dumps({"ai_provider": "ollama", "active_model": "qwen2.5:3b", "openai_api_key": "should-be-stripped"}),
        encoding="utf-8",
    )

    # Plant a real secret in OS Keychain (or encrypted fallback vault)
    credential_store.set_secret("openai_api_key", "sk-secret-do-not-backup")
    try:
        # 1. Integrity check passes
        integrity = check_integrity(db_override=db_path)
        assert integrity["ok"] is True
        assert integrity["integrity"] == "ok"
        assert integrity["counts"]["documents"] == 1

        # 2. Backup creation produces verified ZIP excluding ALL secrets
        backup_info = create_backup(label="phase8", db_override=db_path)
        zip_path = Path(backup_info["path"])
        assert zip_path.exists()
        raw_zip = zip_path.read_bytes()
        assert b"sk-secret-do-not-backup" not in raw_zip
        assert b"should-be-stripped" not in raw_zip

        with zipfile.ZipFile(zip_path, "r") as zf:
            names = set(zf.namelist())
            assert "agentix.db" in names
            assert "documents/policy.txt" in names
            assert "config/ai_runtime_config.json" in names
            assert "manifest.json" in names
            manifest = json.loads(zf.read("manifest.json"))
            assert manifest["excludes_secrets"] is True
            restored_cfg = json.loads(zf.read("config/ai_runtime_config.json"))
            assert "openai_api_key" not in restored_cfg

        # 3. Wipe local DB record + document, then restore backup and confirm intact recovery
        doc_file.unlink()
        conn = sqlite3.connect(str(db_path))
        conn.execute("DELETE FROM notes")
        conn.commit()
        conn.close()

        res = restore_backup(filename=backup_info["filename"], db_override=db_path)
        assert res["status"] == "restored"
        assert res["db_integrity"] == "ok"
        assert doc_file.exists()
        assert doc_file.read_text(encoding="utf-8") == "Agentix persistence verification document"

        conn = sqlite3.connect(str(db_path))
        row = conn.execute("SELECT body FROM notes WHERE id = 1").fetchone()
        conn.close()
        assert row and row[0] == "important-record"
    finally:
        credential_store.delete_secret("openai_api_key")


def test_restore_rejects_zip_slip_corrupted_db_and_enforces_rbac(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTIX_DATA_DIR", str(tmp_path))
    db_path = tmp_path / "agentix.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE sentinel (val TEXT)")
    conn.execute("INSERT INTO sentinel VALUES ('untouched')")
    conn.commit()
    conn.close()

    client = TestClient(app)

    # 1. Zip Slip attack payload MUST return 400 and never write outside tmp_path
    evil_target = tmp_path.parent / "agentix_zipslip_probe.txt"
    evil_target.unlink(missing_ok=True)
    evil_zip = _make_zip({
        "manifest.json": json.dumps({"format_version": "1.0"}).encode("utf-8"),
        "../../agentix_zipslip_probe.txt": b"pwned",
    })
    r_slip = client.post("/api/v1/system/restore", files={"file": ("evil.zip", evil_zip, "application/zip")})
    assert r_slip.status_code == 400
    assert "Zip Slip" in r_slip.text or "Path traversal" in r_slip.text
    assert not evil_target.exists()

    # 2. Corrupted SQLite file MUST return 400 and leave live DB untouched
    corrupt_zip = _make_zip({
        "manifest.json": json.dumps({"format_version": "1.0"}).encode("utf-8"),
        "agentix.db": b"not-a-valid-sqlite-database-file-at-all-" * 10,
    })
    r_bad_db = client.post("/api/v1/system/restore", files={"file": ("corrupt.zip", corrupt_zip, "application/zip")})
    assert r_bad_db.status_code == 400
    conn = sqlite3.connect(str(db_path))
    val = conn.execute("SELECT val FROM sentinel").fetchone()
    conn.close()
    assert val and val[0] == "untouched"

    # 3. API end-to-end integrity + backup download for admin
    r_int = client.get("/api/v1/system/integrity")
    assert r_int.status_code == 200
    assert r_int.json()["ok"] is True

    r_bak = client.post("/api/v1/system/backup?download=true")
    assert r_bak.status_code == 200
    assert r_bak.content[:2] == b"PK"

    # 4. Non-admin viewer MUST receive 403 Forbidden
    app.dependency_overrides[get_current_user] = lambda: User(
        id="viewer-1", email="viewer@example.com", hashed_password="h", role="viewer", is_active=True
    )
    try:
        assert client.get("/api/v1/system/integrity").status_code == 403
        assert client.post("/api/v1/system/backup").status_code == 403
        assert client.post("/api/v1/system/restore", files={"file": ("ok.zip", r_bak.content, "application/zip")}).status_code == 403
    finally:
        app.dependency_overrides.pop(get_current_user, None)
