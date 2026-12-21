from core.auth.rbac import get_user_permissions
import re
import os
import time
import hashlib
import secrets
import threading
import smtplib
from email.message import EmailMessage
from datetime import datetime, timedelta, timezone
from typing import Optional, List, Dict, Any
from fastapi import APIRouter, Depends, HTTPException, status, Request, Header
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.orm import Session
from pydantic import BaseModel, Field
import jwt

from core.repositories.database import get_db
from core.models.models import User, TwoFactorRecoveryCode, UserSession
from core.auth import (
    verify_password,
    get_password_hash,
    create_access_token,
    get_current_user,
    SECRET_KEY,
    ALGORITHM,
    ACCESS_TOKEN_EXPIRE_MINUTES,
    MIN_PASSWORD_LENGTH,
    oauth2_scheme,
)
from core.auth.entitlements import get_user_entitlement_summary, record_audit_event
from core.auth.crypto import encrypt_secret, decrypt_secret
from core.auth.totp import (
    generate_totp_secret,
    get_totp_uri,
    generate_qr_svg_data_uri,
    verify_totp_code,
    generate_backup_codes,
    hash_backup_code,
)
from core.auth.google_oauth import (
    verify_google_id_token,
    verify_google_claims,
    resolve_or_create_google_user,
)

router = APIRouter()

EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# ---------------------------------------------------------------------------
# Request & Response Schemas
# ---------------------------------------------------------------------------

class UserCreate(BaseModel):
    email: str
    password: str = Field(..., min_length=8, description="Password must be at least 8 characters long")
    role: str = "user"
    full_name: Optional[str] = None
    name: Optional[str] = None

class Token(BaseModel):
    access_token: Optional[str] = None
    token_type: Optional[str] = "bearer"
    requires_2fa: Optional[bool] = False
    ticket: Optional[str] = None
    email: Optional[str] = None
    user: Optional[Dict[str, Any]] = None

class GoogleVerifyRequest(BaseModel):
    id_token: Optional[str] = None
    credential: Optional[str] = None
    claims: Optional[Dict[str, Any]] = None

class TwoFactorVerifySetupRequest(BaseModel):
    code: str

class TwoFactorChallengeRequest(BaseModel):
    ticket: str
    code: str

class TwoFactorBackupRequest(BaseModel):
    ticket: str
    backup_code: str

class TwoFactorDisableRequest(BaseModel):
    code: str
    password: Optional[str] = None

class RevokeSessionRequest(BaseModel):
    session_id: Optional[str] = None
    revoke_all_others: Optional[bool] = False


class ForgotPasswordRequest(BaseModel):
    email: str


class ResetPasswordRequest(BaseModel):
    token: str
    new_password: str = Field(..., min_length=8)


_AUTH_LOCK = threading.Lock()
_2FA_FAILED_ATTEMPTS: Dict[str, List[float]] = {}
_FORGOT_PW_RATE: Dict[str, List[float]] = {}


def _check_forgot_rate_limit(key: str, max_attempts: int = 5, window_sec: int = 900) -> bool:
    now = time.time()
    with _AUTH_LOCK:
        recent = [t for t in _FORGOT_PW_RATE.get(key, []) if now - t < window_sec]
        if len(recent) >= max_attempts:
            _FORGOT_PW_RATE[key] = recent
            return False
        recent.append(now)
        _FORGOT_PW_RATE[key] = recent
        return True


def _check_2fa_ticket_attempts(ticket: str, max_attempts: int = 5) -> None:
    ticket_key = hashlib.sha256(ticket.encode("utf-8")).hexdigest()
    now = time.time()
    with _AUTH_LOCK:
        recent = [t for t in _2FA_FAILED_ATTEMPTS.get(ticket_key, []) if now - t < 600]
        _2FA_FAILED_ATTEMPTS[ticket_key] = recent
        if len(recent) >= max_attempts:
            raise HTTPException(
                status_code=429,
                detail="Too many failed 2FA verification attempts. Please sign in again.",
            )


