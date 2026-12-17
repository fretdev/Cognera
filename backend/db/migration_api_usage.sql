-- Run once in Supabase SQL Editor (Project -> SQL Editor -> New query)
-- Creates the creator-only API usage telemetry table for the /admin dashboard.

create table if not exists api_usage_logs (
    id uuid primary key default gen_random_uuid(),
    user_id uuid references auth.users(id) on delete set null,
    user_email text,
    provider text not null,             -- 'groq' | 'openrouter' | 'gemini' | 'fallback'
    model text not null,                -- e.g. 'qwen/qwen3.8-27b', 'deepseek/deepseek-chat'
    endpoint text not null,             -- 'chat' | 'flashcards' | 'quiz' | 'embedding'
    status text not null default 'ok',  -- 'ok' | 'error'
    prompt_tokens int not null default 0,
    completion_tokens int not null default 0,
    total_tokens int not null default 0,
    latency_ms int not null default 0,
    error_detail text,
    created_at timestamptz not null default now()
);

create index if not exists api_usage_logs_created_at_idx
    on api_usage_logs (created_at desc);

create index if not exists api_usage_logs_provider_created_idx
    on api_usage_logs (provider, created_at desc);

-- Strict Row-Level Security: enabled with NO client policies.
-- Regular users cannot read or insert via the Supabase anon key;
-- only the FastAPI backend (service_role) accesses this table.
alter table api_usage_logs enable row level security;
