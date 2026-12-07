from enum import Enum
from typing import Callable, List, Set, Union
from fastapi import Depends, HTTPException, status
from core.models.models import User


class Role(str, Enum):
    OWNER = "owner"
    ADMIN = "admin"
    DATA_SCIENTIST = "data_scientist"
    PRO_CUSTOMER = "pro"
    USER = "user"
    ANALYST = "analyst"
    VIEWER = "viewer"


class Permission(str, Enum):
    DATASET_READ = "DATASET_READ"
    DATASET_WRITE = "DATASET_WRITE"
    DATASET_DELETE = "DATASET_DELETE"
    MODEL_TRAIN = "MODEL_TRAIN"
    MODEL_EVALUATE = "MODEL_EVALUATE"
    REPORT_GENERATE = "REPORT_GENERATE"
    SYSTEM_ADMIN = "SYSTEM_ADMIN"


ROLE_PERMISSIONS: dict[str, Set[str]] = {
    Role.ADMIN.value: {
        Permission.DATASET_READ.value,
        Permission.DATASET_WRITE.value,
        Permission.DATASET_DELETE.value,
        Permission.MODEL_TRAIN.value,
        Permission.MODEL_EVALUATE.value,
        Permission.REPORT_GENERATE.value,
        Permission.SYSTEM_ADMIN.value,
    },
    Role.DATA_SCIENTIST.value: {
        Permission.DATASET_READ.value,
        Permission.DATASET_WRITE.value,
        Permission.MODEL_TRAIN.value,
        Permission.MODEL_EVALUATE.value,
        Permission.REPORT_GENERATE.value,
    },
    Role.ANALYST.value: {
        Permission.DATASET_READ.value,
        Permission.MODEL_EVALUATE.value,
        Permission.REPORT_GENERATE.value,
    },
    Role.VIEWER.value: {
        Permission.DATASET_READ.value,
    },
}


# Identity v2 roles: owner inherits admin; plain "user" and "pro" customer
# receive non-admin analytical permissions scoped to their own resources.
ROLE_PERMISSIONS[Role.OWNER.value] = set(ROLE_PERMISSIONS[Role.ADMIN.value])
ROLE_PERMISSIONS[Role.USER.value] = set(ROLE_PERMISSIONS[Role.DATA_SCIENTIST.value]) | {Permission.DATASET_DELETE.value}
ROLE_PERMISSIONS[Role.PRO_CUSTOMER.value] = set(ROLE_PERMISSIONS[Role.DATA_SCIENTIST.value]) | {Permission.DATASET_DELETE.value}


def get_user_permissions(role: str) -> List[str]:
    clean_role = (role or "").strip().lower()
    perms = ROLE_PERMISSIONS.get(clean_role, set())
    return sorted(list(perms))


def has_permission(role: str, permission: Union[Permission, str]) -> bool:
    perm_val = permission.value if isinstance(permission, Permission) else str(permission)
    clean_role = (role or "viewer").lower()
    perms = ROLE_PERMISSIONS.get(clean_role, set())
    return (perm_val in perms) or (Permission.SYSTEM_ADMIN.value in perms)


def require_permission(permission: Union[Permission, str]) -> Callable:
    """FastAPI dependency factory enforcing granular RBAC permissions."""
    from core.auth import get_current_user

    perm_val = permission.value if isinstance(permission, Permission) else str(permission)

    def dependency(current_user: User = Depends(get_current_user)) -> User:
        role_val = getattr(current_user, "role", "viewer") or "viewer"
        if not has_permission(role_val, perm_val):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Permission denied: user role '{role_val}' lacks '{perm_val}'.",
            )
        return current_user

    return dependency
