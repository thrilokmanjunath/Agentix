"""Authoritative central Entitlement Registry & Audit Trail for Agentix.

Reconciles and enforces the company-provided Pro / Administrator account
registry without ever fabricating missing IDs or granting admin authority
to Pro customer accounts.
"""
from __future__ import annotations

import csv
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy.orm import Session

from core.models.models import EntitlementAuditLog, EntitlementEntry, User

EXPECTED_COMPANY_TOTAL = 69
EXPECTED_COMPANY_ADMINS = 10
EXPECTED_COMPANY_CUSTOMERS = 59

VALID_ENTITLEMENT_TYPES = {"admin", "pro_customer"}
VALID_ENTITLEMENT_STATUSES = {"active", "suspended", "revoked"}
VALID_USER_TIERS = {"standard", "pro"}

_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{1,127}$")


def record_audit_event(
    db: Session,
    *,
    actor_user_id: Optional[str],
    action: str,
    target_user_id: Optional[str] = None,
    company_account_id: Optional[str] = None,
    before_state: Optional[Dict[str, Any]] = None,
    after_state: Optional[Dict[str, Any]] = None,
    detail: Optional[str] = None,
    commit: bool = False,
) -> EntitlementAuditLog:
    entry = EntitlementAuditLog(
        actor_user_id=actor_user_id,
        target_user_id=target_user_id,
        company_account_id=company_account_id,
        action=action,
        before_state=json.dumps(before_state, default=str) if before_state is not None else None,
        after_state=json.dumps(after_state, default=str) if after_state is not None else None,
        detail=detail,
    )
    db.add(entry)
    if commit:
        db.commit()
        db.refresh(entry)
    return entry


