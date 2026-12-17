# Keep-Alive & Health Resilience — Change Summary & Code Review Guide

This document summarizes all changes made to implement the **Supabase + Backend Keep-Alive** system, why each change was needed, and how to review and test them on any machine.

---

## 1. Why These Changes Were Made

1. **Prevent Supabase Free-Tier Pausing**: Supabase pauses free-tier projects after 7 days of inactivity. A daily automated query against Postgres (`documents` table) keeps the database active without exposing any user data.
2. **Prevent Middleware Redirect Loops on Cron Requests**: Next.js auth middleware (`frontend/middleware.ts`) redirects unauthenticated requests to `/login`. Without explicitly exempting `/api/keep-alive`, Vercel Cron pings would be redirected (`307 -> /login`) instead of executing the route handler.
3. **Daily End-to-End Backend Health Check**: Extending `/api/keep-alive` to also ping the FastAPI backend's `/health/supabase` endpoint verifies that the backend (hosted on Render) and its `service_role` Supabase connection remain healthy, while staying resilient to Render free-tier cold starts.
4. **Resilient Backend Health Check**: Wrapping the backend `/health/supabase` query in `call_supabase(...)` ensures transient dropped idle connections (`httpx.ReadError`, `httpx.ConnectError`, `httpx.RemoteProtocolError`) are retried automatically instead of immediately returning HTTP 500.

> **Important Note on Render Free Tier:** Render free instances spin down after ~15 minutes of inactivity, whereas Vercel Hobby (Free) Cron jobs run once per day (`0 9 * * *` UTC). Therefore:
> - This cron **guarantees** Supabase stays active (preventing the 7-day pause) and runs a daily end-to-end check on the backend.
> - It does **not** keep Render awake 24/7. If you later want zero cold starts on Render, point a free external pinger (such as UptimeRobot or cron-job.org) at `<your-render-url>/health` every 10–14 minutes.

---

## 2. Architecture & Request Flow

```text
Vercel Cron (daily at 09:00 UTC: "0 9 * * *")
        │
        ▼
GET /api/keep-alive  (bypasses auth middleware via matcher + PUBLIC_PATHS)
        │
        ├─[optional] Verify Authorization: Bearer <CRON_SECRET> (if CRON_SECRET is set)
        │
        ├──(parallel)──► Direct Supabase query (anon key, RLS active)
        │                SELECT id FROM documents LIMIT 1  ──► returns [] (0 rows exposed)
        │
        └──(parallel)──► GET ${NEXT_PUBLIC_API_URL}/health/supabase (8s timeout)
                         └─► FastAPI backend -> call_supabase() retry wrapper -> Supabase (service_role)
        │
        ▼
JSON Response (Cache-Control: no-store)
  • HTTP 200 ("ok")       → Supabase OK & Backend OK (or skipped)
  • HTTP 200 ("degraded") → Supabase OK, Backend waking up / unreachable / error (non-fatal)
  • HTTP 500 ("error")    → Supabase check failed (primary keep-alive failed)
```

---

## 3. File-by-File Breakdown

### 1. `frontend/app/api/keep-alive/route.ts` *(Added)*
The Next.js App Router API route that executes the keep-alive checks.
- **`export const dynamic = "force-dynamic"`**: Ensures Next.js never statically caches the response.
- **Optional `CRON_SECRET` protection**: If `CRON_SECRET` is configured in Vercel Environment Variables, requests must send `Authorization: Bearer <CRON_SECRET>` (which Vercel Cron sends automatically); otherwise returns `401 Unauthorized`. If unset, the endpoint remains callable without a header.
- **`pingSupabase()`**:
  - Uses `NEXT_PUBLIC_SUPABASE_URL` and `NEXT_PUBLIC_SUPABASE_ANON_KEY` with session persistence disabled (`persistSession: false`, `autoRefreshToken: false`).
  - Runs `supabase.from("documents").select("id").limit(1)`. Because Row-Level Security (RLS) is enabled on `documents`, an anonymous query returns an empty array `[]` with `error: null` — real Postgres activity with zero user data exposed.
