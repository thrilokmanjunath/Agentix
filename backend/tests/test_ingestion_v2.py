"""Large-data ingestion v2: resumable/verified uploads, streaming conversion,
bounded-memory profiling, paged preview, persisted metadata."""
import hashlib
import io
import os
from collections import namedtuple

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from core.api.main import app

client = TestClient(app)
CH = 64 * 1024


def _csv_bytes(n=6000, seed=3):
    import numpy as np

    rng = np.random.default_rng(seed)
    df = pd.DataFrame({
        "id": range(n),
        "amount": rng.lognormal(3, 1, n).round(2),
        "region": rng.choice(["north", "south", "east", "west"], n),
        "score": rng.random(n).round(4),
        "label": (rng.random(n) < 0.3).astype(int),
    })
    df.loc[::50, "amount"] = None
    df = pd.concat([df, df.iloc[:25]], ignore_index=True)  # 25 duplicate rows
    return df.to_csv(index=False).encode()


def _init(data: bytes, name="t.csv", sha=True, **over):
    total = len(data)
    n = -(-total // CH)
    body = {"file_name": name, "total_chunks": n, "total_size": total, "chunk_size": CH}
    if sha:
        body["sha256"] = hashlib.sha256(data).hexdigest()
    body.update(over)
    return client.post("/api/v1/dataset/upload/init", json=body), n


def _send(uid, data, idx, corrupt=False):
    piece = data[idx * CH:(idx + 1) * CH]
    digest = hashlib.sha256(piece).hexdigest()
    if corrupt:
        piece = b"X" + piece[1:]
    return client.post(
        "/api/v1/dataset/upload/chunk",
        data={"upload_id": uid, "chunk_index": str(idx), "chunk_sha256": digest},
        files={"chunk": ("blob", io.BytesIO(piece))},
    )


def test_v2_upload_resume_and_verified_complete_then_paged_preview():
    data = _csv_bytes()
    r, n = _init(data)
    assert r.status_code == 200 and r.json()["protocol"] == 2
    uid = r.json()["upload_id"]
    for i in range(0, n, 2):  # simulate interruption: only even chunks arrive
        assert _send(uid, data, i).status_code == 200
    st = client.get(f"/api/v1/dataset/upload/{uid}/status").json()
    assert st["missing_chunks"] == list(range(1, n, 2))
    early = client.post("/api/v1/dataset/upload/complete", json={"upload_id": uid, "file_name": "t.csv"})
    assert early.status_code == 409  # never finalize an incomplete file
    for i in st["missing_chunks"]:  # resume
        assert _send(uid, data, i).status_code == 200
    assert _send(uid, data, 0).status_code == 200  # idempotent retry of a received chunk
    done = client.post("/api/v1/dataset/upload/complete", json={"upload_id": uid, "file_name": "t.csv"})
    assert done.status_code == 200, done.text
    name = done.json()["dataset_name"]
    job = client.get(f"/api/v1/jobs/{done.json()['job_id']}").json()
    assert job["status"] == "completed", job.get("error")

    profile = job["result"]["ProfilingAgent"]
    src = pd.read_csv(io.BytesIO(data))
    assert profile["rows"] == len(src)
    assert profile["missing"] == int(src.isna().sum().sum())
    assert profile["duplicates"] == int(src.duplicated().sum())

    pv = client.get(f"/api/v1/dataset/{name}/preview", params={"offset": 100, "limit": 7}).json()["dataset"]
    assert pv["rows"] == len(src) and pv["columns"] == 5
    assert [r["id"] for r in pv["preview"]] == list(range(100, 107))
    assert "region" in pv["column_names"]  # raw columns, not one-hot encoded ones

    listed = client.get("/api/v1/dataset/list").json()["datasets"]
    me = next(d for d in listed if d["name"] == name)
    assert me["rows"] == len(src) and me["columns"] == 5  # previously always 0


def test_corrupted_chunk_is_rejected():
    data = _csv_bytes(800)
    r, _ = _init(data)
    uid = r.json()["upload_id"]
    assert _send(uid, data, 0, corrupt=True).status_code == 422


def test_whole_file_checksum_mismatch_rejected():
    data = _csv_bytes(800)
    r, n = _init(data, sha=False, sha256="0" * 64)
    uid = r.json()["upload_id"]
    for i in range(n):
        assert _send(uid, data, i).status_code == 200
    assert client.post("/api/v1/dataset/upload/complete", json={"upload_id": uid, "file_name": "t.csv"}).status_code == 422


def test_wrong_chunk_length_and_out_of_range_rejected():
    data = _csv_bytes(800)
    r, n = _init(data)
    uid = r.json()["upload_id"]
    bad = client.post(
        "/api/v1/dataset/upload/chunk",
        data={"upload_id": uid, "chunk_index": "0"},
        files={"chunk": ("blob", io.BytesIO(b"short"))},
    )
    assert bad.status_code == 400
    oor = client.post(
        "/api/v1/dataset/upload/chunk",
        data={"upload_id": uid, "chunk_index": str(n + 5)},
        files={"chunk": ("blob", io.BytesIO(b"x"))},
    )
    assert oor.status_code == 400


def test_limits_are_disk_gated_not_a_fixed_500mb(monkeypatch):
    import core.api.v1.routes_data as rd

    # 2 GB declared upload is accepted when disk allows (old hard cap was 500 MB)
    Usage = namedtuple("Usage", "total used free")
    monkeypatch.setattr("shutil.disk_usage", lambda p: Usage(10**13, 0, 10**12))
    ok = client.post("/api/v1/dataset/upload/init", json={
        "file_name": "big.csv", "total_size": 2 * 1024**3, "total_chunks": 128, "chunk_size": 16 * 1024 * 1024})
    assert ok.status_code == 200, ok.text
    # insufficient disk -> 507
    monkeypatch.setattr("shutil.disk_usage", lambda p: Usage(10**10, 0, 10**9))
    full = client.post("/api/v1/dataset/upload/init", json={
        "file_name": "big.csv", "total_size": 2 * 1024**3, "total_chunks": 128, "chunk_size": 16 * 1024 * 1024})
    assert full.status_code == 507
    over = client.post("/api/v1/dataset/upload/init", json={
        "file_name": "x.csv", "total_size": rd.MAX_FILE_SIZE_BYTES + 1, "total_chunks": 1})
    assert over.status_code == 413


def test_legacy_v1_clients_still_work_and_missing_chunk_detected():
    data = _csv_bytes(1500)
    parts = [data[i:i + CH] for i in range(0, len(data), CH)]
    r = client.post("/api/v1/dataset/upload/init", json={"file_name": "v1.csv", "total_chunks": len(parts), "total_size": len(data)})
    uid = r.json()["upload_id"]
    for i, p in enumerate(parts[:-1]):
        client.post("/api/v1/dataset/upload/chunk", data={"upload_id": uid, "chunk_index": str(i)},
                    files={"chunk": ("blob", io.BytesIO(p))})
    miss = client.post("/api/v1/dataset/upload/complete", json={"upload_id": uid, "file_name": "v1.csv"})
    assert miss.status_code == 409
    client.post("/api/v1/dataset/upload/chunk", data={"upload_id": uid, "chunk_index": str(len(parts) - 1)},
                files={"chunk": ("blob", io.BytesIO(parts[-1]))})
    ok = client.post("/api/v1/dataset/upload/complete", json={"upload_id": uid, "file_name": "v1.csv"})
    assert ok.status_code == 200, ok.text


def test_streaming_csv_conversion_matches_pandas(tmp_path):
    from core.engines.columnar import csv_to_parquet

    data = _csv_bytes(3000) + b"999999,abc,north,0.5,1\n"  # late type conflict in 'amount'
    p = tmp_path / "m.csv"
    p.write_bytes(data)
    info = csv_to_parquet(str(p), str(tmp_path / "m.parquet"), block_size=16 * 1024)
    assert info["widened_columns"].get("amount") == "string"
    a = pd.read_parquet(tmp_path / "m.parquet")
    b = pd.read_csv(p, low_memory=False)
    assert a.shape == b.shape
    assert a.astype(str).equals(b.astype(str))


def test_ml_working_set_is_capped_and_reported(monkeypatch):
    monkeypatch.setenv("AGENTIX_ML_MAX_ROWS", "1000")
    data = _csv_bytes(5000)
    r, n = _init(data, name="cap.csv")
    uid = r.json()["upload_id"]
    for i in range(n):
        _send(uid, data, i)
    done = client.post("/api/v1/dataset/upload/complete", json={"upload_id": uid, "file_name": "cap.csv"}).json()
    job = client.get(f"/api/v1/jobs/{done['job_id']}").json()
    assert job["status"] == "completed", job.get("error")
    ws = job["result"]["ParserAgent"]["result"]["ml_working_set"]
    assert ws["sampled"] is True and 700 < ws["rows"] < 1300 and ws["source_rows"] == 5025
    eda = job["result"]["EDAAgent"]["result"]
    assert eda["sampled"] is True and eda["source_rows"] == 5025
    assert job["result"]["ProfilingAgent"]["rows"] == 5025  # profile is always on the full data


def test_int_column_widens_to_float_not_string(tmp_path):
    from core.engines.columnar import csv_to_parquet

    head = "".join(f"{i},{i % 7}\n" for i in range(5000))
    p = tmp_path / "w.csv"
    p.write_text("id,qty\n" + head + "5000,1.5\n6000,\n")
    csv_to_parquet(str(p), str(tmp_path / "w.parquet"), block_size=8 * 1024)
    a = pd.read_parquet(tmp_path / "w.parquet")
    b = pd.read_csv(p)
    assert str(a["qty"].dtype) == "float64" == str(b["qty"].dtype)
    assert a.astype(str).equals(b.astype(str))


def test_late_null_then_numeric_column_is_numeric(tmp_path):
    from core.engines.columnar import csv_to_parquet

    p = tmp_path / "n.csv"
    p.write_text("id,maybe\n" + "".join(f"{i},\n" for i in range(5000)) + "5000,3.25\n")
    csv_to_parquet(str(p), str(tmp_path / "n.parquet"), block_size=8 * 1024)
    assert str(pd.read_parquet(tmp_path / "n.parquet")["maybe"].dtype) == "float64"


def test_short_rows_fall_back_to_pandas_parity(tmp_path):
    from core.engines.columnar import ShortRowsDetected, csv_to_parquet

    p = tmp_path / "s.csv"
    p.write_text("a,b,c\n1,2,3\n4,5\n7,8,9\n")
    with pytest.raises(ShortRowsDetected):
        csv_to_parquet(str(p), str(tmp_path / "s.parquet"))


def test_latin1_bytes_late_in_file_are_decoded(tmp_path):
    from core.engines.columnar import csv_to_parquet

    p = tmp_path / "l.csv"
    p.write_bytes(b"id,name\n" + b"".join(b"%d,plain\n" % i for i in range(4000)) + b"4000,caf\xe9\n")
    info = csv_to_parquet(str(p), str(tmp_path / "l.parquet"), block_size=8 * 1024)
    a = pd.read_parquet(tmp_path / "l.parquet")
    assert a["name"].iloc[-1] == "caf\u00e9" and info["encoding"] in ("cp1252", "latin-1")


def test_duplicate_count_stable_across_batches_with_nulls(tmp_path):
    import numpy as np
    from core.engines.columnar import profile_parquet

    df = pd.DataFrame({"k": np.arange(1000) % 10, "v": [1.0] * 1000})
    df.loc[5, "k"] = None  # first half has a null -> float in pandas
    df["k"] = df["k"].astype("Int64")
    df.to_parquet(tmp_path / "d.parquet", row_group_size=500)
    prof = profile_parquet(str(tmp_path / "d.parquet"), "d", batch_rows=500)
    assert prof["duplicates"] == int(df.astype("float64").duplicated().sum())


@pytest.mark.parametrize("bad_id", [".", "", "..", "C:\\Users\\x", "/etc", "not-a-uuid", "../x"])
def test_upload_complete_rejects_non_session_ids_without_touching_files(bad_id):
    """Regression (independent review, critical): '.'/'' resolved to the shared
    upload root and the cleanup rmtree deleted every user's uploads."""
    import core.api.v1.routes_data as rd

    sentinel = os.path.join(rd.TEMP_UPLOAD_DIR, "other_users_dataset.csv")
    with open(sentinel, "w") as f:
        f.write("a,b\n1,2\n")
    r = client.post("/api/v1/dataset/upload/complete", json={"upload_id": bad_id, "file_name": "x.csv"})
    assert r.status_code in (400, 404, 422)
    assert os.path.exists(sentinel)
    os.remove(sentinel)


def test_stale_sweep_respects_recent_chunk_activity(tmp_path, monkeypatch):
    import time as _t
    import core.api.v1.routes_data as rd

    data = _csv_bytes(800)
    r, n = _init(data)
    uid = r.json()["upload_id"]
    d = os.path.join(rd.TEMP_UPLOAD_DIR, uid)
    old = _t.time() - 2 * rd.UPLOAD_SESSION_TTL_S
    os.utime(d, (old, old))  # dir mtime old, but files inside are fresh
    rd.sweep_stale_upload_sessions()
    assert os.path.isdir(d)
