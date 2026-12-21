from fastapi import Depends, HTTPException, status
from sqlalchemy.orm import Session
from app.db.database import get_db
from app.db.models import User
from app.auth.dependencies import require_current_user


async def require_admin(
    current_user: User = Depends(require_current_user),
    db: Session = Depends(get_db)
) -> User:
    """
    Dependency to require admin privileges
    """
    from app.auth.roles import has

    if not has(current_user, "admin.dashboard"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privileges required"
        )
    
    if not current_user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is inactive"
        )
    
    return current_user


def require_admin_permission(perm: str):
    """لوحة التحكم + صلاحية بعينها. مسارات المستخدمين كانت تكتفي بـ«فتح اللوحة» فيصلها كل من يفتحها؛ الآن
    لكل مسار صلاحيته (المطوّر يفتح اللوحة لكنه لا يرى المستخدمين ولا يديرهم — قرار المالك 2026-12-21)."""
    async def _dep(current_user: User = Depends(require_admin)) -> User:
        from app.auth.roles import PERMISSION_LABELS, has

        if not has(current_user, perm):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                detail=f"صلاحية «{PERMISSION_LABELS.get(perm, perm)}» مطلوبة")
        return current_user
    return _dep
