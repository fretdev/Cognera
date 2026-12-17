import { createClient } from "@supabase/supabase-js";
import { NextRequest, NextResponse } from "next/server";

export const dynamic = "force-dynamic";

const BACKEND_TIMEOUT_MS = 8_000;
const NO_STORE_HEADERS = { "Cache-Control": "no-store" };

type CheckResult =
  | { status: "ok" }
  | { status: "skipped"; detail: string }
  | { status: "waking_up"; detail: string }
  | { status: "unreachable"; detail: string }
  | { status: "error"; detail: string };

async function pingSupabase(): Promise<CheckResult> {
  const supabaseUrl = process.env.NEXT_PUBLIC_SUPABASE_URL;
  const supabaseAnonKey = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY;

  if (!supabaseUrl || !supabaseAnonKey) {
    return { status: "error", detail: "Missing Supabase environment variables" };
  }

  try {
    const supabase = createClient(supabaseUrl, supabaseAnonKey, {
      auth: { persistSession: false, autoRefreshToken: false },
    });

    // Lightweight read-only query; RLS returns [] for anon requests,
    // which exposes no user data while counting as real Postgres activity.
    const { error } = await supabase.from("documents").select("id").limit(1);

    if (error) {
      return { status: "error", detail: error.message };
    }

    return { status: "ok" };
  } catch (err) {
    const message = err instanceof Error ? err.message : "Unknown error";
    return { status: "error", detail: message };
  }
}

async function pingBackend(): Promise<CheckResult> {
  const rawApiUrl = process.env.NEXT_PUBLIC_API_URL?.trim();
  if (!rawApiUrl) {
    return { status: "skipped", detail: "NEXT_PUBLIC_API_URL is not set" };
  }

  const baseUrl = rawApiUrl.replace(/\/+$/, "");

  try {
    const response = await fetch(`${baseUrl}/health/supabase`, {
      method: "GET",
      cache: "no-store",
      signal: AbortSignal.timeout(BACKEND_TIMEOUT_MS),
    });

    if (!response.ok) {
      return { status: "error", detail: `HTTP ${response.status}` };
    }

    return { status: "ok" };
  } catch (err) {
    if (
      err instanceof Error &&
      (err.name === "TimeoutError" || err.name === "AbortError")
    ) {
      return {
        status: "waking_up",
        detail: `Backend did not respond within ${BACKEND_TIMEOUT_MS / 1000}s (cold start likely in progress)`,
      };
    }

    const message = err instanceof Error ? err.message : "Unknown error";
    return { status: "unreachable", detail: message };
  }
}

export async function GET(request: NextRequest) {
  // Optional protection: if CRON_SECRET is set in Vercel env vars, require it.
  const cronSecret = process.env.CRON_SECRET;
  if (cronSecret) {
    const authHeader = request.headers.get("authorization");
    if (authHeader !== `Bearer ${cronSecret}`) {
      return NextResponse.json(
        { error: "Unauthorized" },
        { status: 401, headers: NO_STORE_HEADERS }
      );
    }
  }

  // Run both checks in parallel so total latency stays within Vercel's function timeout.
  const [supabase, backend] = await Promise.all([
    pingSupabase(),
    pingBackend(),
  ]);

  const timestamp = new Date().toISOString();

  // Supabase is the primary keep-alive target; fail with 500 if it cannot be reached.
  if (supabase.status === "error") {
    return NextResponse.json(
      { status: "error", supabase, backend, timestamp },
      { status: 500, headers: NO_STORE_HEADERS }
    );
  }

  // Backend timeouts/unreachable states are non-fatal (Render free tier sleeps after 15m),
  // so still return 200 while surfacing "degraded" in the JSON payload for log visibility.
  const overallStatus =
    backend.status === "ok" || backend.status === "skipped" ? "ok" : "degraded";

  return NextResponse.json(
    { status: overallStatus, supabase, backend, timestamp },
    { status: 200, headers: NO_STORE_HEADERS }
  );
}
