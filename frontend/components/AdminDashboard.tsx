"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  Cpu,
  Database,
  FileText,
  Layers,
  MessageSquare,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Users,
  Zap,
  Clock,
  Server,
} from "lucide-react";
import { apiGet } from "@/lib/api";

/* ── Types ─────────────────────────────────────────────────────────────── */
type ProviderStat = {
  provider: string;
  requests: number;
  tokens: number;
  errors: number;
  avg_latency_ms: number;
};

type ModelStat = {
  provider: string;
  model: string;
  requests: number;
  tokens: number;
  errors: number;
};

type EndpointStat = {
  endpoint: string;
  requests: number;
  tokens: number;
  errors: number;
};

type DailyPoint = {
  date: string;
  requests: number;
  tokens: number;
  errors: number;
};

type RecentLog = {
  id: string;
  created_at: string;
  user_email: string | null;
  provider: string;
  model: string;
  endpoint: string;
  status: string;
  total_tokens: number;
  latency_ms: number;
  error_detail: string | null;
};

type AdminOverview = {
  admin_email: string | null;
  days: number;
  generated_at: string;
  usage_table_ready: boolean;
  app_stats: {
    users: number;
    documents: number;
    conversations: number;
    flashcards: number;
    quizzes: number;
    planner_items: number;
  };
  today: {
    requests: number;
    total_tokens: number;
    errors: number;
    groq_requests: number;
    groq_daily_pool: number;
  };
  period: {
    requests: number;
    prompt_tokens: number;
    completion_tokens: number;
    total_tokens: number;
    errors: number;
    avg_latency_ms: number;
  };
  by_provider: ProviderStat[];
  by_model: ModelStat[];
  by_endpoint: EndpointStat[];
  daily_trend: DailyPoint[];
  recent_logs: RecentLog[];
  system: {
    supabase_connected: boolean;
    groq_configured: boolean;
    groq_key_count: number;
    groq_models: string[];
    openrouter_configured: boolean;
    gemini_configured: boolean;
    gemini_chat_model: string;
    gemini_embedding_model: string;
  };
};

