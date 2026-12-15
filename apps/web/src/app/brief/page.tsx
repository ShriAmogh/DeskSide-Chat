"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  ArrowRight,
  Calendar,
  CheckSquare,
  Clock,
  FileText,
  MailWarning,
  MapPin,
  NotebookPen,
  RefreshCw,
  ShieldAlert,
  Sparkles,
  Video,
} from "lucide-react";
import { CalendarReconnectBanner } from "@/components/CalendarReconnectBanner";
import { ApiError, api } from "@/lib/api";
import { useAuth } from "@/lib/auth-context";
import { formatDateTime, formatReasonLabel } from "@/lib/format";
import type { DailyBrief, DailyBriefItem } from "@/lib/types";

export default function DailyBriefPage() {
  const { user } = useAuth();
  const [brief, setBrief] = useState<DailyBrief | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadBrief = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await api.getDailyBrief();
      setBrief(data);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.detail
          : "Failed to load Executive Daily Brief."
      );
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (user) {
      void loadBrief();
    }
  }, [user, loadBrief]);

  const counts = brief?.counts ?? {};
  const totalTriaged =
    counts.total_triaged ?? brief?.total_triaged ?? 0;
  const routineCount =
    counts.routine_count ?? counts.routine ?? brief?.routine_count ?? 0;
  const sensitiveCount =
    counts.sensitive_count ?? counts.sensitive ?? brief?.sensitive_count ?? 0;
  const pendingCount =
    counts.pending_approvals_count ??
    counts.pending_approvals ??
    brief?.pending_approvals_count ??
    0;
  const escalatedCount =
    counts.escalated_checkpoints ??
    counts.escalated_count ??
    counts.escalated ??
    brief?.escalated_count ??
    0;
  const sentCount =
    counts.sent_count ??
    counts.drafts_sent ??
    counts.executed ??
    brief?.sent_count ??
    0;

  const escalatedItems: DailyBriefItem[] = brief?.escalated_items ?? [];
  const stagedDrafts: DailyBriefItem[] =
    brief?.staged_drafts ?? brief?.pending_drafts ?? [];
  const followUps: Array<DailyBriefItem | string> =
    brief?.follow_up_items ??
    brief?.follow_ups ??
    brief?.follow_up_reminders ??
    [];

  return (
    <div className="space-y-6">
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold text-navy-900 tracking-tight">
            Executive Daily Brief
          </h1>
          <p className="text-sm text-slate-600 mt-0.5">
            Consolidated morning summary of mail triage, escalated decisions,
            staged drafts, and open follow-ups.
          </p>
        </div>

        <button
          type="button"
          onClick={() => void loadBrief()}
          disabled={loading}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 px-3.5 py-2 text-xs font-medium text-slate-700 transition-colors disabled:opacity-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          <span>Refresh Brief</span>
        </button>
      </div>

      {error && (
        <div className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-900">
          {error}
        </div>
      )}

      {/* Executive Daily Brief Summary Card */}
      <section className="bg-white rounded-xl border border-slate-200 shadow-sm overflow-hidden">
        <div className="bg-navy-900 px-6 py-5 text-white border-b-4 border-crimson-600 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div className="flex items-center gap-3">
            <FileText className="h-5 w-5 text-crimson-600 shrink-0" />
            <div>
              <h2 className="text-base font-semibold">
                Morning Triage Digest —{" "}
                {brief?.brief_date || brief?.date || "Today"}
              </h2>
              <p className="text-xs text-slate-300 mt-0.5">
                Principal: {user?.email}
                {brief?.daily_brief_time
                  ? ` • Scheduled ${brief.daily_brief_time} (${brief.timezone ?? "UTC"})`
                  : ""}
              </p>
            </div>
          </div>

          {brief?.generated_at && (
            <span className="text-xs text-slate-300 font-mono">
              Generated {formatDateTime(brief.generated_at)}
            </span>
          )}
        </div>

        <div className="p-6 space-y-6">
          {brief?.summary && (
            <div className="rounded-xl border border-slate-200 bg-slate-50 p-4 flex items-start gap-3">
              <Sparkles className="h-4 w-4 text-navy-800 mt-0.5 shrink-0" />
              <p className="text-sm text-slate-700 leading-relaxed">
                {brief.summary}
              </p>
            </div>
          )}

          {/* Mail Triage Counts */}
          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3">
            <CountTile label="Triaged" value={totalTriaged} />
            <CountTile label="Routine" value={routineCount} />
            <CountTile label="Sensitive" value={sensitiveCount} accent="red" />
            <CountTile label="Awaiting Sign-Off" value={pendingCount} />
            <CountTile label="Escalated" value={escalatedCount} accent="red" />
            <CountTile label="Drafts Sent" value={sentCount} accent="green" />
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
            {/* Escalated Items Requiring Principal Decision */}
            <div className="rounded-xl border border-red-200 bg-red-50/30 p-5 space-y-3">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <ShieldAlert className="h-4 w-4 text-crimson-600" />
                  <h3 className="text-sm font-semibold text-navy-900">
                    Escalated Items Requiring Decision
                  </h3>
                </div>
                <Link
                  href="/inbox"
                  className="inline-flex items-center gap-1 text-xs font-medium text-crimson-700 hover:underline"
                >
                  <span>Review in Inbox</span>
                  <ArrowRight className="h-3 w-3" />
                </Link>
              </div>

              {escalatedItems.length === 0 ? (
                <p className="text-xs text-slate-500 py-3">
                  No sensitive items pending principal decision.
                </p>
              ) : (
                <ul className="space-y-2.5">
                  {escalatedItems.map((item, idx) => (
                    <li
                      key={item.id ?? idx}
                      className="rounded-lg border border-red-200 bg-white p-3 space-y-1"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-xs font-semibold text-navy-900">
                          {item.subject || item.title || "Sensitive Mail"}
                        </span>
                        {item.sender_email && (
                          <span className="text-[11px] text-slate-500">
                            {item.sender_email}
                          </span>
                        )}
                      </div>
                      {(item.sensitivity_reasons?.length ?? 0) > 0 && (
                        <div className="flex flex-wrap gap-1">
                          {item.sensitivity_reasons?.map((r) => (
                            <span
                              key={r}
                              className="px-1.5 py-0.5 rounded bg-red-100 text-red-800 text-[10px] font-medium"
                            >
                              {formatReasonLabel(r)}
                            </span>
                          ))}
                        </div>
                      )}
                      <p className="text-xs text-slate-600">
                        {item.escalation_note ||
                          item.redacted_summary ||
                          item.reason ||
                          item.detail ||
                          "Requires direct principal handling."}
                      </p>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            {/* Staged Drafts Awaiting Sign-Off */}
            <div className="rounded-xl border border-slate-200 bg-slate-50/50 p-5 space-y-3">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <MailWarning className="h-4 w-4 text-navy-800" />
                  <h3 className="text-sm font-semibold text-navy-900">
                    Staged Drafts Awaiting Sign-Off
                  </h3>
                </div>
                <Link
                  href="/inbox"
                  className="inline-flex items-center gap-1 text-xs font-medium text-navy-800 hover:underline"
                >
                  <span>Open Inbox</span>
                  <ArrowRight className="h-3 w-3" />
                </Link>
              </div>

              {stagedDrafts.length === 0 ? (
                <p className="text-xs text-slate-500 py-3">
                  All routine drafts have been reviewed.
                </p>
              ) : (
                <ul className="space-y-2.5">
                  {stagedDrafts.map((draft, idx) => (
                    <li
                      key={draft.id ?? idx}
                      className="rounded-lg border border-slate-200 bg-white p-3 space-y-1"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-xs font-semibold text-navy-900">
                          {draft.subject || draft.title || "Staged Reply"}
                        </span>
                        <span className="text-[11px] text-slate-500">
                          {draft.recipient_email || draft.sender_email || ""}
                        </span>
                      </div>
                      {(draft.redacted_summary || draft.summary || draft.detail) && (
                        <p className="text-xs text-slate-600">
                          {draft.redacted_summary || draft.summary || draft.detail}
                        </p>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>

          {/* Follow-Up Reminders */}
          <div className="rounded-xl border border-slate-200 bg-white p-5 space-y-3">
            <div className="flex items-center gap-2">
              <CheckSquare className="h-4 w-4 text-navy-800" />
              <h3 className="text-sm font-semibold text-navy-900">
                Follow-Up Reminders
              </h3>
            </div>

            {followUps.length === 0 ? (
              <p className="text-xs text-slate-500">
                No pending follow-up reminders recorded.
              </p>
            ) : (
              <ul className="divide-y divide-slate-100">
                {followUps.map((item, idx) => {
                  if (typeof item === "string") {
                    return (
                      <li
                        key={idx}
                        className="py-2 text-xs text-slate-700 flex items-center gap-2"
                      >
                        <span className="h-1.5 w-1.5 rounded-full bg-crimson-600 shrink-0" />
                        <span>{item}</span>
                      </li>
                    );
                  }
                  const label =
                    item.title ||
                    item.subject ||
                    item.detail ||
                    item.summary ||
                    "Follow-up item";
                  const party = item.recipient_email || item.sender_email;
                  return (
                    <li
                      key={item.approval_id ?? item.id ?? idx}
                      className="py-2.5 text-xs text-slate-700 flex flex-wrap items-center justify-between gap-2"
                    >
                      <div className="flex items-center gap-2 min-w-0">
                        <span className="h-1.5 w-1.5 rounded-full bg-crimson-600 shrink-0" />
                        <span className="font-medium text-navy-900 truncate">
                          {label}
                        </span>
                        {party && (
                          <span className="text-slate-500 truncate">
                            ({party})
                          </span>
                        )}
                      </div>
                      {item.status && (
                        <span className="px-2 py-0.5 rounded bg-slate-100 text-slate-700 font-mono text-[10px]">
                          {item.status}
                        </span>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
        </div>
      </section>

      {/* Today's Schedule & Meeting Prep Notes */}
      {brief?.calendar_connected || user?.calendar_connected ? (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
          <section className="bg-white rounded-xl border border-slate-200 shadow-sm p-5 space-y-3">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2">
                <Calendar className="h-4 w-4 text-navy-800" />
                <h2 className="text-sm font-semibold text-navy-900">
                  Today&apos;s Schedule
                </h2>
              </div>
              <Link
                href="/calendar"
                className="inline-flex items-center gap-1 text-xs font-medium text-navy-800 hover:underline"
              >
                <span>Open Calendar</span>
                <ArrowRight className="h-3 w-3" />
              </Link>
            </div>

            {(brief?.todays_events?.length ?? 0) === 0 ? (
              <p className="text-xs text-slate-500 py-3">
                No scheduled events on your calendar for today.
              </p>
            ) : (
              <ul className="divide-y divide-slate-100">
                {brief?.todays_events?.map((ev) => (
                  <li key={ev.id} className="py-2.5 space-y-1">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-semibold text-navy-900">
                        {ev.summary}
                      </span>
                      <span className="inline-flex items-center gap-1 text-[11px] text-slate-500 whitespace-nowrap">
                        <Clock className="h-3 w-3" />
                        {formatDateTime(ev.start_time)}
                      </span>
                    </div>
                    <div className="flex flex-wrap items-center gap-3 text-[11px] text-slate-600">
                      {ev.location && (
                        <span className="inline-flex items-center gap-1">
                          <MapPin className="h-3 w-3 text-slate-400" />
                          {ev.location}
                        </span>
                      )}
                      {ev.meet_link && (
                        <a
                          href={ev.meet_link}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="inline-flex items-center gap-1 text-blue-700 hover:underline font-medium"
                        >
                          <Video className="h-3 w-3" />
                          <span>Join Meet</span>
                        </a>
                      )}
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className="bg-white rounded-xl border border-slate-200 shadow-sm p-5 space-y-3">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2">
                <NotebookPen className="h-4 w-4 text-navy-800" />
                <h2 className="text-sm font-semibold text-navy-900">
                  Meeting Prep Notes
                </h2>
              </div>
              <Link
                href="/calendar"
                className="inline-flex items-center gap-1 text-xs font-medium text-navy-800 hover:underline"
              >
                <span>Manage Notes</span>
                <ArrowRight className="h-3 w-3" />
              </Link>
            </div>

            {(brief?.upcoming_prep_notes?.length ?? 0) === 0 ? (
              <p className="text-xs text-slate-500 py-3">
                No active meeting prep notes or reminders.
              </p>
            ) : (
              <ul className="divide-y divide-slate-100">
                {brief?.upcoming_prep_notes?.map((note) => (
                  <li key={note.id} className="py-2.5 space-y-1">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-semibold text-navy-900">
                        {note.event_summary}
                      </span>
                      {note.event_start && (
                        <span className="text-[11px] text-slate-500">
                          {formatDateTime(note.event_start)}
                        </span>
                      )}
                    </div>
                    <p className="text-xs text-slate-600 line-clamp-2">
                      {note.prep_notes}
                    </p>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </div>
      ) : (
        <CalendarReconnectBanner reason={brief?.calendar_phase_2_notice} />
      )}
    </div>
  );
}

function CountTile({
  label,
  value,
  accent,
}: {
  label: string;
  value: number;
  accent?: "red" | "green";
}) {
  const colorClass =
    accent === "red"
      ? "text-crimson-600"
      : accent === "green"
      ? "text-emerald-700"
      : "text-navy-900";

  return (
    <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3">
      <p className="text-[11px] font-medium text-slate-500 uppercase tracking-wider">
        {label}
      </p>
      <p className={`text-xl font-semibold mt-1 tabular-nums ${colorClass}`}>
        {value}
      </p>
    </div>
  );
}