def _record_2fa_failure(ticket: str) -> None:
    ticket_key = hashlib.sha256(ticket.encode("utf-8")).hexdigest()
    with _AUTH_LOCK:
        _2FA_FAILED_ATTEMPTS.setdefault(ticket_key, []).append(time.time())


def _clear_2fa_failures(ticket: str) -> None:
    ticket_key = hashlib.sha256(ticket.encode("utf-8")).hexdigest()
    with _AUTH_LOCK:
        _2FA_FAILED_ATTEMPTS.pop(ticket_key, None)


def send_password_reset_email(email: str, reset_token: str, expires_minutes: int = 15) -> bool:
    """Send password reset instructions via configured SMTP or Resend if available."""
    app_url = (os.getenv("NEXTAUTH_URL") or os.getenv("AGENTIX_WEB_URL") or "http://127.0.0.1:3000").rstrip("/")
    reset_link = f"{app_url}/login?reset_token={reset_token}"
    resend_key = os.getenv("RESEND_API_KEY", "").strip()
    email_from = os.getenv("EMAIL_FROM", "").strip()
    if resend_key and email_from:
        try:
            import requests
            resp = requests.post(
                "https://api.resend.com/emails",
                headers={"Authorization": f"Bearer {resend_key}", "Content-Type": "application/json"},
                json={
                    "from": email_from,
                    "to": [email],
                    "subject": "Agentix Password Reset Request",
                    "text": (
                        f"A password reset was requested for your Agentix account.\n\n"
                        f"Reset link (valid for {expires_minutes} minutes): {reset_link}\n"
                        f"If you did not request this, you can safely ignore this email."
                    ),
                },
                timeout=10,
            )
            return resp.status_code < 300
        except Exception:
            return False

    smtp_host = os.getenv("SMTP_HOST", "").strip()
    if smtp_host and email_from:
        try:
            msg = EmailMessage()
            msg["Subject"] = "Agentix Password Reset Request"
            msg["From"] = email_from
            msg["To"] = email
            msg.set_content(
                f"A password reset was requested for your Agentix account.\n\n"
                f"Reset link (valid for {expires_minutes} minutes): {reset_link}\n"
                f"If you did not request this, you can safely ignore this email."
            )
            smtp_port = int(os.getenv("SMTP_PORT", "587"))
            with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as server:
                if os.getenv("SMTP_TLS", "true").lower() == "true":
                    server.starttls()
                smtp_user = os.getenv("SMTP_USER", "").strip()
                smtp_pass = os.getenv("SMTP_PASSWORD", "").strip()
                if smtp_user and smtp_pass:
                    server.login(smtp_user, smtp_pass)
                server.send_message(msg)
            return True
        except Exception:
            return False

    return False

# ---------------------------------------------------------------------------
# Ticket & Session Helpers
# ---------------------------------------------------------------------------

def _utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def create_2fa_ticket(user_id: str, email: str) -> str:
    """Generate a short-lived (5 min) signed ticket for pending 2FA challenges."""
    expire = datetime.now(timezone.utc) + timedelta(minutes=5)
    payload = {
        "sub": user_id,
        "email": email,
        "type": "2fa_ticket",
        "exp": expire,
    }
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)

def verify_2fa_ticket(ticket: str) -> Dict[str, Any]:
    """Validate a 2FA challenge ticket."""
    try:
        payload = jwt.decode(ticket, SECRET_KEY, algorithms=[ALGORITHM])
        if payload.get("type") != "2fa_ticket":
            raise HTTPException(status_code=401, detail="Invalid 2FA challenge ticket type")
        return payload
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Expired or invalid 2FA challenge ticket")