/* ── Formatting helpers ────────────────────────────────────────────────── */
function fmtNum(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`;
  if (n >= 10_000) return `${(n / 1_000).toFixed(1)}k`;
  return n.toLocaleString();
}

function fmtLatency(ms: number): string {
  if (!ms) return "—";
  if (ms >= 1000) return `${(ms / 1000).toFixed(2)}s`;
  return `${ms}ms`;
}

function fmtShortTime(iso: string): string {
  try {
    const d = new Date(iso);
    return d.toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return iso;
  }
}

function fmtShortDate(dateKey: string): string {
  try {
    const d = new Date(`${dateKey}T00:00:00Z`);
    return d.toLocaleDateString(undefined, { month: "short", day: "numeric", timeZone: "UTC" });
  } catch {
    return dateKey.slice(5);
  }
}

const PROVIDER_COLORS: Record<string, string> = {
  groq: "#f97316",
  openrouter: "#6366f1",
  gemini: "#3b82f6",
  fallback: "#64748b",
};

function providerColor(p: string): string {
  return PROVIDER_COLORS[p.toLowerCase()] ?? "var(--accent)";
}

/* ── Small reusable pieces ─────────────────────────────────────────────── */
function Card({
  children,
  className = "",
}: {
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <div
      className={`rounded-2xl p-4 sm:p-5 ${className}`}
      style={{
        background: "var(--s1)",
        border: "1px solid var(--b1)",
        boxShadow: "var(--card-shadow)",
      }}
    >
      {children}
    </div>
  );
}

function KpiCard({
  icon: Icon,
  label,
  value,
  sub,
}: {
  icon: React.ElementType;
  label: string;
  value: string | number;
  sub?: string;
}) {
  return (
    <div
      className="flex items-center gap-3.5 rounded-2xl p-4"
      style={{
        background: "var(--s1)",
        border: "1px solid var(--b1)",
        boxShadow: "var(--card-shadow)",
      }}
    >
      <div
        className="flex h-10 w-10 items-center justify-center rounded-xl flex-shrink-0"
        style={{
          background: "var(--accent-soft)",
          border: "1px solid var(--accent-border)",
          color: "var(--accent)",
        }}
      >
        <Icon size={18} strokeWidth={1.8} />
      </div>
      <div className="min-w-0">
        <p className="text-xs truncate" style={{ color: "var(--t3)" }}>
          {label}
        </p>
        <p
          className="text-xl font-semibold leading-tight mt-0.5"
          style={{ color: "var(--t1)", fontFamily: "var(--font-display)" }}
        >
          {value}
        </p>
        {sub && (
          <p className="text-[11px] truncate mt-0.5" style={{ color: "var(--t3)" }}>
            {sub}
          </p>
        )}
      </div>
    </div>
  );
}

function StatusPill({ label, active }: { label: string; active: boolean }) {
  return (
    <span
      className="inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-medium"
      style={{
        background: "var(--s2)",
        border: "1px solid var(--b1)",
        color: active ? "var(--t1)" : "var(--t3)",
      }}
    >
      <span
        className="h-2 w-2 rounded-full"
        style={{ background: active ? "#22c55e" : "#94a3b8" }}
      />
      {label}
    </span>
  );
}

/* ── Main Dashboard ────────────────────────────────────────────────────── */
export default function AdminDashboard() {
  const [days, setDays] = useState<number>(7);
  const [data, setData] = useState<AdminOverview | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [forbidden, setForbidden] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const loadData = useCallback(async (selectedDays: number) => {
    setLoading(true);
    setError(null);
    setForbidden(false);
    try {
      const res = await apiGet<AdminOverview>(`/admin/overview?days=${selectedDays}`);
      setData(res);
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Failed to load admin overview";
      if (msg.toLowerCase().includes("admin access") || msg.includes("403")) {
        setForbidden(true);
      } else {
        setError(msg);
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadData(days);
  }, [days, loadData]);

  /* ── Access denied state ── */
  if (forbidden) {
    return (
      <div className="flex min-h-[70vh] items-center justify-center p-6">
        <Card className="max-w-md w-full text-center py-8">
          <div
            className="mx-auto mb-4 flex h-12 w-12 items-center justify-center rounded-2xl"
            style={{ background: "rgba(239,68,68,0.12)", color: "var(--red)" }}
          >
            <ShieldAlert size={24} />
          </div>
          <h1
            className="text-lg font-semibold mb-1.5"
            style={{ color: "var(--t1)", fontFamily: "var(--font-display)" }}
          >
            Creator Access Only
          </h1>
          <p className="text-sm mb-5" style={{ color: "var(--t2)" }}>
            This monitoring dashboard is restricted to accounts listed in{" "}
            <code className="font-mono text-xs">ADMIN_EMAILS</code> on the backend.
          </p>
          <Link
            href="/chat"
            className="inline-flex items-center justify-center rounded-xl px-4 py-2 text-sm font-medium"
            style={{ background: "var(--accent)", color: "#fff" }}
          >
            Return to Chat
          </Link>
        </Card>
      </div>
    );
  }

  const maxProviderReqs = Math.max(1, ...(data?.by_provider.map((p) => p.requests) ?? [1]));
  const maxDayReqs = Math.max(1, ...(data?.daily_trend.map((d) => d.requests) ?? [1]));
  const groqPct = data
    ? Math.min(100, Math.round((data.today.groq_requests / Math.max(1, data.today.groq_daily_pool)) * 100))
    : 0;

  return (
    <div className="mx-auto max-w-6xl px-4 py-6 sm:px-6 sm:py-8 space-y-6">
      {/* Header */}
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <div className="flex items-center gap-2">
            <ShieldCheck size={20} style={{ color: "var(--accent)" }} />
            <h1
              className="text-xl sm:text-2xl font-bold tracking-tight"
              style={{ color: "var(--t1)", fontFamily: "var(--font-display)" }}
            >
              Creator Command Center
            </h1>
          </div>
          <p className="text-xs sm:text-sm mt-1" style={{ color: "var(--t3)" }}>
            App-wide telemetry, AI provider usage, and live system health
            {data?.generated_at ? ` · Updated ${fmtShortTime(data.generated_at)}` : ""}
          </p>
        </div>

        <div className="flex items-center gap-2">
          <div
            className="inline-flex rounded-xl p-1"
            style={{ background: "var(--s1)", border: "1px solid var(--b1)" }}
          >
            {[
              { label: "24h", value: 1 },
              { label: "7d", value: 7 },
              { label: "30d", value: 30 },
            ].map((opt) => {
              const active = days === opt.value;
              return (
                <button
                  key={opt.value}
                  type="button"
                  onClick={() => setDays(opt.value)}
                  className="rounded-lg px-3 py-1 text-xs font-medium transition-colors"
                  style={{
                    background: active ? "var(--s3)" : "transparent",
                    color: active ? "var(--t1)" : "var(--t3)",
                  }}
                >
                  {opt.label}
                </button>
              );
            })}
          </div>

          <button
            type="button"
            onClick={() => loadData(days)}
            disabled={loading}
            className="inline-flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-xs font-medium transition-colors"
            style={{
              background: "var(--s1)",
              border: "1px solid var(--b1)",
              color: "var(--t1)",
              opacity: loading ? 0.6 : 1,
            }}
          >
            <RefreshCw size={13} className={loading ? "animate-spin" : ""} />
            Refresh
          </button>
        </div>
      </div>

      {/* Error banner */}
      {error && (
        <div
          className="flex items-center gap-2.5 rounded-xl p-3.5 text-sm"
          style={{
            background: "rgba(239,68,68,0.1)",
            border: "1px solid rgba(239,68,68,0.3)",
            color: "var(--red)",
          }}
        >
          <AlertTriangle size={16} className="flex-shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {/* Migration setup notice if api_usage_logs table doesn't exist yet */}
      {data && !data.usage_table_ready && (
        <div
          className="flex items-start gap-3 rounded-2xl p-4 text-sm"
          style={{
            background: "var(--accent-soft)",
            border: "1px solid var(--accent-border)",
            color: "var(--t1)",
          }}
        >
          <Database size={18} className="mt-0.5 flex-shrink-0" style={{ color: "var(--accent)" }} />
          <div>
            <p className="font-medium">One-time SQL setup needed for API call logs</p>
            <p className="text-xs mt-1" style={{ color: "var(--t2)" }}>
              Run <code className="font-mono">backend/db/migration_api_usage.sql</code> in your
              Supabase SQL Editor to create the <code className="font-mono">api_usage_logs</code>{" "}
              table. App-wide stats below are already live!
            </p>
          </div>
        </div>
      )}

      {/* Loading skeleton */}
      {loading && !data && (
        <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-3">
          {Array.from({ length: 6 }).map((_, i) => (
            <div
              key={i}
              className="h-20 rounded-2xl animate-pulse"
              style={{ background: "var(--s1)", border: "1px solid var(--b1)" }}
            />
          ))}
        </div>
      )}

      {data && (
        <>
          {/* App-wide KPIs */}
          <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-3">
            <KpiCard icon={Users} label="Users" value={fmtNum(data.app_stats.users)} />
            <KpiCard icon={FileText} label="Documents" value={fmtNum(data.app_stats.documents)} />
            <KpiCard
              icon={MessageSquare}
              label="Conversations"
              value={fmtNum(data.app_stats.conversations)}
            />
            <KpiCard
              icon={Layers}
              label="Study Items"
              value={fmtNum(data.app_stats.flashcards + data.app_stats.quizzes)}
              sub={`${data.app_stats.flashcards} cards · ${data.app_stats.quizzes} quiz`}
            />
            <KpiCard
              icon={Zap}
              label={`AI Calls (${days}d)`}
              value={fmtNum(data.period.requests)}
              sub={`${data.today.requests} today · ${data.period.errors} err`}
            />
            <KpiCard
              icon={Activity}
              label={`Tokens (${days}d)`}
              value={fmtNum(data.period.total_tokens)}
              sub={`avg ${fmtLatency(data.period.avg_latency_ms)}`}
            />
          </div>

          {/* System Health & Groq Daily Free Pool */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <Card>
              <div className="flex items-center justify-between mb-3">
                <div className="flex items-center gap-2">
                  <Cpu size={16} style={{ color: "var(--accent)" }} />
                  <h2 className="text-sm font-semibold" style={{ color: "var(--t1)" }}>
                    Groq Daily Free Pool (UTC)
                  </h2>
                </div>
                <span className="text-xs font-mono" style={{ color: "var(--t2)" }}>
                  {data.today.groq_requests} / {data.today.groq_daily_pool} reqs ({groqPct}%)
                </span>
              </div>
              <div
                className="h-2.5 w-full rounded-full overflow-hidden mb-3"
                style={{ background: "var(--s3)" }}
              >
                <div
                  className="h-full rounded-full transition-all duration-300"
                  style={{
                    width: `${groqPct}%`,
                    background: groqPct > 85 ? "var(--red)" : "#f97316",
                  }}
                />
              </div>
              <p className="text-xs" style={{ color: "var(--t3)" }}>
                Active cascade:{" "}
                <span className="font-mono" style={{ color: "var(--t2)" }}>
                  {data.system.groq_models.join(" → ")}
                </span>
              </p>
            </Card>

            <Card>
              <div className="flex items-center gap-2 mb-3">
                <Server size={16} style={{ color: "var(--accent)" }} />
                <h2 className="text-sm font-semibold" style={{ color: "var(--t1)" }}>
                  Connected Providers & Stack
                </h2>
              </div>
              <div className="flex flex-wrap gap-2 mb-3">
                <StatusPill label="Supabase DB" active={data.system.supabase_connected} />
                <StatusPill
                  label={`Groq (${data.system.groq_key_count} key${data.system.groq_key_count === 1 ? "" : "s"})`}
                  active={data.system.groq_configured}
                />
                <StatusPill label="OpenRouter" active={data.system.openrouter_configured} />
                <StatusPill label="Gemini" active={data.system.gemini_configured} />
              </div>
              <p className="text-xs" style={{ color: "var(--t3)" }}>
                Embeddings: <code className="font-mono">{data.system.gemini_embedding_model}</code>
                {" · "}Gemini fallback:{" "}
                <code className="font-mono">{data.system.gemini_chat_model}</code>
              </p>
            </Card>
          </div>

          {/* Provider & Model / Feature Breakdown */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <Card>
              <h2 className="text-sm font-semibold mb-4" style={{ color: "var(--t1)" }}>
                Usage by Provider ({days}d)
              </h2>
              {data.by_provider.length === 0 ? (
                <p className="text-xs py-6 text-center" style={{ color: "var(--t3)" }}>
                  No AI requests logged in this period yet. Send a chat message to see live data!
                </p>
              ) : (
                <div className="space-y-3.5">
                  {data.by_provider.map((p) => {
                    const widthPct = Math.max(4, Math.round((p.requests / maxProviderReqs) * 100));
                    return (
                      <div key={p.provider}>
                        <div className="flex items-center justify-between text-xs mb-1">
                          <span className="font-medium capitalize" style={{ color: "var(--t1)" }}>
                            {p.provider}
                          </span>
                          <span style={{ color: "var(--t2)" }}>
                            {p.requests} reqs · {fmtNum(p.tokens)} tok · {fmtLatency(p.avg_latency_ms)}
                            {p.errors > 0 && (
                              <span style={{ color: "var(--red)" }}> · {p.errors} err</span>
                            )}
                          </span>
                        </div>
                        <div
                          className="h-2 w-full rounded-full overflow-hidden"
                          style={{ background: "var(--s3)" }}
                        >
                          <div
                            className="h-full rounded-full"
                            style={{
                              width: `${widthPct}%`,
                              background: providerColor(p.provider),
                            }}
                          />
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </Card>

            <Card>
              <h2 className="text-sm font-semibold mb-4" style={{ color: "var(--t1)" }}>
                By Model & Feature ({days}d)
              </h2>
              {data.by_model.length === 0 ? (
                <p className="text-xs py-6 text-center" style={{ color: "var(--t3)" }}>
                  No model usage recorded yet.
                </p>
              ) : (
                <div className="space-y-4">
                  <div className="space-y-2">
                    {data.by_model.slice(0, 6).map((m) => (
                      <div
                        key={`${m.provider}-${m.model}`}
                        className="flex items-center justify-between rounded-xl px-3 py-2 text-xs"
                        style={{ background: "var(--s2)" }}
                      >
                        <div className="flex items-center gap-2 min-w-0">
                          <span
                            className="h-2 w-2 rounded-full flex-shrink-0"
                            style={{ background: providerColor(m.provider) }}
                          />
                          <span className="font-mono truncate" style={{ color: "var(--t1)" }}>
                            {m.model}
                          </span>
                        </div>
                        <span className="flex-shrink-0 ml-2" style={{ color: "var(--t2)" }}>
                          {m.requests} req · {fmtNum(m.tokens)} tok
                        </span>
                      </div>
                    ))}
                  </div>

                  {data.by_endpoint.length > 0 && (
                    <div
                      className="flex flex-wrap gap-2 pt-3"
                      style={{ borderTop: "1px solid var(--b1)" }}
                    >
                      {data.by_endpoint.map((ep) => (
                        <span
                          key={ep.endpoint}
                          className="rounded-lg px-2.5 py-1 text-xs"
                          style={{
                            background: "var(--s2)",
                            border: "1px solid var(--b1)",
                            color: "var(--t2)",
                          }}
                        >
                          <strong className="capitalize" style={{ color: "var(--t1)" }}>
                            {ep.endpoint}
                          </strong>
                          : {ep.requests} ({fmtNum(ep.tokens)} tok)
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              )}
            </Card>
          </div>

          {/* Daily Trend */}
          <Card>
            <div className="flex items-center justify-between mb-4">
              <h2 className="text-sm font-semibold" style={{ color: "var(--t1)" }}>
                Daily Request Volume ({days}d)
              </h2>
              <span className="text-xs" style={{ color: "var(--t3)" }}>
                {fmtNum(data.period.prompt_tokens)} prompt ·{" "}
                {fmtNum(data.period.completion_tokens)} completion tokens
              </span>
            </div>
            <div className="flex items-end gap-1.5 h-32 pt-2">
              {data.daily_trend.map((pt) => {
                const heightPct =
                  pt.requests > 0 ? Math.max(8, Math.round((pt.requests / maxDayReqs) * 100)) : 2;
                return (
                  <div
                    key={pt.date}
                    className="flex-1 flex flex-col items-center justify-end h-full group"
                    title={`${pt.date}: ${pt.requests} requests, ${fmtNum(pt.tokens)} tokens, ${pt.errors} errors`}
                  >
                    <div
                      className="w-full max-w-[36px] rounded-t-md transition-all"
                      style={{
                        height: `${heightPct}%`,
                        background:
                          pt.requests > 0
                            ? pt.errors > 0 && pt.errors === pt.requests
                              ? "var(--red)"
                              : "var(--accent)"
                            : "var(--s3)",
                        opacity: pt.requests > 0 ? 0.9 : 0.4,
                      }}
                    />
                    {(days <= 7 || data.daily_trend.indexOf(pt) % 5 === 0) && (
                      <span
                        className="text-[10px] mt-1.5 truncate"
                        style={{ color: "var(--t3)" }}
                      >
                        {fmtShortDate(pt.date)}
                      </span>
                    )}
                  </div>
                );
              })}
            </div>
          </Card>

          {/* Recent API Calls Table */}
          <Card>
            <div className="flex items-center justify-between mb-3">
              <div className="flex items-center gap-2">
                <Clock size={15} style={{ color: "var(--accent)" }} />
                <h2 className="text-sm font-semibold" style={{ color: "var(--t1)" }}>
                  Recent API Calls (Latest 25)
                </h2>
              </div>
              <span className="text-xs" style={{ color: "var(--t3)" }}>
                Newest first
              </span>
            </div>

            {data.recent_logs.length === 0 ? (
              <p className="text-xs py-6 text-center" style={{ color: "var(--t3)" }}>
                No logged calls yet.
              </p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs border-collapse">
                  <thead>
                    <tr style={{ borderBottom: "1px solid var(--b1)", color: "var(--t3)" }}>
                      <th className="py-2 pr-3 font-medium">Time</th>
                      <th className="py-2 pr-3 font-medium">User</th>
                      <th className="py-2 pr-3 font-medium">Feature</th>
                      <th className="py-2 pr-3 font-medium">Provider / Model</th>
                      <th className="py-2 pr-3 font-medium text-right">Tokens</th>
                      <th className="py-2 pr-3 font-medium text-right">Latency</th>
                      <th className="py-2 font-medium text-right">Status</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.recent_logs.map((log) => {
                      const ok = log.status === "ok";
                      return (
                        <tr
                          key={log.id}
                          style={{ borderBottom: "1px solid var(--b1)", color: "var(--t2)" }}
                        >
                          <td className="py-2.5 pr-3 whitespace-nowrap">
                            {fmtShortTime(log.created_at)}
                          </td>
                          <td className="py-2.5 pr-3 max-w-[160px] truncate">
                            {log.user_email || "—"}
                          </td>
                          <td className="py-2.5 pr-3 capitalize">{log.endpoint}</td>
                          <td className="py-2.5 pr-3 whitespace-nowrap">
                            <span
                              className="inline-flex items-center gap-1.5 font-mono text-[11px]"
                              style={{ color: "var(--t1)" }}
                            >
                              <span
                                className="h-2 w-2 rounded-full"
                                style={{ background: providerColor(log.provider) }}
                              />
                              {log.provider} / {log.model}
                            </span>
                          </td>
                          <td className="py-2.5 pr-3 text-right font-mono">
                            {fmtNum(log.total_tokens)}
                          </td>
                          <td className="py-2.5 pr-3 text-right font-mono">
                            {fmtLatency(log.latency_ms)}
                          </td>
                          <td
                            className="py-2.5 text-right whitespace-nowrap"
                            title={log.error_detail || undefined}
                          >
                            {ok ? (
                              <span
                                className="inline-flex items-center gap-1"
                                style={{ color: "#22c55e" }}
                              >
                                <CheckCircle2 size={13} /> ok
                              </span>
                            ) : (
                              <span
                                className="inline-flex items-center gap-1"
                                style={{ color: "var(--red)" }}
                              >
                                <AlertTriangle size={13} /> error
                              </span>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
        </>
      )}
    </div>
  );
}
