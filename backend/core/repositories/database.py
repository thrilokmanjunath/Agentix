import os
import sys
import time
import logging
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker, declarative_base
from sqlalchemy.exc import OperationalError

logger = logging.getLogger(__name__)


def _default_database_url() -> str:
    env_url = (os.getenv("DATABASE_URL") or "").strip()
    if env_url:
        return env_url
    if (
        os.getenv("AGENTIX_DATA_DIR")
        or os.getenv("AGENTIX_DESKTOP_MODE", "").lower() == "true"
        or getattr(sys, "frozen", False)
    ):
        from core.paths import get_db_path
        return f"sqlite:///{get_db_path()}"
    return "sqlite:///./agentix.db"


RAW_DATABASE_URL = _default_database_url()
if RAW_DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = "postgresql+psycopg2://" + RAW_DATABASE_URL[len("postgres://"):]
elif RAW_DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = "postgresql+psycopg2://" + RAW_DATABASE_URL[len("postgresql://"):]
else:
    DATABASE_URL = RAW_DATABASE_URL

# Connection Pooling & Configuration
if DATABASE_URL.startswith("sqlite"):
    # SQLAlchemy's default QueuePool (pool_size=5, max_overflow=10) is sized for a
    # networked database where each connection is expensive; a SQLite connection is
    # just a local file handle, cheap to hold one per in-flight request. With the
    # default pool, as few as ~12 truly concurrent dataset uploads (each holding a
    # connection through a multi-stage pipeline run) exhausted the pool and failed
    # with "QueuePool limit of size 5 overflow 10 reached, connection timed out" -
    # reproduced directly. WAL mode below already allows real concurrent SQLite
    # access; raise the pool to actually take advantage of that instead of
    # bottlenecking on an unrelated default.
    engine = create_engine(
        DATABASE_URL,
        connect_args={"check_same_thread": False, "timeout": 15},
        pool_size=30,
        max_overflow=60,
        pool_timeout=30,
    )
    # Enable WAL mode for concurrent writes
    from sqlalchemy import event
    @event.listens_for(engine, "connect")
    def set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.close()
else:
    engine = create_engine(
        DATABASE_URL,
        pool_size=5,
        max_overflow=10,
        pool_timeout=30,
        pool_pre_ping=True,  # Health Check before using a connection
        pool_recycle=300     # Recycle connections cleanly for serverless Postgres
    )

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

def wait_for_db(retries=5, delay=5):
    """Retry logic for database connection"""
    for i in range(retries):
        try:
            with engine.connect() as conn:
                logger.info("Successfully connected to the database.")
                return True
        except OperationalError as e:
            logger.warning(f"Database connection failed. Retrying in {delay} seconds... ({i+1}/{retries})")
            time.sleep(delay)
    
    logger.error("Failed to connect to the database after multiple retries.")
    return False

def ensure_guest_user():
    """
    Several code paths (unauthenticated uploads, platform routes) fall back to
    owner_id="guest_user" without ever inserting a matching User row. SQLite
    doesn't enforce foreign keys by default so this went unnoticed, but Postgres
    always enforces them — every unauthenticated WorkflowRun/Dataset insert would
    fail with a ForeignKeyViolation without this row existing first.
    """
    from core.models.models import User
    from core.auth import get_password_hash
    db = SessionLocal()
    try:
        if not db.query(User).filter_by(id="guest_user").first():
            db.add(User(
                id="guest_user",
                email="guest@agentix.local",
                hashed_password="!disabled",
                role="guest",
            ))
            db.commit()
            logger.info("Created default guest_user row.")

        allow_demo_admin = (
            os.getenv("AGENTIX_DESKTOP_MODE", "").lower() != "true"
            and os.getenv("ENVIRONMENT", "development") == "development"
        )
        if allow_demo_admin:
            admin = db.query(User).filter(User.email == "admin@agentix.com").first()
            if not admin:
                db.add(User(
                    id="default-user",
                    email="admin@agentix.com",
                    hashed_password=get_password_hash("admin123"),
                    role="admin",
                    is_active=True,
                ))
                db.commit()
                logger.info("Created default admin user row.")
            elif admin.role != "admin":
                admin.role = "admin"
                db.commit()
                logger.info("Updated admin user role to 'admin'.")
    finally:
        db.close()

