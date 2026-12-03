from fastapi import APIRouter, HTTPException, Depends
from core.repositories.database import SessionLocal
from core.models.models import WorkflowRun, PipelineStage, Dataset, User
from core.auth import get_current_user, is_admin_role
import json

router = APIRouter()

@router.get("/{job_id}")
def get_job_status(job_id: str, current_user: User = Depends(get_current_user)):
    db = SessionLocal()
    try:
        run = db.query(WorkflowRun).filter_by(id=job_id).first()
        if not run:
            raise HTTPException(status_code=404, detail="Job not found")

        # Tenant isolation & authorization check
        user_id = current_user.id
        if run.owner_id != user_id and not is_admin_role(current_user.role):
            raise HTTPException(status_code=403, detail="Forbidden: You do not have permission to access this job.")
            
        stages = db.query(PipelineStage).filter_by(run_id=job_id).order_by(PipelineStage.step_order).all()
        
        current_stage = "Starting..."
        current_stage_index = 0
        progress = 0
        total_stages = len(stages)
        error = None
        result = None
        
        # Calculate progress and find current stage
        completed_count = 0
        for i, stage in enumerate(stages):
            if stage.status == "completed":
                completed_count += 1
                if i == total_stages - 1:
                    current_stage = "Complete"
                    current_stage_index = total_stages
            elif stage.status == "running":
                current_stage = stage.agent_name
                current_stage_index = i
            elif stage.status == "failed":
                current_stage = stage.agent_name
                current_stage_index = i
                error = stage.errors
                
        # Live intra-stage progress (rows/bytes streamed) from the pipeline worker.
        from core import jobs as _jobs
        live = _jobs.get_progress(job_id)
        stage_fraction = float(live.get("fraction") or 0.0) if live.get("stage") == current_stage else 0.0
        progress = int(((completed_count + min(stage_fraction, 0.99)) / max(1, total_stages)) * 100)
        if run.status in ("started", "running") and not any(st.status == "running" for st in stages) and live.get("stage") == "queued":
            current_stage = "Queued (waiting for another dataset to finish)"

        if run.status == "completed":
            progress = 100
            current_stage = "Complete"
            current_stage_index = total_stages

        dataset_name = "Unknown"
        if run.dataset_id:
            dataset = db.query(Dataset).filter_by(id=run.dataset_id).first()
            if dataset:
                dataset_name = dataset.name

        if run.status == "completed":
            result = {
                stage.agent_name: json.loads(stage.output_data)
                for stage in stages
                if stage.status == "completed" and stage.output_data
            }

        eta = None
        if run.status in ("started", "running") and run.created_at and 5 <= progress < 100:
            from datetime import datetime as _dt
            elapsed = (_dt.utcnow() - run.created_at).total_seconds()
            eta = int(elapsed * (100 - progress) / progress)

        if error and not is_admin_role(current_user.role):
            try:  # tracebacks are diagnostics, not user-facing content
                err_obj = json.loads(error)
                err_obj.pop("stack_trace", None)
                error = json.dumps(err_obj)
            except Exception:
                pass

        return {
            "job_id": run.id,
            "status": run.status,
            "dataset_name": dataset_name,
            "current_stage": current_stage,
            "current_stage_index": current_stage_index,
            "total_stages": total_stages,
            "progress": progress,
            "estimated_remaining": eta,  # seconds, extrapolated from elapsed time; None when unknown
            "stage_progress": live or None,
            "error": error,
            "result": result
        }
    finally:
        db.close()


@router.post("/{job_id}/cancel")
def cancel_job(job_id: str, current_user: User = Depends(get_current_user)):
    """Request cancellation. The worker stops at the next batch/stage boundary,
    marks the run 'cancelled' and removes partial outputs of the interrupted step."""
    db = SessionLocal()
    try:
        run = db.query(WorkflowRun).filter_by(id=job_id).first()
        if not run:
            raise HTTPException(status_code=404, detail="Job not found")
        if run.owner_id != current_user.id and not is_admin_role(current_user.role):
            raise HTTPException(status_code=403, detail="Forbidden: You do not have permission to cancel this job.")
        if run.status in ("completed", "failed", "cancelled"):
            return {"job_id": job_id, "status": run.status, "cancelled": False}
        from core import jobs as _jobs
        _jobs.request_cancel(job_id)
        return {"job_id": job_id, "status": "cancelling", "cancelled": True}
    finally:
        db.close()
