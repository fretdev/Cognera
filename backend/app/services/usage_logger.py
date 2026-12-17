"""
Non-blocking API usage logger for Cognera's Creator Admin Dashboard.

Writes each completed AI provider call (or failover error) to Supabase's
`api_usage_logs` table on a background thread so streaming latency is never
affected and missing tables/network glitches never break user requests.
"""

import logging
from concurrent.futures import ThreadPoolExecutor

from app.db.supabase_client import call_supabase, get_supabase

logger = logging.getLogger(__name__)

_LOG_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="usage-log")


def estimate_tokens(text: str | None) -> int:
    """Lightweight character-based token estimate (~4 chars/token) when a
    provider does not return exact usage metadata."""
    if not text:
        return 0
    return max(1, len(text) // 4)


def estimate_messages_tokens(messages: list[dict] | None) -> int:
    if not messages:
        return 0
    total_chars = 0
    for m in messages:
        if isinstance(m, dict):
            content = m.get("content")
            if isinstance(content, str):
                total_chars += len(content)
    return max(1, total_chars // 4) if total_chars > 0 else 0


def _write_log_sync(row: dict) -> None:
    try:
        call_supabase(
            lambda: get_supabase().table("api_usage_logs").insert(row).execute()
        )
    except Exception as exc:
        # Never surface telemetry errors to users (e.g. if migration hasn't been run yet)
        logger.debug("Skipping api_usage_logs write: %s", exc)


def log_api_usage(
    *,
    provider: str,
    model: str,
    endpoint: str,
    status: str = "ok",
    user_id: str | None = None,
    user_email: str | None = None,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    total_tokens: int | None = None,
    latency_ms: int = 0,
    error_detail: str | None = None,
) -> None:
    """Queue an API usage record for background insertion into Supabase."""
    p_tokens = max(0, int(prompt_tokens or 0))
    c_tokens = max(0, int(completion_tokens or 0))
    t_tokens = (
        max(0, int(total_tokens))
        if total_tokens is not None
        else p_tokens + c_tokens
    )

    row = {
        "user_id": user_id,
        "user_email": user_email,
        "provider": provider,
        "model": model,
        "endpoint": endpoint,
        "status": status,
        "prompt_tokens": p_tokens,
        "completion_tokens": c_tokens,
        "total_tokens": t_tokens,
        "latency_ms": max(0, int(latency_ms or 0)),
        "error_detail": (error_detail[:300] if error_detail else None),
    }

    try:
        _LOG_EXECUTOR.submit(_write_log_sync, row)
    except Exception as exc:
        logger.debug("Could not submit usage log task: %s", exc)