def validate_company_registry_records(records: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """Validate and reconcile raw company entitlement records strictly.

    Never invents missing IDs and never coerces customer IDs into admin roles.
    """
    seen_ids: Dict[str, str] = {}
    duplicate_ids: List[str] = []
    invalid_records: List[Dict[str, Any]] = []
    normalized: List[Dict[str, Any]] = []
    unexpected_roles: List[Dict[str, Any]] = []

    for idx, raw in enumerate(records or []):
        if not isinstance(raw, dict):
            invalid_records.append({"index": idx, "reason": "record must be an object"})
            continue

        cid = str(raw.get("company_account_id") or raw.get("id") or raw.get("account_id") or "").strip()
        if not cid or not _ID_PATTERN.match(cid):
            invalid_records.append({"index": idx, "company_account_id": cid, "reason": "invalid_or_missing_id"})
            continue

        raw_type = str(raw.get("entitlement_type") or raw.get("role") or raw.get("tier") or "").strip().lower()
        if raw_type in ("pro", "customer", "pro_customer", "user"):
            etype = "pro_customer"
        elif raw_type in ("admin", "administrator", "company_admin"):
            etype = "admin"
        else:
            unexpected_roles.append({"index": idx, "company_account_id": cid, "raw_type": raw_type})
            continue

        if cid in seen_ids:
            duplicate_ids.append(cid)
            continue
        seen_ids[cid] = etype

        email_raw = raw.get("account_email") or raw.get("email")
        email_clean = str(email_raw).strip().lower() if email_raw else None
        status_raw = str(raw.get("status") or "active").strip().lower()
        if status_raw not in VALID_ENTITLEMENT_STATUSES:
            invalid_records.append({"index": idx, "company_account_id": cid, "reason": f"invalid_status:{status_raw}"})
            continue

        normalized.append({
            "company_account_id": cid,
            "account_email": email_clean,
            "entitlement_type": etype,
            "status": status_raw,
            "notes": str(raw.get("notes") or "")[:500] or None,
        })

    admin_count = sum(1 for r in normalized if r["entitlement_type"] == "admin")
    customer_count = sum(1 for r in normalized if r["entitlement_type"] == "pro_customer")
    total_unique = len(normalized)

    exact_69_match = (
        total_unique == EXPECTED_COMPANY_TOTAL
        and admin_count == EXPECTED_COMPANY_ADMINS
        and customer_count == EXPECTED_COMPANY_CUSTOMERS
        and not duplicate_ids
        and not invalid_records
        and not unexpected_roles
    )

    return {
        "normalized": normalized,
        "total_unique": total_unique,
        "admin_count": admin_count,
        "customer_count": customer_count,
        "missing_total": max(0, EXPECTED_COMPANY_TOTAL - total_unique),
        "missing_admins": max(0, EXPECTED_COMPANY_ADMINS - admin_count),
        "missing_customers": max(0, EXPECTED_COMPANY_CUSTOMERS - customer_count),
        "duplicate_ids": sorted(set(duplicate_ids)),
        "invalid_records": invalid_records,
        "unexpected_roles": unexpected_roles,
        "exact_69_match": exact_69_match,
    }


def reconcile_company_registry(
    db: Session,
    records: Iterable[Dict[str, Any]],
    *,
    actor_user_id: Optional[str] = None,
    source: str = "company_registry",
    require_exact_69: bool = True,
) -> Dict[str, Any]:
    """Import/reconcile company-provided entitlement entries safely.

    - Customer IDs receive ``entitlement_tier='pro'`` only and NEVER gain admin roles.
    - Admin IDs receive ``role='admin'`` only when ``entitlement_type == 'admin'`` and
      never modify or demote the root ``owner`` account.
    """
    validation = validate_company_registry_records(records)
    if require_exact_69 and not validation["exact_69_match"]:
        raise ValueError(
            "Company entitlement registry validation failed strict 69-ID composition "
            f"(unique={validation['total_unique']}/{EXPECTED_COMPANY_TOTAL}, "
            f"admins={validation['admin_count']}/{EXPECTED_COMPANY_ADMINS}, "
            f"customers={validation['customer_count']}/{EXPECTED_COMPANY_CUSTOMERS}, "
            f"duplicates={len(validation['duplicate_ids'])}, "
            f"invalid={len(validation['invalid_records'])}, "
            f"unexpected_roles={len(validation['unexpected_roles'])})."
        )

    created = 0
    updated = 0
    linked_users = 0

    for rec in validation["normalized"]:
        cid = rec["company_account_id"]
        email = rec["account_email"]
        etype = rec["entitlement_type"]
        estatus = rec["status"]

        entry = db.query(EntitlementEntry).filter(EntitlementEntry.company_account_id == cid).first()
        if entry is None:
            entry = EntitlementEntry(
                company_account_id=cid,
                account_email=email,
                entitlement_type=etype,
                status=estatus,
                source=source,
                notes=rec["notes"],
            )
            db.add(entry)
            created += 1
        else:
            entry.account_email = email or entry.account_email
            entry.entitlement_type = etype
            entry.status = estatus
            entry.source = source
            if rec["notes"]:
                entry.notes = rec["notes"]
            updated += 1

        # Match existing user strictly by verified company_account_id or exact email
        user = db.query(User).filter(User.company_account_id == cid).first()
        if user is None and email:
            user = db.query(User).filter(User.email == email).first()

        if user is not None:
            entry.assigned_user_id = user.id
            before = {"role": user.role, "entitlement_tier": user.entitlement_tier, "company_account_id": user.company_account_id}
            user.company_account_id = cid
            if estatus == "active":
                if etype == "pro_customer":
                    # Pro customer entitlement NEVER elevates role to admin
                    if (user.role or "").lower() not in ("admin", "owner"):
                        user.entitlement_tier = "pro"
                elif etype == "admin":
                    if (user.role or "").lower() != "owner":
                        user.role = "admin"
                    user.entitlement_tier = "pro"
            else:
                if (user.role or "").lower() not in ("owner",):
                    user.entitlement_tier = "standard"

            after = {"role": user.role, "entitlement_tier": user.entitlement_tier, "company_account_id": user.company_account_id}
            if before != after:
                record_audit_event(
                    db,
                    actor_user_id=actor_user_id,
                    action="pro_entitlement_changed" if etype == "pro_customer" else "role_changed",
                    target_user_id=user.id,
                    company_account_id=cid,
                    before_state=before,
                    after_state=after,
                    detail=f"Reconciled from {source} ({etype}, status={estatus})",
                )
            linked_users += 1

    record_audit_event(
        db,
        actor_user_id=actor_user_id,
        action="registry_reconciled",
        detail=(
            f"source={source} unique={validation['total_unique']} "
            f"admins={validation['admin_count']} customers={validation['customer_count']} "
            f"created={created} updated={updated} linked={linked_users}"
        ),
    )
    db.commit()
    return {
        "status": "reconciled",
        "exact_69_match": validation["exact_69_match"],
        "total_unique": validation["total_unique"],
        "admin_count": validation["admin_count"],
        "customer_count": validation["customer_count"],
        "created": created,
        "updated": updated,
        "linked_users": linked_users,
    }


def load_configured_company_registry(db: Session) -> Optional[Dict[str, Any]]:
    """Load private company entitlement registry from AGENTIX_ENTITLEMENT_REGISTRY_PATH if configured."""
    cfg_path = (os.getenv("AGENTIX_ENTITLEMENT_REGISTRY_PATH") or "").strip()
    if not cfg_path:
        return None
    path = Path(cfg_path)
    if not path.is_file():
        return {"status": "missing_file", "path": cfg_path}

    if path.suffix.lower() == ".json":
        payload = json.loads(path.read_text(encoding="utf-8"))
        records = payload if isinstance(payload, list) else payload.get("accounts", [])
    elif path.suffix.lower() == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            records = list(csv.DictReader(f))
    else:
        raise ValueError("Unsupported entitlement registry format (use .json or .csv)")

    return reconcile_company_registry(db, records, actor_user_id="system", source=path.name, require_exact_69=True)


def get_registry_summary(db: Session) -> Dict[str, Any]:
    entries = db.query(EntitlementEntry).all()
    admin_entries = [e for e in entries if e.entitlement_type == "admin"]
    cust_entries = [e for e in entries if e.entitlement_type == "pro_customer"]
    active_entries = [e for e in entries if e.status == "active"]
    assigned_entries = [e for e in entries if e.assigned_user_id]
    return {
        "expected_total": EXPECTED_COMPANY_TOTAL,
        "expected_admins": EXPECTED_COMPANY_ADMINS,
        "expected_customers": EXPECTED_COMPANY_CUSTOMERS,
        "registered_total": len(entries),
        "registered_admins": len(admin_entries),
        "registered_customers": len(cust_entries),
        "active_total": len(active_entries),
        "assigned_total": len(assigned_entries),
        "reconciled_exact_69": (
            len(entries) == EXPECTED_COMPANY_TOTAL
            and len(admin_entries) == EXPECTED_COMPANY_ADMINS
            and len(cust_entries) == EXPECTED_COMPANY_CUSTOMERS
        ),
        "missing_from_source": max(0, EXPECTED_COMPANY_TOTAL - len(entries)),
    }


def get_user_entitlement_summary(user: User) -> Dict[str, Any]:
    role = (getattr(user, "role", "user") or "user").strip().lower()
    tier = (getattr(user, "entitlement_tier", "standard") or "standard").strip().lower()
    is_owner = role == "owner"
    is_admin = role in ("owner", "admin")
    is_pro = is_admin or tier == "pro"
    return {
        "role": role,
        "entitlement_tier": "pro" if is_pro and tier == "standard" and is_admin else tier,
        "is_owner": is_owner,
        "is_admin": is_admin,
        "is_pro": is_pro,
        "company_account_id": getattr(user, "company_account_id", None),
    }
