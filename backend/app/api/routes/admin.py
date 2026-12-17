"""
Creator-only Admin Dashboard API endpoints.

- GET /admin/me       -> returns { "is_admin": bool } for the logged-in user
                         (used by Sidebar to conditionally show the /admin nav link).
- GET /admin/overview -> strictly guarded by require_admin (403 for non-admins);
                         aggregates app-wide totals, AI API usage by provider/model/feature,
                         daily trend, Groq free-tier pool utilization, and recent logs.
"""

import datetime
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from fastapi import APIRouter, Depends, Query

from app.core.auth import CurrentUser, get_current_user, is_admin_email, require_admin
from app.core.config import settings
from app.db.supabase_client import call_supabase, get_supabase
from app.services.key_rotator import get_all_groq_keys, get_openrouter_key
from app.services.multi_model_client import GROQ_MODELS

router = APIRouter(prefix="/admin", tags=["admin"])

GROQ_FREE_RPD_PER_MODEL = 100


@router.get("/me")
def admin_me(user: CurrentUser = Depends(get_current_user)):
    """Lightweight check used by the frontend to decide whether to show the Admin link."""
    return {
        "is_admin": is_admin_email(user.email),
        "email": user.email,
    }


def _count_table(table: str) -> int:
    try:
        res = call_supabase(
            lambda: get_supabase().table(table).select("id", count="exact").limit(1).execute()
        )
        return res.count or 0
    except Exception:
        return 0


def _count_users() -> int:
    try:
        supabase = get_supabase()
        # list_users returns a list of User objects in supabase-py v2
        users = supabase.auth.admin.list_users(page=1, per_page=1000)
        if isinstance(users, list):
            return len(users)
        inner = getattr(users, "users", None)
        return len(inner) if inner is not None else 0
    except Exception:
        return 0


def _fetch_usage_logs(since_iso: str) -> tuple[bool, list[dict]]:
    """Fetch api_usage_logs rows since `since_iso`.
    Returns (table_ready, rows)."""
    try:
        res = call_supabase(
            lambda: get_supabase()
            .table("api_usage_logs")
            .select(
                "id, user_email, provider, model, endpoint, status, "
                "prompt_tokens, completion_tokens, total_tokens, latency_ms, "
                "error_detail, created_at"
            )
            .gte("created_at", since_iso)
            .order("created_at", desc=True)
            .limit(2000)
            .execute()
        )
        return True, (res.data or [])
    except Exception:
        return False, []


