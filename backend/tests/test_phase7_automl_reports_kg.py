import numpy as np
import pandas as pd
from pathlib import Path
from fastapi.testclient import TestClient

from core.api.main import app
from core.agents.profiling_agent import ProfilingAgent, ProfilingInput
from core.automl.engine import automl_engine
from core.automl.preprocessing import LeakFreePreprocessor
from core.automl.types import TaskType
from core.engines.base import PandasEngine
from core.models.models import Dataset, PipelineStage, User, WorkflowRun
from core.repositories.database import SessionLocal, init_db
from core.services.data_service import data_service


def test_leak_free_categorical_encoding_and_cv_shap(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTIX_DATA_DIR", str(tmp_path))
    rng = np.random.default_rng(7)
    n = 60
    x1 = rng.normal(0, 1, size=n)
    x2 = rng.normal(0, 1, size=n)
    cats = np.where(x1 > 0, "high", "low")
    y = (x1 + 0.4 * x2 > 0).astype(int)
    df = pd.DataFrame({"signal": x1, "aux": x2, "bucket": cats, "target": y})

    split = LeakFreePreprocessor.prepare_data(df, task_type=TaskType.CLASSIFICATION, target_column="target", random_state=42)
    assert "raw_columns" in dir(split)
    assert not np.isnan(split.X_train).any()

    summary = automl_engine.run_automl(
        df=df,
        dataset_name="cv_shap_ds",
        target_column="target",
        selected_algorithm_ids=["logistic_regression", "random_forest"],
        max_candidates=2,
        cv_folds=3,
    )
    assert summary.cv_folds == 3
    assert any(c.cv_mean is not None and c.cv_std is not None for c in summary.leaderboard)
    assert summary.attribution_method in ("shap_tree", "shap_linear", "model_native", "permutation_importance")
    assert summary.best_feature_importances
    assert summary.model_artifact_path and Path(summary.model_artifact_path).exists()


def test_profiling_real_outliers_count(tmp_path):
    csv_p = tmp_path / "outliers.csv"
    df = pd.DataFrame({
        "normal_col": [10, 11, 12, 10, 11, 12, 11, 10, 12, 1000],  # 1000 is an extreme IQR outlier
        "category": ["a"] * 10,
    })
    df.to_csv(csv_p, index=False)
    agent = ProfilingAgent()
    out = agent.execute(
        ProfilingInput(dataset_name="outliers.csv", file_path=str(csv_p), user_id="u1"),
        PandasEngine(),
    )
    assert out.outliers >= 1


def test_automl_run_predict_reports_export_kg_and_dataset_crud(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTIX_DATA_DIR", str(tmp_path))
    init_db()
    csv_file = tmp_path / "iris_synth.csv"
    rng = np.random.default_rng(11)
    n = 50
    f1 = rng.normal(0, 1, size=n)
    f2 = rng.normal(0, 1, size=n)
    target = np.where(f1 + 0.5 * f2 > 0, "Approve", "Decline")
    df = pd.DataFrame({"income_z": f1, "credit_z": f2, "decision": target})
    df.to_csv(csv_file, index=False)

    db = SessionLocal()
    try:
        user = db.query(User).filter_by(id="test-user-id").first()
        if not user:
            user = User(id="test-user-id", email="test@example.com", hashed_password="h", role="admin", is_active=True)
            db.add(user)
            db.commit()
        ds = Dataset(
            name="iris_synth.csv",
            owner_id="test-user-id",
            filepath=str(csv_file),
            rows=len(df),
            columns=len(df.columns),
            target_column="decision",
        )
        db.add(ds)
        db.commit()
        db.refresh(ds)

        run = WorkflowRun(owner_id="test-user-id", dataset_id=ds.id, status="completed", execution_time=0.5)
        db.add(run)
        db.commit()
        db.refresh(run)
        db.add(PipelineStage(run_id=run.id, agent_name="ProfilingAgent", step_order=1, status="completed", output_data='{"rows":50,"cols":3}'))
        db.commit()
    finally:
        db.close()

    try:
        client = TestClient(app)

        # 1. Dataset list, preview, target update
        list_r = client.get("/api/v1/dataset/list")
        assert list_r.status_code == 200
        assert any(d["name"] == "iris_synth.csv" for d in list_r.json()["datasets"])

        prev_r = client.get("/api/v1/dataset/iris_synth.csv/preview")
        assert prev_r.status_code == 200
        assert len(prev_r.json()["dataset"]["preview"]) == 20

        # 2. Run AutoML (regression fix: previously crashed on dataset.file_path & user_selected_ids)
        aml_r = client.post(
            "/api/v1/platform/automl/run",
            json={"dataset_name": "iris_synth.csv", "target_column": "decision", "selected_algorithms": ["random_forest", "logistic_regression"]},
        )
        assert aml_r.status_code == 200, aml_r.text
        aml_data = aml_r.json()["data"]
        assert aml_data["model_artifact_path"]
        assert aml_data["best_score"] > 0.5

        # 3. Real /predict scoring on new rows
        pred_r = client.post(
            "/api/v1/platform/predict",
            json={"dataset_name": "iris_synth.csv", "rows": [{"income_z": 2.5, "credit_z": 1.8}, {"income_z": -2.5, "credit_z": -1.8}]},
        )
        assert pred_r.status_code == 200, pred_r.text
        preds = pred_r.json()["data"]["predictions"]
        assert len(preds) == 2
        assert preds[0] == "Approve"
        assert preds[1] == "Decline"

        # 4. Executive Report export (PDF, Markdown, JSON, CSV)
        for fmt, header_check in [("pdf", b"%PDF-"), ("markdown", b"# Agentix"), ("json", b"iris_synth"), ("csv", b"rank,model,algorithm_id")]:
            rep_r = client.post("/api/v1/platform/reports/export", json={"dataset_name": "iris_synth.csv", "format": fmt})
            assert rep_r.status_code == 200, rep_r.text
            assert header_check in rep_r.content[:200]

        # 5. Knowledge Graph & Experiment Runs
        kg_r = client.get("/api/v1/platform/knowledge-graph")
        assert kg_r.status_code == 200
        assert len(kg_r.json()["data"]["nodes"]) >= 1

        hist_r = client.get("/api/v1/platform/experiment-runs")
        assert hist_r.status_code == 200
        assert isinstance(hist_r.json()["data"], list)
        assert hist_r.json()["data"][0]["dataset_name"] == "iris_synth.csv"

        # Cleanup dataset
        del_r = client.delete("/api/v1/dataset/iris_synth.csv")
        assert del_r.status_code == 200
    finally:
        # Remove leftover test workflow run & dataset rows even on failure
        clean_db = SessionLocal()
        try:
            for left_ds in clean_db.query(Dataset).filter_by(name="iris_synth.csv").all():
                for left_run in clean_db.query(WorkflowRun).filter_by(dataset_id=left_ds.id).all():
                    clean_db.query(PipelineStage).filter_by(run_id=left_run.id).delete()
                    clean_db.delete(left_run)
                clean_db.delete(left_ds)
            clean_db.commit()
        finally:
            clean_db.close()
