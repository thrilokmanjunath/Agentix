from contextvars import ContextVar
current_user_id: ContextVar[str] = ContextVar("current_user_id", default="default")
current_user_role: ContextVar[str] = ContextVar("current_user_role", default="viewer")