@router.get("/overview")
def admin_overview(
    days: int = Query(default=7, ge=1, le=30),
    user: CurrentUser = Depends(require_admin),
):
    """Returns centralized app-wide monitoring metrics for the creator dashboard."""
    now = datetime.datetime.now(datetime.timezone.utc)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    since_dt = today_start - datetime.timedelta(days=days - 1)
    since_iso = since_dt.isoformat()

    with ThreadPoolExecutor(max_workers=7) as ex:
        f_users = ex.submit(_count_users)
        f_docs = ex.submit(_count_table, "documents")
        f_convos = ex.submit(_count_table, "conversations")
        f_cards = ex.submit(_count_table, "flashcards")
        f_quizzes = ex.submit(_count_table, "quiz_questions")
        f_planner = ex.submit(_count_table, "study_planner")
        f_logs = ex.submit(_fetch_usage_logs, since_iso)

        total_users = f_users.result()
        total_docs = f_docs.result()
        total_convos = f_convos.result()
        total_cards = f_cards.result()
        total_quizzes = f_quizzes.result()
        total_planner = f_planner.result()
        usage_table_ready, logs = f_logs.result()

    # Initialize daily buckets across the requested range
    day_keys = [
        (since_dt + datetime.timedelta(days=i)).date().isoformat()
        for i in range(days)
    ]
    daily_map: dict[str, dict] = {
        k: {"date": k, "requests": 0, "tokens": 0, "errors": 0}
        for k in day_keys
    }

    today_key = now.date().isoformat()
    today_stats = {
        "requests": 0,
        "total_tokens": 0,
        "errors": 0,
        "groq_requests": 0,
        "groq_daily_pool": len(GROQ_MODELS) * GROQ_FREE_RPD_PER_MODEL,
    }

    period_requests = 0
    period_prompt_tokens = 0
    period_completion_tokens = 0
    period_total_tokens = 0
    period_errors = 0
    latency_sum = 0
    latency_count = 0

    provider_agg: dict[str, dict] = defaultdict(
        lambda: {"requests": 0, "tokens": 0, "errors": 0, "latency_sum": 0, "latency_n": 0}
    )
    model_agg: dict[tuple[str, str], dict] = defaultdict(
        lambda: {"requests": 0, "tokens": 0, "errors": 0}
    )
    endpoint_agg: dict[str, dict] = defaultdict(
        lambda: {"requests": 0, "tokens": 0, "errors": 0}
    )

    for row in logs:
        period_requests += 1
        p_tok = int(row.get("prompt_tokens") or 0)
        c_tok = int(row.get("completion_tokens") or 0)
        t_tok = int(row.get("total_tokens") or (p_tok + c_tok))
        lat = int(row.get("latency_ms") or 0)
        status = row.get("status") or "ok"
        is_err = status != "ok"
        provider = row.get("provider") or "unknown"
        model = row.get("model") or "unknown"
        endpoint = row.get("endpoint") or "unknown"

        period_prompt_tokens += p_tok
        period_completion_tokens += c_tok
        period_total_tokens += t_tok
        if is_err:
            period_errors += 1
        if lat > 0:
            latency_sum += lat
            latency_count += 1

        pa = provider_agg[provider]
        pa["requests"] += 1
        pa["tokens"] += t_tok
        if is_err:
            pa["errors"] += 1
        if lat > 0:
            pa["latency_sum"] += lat
            pa["latency_n"] += 1

        ma = model_agg[(provider, model)]
        ma["requests"] += 1
        ma["tokens"] += t_tok
        if is_err:
            ma["errors"] += 1

        ea = endpoint_agg[endpoint]
        ea["requests"] += 1
        ea["tokens"] += t_tok
        if is_err:
            ea["errors"] += 1

        created_str = row.get("created_at") or ""
        date_key = created_str[:10]
        if date_key in daily_map:
            daily_map[date_key]["requests"] += 1
            daily_map[date_key]["tokens"] += t_tok
            if is_err:
                daily_map[date_key]["errors"] += 1

        if date_key == today_key:
            today_stats["requests"] += 1
            today_stats["total_tokens"] += t_tok
            if is_err:
                today_stats["errors"] += 1
            if provider == "groq" and not is_err:
                today_stats["groq_requests"] += 1

    by_provider = sorted(
        [
            {
                "provider": p,
                "requests": d["requests"],
                "tokens": d["tokens"],
                "errors": d["errors"],
                "avg_latency_ms": round(d["latency_sum"] / d["latency_n"]) if d["latency_n"] else 0,
            }
            for p, d in provider_agg.items()
        ],
        key=lambda x: x["requests"],
        reverse=True,
    )

    by_model = sorted(
        [
            {
                "provider": p,
                "model": m,
                "requests": d["requests"],
                "tokens": d["tokens"],
                "errors": d["errors"],
            }
            for (p, m), d in model_agg.items()
        ],
        key=lambda x: x["requests"],
        reverse=True,
    )

    by_endpoint = sorted(
        [
            {
                "endpoint": ep,
                "requests": d["requests"],
                "tokens": d["tokens"],
                "errors": d["errors"],
            }
            for ep, d in endpoint_agg.items()
        ],
        key=lambda x: x["requests"],
        reverse=True,
    )

    recent_logs = [
        {
            "id": r.get("id"),
            "created_at": r.get("created_at"),
            "user_email": r.get("user_email"),
            "provider": r.get("provider"),
            "model": r.get("model"),
            "endpoint": r.get("endpoint"),
            "status": r.get("status"),
            "total_tokens": int(r.get("total_tokens") or 0),
            "latency_ms": int(r.get("latency_ms") or 0),
            "error_detail": r.get("error_detail"),
        }
        for r in logs[:25]
    ]

    return {
        "admin_email": user.email,
        "days": days,
        "generated_at": now.isoformat(),
        "usage_table_ready": usage_table_ready,
        "app_stats": {
            "users": total_users,
            "documents": total_docs,
            "conversations": total_convos,
            "flashcards": total_cards,
            "quizzes": total_quizzes,
            "planner_items": total_planner,
        },
        "today": today_stats,
        "period": {
            "requests": period_requests,
            "prompt_tokens": period_prompt_tokens,
            "completion_tokens": period_completion_tokens,
            "total_tokens": period_total_tokens,
            "errors": period_errors,
            "avg_latency_ms": round(latency_sum / latency_count) if latency_count else 0,
        },
        "by_provider": by_provider,
        "by_model": by_model,
        "by_endpoint": by_endpoint,
        "daily_trend": [daily_map[k] for k in day_keys],
        "recent_logs": recent_logs,
        "system": {
            "supabase_connected": True,
            "groq_configured": len(get_all_groq_keys()) > 0,
            "groq_key_count": len(get_all_groq_keys()),
            "groq_models": GROQ_MODELS,
            "openrouter_configured": bool(get_openrouter_key()),
            "gemini_configured": bool(settings.gemini_api_key or settings.gemini_api_keys),
            "gemini_chat_model": settings.gemini_chat_model,
            "gemini_embedding_model": settings.gemini_embedding_model,
        },
    }
