from sqlalchemy import BigInteger, Column, Integer, String, Boolean, DateTime, ForeignKey, Text, Float
from sqlalchemy.orm import relationship
from datetime import datetime, timezone
import uuid
from core.repositories.database import Base


def _utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(Base):
    __tablename__ = "users"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    email = Column(String, unique=True, index=True, nullable=False)
    full_name = Column(String, nullable=True)
    hashed_password = Column(String, nullable=False)
    role = Column(String, default="user")
    is_active = Column(Boolean, default=True)
    onboarding_completed = Column(Boolean, default=False, nullable=True)
    preferences_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=_utc_now)

    # Enterprise Two-Factor Authentication (TOTP)
    # Sessionless (web-federated / pre-upgrade) tokens issued before this
    # instant are rejected: makes logout/password change/admin reset effective
    # for tokens that are not bound to a user_sessions row.
    tokens_valid_after = Column(DateTime, nullable=True)
    two_factor_enabled = Column(Boolean, default=False, nullable=False)
    two_factor_secret_encrypted = Column(String, nullable=True)
    two_factor_confirmed_at = Column(DateTime, nullable=True)
    last_totp_time_step = Column(Integer, nullable=True)

    # Centralized Entitlement & Account Recovery
    entitlement_tier = Column(String, default="standard", nullable=False)  # standard | pro | admin | owner
    company_account_id = Column(String, nullable=True, index=True)
    email_verified = Column(Boolean, default=False, nullable=False)
    password_reset_token_hash = Column(String, nullable=True, index=True)
    password_reset_expires_at = Column(DateTime, nullable=True)

    datasets = relationship("Dataset", back_populates="owner", cascade="all, delete-orphan")
    settings = relationship("UserSettings", back_populates="owner", uselist=False, cascade="all, delete-orphan")
    workflow_runs = relationship("WorkflowRun", back_populates="owner", cascade="all, delete-orphan")
    conversations = relationship("Conversation", back_populates="owner", cascade="all, delete-orphan")
    recovery_codes = relationship("TwoFactorRecoveryCode", back_populates="user", cascade="all, delete-orphan")
    sessions = relationship("UserSession", back_populates="user", cascade="all, delete-orphan")
    workspaces = relationship("Workspace", back_populates="owner", cascade="all, delete-orphan")
    documents = relationship("DocumentRecord", back_populates="owner", cascade="all, delete-orphan")

class TwoFactorRecoveryCode(Base):
    __tablename__ = "two_factor_recovery_codes"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id"), nullable=False, index=True)
    code_hash = Column(String, nullable=False)
    used = Column(Boolean, default=False, nullable=False)
    used_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    user = relationship("User", back_populates="recovery_codes")

class UserSession(Base):
    __tablename__ = "user_sessions"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id"), nullable=False, index=True)
    session_token_hash = Column(String, unique=True, index=True, nullable=False)
    ip_address = Column(String, nullable=True)
    user_agent = Column(String, nullable=True)
    device_type = Column(String, nullable=True)
    last_active = Column(DateTime, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=True)
    revoked = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    user = relationship("User", back_populates="sessions")

class UserSettings(Base):
    __tablename__ = "user_settings"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id"), unique=True, nullable=False)
    llm_provider = Column(String, default="ollama")
    openai_api_key = Column(String, nullable=True)  # Legacy column; secrets now live in OS Keychain
    theme = Column(String, default="alabaster")
    extra_json = Column(Text, nullable=True)

    owner = relationship("User", back_populates="settings")


class Workspace(Base):
    __tablename__ = "workspaces"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    name = Column(String, nullable=False, default="Institutional Workspace")
    owner_id = Column(String, ForeignKey("users.id"), nullable=False, index=True)
    created_at = Column(DateTime, default=_utc_now)

    owner = relationship("User", back_populates="workspaces")


class Dataset(Base):
    __tablename__ = "datasets"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    name = Column(String, index=True, nullable=False)
    owner_id = Column(String, ForeignKey("users.id"), nullable=False)
    filepath = Column(String, nullable=False)
    rows = Column(Integer, default=0)
    columns = Column(Integer, default=0)
    size_bytes = Column(BigInteger, default=0)
    created_at = Column(DateTime, default=_utc_now)

    # Pipeline intermediate state & persisted metadata
    parquet_path = Column(String, nullable=True)
    target_column = Column(String, nullable=True)
    problem_type = Column(String, nullable=True)
    y_test_json = Column(Text, nullable=True)
    y_pred_json = Column(Text, nullable=True)
    outliers_count = Column(Integer, nullable=True)
    preview_json = Column(Text, nullable=True)
    model_artifact_path = Column(String, nullable=True)

    owner = relationship("User", back_populates="datasets")