- **`pingBackend()`**:
  - Reads `NEXT_PUBLIC_API_URL` (strips any trailing `/`) and calls `GET ${baseUrl}/health/supabase` with `cache: "no-store"` and an **8-second timeout** (`AbortSignal.timeout(8_000)`).
  - If `NEXT_PUBLIC_API_URL` is unset, returns `{ status: "skipped", ... }`.
  - If Render is cold-starting (typically 30–50s) and times out at 8s, returns `{ status: "waking_up", ... }` instead of throwing or hanging Vercel's 10s serverless limit.
  - If the backend is offline/unreachable, returns `{ status: "unreachable", ... }`.
- **Parallel execution & response semantics**:
  - Runs `Promise.all([pingSupabase(), pingBackend()])` so both checks happen concurrently.
  - Only returns HTTP `500` if **Supabase** fails. A sleeping or temporarily unreachable backend returns HTTP `200` with `"status": "degraded"` so Vercel Cron logs clearly flag it without falsely failing the Supabase keep-alive.
  - Always sets `Cache-Control: no-store`.

### 2. `frontend/vercel.json` *(Added)*
Configures Vercel's native Cron Job:
```json
{
  "crons": [
    {
      "path": "/api/keep-alive",
      "schedule": "0 9 * * *"
    }
  ]
}
```
- Runs once daily at **09:00 UTC**.
- Lives in `frontend/` because the Vercel project's Root Directory is `frontend`.

### 3. `frontend/middleware.ts` *(Restored & Modified)*
*(Note: During the interrupted previous session, this file was zero-filled on disk. It was restored cleanly from `HEAD` and updated with the keep-alive exemption.)*
- Added `"/api/keep-alive"` to `PUBLIC_PATHS`.
- Excluded `api/keep-alive` in `config.matcher`:
  ```ts
  "/((?!_next/static|_next/image|favicon\\.ico|icon\\.svg|api/keep-alive|.*\\.(?:svg|png|jpg|jpeg|gif|webp)$).*)"
  ```
- **Why both?** Excluding `api/keep-alive` from `matcher` skips creating a Supabase SSR cookie client entirely on cron pings (zero overhead), while keeping it in `PUBLIC_PATHS` acts as a safeguard if the matcher regex is ever edited later.
- All protected routes (e.g., `/chat`, `/documents`, `/planner`, `/profile`, `/study-tools`) continue to require an active session and redirect unauthenticated users to `/login`.

### 4. `backend/app/api/routes/health.py` *(Modified)*
- Imported `call_supabase` from `app.db.supabase_client`.
- Updated `health_supabase()` (`/health/supabase`) from:
  ```python
  get_supabase().table("documents").select("id").limit(1).execute()
  ```
  to:
  ```python
  call_supabase(
      lambda: get_supabase().table("documents").select("id").limit(1).execute()
  )
  ```
- Gives `/health/supabase` the same automatic retry behavior on dropped HTTP/2 / idle connections (`httpx.ReadError`, `httpx.ConnectError`, `httpx.RemoteProtocolError`) already used elsewhere in the backend.

---

## 4. Example JSON Responses from `/api/keep-alive`

**Both Supabase and Backend healthy (`200 OK`):**
```json
{
  "status": "ok",
  "supabase": { "status": "ok" },
  "backend": { "status": "ok" },
  "timestamp": "2026-12-17T17:50:06.839Z"
}
```

**Supabase healthy, Render backend cold-starting (`200 OK`):**
```json
{
  "status": "degraded",
  "supabase": { "status": "ok" },
  "backend": {
    "status": "waking_up",
    "detail": "Backend did not respond within 8s (cold start likely in progress)"
  },
  "timestamp": "2026-12-17T17:50:14.120Z"
}
```

**Supabase healthy, local backend not running (`200 OK`):**
```json
{
  "status": "degraded",
  "supabase": { "status": "ok" },
  "backend": {
    "status": "unreachable",
    "detail": "fetch failed"
  },
  "timestamp": "2026-12-17T17:50:07.011Z"
}
```

**Supabase unreachable or misconfigured (`500 Internal Server Error`):**
```json
{
  "status": "error",
  "supabase": { "status": "error", "detail": "..." },
  "backend": { "status": "ok" },
  "timestamp": "2026-12-17T17:50:07.011Z"
}
```

