"""Regression tests for the Dec 2026 XAI / report fixes."""

import contextvars

import numpy as np
import pandas as pd
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from core.agents.pipeline_agents import _coerce_numeric_text_columns, _identifier_columns
from core.reports.builder import (
    attribution_label,
    build_report_context,
    display_dataset_name,
    group_importances,
    leaderboard_csv_rows,
    normalize_leaderboard,
)
from core.reports.exporter import build_dataset_report_artifact, render_markdown_text


ENGINE_SHAPE = [
    {"algorithm_name": "LightGBM", "algorithm_id": "lightgbm", "primary_metric_name": "f1_score", "primary_metric_value": 0.78, "cv_mean": 0.79, "cv_std": 0.01, "status": "success"},
    {"algorithm_name": "Logistic Regression", "algorithm_id": "logistic_regression", "primary_metric_name": "f1_score", "primary_metric_value": 0.80, "cv_mean": 0.80, "cv_std": 0.01, "status": "success"},
    {"algorithm_name": "Broken", "algorithm_id": "x", "primary_metric_name": "f1_score", "primary_metric_value": 0.0, "status": "failed", "error_message": "boom"},
]


def test_leaderboard_is_ranked_by_cv_and_failed_last():
    rows = normalize_leaderboard(ENGINE_SHAPE)
    assert [r["model"] for r in rows] == ["Logistic Regression", "LightGBM", "Broken"]
    assert [r["rank"] for r in rows] == [1, 2, 3]
    assert rows[0]["is_best"] and not rows[1]["is_best"] and not rows[2]["is_best"]
    assert rows[0]["score"] == 0.80 and rows[0]["cv_std"] == 0.01


def test_leaderboard_accepts_old_api_shape_and_lower_is_better():
    rows = normalize_leaderboard([
        {"model": "A", "score": 12.0, "primary_metric": "rmse"},
        {"model": "B", "score": 9.0, "primary_metric": "rmse"},
    ])
    assert rows[0]["model"] == "B"


def test_csv_export_lists_every_model_once_with_real_scores():
    ctx = build_report_context("0d1f2a3b-1111-2222-3333-444455556666_sales.csv", training={"leaderboard": ENGINE_SHAPE, "primary_metric": "f1_score"})
    headers, rows = leaderboard_csv_rows(ctx)
    assert headers[:2] == ["rank", "model"]
    assert [r[1] for r in rows] == ["Logistic Regression", "LightGBM", "Broken"]
    assert rows[0][4] == 0.80  # cv_mean, not "N/A"
    assert all(r[-1] == "sales.csv" for r in rows)


def test_display_name_strips_upload_id_only():
    assert display_dataset_name("0d1f2a3b-1111-2222-3333-444455556666_sales.csv") == "sales.csv"
    assert display_dataset_name("my_file.csv") == "my_file.csv"


def test_encoded_features_fold_into_their_source_column():
    groups = group_importances(
        {"Contract_Two year": 0.3, "Contract_One year": 0.1, "tenure": 0.4, "Internet_Service_Fiber": 0.2},
        ["Contract", "tenure", "Internet_Service"],
    )
    by = {g["feature"]: g for g in groups}
    assert set(by) == {"Contract", "tenure", "Internet_Service"}
    assert abs(by["Contract"]["share"] - 0.4) < 1e-9
    assert by["Contract"]["parts"][0]["level"] == "Two year"
    assert abs(sum(g["share"] for g in groups) - 1.0) < 1e-6


def test_attribution_label_uses_the_measured_method():
    assert attribution_label("shap_linear", "Logistic Regression")[0] == "shap_linear"
    assert attribution_label("model_native", "Random Forest")[0] == "model_native_tree"
    assert attribution_label("model_native", "Ridge")[0] == "model_native_linear"


def test_numeric_text_column_with_blanks_becomes_numeric():
    df = pd.DataFrame({"TotalCharges": ["29.85", " ", "1889.5", "108.15"] * 30, "Plan": ["a", "b", "c", "d"] * 30})
    changed = _coerce_numeric_text_columns(df, exclude=set())
    assert "TotalCharges" in changed and "Plan" not in changed
    assert df["TotalCharges"].dtype == float
    assert changed["TotalCharges"]["blank_to_missing"] == 30


def test_identifier_columns_are_detected_but_not_categories():
    n = 120
    df = pd.DataFrame({
        "customerID": [f"C{i:05d}" for i in range(n)],
        "row_id": np.arange(n),
        "plan": ["basic", "pro"] * (n // 2),
        "amount": np.linspace(1, 2, n),
        "target": [0, 1] * (n // 2),
    })
    assert _identifier_columns(df, exclude={"target"}) == ["customerID", "row_id"]


def test_markdown_table_survives_pipes_in_values():
    md = render_markdown_text("t", sections=[{"heading": "h", "table": [["k", "v"], ["a|b", "c"]]}])
    assert "a\\|b" in md


def test_all_four_formats_render_from_one_context():
    ctx = build_report_context("f.csv", profiling={"rows": 10, "cols": 3, "missing": 0, "duplicates": 0}, training={"leaderboard": ENGINE_SHAPE, "primary_metric": "f1_score", "attribution_method": "shap_tree", "feature_importances": {"x": 1.0}})
    for fmt, magic in (("pdf", b"%PDF-"), ("md", b"# Agentix report: f.csv"), ("json", b"{"), ("csv", b"rank,model")):
        data, _, _ = build_dataset_report_artifact(fmt, ctx)
        assert data.startswith(magic), fmt


def test_user_context_set_by_auth_dependency_reaches_sync_endpoints():
    """set_user_context must be async: a ContextVar set in a sync dependency is
    lost before a sync endpoint runs, which made such routes act as guest."""
    import inspect

    from core.auth import set_user_context

    assert inspect.iscoroutinefunction(set_user_context)

    var = contextvars.ContextVar("v", default="unset")

    async def dep():
        var.set("user-1")

    app = FastAPI()

    @app.get("/x")
    def x(_=Depends(dep)):
        return {"v": var.get()}

    assert TestClient(app).get("/x").json() == {"v": "user-1"}