def reap_stale_workflow_runs():
    """
    WorkflowRun/PipelineStage progress is only ever advanced by the process
    that started it (FastAPI BackgroundTasks in this in-process orchestrator,
    not a durable external worker). If that process is killed or restarted
    while a run is mid-flight, the run's row is permanently left at status
    "started"/"running" with no code path left to ever move it forward -
    a real, previously-unresolved defect (confirmed via runtime inspection:
    thousands of "started" rows with no dataset_id had accumulated in the
    database from an unrelated bug, plus at least one genuine "running" row
    stale since a prior backend restart).

    On every fresh process start, nothing can possibly still be executing a
    run that predates this process, so any run left at started/running is
    unambiguously stale. Mark it (and any of its non-terminal stages) failed
    with an honest, diagnosable reason instead of leaving it stuck forever
    or silently deleting history.
    """
    from core.models.models import WorkflowRun, PipelineStage
    db = SessionLocal()
    try:
        stale_runs = db.query(WorkflowRun).filter(WorkflowRun.status.in_(["started", "running"])).all()
        if not stale_runs:
            return
        for run in stale_runs:
            run.status = "failed"
            reason = "Backend process restarted while this run was in progress; no worker remained to complete it."
            run.logs = (run.logs + "\n" if run.logs else "") + f"[stale-run-reaper] {reason}"
            for stage in run.stages:
                if stage.status in ("pending", "running"):
                    stage.status = "failed"
                    stage.errors = stage.errors or (
                        '{"root_cause": "StaleRunOnStartup", "message": "%s"}' % reason
                    )
        db.commit()
        logger.warning(f"[stale-run-reaper] Marked {len(stale_runs)} orphaned workflow run(s) as failed on startup.")
    finally:
        db.close()


def _migrate_add_missing_columns():
    """
    Base.metadata.create_all() only creates tables that don't exist yet - it
    never alters an existing table to add a column a model gained later, so
    a column added to a model (e.g. Dataset.parquet_path) would silently be
    missing from an already-initialized database, causing a confusing
    "no such column" error the first time it's read rather than at startup.
    Compares each mapped table's columns against what's actually in the
    database and adds any that are missing, which is safe because every
    column added this way is nullable (ADD COLUMN with no default backfills
    existing rows as NULL in both SQLite and Postgres).
    """
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    for table in Base.metadata.sorted_tables:
        if table.name not in existing_tables:
            continue
        existing_columns = {col["name"] for col in inspector.get_columns(table.name)}
        for column in table.columns:
            if column.name in existing_columns:
                continue
            col_type = column.type.compile(engine.dialect)
            default_clause = ""
            if column.server_default is not None:
                default_val = getattr(column.server_default, "arg", None)
                if default_val is not None:
                    default_clause = f" DEFAULT {default_val}"
            elif not column.nullable:
                # Provide a sensible default fallback for non-nullable boolean/int/string columns
                type_str = str(col_type).lower()
                if "bool" in type_str:
                    default_clause = " DEFAULT 0" if engine.dialect.name == "sqlite" else " DEFAULT FALSE"
                elif "int" in type_str:
                    default_clause = " DEFAULT 0"
                else:
                    default_clause = " DEFAULT ''"

            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE {table.name} ADD COLUMN {column.name} {col_type}{default_clause}"))
            logger.info(f"[migrate] Added missing column {table.name}.{column.name} ({col_type}{default_clause})")


def ensure_sqlite_fts():
    """Initialize SQLite FTS5 virtual table and triggers for document chunk retrieval."""
    if not DATABASE_URL.startswith("sqlite"):
        return
    try:
        with engine.begin() as conn:
            conn.execute(text(
                "CREATE VIRTUAL TABLE IF NOT EXISTS document_chunks_fts "
                "USING fts5(chunk_id UNINDEXED, document_id UNINDEXED, owner_id UNINDEXED, heading, content)"
            ))
    except Exception as exc:
        logger.warning(f"[sqlite-fts] Could not initialize document_chunks_fts: {exc}")


