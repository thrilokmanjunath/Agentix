import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from core.agents.profiling_agent import ProfilingAgent, ProfilingInput
from core.engines.base import ChunkedPandasEngine
from core.engines.format_detector import FormatDetector


def test_init_db_never_creates_default_admin_in_desktop_mode(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from core.models.models import Base, User
    import core.repositories.database as db_mod

    db_path = tmp_path / "desktop_first_run.db"
    eng = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Session = sessionmaker(bind=eng)
    Base.metadata.create_all(bind=eng)

    monkeypatch.setattr(db_mod, "engine", eng)
    monkeypatch.setattr(db_mod, "SessionLocal", Session)
    monkeypatch.setenv("AGENTIX_DESKTOP_MODE", "true")
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ENABLE_DEMO_LOGIN", "true")

    db_mod.init_db()

    session = Session()
    try:
        admin = session.query(User).filter(User.email == "admin@agentix.com").first()
        assert admin is None
    finally:
        session.close()
        eng.dispose()


def test_streaming_profiling_discloses_approximate_stats(tmp_path):
    csv_path = tmp_path / "stream_prof.csv"
    pq_path = tmp_path / "stream_prof.parquet"
    df = pd.DataFrame({
        "x": np.concatenate([np.linspace(0.0, 10.0, 400), np.array([100.0, 200.0, -50.0, 999.0])]),
        "cat": ["a", "b"] * 202,
    })
    df.to_csv(csv_path, index=False)

    engine = ChunkedPandasEngine(chunksize=100)
    engine.save_dataset(engine.load_dataset(str(csv_path)), str(pq_path))

    out = ProfilingAgent().execute(
        ProfilingInput(dataset_name="stream_prof", file_path=str(pq_path)),
        engine,
    )
    summary = out.full_profile["metadata_summary"]
    assert out.rows == 404
    assert out.cols == 2
    assert summary["Profiling mode"] == "streaming_approximate"
    assert summary["Approximate statistics"] is True
    assert summary["Outlier count approximate"] is True
    assert out.outliers > 0


def test_streaming_json_array_large_file_path(tmp_path, monkeypatch):
    json_path = tmp_path / "large_array.json"
    records = [{"id": i, "val": i * 2} for i in range(120)]
    json_path.write_text(json.dumps(records), encoding="utf-8")

    # Force the >10MB streaming JSON decoder path without creating a 10MB test fixture
    orig_getsize = Path.stat
    import os
    real_getsize = os.path.getsize
    monkeypatch.setattr(os.path, "getsize", lambda p: 11 * 1024 * 1024 if str(p) == str(json_path) else real_getsize(p))

    engine = ChunkedPandasEngine(chunksize=50)
    meta = FormatDetector.validate_and_detect(str(json_path))
    chunks = list(engine._stream_json_array(str(json_path), meta))
    assert len(chunks) == 3
    assert sum(len(c) for c in chunks) == 120


def test_preview_dataset_uses_parquet_streaming(tmp_path, monkeypatch):
    from core.api.v1 import routes_data

    pq_path = tmp_path / "preview_test.parquet"
    pd.DataFrame({"a": range(50), "b": [f"row_{i}" for i in range(50)]}).to_parquet(pq_path, index=False)

    fake_ds = SimpleNamespace(
        id="ds-1",
        name="preview_test",
        parquet_path=str(pq_path),
        filepath=str(pq_path),
        target_column="b",
        problem_type="classification",
        owner_id="u1",
    )

    class _FakeQuery:
        def filter_by(self, **kwargs):
            return self
        def filter(self, *args, **kwargs):
            return self
        def order_by(self, *args, **kwargs):
            return self
        def first(self):
            return fake_ds

    class _FakeDB:
        def query(self, *args, **kwargs):
            return _FakeQuery()
        def close(self):
            pass

    monkeypatch.setattr("core.repositories.database.SessionLocal", lambda: _FakeDB())
    monkeypatch.setattr(pd, "read_parquet", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Full read_parquet should not be called")))

    res = routes_data.preview_dataset_endpoint(
        "preview_test",
        limit=5,
        current_user=SimpleNamespace(id="u1", role="admin"),
    )
    assert res["status"] == "success"
    assert res["dataset"]["rows"] == 50
    assert len(res["dataset"]["preview"]) == 5