def record_user_session(db: Session, user_id: str, request: Optional[Request] = None) -> UserSession:
    """Record an active session for the authenticated user."""
    ip_addr = "127.0.0.1"
    ua = "Agentix Client"
    if request:
        client_host = getattr(request.client, "host", None)
        if client_host:
            ip_addr = client_host
        fwd = request.headers.get("x-forwarded-for")
        if fwd:
            ip_addr = fwd.split(",")[0].strip()
        ua = request.headers.get("user-agent", ua)
    
    device_type = "Desktop" if "Windows" in ua or "Macintosh" in ua or "Linux" in ua else "Mobile"
    token_hash = hashlib.sha256(os.urandom(32)).hexdigest()

    session = UserSession(
        user_id=user_id,
        session_token_hash=token_hash,
        ip_address=ip_addr,
        user_agent=ua[:255] if ua else None,
        device_type=device_type,
        last_active=_utc_now(),
        expires_at=_utc_now() + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES),
        revoked=False,
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    return session

def issue_session_token(db: Session, user: User, request: Optional[Request] = None) -> str:
    """Create a ``user_sessions`` row and an access JWT bound to it (``sid``).

    Revoking the row (logout, session revoke, password change, admin disable)
    invalidates the token immediately instead of waiting for JWT expiry."""
    session = record_user_session(db, user.id, request=request)
    return create_access_token(
        data={"sub": user.id, "email": user.email, "role": user.role},
        session_id=session.id,
    )


def revoke_user_sessions(db: Session, user_id: str, keep_session_id: Optional[str] = None) -> int:
    q = db.query(UserSession).filter(UserSession.user_id == user_id, UserSession.revoked == False)
    if keep_session_id:
        q = q.filter(UserSession.id != keep_session_id)
    n = q.update({"revoked": True}, synchronize_session=False)
    # Also invalidate sessionless tokens (web federation / issued pre-upgrade).
    db.query(User).filter(User.id == user_id).update(
        {"tokens_valid_after": datetime.now(timezone.utc).replace(tzinfo=None)}, synchronize_session=False
    )
    db.commit()
    return n


def current_session_id(token: Optional[str]) -> Optional[str]:
    if not token:
        return None
    try:
        return jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM]).get("sid")
    except jwt.PyJWTError:
        return None


# ---------------------------------------------------------------------------
# Native Email / Password Authentication
# ---------------------------------------------------------------------------

@router.post("/register", response_model=Token)
def register(user: UserCreate, request: Request, db: Session = Depends(get_db)):
    clean_email = user.email.strip().lower()
    if not EMAIL_REGEX.match(clean_email):
        raise HTTPException(
            status_code=400,
            detail="Invalid email format. Please use an address with a domain (e.g. name@organization.com).",
        )

    if len(user.password) < MIN_PASSWORD_LENGTH:
        raise HTTPException(status_code=400, detail=f"Password must be at least {MIN_PASSWORD_LENGTH} characters long")

    db_user = db.query(User).filter(User.email == clean_email).first()
    if db_user:
        raise HTTPException(status_code=400, detail="Email already registered")
    
    hashed_password = get_password_hash(user.password)
    clean_name = (user.full_name or user.name or clean_email.split("@")[0]).strip()[:120]
    db_user = User(
        email=clean_email,
        full_name=clean_name,
        hashed_password=hashed_password,
        role="user",
        entitlement_tier="standard",
        email_verified=False,
        onboarding_completed=True,
    )
    db.add(db_user)
    db.commit()
    db.refresh(db_user)

    try:
        from core.models.models import Workspace
        db.add(Workspace(name="Institutional Workspace", owner_id=db_user.id))
        db.commit()
    except Exception:
        db.rollback()

    try:
        record_audit_event(
            db,
            actor_user_id=db_user.id,
            action="account_created",
            target_user_id=db_user.id,
            after_state={"email": db_user.email, "role": db_user.role, "entitlement_tier": db_user.entitlement_tier},
            detail="Self-service registration",
            commit=True,
        )
    except Exception:
        db.rollback()
    
    access_token = issue_session_token(db, db_user, request=request)
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user": {
            "id": db_user.id,
            "email": db_user.email,
            "role": db_user.role,
            "full_name": db_user.full_name,
            "entitlement": get_user_entitlement_summary(db_user),
        },
    }


