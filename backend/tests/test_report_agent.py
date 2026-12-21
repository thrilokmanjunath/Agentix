import json

import pandas as pd

from core.agents.pipeline_agents import PipelineInput, ReportAgent
from core.engines.execution import ExecutionEngine
from core.models.models import Dataset, PipelineStage, User, WorkflowRun
from core.repositories.database import SessionLocal, init_db


def test_report_agent_builds_from_stored_stages_and_never_invents_a_file(tmp_path):
    """ReportAgent used to say "PDF export is not implemented yet" (stale since
    the exporter landed) and, before that, pointed at a PDF that was never
    written. It now assembles the report from the run's stored stage results
    and lists the export formats; it never claims a file URL."""
    init_db()
    name = "report_agent_stage_ds.csv"
    db = SessionLocal()
    try:
        if not db.query(User).filter_by(id="rep-owner").first():
            db.add(User(id="rep-owner", email="rep@example.com", hashed_password="h", role="user", is_active=True))
            db.commit()
        ds = Dataset(name=name, owner_id="rep-owner", filepath=str(tmp_path / "x.csv"), rows=3, columns=2)
        db.add(ds)
        db.commit()
        run = WorkflowRun(owner_id="rep-owner", dataset_id=ds.id, status="running")
        db.add(run)
        db.commit()
        stages = {
            "ProfilingAgent": {"rows": 3, "cols": 2, "missing": 1, "duplicates": 0},
            "TrainingAgent": {
                "problem_type": "classification",
                "target": "target",
                "primary_metric": "f1_score",
                "attribution_method": "shap_tree",
                "raw_columns": ["a"],
                "feature_importances": {"a": 1.0},
                "leaderboard": [
                    {"algorithm_name": "B", "primary_metric_value": 0.9, "cv_mean": 0.70, "cv_std": 0.01, "status": "success"},
                    {"algorithm_name": "A", "primary_metric_value": 0.6, "cv_mean": 0.80, "cv_std": 0.02, "status": "success"},
                ],
            },
        }
        for i, (agent, result) in enumerate(stages.items()):
            db.add(PipelineStage(run_id=run.id, agent_name=agent, step_order=i, status="completed", output_data=json.dumps({"result": result})))
        db.commit()
    finally:
        db.close()

    out = ReportAgent().execute(
        PipelineInput(dataset_name=name, user_id="rep-owner"),
        ExecutionEngine.get_optimal_engine(dataset_size_mb=0.0),
    ).result

    assert "pdf_url" not in out and "report_url" not in out
    assert out["formats"] == ["pdf", "md", "json", "csv"]
    assert out["rows"] == 3 and out["missing"] == 1
    # Ranked by CV mean, not by hold-out score: A (0.80 CV) beats B (0.90 hold-out).
    assert [r["model"] for r in out["leaderboard"]] == ["A", "B"]
    assert out["best_model"] == "A"
    assert out["attribution_method"] == "shap_tree"
    assert any("Best of 2 candidates: A" in f for f in out["findings"])
