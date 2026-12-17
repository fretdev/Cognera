"""
Auth dependency for protected routes — verifies the Supabase access token
from the Authorization header with connection-error resilience.
"""
from dataclasses import dataclass
import httpx
import time

from fastapi import Depends, Header, HTTPException
from app.core.config import settings
from app.db.supabase_client import get_supabase


@dataclass
class CurrentUser:
    id: str
    email: str | None


def get_current_user(authorization: str = Header(default="")) -> CurrentUser:
    if not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=401, detail="Missing or malformed Authorization header"
        )

    token = authorization.removeprefix("Bearer ").strip()

    last_exc = None
    for attempt in range(2):
        try:
            result = get_supabase().auth.get_user(token)
            break
        except (httpx.ReadError, httpx.ConnectError, httpx.RemoteProtocolError) as e:
            last_exc = e
            if attempt == 0:
                time.sleep(0.5)
            continue
    else:
        raise HTTPException(status_code=503, detail=f"Auth service temporarily unavailable: {last_exc}")

    if not result or not result.user:
        raise HTTPException(status_code=401, detail="Invalid or expired token")

    return CurrentUser(id=result.user.id, email=result.user.email)


def is_admin_email(email: str | None) -> bool:
    if not email:
        return False
    return email.strip().lower() in settings.admin_email_set


def require_admin(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    if not is_admin_email(user.email):
        raise HTTPException(status_code=403, detail="Admin access required")
    return user