class _LoginThrottle:
    """Per-account limit on failed password attempts.

    The middleware's 30-per-minute limit is per IP, which does nothing against
    a slow guess of one account from many addresses. After 5 failures within
    15 minutes the account must wait, doubling from 30 s up to 15 minutes.
    A success clears it. In memory: a restart resets it, which is acceptable
    for a single-node desktop/back end and keeps no extra state on disk.
    """

    WINDOW_S = 15 * 60
    FREE_ATTEMPTS = 5
    MAX_WAIT_S = 15 * 60

    def __init__(self) -> None:
        import threading

        self._fails: dict = {}
        self._lock = threading.Lock()

    def _recent(self, key: str, now: float) -> list:
        times = [t for t in self._fails.get(key, []) if now - t < self.WINDOW_S]
        self._fails[key] = times
        return times

    def retry_after(self, key: str) -> int:
        now = time.time()
        with self._lock:
            times = self._recent(key, now)
            extra = len(times) - self.FREE_ATTEMPTS
            if extra < 0:
                return 0
            wait = min(self.MAX_WAIT_S, 30 * (2 ** extra))
            remaining = int(times[-1] + wait - now)
            return max(0, remaining)

    def record_failure(self, key: str) -> None:
        with self._lock:
            self._recent(key, time.time()).append(time.time())

    def clear(self, key: str) -> None:
        with self._lock:
            self._fails.pop(key, None)

    def reset_all(self) -> None:
        with self._lock:
            self._fails.clear()


_login_throttle = _LoginThrottle()

@router.post("/login", response_model=Token)
def login(request: Request, form_data: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    clean_email = form_data.username.strip().lower()
    wait = _login_throttle.retry_after(clean_email)
    if wait:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Too many failed sign-in attempts for this account. Try again in {wait} seconds.",
            headers={"Retry-After": str(wait)},
        )
    user = db.query(User).filter(User.email == clean_email).first()
    if not user or not verify_password(form_data.password, user.hashed_password):
        _login_throttle.record_failure(clean_email)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    _login_throttle.clear(clean_email)
    if not user.is_active:
        raise HTTPException(status_code=403, detail="Inactive user account")
    
    if user.two_factor_enabled:
        ticket = create_2fa_ticket(user.id, user.email)
        return {
            "requires_2fa": True,
            "ticket": ticket,
            "email": user.email,
            "access_token": "",
            "token_type": "bearer",
        }

    access_token = issue_session_token(db, user, request=request)
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user": {
            "id": user.id,
            "email": user.email,
            "role": user.role,
            "full_name": user.full_name,
            "entitlement": get_user_entitlement_summary(user),
        },
    }

@router.post("/refresh", response_model=Token)
def refresh_token(
    request: Request,
    current_user: User = Depends(get_current_user),
    token: Optional[str] = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
):
    """Rotate the session: the presented token's session is revoked and a new one issued."""
    if not current_user.is_active:
        raise HTTPException(status_code=403, detail="Inactive user account")
    old_sid = current_session_id(token)
    access_token = issue_session_token(db, current_user, request=request)
    if old_sid:
        db.query(UserSession).filter(UserSession.id == old_sid).update({"revoked": True})
        db.commit()
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user": {
            "id": current_user.id,
            "email": current_user.email,
            "role": current_user.role,
            "full_name": current_user.full_name,
            "entitlement": get_user_entitlement_summary(current_user),
        },
    }