class DatasetVersion(Base):
    __tablename__ = "dataset_versions"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    dataset_id = Column(String, ForeignKey("datasets.id", ondelete="CASCADE"), nullable=False, index=True)
    version_number = Column(Integer, nullable=False, default=1)
    summary = Column(Text, nullable=True)
    filepath = Column(String, nullable=False)
    parquet_path = Column(String, nullable=True)
    rows = Column(Integer, default=0)
    columns = Column(Integer, default=0)
    created_at = Column(DateTime, default=_utc_now)

class WorkflowRun(Base):
    __tablename__ = "workflow_runs"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    owner_id = Column(String, ForeignKey("users.id"), nullable=False)
    dataset_id = Column(String, ForeignKey("datasets.id"), nullable=True)
    status = Column(String, default="running") # running, completed, failed
    execution_time = Column(Float, default=0.0)
    logs = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    
    owner = relationship("User", back_populates="workflow_runs")
    stages = relationship("PipelineStage", back_populates="run", cascade="all, delete-orphan", order_by="PipelineStage.step_order")

class PipelineStage(Base):
    __tablename__ = "pipeline_stages"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    run_id = Column(String, ForeignKey("workflow_runs.id"), nullable=False)
    agent_name = Column(String, nullable=False)
    step_order = Column(Integer, nullable=False)
    status = Column(String, default="pending") # pending, started, running, completed, failed
    execution_time = Column(Float, default=0.0)
    memory_usage_mb = Column(Float, default=0.0)
    output_data = Column(Text, nullable=True) # JSON
    errors = Column(Text, nullable=True) # JSON
    warnings = Column(Text, nullable=True) # JSON
    recommendations = Column(Text, nullable=True) # JSON
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    run = relationship("WorkflowRun", back_populates="stages")

class Conversation(Base):
    __tablename__ = "conversations"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    title = Column(String, nullable=False, default="New Conversation")
    owner_id = Column(String, ForeignKey("users.id"), nullable=False)
    tenant_id = Column(String, default="default", nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    owner = relationship("User", back_populates="conversations")
    messages = relationship("ChatMessage", back_populates="conversation", cascade="all, delete-orphan", order_by="ChatMessage.created_at")

class ChatMessage(Base):
    __tablename__ = "chat_messages"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    conversation_id = Column(String, ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False)
    role = Column(String, nullable=False) # 'user' or 'agent'
    content = Column(Text, nullable=False)
    model = Column(String, nullable=True)
    latency_ms = Column(Integer, nullable=True)
    tokens = Column(Integer, nullable=True)
    cached = Column(Boolean, default=False)
    guardrail_status = Column(String, nullable=True)
    attachments_json = Column(Text, nullable=True)
    citations_json = Column(Text, nullable=True)
    feedback = Column(String, nullable=True)
    created_at = Column(DateTime, default=_utc_now)

    conversation = relationship("Conversation", back_populates="messages")


class ChatAttachment(Base):
    __tablename__ = "chat_attachments"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    owner_id = Column(String, ForeignKey("users.id"), nullable=False, index=True)
    conversation_id = Column(String, nullable=True, index=True)
    filename = Column(String, nullable=False)
    mime_type = Column(String, nullable=False)
    kind = Column(String, nullable=False, default="image")  # image | document
    size_bytes = Column(Integer, nullable=False, default=0)
    sha256 = Column(String, nullable=False)
    storage_path = Column(String, nullable=False)
    ocr_text = Column(Text, nullable=True)
    metadata_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=_utc_now)


class DocumentRecord(Base):
    __tablename__ = "documents"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    owner_id = Column(String, ForeignKey("users.id"), nullable=False, index=True)
    batch_id = Column(String, nullable=True, index=True)
    tenant_id = Column(String, nullable=True, index=True)
    filename = Column(String, nullable=False)
    file_ext = Column(String, nullable=False)
    mime_type = Column(String, nullable=False)
    size_bytes = Column(Integer, nullable=False, default=0)
    sha256 = Column(String, nullable=False, index=True)
    storage_path = Column(String, nullable=False)
    classification = Column(String, nullable=False, default="unknown")  # digital_pdf | scanned_pdf | image | office | tabular | text
    extraction_method = Column(String, nullable=True)  # pymupdf | paddleocr | pp_structure_v3 | docx | pptx | pandas
    status = Column(String, nullable=False, default="queued")  # queued | running | completed | failed | cancelled
    page_count = Column(Integer, default=0)
    word_count = Column(Integer, default=0)
    table_count = Column(Integer, default=0)
    confidence_avg = Column(Float, nullable=True)
    normalized_json = Column(Text, nullable=True)
    warnings_json = Column(Text, nullable=True)
    error_message = Column(Text, nullable=True)
    created_at = Column(DateTime, default=_utc_now)
    updated_at = Column(DateTime, default=_utc_now, onupdate=_utc_now)

    owner = relationship("User", back_populates="documents")
    chunks = relationship("DocumentChunk", back_populates="document", cascade="all, delete-orphan")
    jobs = relationship("DocumentJob", back_populates="document", cascade="all, delete-orphan")
    reports = relationship("DocumentReport", back_populates="document", cascade="all, delete-orphan")