def check_db_integrity() -> dict:
    """Verify database connectivity and SQLite PRAGMA integrity_check."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
            if DATABASE_URL.startswith("sqlite"):
                row = conn.execute(text("PRAGMA integrity_check")).fetchone()
                status = row[0] if row else "unknown"
                return {"ok": status == "ok", "engine": "sqlite", "detail": status}
            return {"ok": True, "engine": "postgresql", "detail": "ok"}
    except Exception as exc:
        return {"ok": False, "engine": "sqlite" if DATABASE_URL.startswith("sqlite") else "postgresql", "detail": str(exc)}


def checkpoint_wal():
    """Flush SQLite WAL frames cleanly before shutdown or backup."""
    if not DATABASE_URL.startswith("sqlite"):
        return
    try:
        with engine.begin() as conn:
            conn.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))
    except Exception as exc:
        logger.debug(f"[sqlite-wal] Checkpoint skipped: {exc}")


def reap_stale_document_jobs():
    """Mark any interrupted in-flight DocumentJob rows as failed on process startup."""
    from core.models.models import DocumentJob, DocumentRecord
    db = SessionLocal()
    try:
        stale_jobs = db.query(DocumentJob).filter(DocumentJob.status.in_(["queued", "running"])).all()
        for job in stale_jobs:
            job.status = "failed"
            job.error_message = job.error_message or "Interrupted by backend restart. You can reprocess cleanly."
            doc = db.query(DocumentRecord).filter_by(id=job.document_id).first()
            if doc and doc.status in ("queued", "running"):
                doc.status = "failed"
                doc.error_message = job.error_message
        if stale_jobs:
            db.commit()
    finally:
        db.close()


_QUERY_INDEXES = (
    # (index name, table, columns) - chosen from real query patterns:
    # job polling (pipeline_stages by run_id), _latest_dataset_and_run,
    # ownership filters on datasets/workflow runs, session checks per request.
    ("ix_pipeline_stages_run_id", "pipeline_stages", "run_id"),
    ("ix_workflow_runs_dataset_id", "workflow_runs", "dataset_id"),
    ("ix_workflow_runs_owner_id", "workflow_runs", "owner_id"),
    ("ix_datasets_owner_id", "datasets", "owner_id"),
    ("ix_chat_messages_conversation_created", "chat_messages", "conversation_id, created_at"),
)


def ensure_wide_integer_columns():
    """datasets.size_bytes must hold >2 GB files (now supported). SQLite INTEGER
    is already 64-bit; Postgres needs an explicit widening."""
    if engine.url.get_backend_name() != "postgresql":
        return
    try:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE datasets ALTER COLUMN size_bytes TYPE BIGINT"))
    except Exception as exc:
        logger.warning("Could not widen datasets.size_bytes: %s", exc)


def ensure_query_indexes():
    from sqlalchemy import inspect as _inspect

    try:
        tables = set(_inspect(engine).get_table_names())
    except Exception:
        return
    with engine.begin() as conn:
        for name, table, cols in _QUERY_INDEXES:
            if table not in tables:
                continue
            try:
                conn.execute(text(f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({cols})"))
            except Exception as exc:
                logger.warning("Could not create index %s: %s", name, exc)


def _run_identity_migration():
    try:
        from core.auth.identity_migration import migrate_identity_engine
        from core.paths import get_backups_dir

        dev = os.getenv("ENVIRONMENT", "development") == "development" and os.getenv("AGENTIX_DESKTOP_MODE", "").lower() != "true"
        migrate_identity_engine(
            engine,
            backup_dir=str(get_backups_dir()),
            disable_demo_admin=not (dev or os.getenv("ENABLE_DEMO_LOGIN") == "true"),
            allow_user_promotion=os.getenv("AGENTIX_DESKTOP_MODE", "").lower() == "true",
        )
    except Exception as exc:  # never block startup on this; log loudly
        logger.error("Identity migration failed (accounts untouched): %s", exc, exc_info=True)


def init_db():
    """Automatic Migration (Creates tables if they do not exist)"""
    import core.models.models  # noqa: F401 - register all SQLAlchemy models on Base.metadata before create_all
    if wait_for_db():
        Base.metadata.create_all(bind=engine)
        _migrate_add_missing_columns()
        ensure_query_indexes()
        ensure_wide_integer_columns()
        ensure_sqlite_fts()
        logger.info("Database schema initialized.")
        ensure_guest_user()
        _run_identity_migration()
        reap_stale_workflow_runs()
        reap_stale_document_jobs()
