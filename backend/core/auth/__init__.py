import bcrypt
from datetime import datetime, timedelta, timezone
from typing import Optional
import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session
from core.repositories.database import get_db
from core.models.models import User
from core.context import current_user_id, current_user_role
import os

# Fail-closed by default: the dev-only bypass/secret below only ever apply when
# ENVIRONMENT is explicitly "development" (unset also counts as development, for
# local convenience) — anything else (production, staging, or a misconfigured/
# unrecognized value) requires a real JWT_SECRET_KEY and a real bearer token.
ENVIRONMENT = os.getenv("ENVIRONMENT", "development")

SECRET_KEY = os.getenv("JWT_SECRET_KEY") or os.getenv("JWT_SECRET")
if not SECRET_KEY:
    import sys as _sys
    if ENVIRONMENT != "development" or getattr(_sys, "frozen", False) or os.getenv("AGENTIX_DESKTOP_MODE", "").lower() == "true":
        raise RuntimeError("JWT_SECRET_KEY must be set outside local development (desktop and frozen builds included)")
    SECRET_KEY = "super-secret-agentix-key-2026"  # dev-only fallback, never used outside development
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24 * 7 # 7 days

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="api/v1/auth/login", auto_error=False)

# ---------------------------------------------------------------------------
# Roles
# ---------------------------------------------------------------------------
# owner > admin > user. "guest" is an internal placeholder row, never a login.
# Legacy RBAC roles (analyst / data_scientist / viewer) keep user-level access.
ROLE_RANK = {"guest": 0, "viewer": 1, "analyst": 1, "data_scientist": 1, "user": 1, "pro": 1, "admin": 2, "owner": 3}
ASSIGNABLE_ROLES = ("user", "pro", "admin")  # "owner" is only ever assigned by bootstrap / migration
PLACEHOLDER_USER_IDS = ("guest_user", "default-user")


def role_rank(role: Optional[str]) -> int:
    return ROLE_RANK.get((role or "").lower(), 0)


def is_admin_role(role: Optional[str]) -> bool:
    """True for admin and owner."""
    return role_rank(role) >= ROLE_RANK["admin"]


def is_desktop_mode() -> bool:
    return os.getenv("AGENTIX_DESKTOP_MODE", "").lower() == "true"


MIN_PASSWORD_LENGTH = 8


def _bcrypt_input(password: str) -> bytes:
    # bcrypt only uses the first 72 *bytes*; bcrypt>=5 raises on longer input.
    # Truncating bytes (not characters) is identical to the previous behaviour
    # for every ASCII password, so existing hashes keep verifying.
    return password.encode("utf-8")[:72]


def verify_password(plain_password: str, hashed_password: str) -> bool:
    if not plain_password or not hashed_password or hashed_password.startswith("!"):
        return False
    try:
        return bcrypt.checkpw(_bcrypt_input(plain_password), hashed_password.encode("utf-8"))
    except Exception:
        return False

def get_password_hash(password: str) -> str:
    salt = bcrypt.gensalt(rounds=12)
    return bcrypt.hashpw(_bcrypt_input(password), salt).decode("utf-8")

def create_access_token(data: dict, expires_delta: Optional[timedelta] = None, session_id: Optional[str] = None):
    """Issue an access JWT. When ``session_id`` is given the token is bound to that
    ``user_sessions`` row and stops working as soon as the session is revoked."""
    to_encode = data.copy()
    if session_id:
        to_encode["sid"] = session_id
    if expires_delta:
        expire = datetime.utcnow() + expires_delta
    else:
        expire = datetime.utcnow() + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire, "iat": datetime.utcnow()})
    
    # Enrich with role permissions and tenant metadata if role is provided
    role = to_encode.get("role")
    if role:
        from core.auth.rbac import get_user_permissions
        to_encode["permissions"] = get_user_permissions(role)
        if "tenant_id" not in to_encode:
            to_encode["tenant_id"] = "default"

    encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
    return encoded_jwt