---

## 5. How to Review These Changes on Your Second Computer

Once you pull the latest branch on your second machine, walk through the changes in this order:

### Step 1: Inspect the Commit & Exact Diffs
```bash
# View the commit summary and list of changed files
git log -n 1 --stat

# Inspect the full diff of the commit
git show HEAD
```

### Step 2: Read Each File in Order
1. **`frontend/vercel.json`** — Confirm the cron path (`/api/keep-alive`) and schedule (`0 9 * * *`).
2. **`frontend/middleware.ts`** — Confirm only `PUBLIC_PATHS` and `config.matcher` changed, and that auth redirects for `/`, `/login`, and protected routes are untouched.
3. **`frontend/app/api/keep-alive/route.ts`** — Review `pingSupabase()`, `pingBackend()`, the 8s timeout, `CRON_SECRET` header check, and HTTP `200`/`500` logic.
4. **`backend/app/api/routes/health.py`** — Confirm `health_supabase()` wraps the Supabase query in `call_supabase(...)` (you can check `backend/app/db/supabase_client.py` to see how `call_supabase` retries).

### Step 3: Test Locally
1. **Build and start the frontend**:
   ```bash
   cd frontend
   npm run build
   npm run start
   ```
2. **Test `/api/keep-alive` without the backend running** (in another terminal):
   ```bash
   curl -i http://localhost:3000/api/keep-alive
   ```
   - Expected: `HTTP/1.1 200 OK`, `cache-control: no-store`, `"supabase": { "status": "ok" }`, and `"backend": { "status": "unreachable", ... }` (if `NEXT_PUBLIC_API_URL` points to localhost:8000) or `"backend": { "status": "ok" }` (if pointing to a live Render backend).
3. **Test `/api/keep-alive` with the local FastAPI backend running**:
   ```bash
   # In backend/
   uvicorn app.main:app --reload --port 8000
   ```
   Re-run `curl -i http://localhost:3000/api/keep-alive`:
   - Expected: `HTTP/1.1 200 OK` with `"status": "ok"`, `"supabase": { "status": "ok" }`, `"backend": { "status": "ok" }`.
4. **Verify auth middleware still protects private routes**:
   ```bash
   curl -I http://localhost:3000/chat
   ```
   - Expected: `HTTP/1.1 307 Temporary Redirect` with `location: /login`.
5. **(Optional) Test `CRON_SECRET` protection**:
   - Temporarily add `CRON_SECRET=test-secret` to `frontend/.env.local` and restart Next.js.
   - `curl -i http://localhost:3000/api/keep-alive` → `401 Unauthorized`.
   - `curl -i -H "Authorization: Bearer test-secret" http://localhost:3000/api/keep-alive` → `200 OK`.

---

## 6. Production Deployment Checklist (Vercel + Render)

- [ ] **Vercel Root Directory**: Confirm your Vercel project's Root Directory is set to `frontend` so Vercel reads `frontend/vercel.json`.
- [ ] **Vercel Environment Variables**: Verify these are set in Vercel → Project Settings → Environment Variables:
  - `NEXT_PUBLIC_SUPABASE_URL`
  - `NEXT_PUBLIC_SUPABASE_ANON_KEY`
  - `NEXT_PUBLIC_API_URL` (your deployed Render backend URL, e.g., `https://<service>.onrender.com`)
  - *(Optional, recommended)* `CRON_SECRET` — a random secret string; Vercel automatically sends `Authorization: Bearer <CRON_SECRET>` when invoking Cron Jobs.
- [ ] **Verify Cron Registration**: After pushing to `main` and Vercel finishes deploying, go to **Vercel Dashboard → Project → Settings → Cron Jobs** and confirm `/api/keep-alive` (`0 9 * * *`) is listed. You can trigger a manual test run from that screen and inspect the response in **Logs**.
- [ ] **Render Backend Deploy**: Confirm Render deploys the updated `backend/app/api/routes/health.py` and test `GET https://<your-render-url>/health/supabase` returns `{"status":"ok"}`.