class DocumentChunk(Base):
    __tablename__ = "document_chunks"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    document_id = Column(String, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    owner_id = Column(String, nullable=False, index=True)
    chunk_index = Column(Integer, nullable=False)
    page_number = Column(Integer, nullable=True)
    section_heading = Column(String, nullable=True)
    chunk_type = Column(String, nullable=False, default="text")  # text | table | heading
    content = Column(Text, nullable=False)
    metadata_json = Column(Text, nullable=True)
    embedding_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=_utc_now)

    document = relationship("DocumentRecord", back_populates="chunks")


class DocumentJob(Base):
    __tablename__ = "document_jobs"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    document_id = Column(String, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    owner_id = Column(String, nullable=False, index=True)
    status = Column(String, nullable=False, default="queued")  # queued | running | completed | failed | cancelled
    current_stage = Column(String, nullable=False, default="upload")
    stage_index = Column(Integer, nullable=False, default=1)
    total_stages = Column(Integer, nullable=False, default=8)
    progress = Column(Integer, nullable=False, default=0)
    duration_sec = Column(Float, nullable=True)
    cancel_requested = Column(Boolean, nullable=False, default=False)
    error_message = Column(Text, nullable=True)
    diagnostics_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=_utc_now)
    updated_at = Column(DateTime, default=_utc_now, onupdate=_utc_now)

    document = relationship("DocumentRecord", back_populates="jobs")


class DocumentReport(Base):
    __tablename__ = "document_reports"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    document_id = Column(String, ForeignKey("documents.id", ondelete="CASCADE"), nullable=True, index=True)
    owner_id = Column(String, nullable=False, index=True)
    report_type = Column(String, nullable=False)  # document_ingestion | dataset_profile | automl | xai | diagnostics
    title = Column(String, nullable=False)
    format = Column(String, nullable=False, default="json")
    storage_path = Column(String, nullable=True)
    summary_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=_utc_now)

    document = relationship("DocumentRecord", back_populates="reports")


class NotificationItem(Base):
    __tablename__ = "notifications"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    owner_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    title = Column(String, nullable=False)
    message = Column(Text, nullable=False)
    severity = Column(String, default="info")
    read = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=_utc_now)


class DocumentBatch(Base):
    __tablename__ = "document_batches"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    owner_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    title = Column(String, nullable=True)
    status = Column(String, nullable=False, default="queued")  # queued | running | completed | partial_failure | failed
    total_files = Column(Integer, nullable=False, default=0)
    completed_files = Column(Integer, nullable=False, default=0)
    failed_files = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, default=_utc_now)
    updated_at = Column(DateTime, default=_utc_now, onupdate=_utc_now)


class EntitlementEntry(Base):
    __tablename__ = "entitlement_registry"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    company_account_id = Column(String, unique=True, index=True, nullable=False)
    account_email = Column(String, nullable=True, index=True)
    entitlement_type = Column(String, nullable=False, default="pro_customer")  # admin | pro_customer
    status = Column(String, nullable=False, default="active")  # active | suspended | revoked
    assigned_user_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    source = Column(String, nullable=False, default="company_registry")
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime, default=_utc_now)
    updated_at = Column(DateTime, default=_utc_now, onupdate=_utc_now)


class EntitlementAuditLog(Base):
    __tablename__ = "entitlement_audit_logs"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    actor_user_id = Column(String, nullable=True, index=True)
    target_user_id = Column(String, nullable=True, index=True)
    company_account_id = Column(String, nullable=True, index=True)
    action = Column(String, nullable=False)
    before_state = Column(Text, nullable=True)
    after_state = Column(Text, nullable=True)
    detail = Column(Text, nullable=True)
    created_at = Column(DateTime, default=_utc_now)


class ActivityEntry(Base):
    __tablename__ = "activity_entries"
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    owner_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    action = Column(String, nullable=False)
    category = Column(String, default="platform")
    detail = Column(Text, nullable=True)
    created_at = Column(DateTime, default=_utc_now)