def _utc_naive_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def get_current_user(token: Optional[str] = Depends(oauth2_scheme), db: Session = Depends(get_db)):
    if not token:
        if ENVIRONMENT != "development" or is_desktop_mode():
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Not authenticated",
                headers={"WWW-Authenticate": "Bearer"},
            )
        # Development-only fallback (ENVIRONMENT == "development", never desktop)
        user = db.query(User).filter(User.email == "admin@agentix.com").first()
        if not user:
            user = User(
                id="default-user",
                email="admin@agentix.com",
                hashed_password=get_password_hash("admin123"),
                role="admin",
                is_active=True
            )
            try:
                db.add(user)
                db.commit()
                db.refresh(user)
            except Exception:
                db.rollback()
        return user

    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        user_id: str = payload.get("sub")
        if user_id is None:
            raise credentials_exception
    except jwt.PyJWTError:
        raise credentials_exception

    if payload.get("type") == "2fa_ticket":
        raise credentials_exception

    desktop = is_desktop_mode()
    session_id = payload.get("sid")
    if desktop and not session_id:
        # Desktop tokens must be revocable: tokens minted before session binding
        # are rejected once, and the user simply signs in again.
        raise credentials_exception

    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        token_email = (payload.get("email") or "").strip().lower()
        if desktop or not token_email:
            # Never materialise accounts from token claims on the desktop.
            raise credentials_exception
        user = db.query(User).filter(User.email == token_email).first()
        if user is None:
            # Web federation (NextAuth signs a backend JWT for its verified user).
            # The role claim is NOT trusted: provisioned users are always "user".
            user = User(
                id=user_id,
                email=token_email,
                hashed_password="!external_auth",
                role="user",
                is_active=True,
            )
            try:
                db.add(user)
                db.commit()
                db.refresh(user)
            except Exception:
                db.rollback()
                user = db.query(User).filter(User.email == token_email).first()
        if user is None:
            raise credentials_exception

    if session_id:
        from core.models.models import UserSession
        sess = db.query(UserSession).filter(UserSession.id == session_id).first()
        if (
            sess is None
            or sess.user_id != user.id
            or sess.revoked
            or (sess.expires_at is not None and sess.expires_at < _utc_naive_now())
        ):
            raise credentials_exception

    if not session_id and getattr(user, "tokens_valid_after", None):
        issued = payload.get("iat")
        if issued is None and payload.get("exp") is not None:
            issued = float(payload["exp"]) - ACCESS_TOKEN_EXPIRE_MINUTES * 60  # conservative estimate
        cutoff = int(user.tokens_valid_after.replace(tzinfo=timezone.utc).timestamp())  # iat has 1 s resolution
        if issued is None or float(issued) < cutoff:
            raise credentials_exception

    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account disabled")
    return user

async def set_user_context(user: User = Depends(get_current_user)):
    # Must be async. FastAPI runs a sync dependency in a worker thread with a
    # COPY of the request context, so a ContextVar set there is lost before
    # the endpoint runs: every route that relied on this dependency alone
    # (predict, chat, workflow status, the /dataset, /platform, /documents and
    # /jobs routers) was executing as "guest_user". An async dependency runs in
    # the request's own context, which sync endpoints then inherit.
    current_user_id.set(user.id)
    current_user_role.set(user.role or "user")
    return user

def get_current_admin(current_user: User = Depends(get_current_user)):
    if not is_admin_role(current_user.role):
        raise HTTPException(status_code=403, detail="Not enough permissions")
    return current_user


# ---------------------------------------------------------------------------
# Granular RBAC & OAuth 2.0 / OIDC Compatibility Layer (Layer 5)
# ---------------------------------------------------------------------------
from core.auth.rbac import (  # noqa: E402
    Role,
    Permission,
    has_permission,
    get_user_permissions,
    require_permission,
)


def introspect_token(token: str) -> dict:
    """RFC 7662 OAuth 2.0 / OIDC Token Introspection endpoint helper."""
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        if payload.get("type") in {"2fa_ticket", "password_reset"}:
            return {"active": False}
        user_id = payload.get("sub")
        if not user_id:
            return {"active": False}
        role = payload.get("role", "viewer")

        # Check database session / account revocation when present
        session_id = payload.get("sid")
        try:
            from core.repositories.database import SessionLocal
            from core.models.models import UserSession

            with SessionLocal() as db:
                db_user = db.query(User).filter(User.id == user_id).first()
                if db_user is not None:
                    if not db_user.is_active:
                        return {"active": False}
                    role = db_user.role
                    if not session_id and getattr(db_user, "tokens_valid_after", None):
                        issued = payload.get("iat")
                        cutoff = int(db_user.tokens_valid_after.replace(tzinfo=timezone.utc).timestamp())
                        if issued is None or float(issued) < cutoff:
                            return {"active": False}
                if session_id:
                    sess = db.query(UserSession).filter(UserSession.id == session_id).first()
                    if (
                        sess is None
                        or sess.user_id != user_id
                        or sess.revoked
                        or (sess.expires_at is not None and sess.expires_at < _utc_naive_now())
                    ):
                        return {"active": False}
        except Exception as exc:
            logger.debug("Token introspection DB check skipped/failed: %s", exc)

        perms = payload.get("permissions") or get_user_permissions(role)
        return {
            "active": True,
            "sub": user_id,
            "role": role,
            "tenant_id": payload.get("tenant_id", "default"),
            "scope": " ".join(perms),
            "permissions": perms,
            "exp": payload.get("exp"),
        }
    except Exception:
        return {"active": False}