@router.post("/forgot-password")
def forgot_password(
    req: ForgotPasswordRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    """Enumeration-resistant forgot-password request issuing single-use hashed token."""
    clean_email = (req.email or "").strip().lower()
    client_ip = getattr(request.client, "host", None) or "unknown"
    generic_msg = {
        "success": True,
        "message": "If an account exists for that email address, password reset instructions have been issued.",
    }
    if not EMAIL_REGEX.match(clean_email):
        return generic_msg

    if not _check_forgot_rate_limit(f"ip:{client_ip}") or not _check_forgot_rate_limit(f"email:{clean_email}"):
        return generic_msg

    user = db.query(User).filter(User.email == clean_email).first()
    if not user or not user.is_active:
        return generic_msg

    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    user.password_reset_token_hash = token_hash
    user.password_reset_expires_at = _utc_now() + timedelta(minutes=15)
    db.commit()

    delivered = send_password_reset_email(user.email, raw_token, expires_minutes=15)
    try:
        record_audit_event(
            db,
            actor_user_id=user.id,
            action="password_reset_requested",
            target_user_id=user.id,
            detail=f"delivery={'email' if delivered else 'pending_unconfigured_mailer'}",
            commit=True,
        )
    except Exception:
        db.rollback()
    return generic_msg


@router.post("/reset-password")
def reset_password(
    req: ResetPasswordRequest,
    db: Session = Depends(get_db),
):
    """Complete password reset using a valid single-use reset token and revoke all sessions."""
    raw_token = (req.token or "").strip()
    if not raw_token:
        raise HTTPException(status_code=400, detail="Reset token is required")
    if len(req.new_password or "") < MIN_PASSWORD_LENGTH:
        raise HTTPException(
            status_code=400,
            detail=f"Password must be at least {MIN_PASSWORD_LENGTH} characters long",
        )

    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    now = _utc_now()
    user = (
        db.query(User)
        .filter(
            User.password_reset_token_hash == token_hash,
            User.password_reset_expires_at.isnot(None),
        )
        .first()
    )
    if not user or user.password_reset_expires_at < now:
        raise HTTPException(status_code=400, detail="Invalid or expired password reset token")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="Account is suspended or inactive")

    user.hashed_password = get_password_hash(req.new_password)
    user.password_reset_token_hash = None
    user.password_reset_expires_at = None
    db.commit()

    revoked = revoke_user_sessions(db, user.id)
    try:
        record_audit_event(
            db,
            actor_user_id=user.id,
            action="password_reset_completed",
            target_user_id=user.id,
            after_state={"revoked_sessions": revoked},
            detail="Self-service password reset completed",
            commit=True,
        )
    except Exception:
        db.rollback()

    return {
        "success": True,
        "revoked_sessions": revoked,
        "message": "Password updated successfully. All active sessions have been signed out.",
    }

class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


@router.post("/change-password")
def change_password(
    req: ChangePasswordRequest,
    current_user: User = Depends(get_current_user),
    token: Optional[str] = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
):
    """Change own password (requires the current one). Other sessions are revoked."""
    if not verify_password(req.current_password, current_user.hashed_password):
        raise HTTPException(status_code=401, detail="Current password is incorrect")
    if len(req.new_password or "") < MIN_PASSWORD_LENGTH:
        raise HTTPException(status_code=400, detail=f"Password must be at least {MIN_PASSWORD_LENGTH} characters long")
    user = db.query(User).filter(User.id == current_user.id).first()
    user.hashed_password = get_password_hash(req.new_password)
    db.commit()
    revoked = revoke_user_sessions(db, user.id, keep_session_id=current_session_id(token))
    return {"success": True, "revoked_sessions": revoked}

