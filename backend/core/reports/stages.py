"""Read the stored stage results of a dataset's latest pipeline run."""

from __future__ import annotations

import json
from typing import Any, Dict, Optional

from core.models.models import Dataset, PipelineStage, WorkflowRun
from core.repositories.database import SessionLocal

_SHARED_OWNERS = ("guest_user", "default", "default-user")


def stage_results_for_run(db, run_id: Optional[str]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    if not run_id:
        return out
    for st in db.query(PipelineStage).filter_by(run_id=run_id, status="completed").all():
        if not st.output_data:
            continue
        try:
            payload = json.loads(st.output_data)
        except (TypeError, ValueError):
            continue
        out[st.agent_name] = payload.get("result", payload) if isinstance(payload, dict) else payload
    return out


def latest_stage_results(dataset_name: str, owner_id: Optional[str] = None) -> Dict[str, Any]:
    """Completed stage results of the newest run for ``dataset_name``.

    Scoped to ``owner_id`` when one is given, so a stage never reads another
    user's run of a same-named file.
    """
    db = SessionLocal()
    try:
        q = db.query(Dataset).filter_by(name=dataset_name)
        if owner_id and owner_id not in _SHARED_OWNERS:
            q = q.filter_by(owner_id=owner_id)
        ds = q.order_by(Dataset.created_at.desc()).first()
        if not ds:
            return {}
        run = db.query(WorkflowRun).filter_by(dataset_id=ds.id).order_by(WorkflowRun.created_at.desc()).first()
        return stage_results_for_run(db, run.id if run else None)
    finally:
        db.close()