@router.post("/logout")
def logout_session(
    all_sessions: bool = False,
    token: Optional[str] = Depends(oauth2_scheme),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Revoke the current server-side session (or all sessions if requested)."""
    sid = current_session_id(token)
    if all_sessions or not sid:
        revoke_user_sessions(db, current_user.id)
    else:
        db.query(UserSession).filter(
            UserSession.id == sid,
            UserSession.user_id == current_user.id,
        ).update({"revoked": True}, synchronize_session=False)
        # Keep tokens_valid_after updated for legacy sessionless tokens without invalidating other sid-bound sessions.
        db.query(User).filter(User.id == current_user.id).update(
            {"tokens_valid_after": datetime.now(timezone.utc).replace(tzinfo=None)},
            synchronize_session=False,
        )
        db.commit()
    return {"success": True}

@router.get("/me")
def read_users_me(current_user: User = Depends(get_current_user)):
    return {
        "id": current_user.id,
        "email": current_user.email,
        "full_name": current_user.full_name,
        "role": current_user.role,
        "entitlement_tier": getattr(current_user, "entitlement_tier", "standard") or "standard",
        "company_account_id": getattr(current_user, "company_account_id", None),
        "email_verified": bool(getattr(current_user, "email_verified", False)),
        "entitlement": get_user_entitlement_summary(current_user),
        "two_factor_enabled": current_user.two_factor_enabled,
        "onboarding_completed": bool(current_user.onboarding_completed),
        # The interface reads this to show only the actions the role can take;
        # the server still checks every request (core.auth.rbac).
        "permissions": get_user_permissions(current_user.role or "viewer"),
    }

# ---------------------------------------------------------------------------
# Google OAuth 2.0 / OIDC Verification
# ---------------------------------------------------------------------------

@router.post("/google/verify", response_model=Token)
def google_verify(req: GoogleVerifyRequest, request: Request, db: Session = Depends(get_db)):
    """Verify Google OIDC ID token cryptographically and resolve session or 2FA ticket."""
    raw_token = req.id_token or req.credential
    if not raw_token:
        raise HTTPException(
            status_code=400,
            detail="Signed Google ID token or credential is required; unsigned claims are not accepted.",
        )

    try:
        claims = verify_google_id_token(raw_token)
    except ValueError as e:
        raise HTTPException(status_code=401, detail=str(e))

    try:
        user, _ = resolve_or_create_google_user(db, claims)
    except ValueError as e:
        raise HTTPException(status_code=403, detail=str(e))
    if not user.is_active:
        raise HTTPException(status_code=403, detail="Inactive user account")

    if user.two_factor_enabled:
        ticket = create_2fa_ticket(user.id, user.email)
        return {
            "requires_2fa": True,
            "ticket": ticket,
            "email": user.email,
            "access_token": "",
            "token_type": "bearer",
        }

    access_token = issue_session_token(db, user, request=request)
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user": {
            "id": user.id,
            "email": user.email,
            "role": user.role,
            "full_name": user.full_name,
            "entitlement": get_user_entitlement_summary(user),
        },
    }

@router.get("/google/config")
def google_oauth_config():
    client_id = (os.getenv("GOOGLE_CLIENT_ID") or os.getenv("NEXT_PUBLIC_GOOGLE_CLIENT_ID") or "").strip()
    return {
        "configured": bool(client_id),
        "client_id": client_id,
        "desktop_mode": os.getenv("AGENTIX_DESKTOP_MODE", "").lower() == "true",
    }


@router.get("/google/login")
def google_login():
    client_id = os.getenv("GOOGLE_CLIENT_ID") or os.getenv("NEXT_PUBLIC_GOOGLE_CLIENT_ID")
    if not client_id:
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail="Google OAuth is not configured on this server.",
        )
    return {"client_id": client_id, "auth_uri": "https://accounts.google.com/o/oauth2/v2/auth"}

@router.get("/google/callback")
def google_callback(code: str, db: Session = Depends(get_db)):
    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail="Please submit Google ID token to /api/v1/auth/google/verify.",
    )

# ---------------------------------------------------------------------------
# Two-Factor Authentication (RFC 6238 TOTP)
# ---------------------------------------------------------------------------

@router.post("/2fa/setup")
def setup_2fa(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Generate TOTP secret and QR code SVG for user enrollment."""
    if current_user.two_factor_enabled:
        raise HTTPException(
            status_code=409,
            detail="Two-factor authentication is already enabled. Disable it first to re-enroll.",
        )
    secret = generate_totp_secret()
    otpauth_uri = get_totp_uri(secret, current_user.email, issuer="Agentix")
    qr_svg = generate_qr_svg_data_uri(otpauth_uri)
    
    # Encrypt secret and stage on user record (unconfirmed until verified)
    current_user.two_factor_secret_encrypted = encrypt_secret(secret)
    db.add(current_user)
    db.commit()
    db.refresh(current_user)

    return {
        "secret": secret,
        "otpauth_uri": otpauth_uri,
        "qr_code": qr_svg,
    }

@router.post("/2fa/verify-setup")
def verify_setup_2fa(
    req: TwoFactorVerifySetupRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Verify code from authenticator app, activate 2FA, and return backup codes."""
    if not current_user.two_factor_secret_encrypted:
        raise HTTPException(status_code=400, detail="2FA setup has not been initiated")

    try:
        secret = decrypt_secret(current_user.two_factor_secret_encrypted)
    except Exception:
        raise HTTPException(status_code=500, detail="Failed to decrypt 2FA secret")

    is_valid, _ = verify_totp_code(secret, req.code)
    if not is_valid:
        raise HTTPException(status_code=400, detail="Invalid verification code. Check your authenticator app.")

    current_user.two_factor_enabled = True
    current_user.two_factor_confirmed_at = _utc_now()
    db.add(current_user)

    # Generate 10 hashed backup recovery codes
    raw_backup_codes = generate_backup_codes(10)
    db.query(TwoFactorRecoveryCode).filter(TwoFactorRecoveryCode.user_id == current_user.id).delete()
    for code in raw_backup_codes:
        rec = TwoFactorRecoveryCode(
            user_id=current_user.id,
            code_hash=hash_backup_code(code),
            used=False,
        )
        db.add(rec)
    
    db.commit()

    return {
        "success": True,
        "backup_codes": raw_backup_codes,
    }

@router.post("/2fa/challenge", response_model=Token)
def challenge_2fa(req: TwoFactorChallengeRequest, request: Request, db: Session = Depends(get_db)):
    """Resolve pending 2FA login challenge with 6-digit TOTP code."""
    payload = verify_2fa_ticket(req.ticket)
    _check_2fa_ticket_attempts(req.ticket)
    user_id = payload.get("sub")
    user = db.query(User).filter(User.id == user_id).first()
    if not user or not user.two_factor_enabled or not user.two_factor_secret_encrypted:
        raise HTTPException(status_code=401, detail="User account not configured for 2FA")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="Inactive user account")

    try:
        secret = decrypt_secret(user.two_factor_secret_encrypted)
    except Exception:
        raise HTTPException(status_code=500, detail="Failed to decrypt authentication secret")

    is_valid, step = verify_totp_code(secret, req.code)
    if not is_valid:
        _record_2fa_failure(req.ticket)
        raise HTTPException(status_code=401, detail="Invalid two-factor authentication code")

    last_step = getattr(user, "last_totp_time_step", None)
    if last_step is not None and step is not None and step <= last_step:
        raise HTTPException(status_code=401, detail="This verification code has already been used. Wait for the next code.")

    user.last_totp_time_step = step
    db.commit()
    _clear_2fa_failures(req.ticket)

    access_token = issue_session_token(db, user, request=request)
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user": {"id": user.id, "email": user.email, "role": user.role, "full_name": user.full_name},
    }

@router.post("/2fa/backup", response_model=Token)
def backup_2fa(req: TwoFactorBackupRequest, request: Request, db: Session = Depends(get_db)):
    """Resolve pending 2FA login challenge with single-use recovery backup code."""
    payload = verify_2fa_ticket(req.ticket)
    _check_2fa_ticket_attempts(req.ticket)
    user_id = payload.get("sub")
    user = db.query(User).filter(User.id == user_id).first()
    if not user or not user.two_factor_enabled:
        raise HTTPException(status_code=401, detail="2FA is not enabled for this user")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="Inactive user account")

    code_hash = hash_backup_code(req.backup_code)
    recovery_code = (
        db.query(TwoFactorRecoveryCode)
        .filter(
            TwoFactorRecoveryCode.user_id == user.id,
            TwoFactorRecoveryCode.code_hash == code_hash,
            TwoFactorRecoveryCode.used == False,
        )
        .first()
    )
    if not recovery_code:
        _record_2fa_failure(req.ticket)
        raise HTTPException(status_code=401, detail="Invalid or already consumed backup code")

    recovery_code.used = True
    recovery_code.used_at = _utc_now()
    db.commit()
    _clear_2fa_failures(req.ticket)

    access_token = issue_session_token(db, user, request=request)
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user": {"id": user.id, "email": user.email, "role": user.role, "full_name": user.full_name},
    }

@router.post("/2fa/disable")
def disable_2fa(
    req: TwoFactorDisableRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Disable 2FA after validating current password and 6-digit TOTP code."""
    if not current_user.two_factor_enabled:
        return {"success": True, "message": "2FA is already disabled"}

    if current_user.hashed_password and not current_user.hashed_password.startswith("!"):
        if not req.password or not verify_password(req.password, current_user.hashed_password):
            raise HTTPException(status_code=401, detail="Invalid password verification")

    # Verify code
    try:
        secret = decrypt_secret(current_user.two_factor_secret_encrypted or "")
        is_valid, _ = verify_totp_code(secret, req.code)
    except Exception:
        is_valid = False

    if not is_valid:
        # Check if code is a valid backup code
        code_hash = hash_backup_code(req.code)
        rec = db.query(TwoFactorRecoveryCode).filter(
            TwoFactorRecoveryCode.user_id == current_user.id,
            TwoFactorRecoveryCode.code_hash == code_hash,
            TwoFactorRecoveryCode.used == False,
        ).first()
        if rec:
            is_valid = True
            rec.used = True

    if not is_valid:
        raise HTTPException(status_code=400, detail="Invalid 2FA code")

    current_user.two_factor_enabled = False
    current_user.two_factor_secret_encrypted = None
    current_user.two_factor_confirmed_at = None
    db.add(current_user)
    db.query(TwoFactorRecoveryCode).filter(TwoFactorRecoveryCode.user_id == current_user.id).delete()
    db.commit()

    return {"success": True}

# ---------------------------------------------------------------------------
# Active Session Management
# ---------------------------------------------------------------------------

@router.get("/sessions")
def list_sessions(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """List active sessions for the current authenticated user."""
    sessions = (
        db.query(UserSession)
        .filter(UserSession.user_id == current_user.id, UserSession.revoked == False)
        .order_by(UserSession.last_active.desc())
        .all()
    )
    return {
        "sessions": [
            {
                "id": s.id,
                "ip_address": s.ip_address,
                "user_agent": s.user_agent,
                "device_type": s.device_type,
                "last_active": s.last_active.isoformat() if s.last_active else None,
                "created_at": s.created_at.isoformat() if s.created_at else None,
            }
            for s in sessions
        ]
    }

@router.post("/sessions/revoke")
def revoke_sessions(
    req: RevokeSessionRequest,
    token: Optional[str] = Depends(oauth2_scheme),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Revoke a specific session or all other sessions for the user."""
    if req.session_id:
        session = db.query(UserSession).filter(
            UserSession.id == req.session_id,
            UserSession.user_id == current_user.id,
        ).first()
        if session:
            session.revoked = True
            db.commit()
    elif req.revoke_all_others:
        revoke_user_sessions(db, current_user.id, keep_session_id=current_session_id(token))

    return {"success": True}

# ---------------------------------------------------------------------------
# OAuth Introspection
# ---------------------------------------------------------------------------

class IntrospectRequest(BaseModel):
    token: str

@router.post("/oauth/introspect")
def introspect_endpoint(req: IntrospectRequest):
    """RFC 7662 OAuth 2.0 / OIDC Token Introspection endpoint."""
    from core.auth import introspect_token
    return introspect_token(req.token)
