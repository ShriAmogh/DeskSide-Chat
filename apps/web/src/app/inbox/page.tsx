"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  Calendar,
  Check,
  Clock,
  FileEdit,
  Inbox,
  Mail,
  RefreshCw,
  Send,
  ShieldCheck,
  XCircle,
} from "lucide-react";
import { CalendarEventApprovalCard } from "@/components/CalendarEventApprovalCard";
import { ApiError, api } from "@/lib/api";
import { useAuth } from "@/lib/auth-context";
import { formatDateTime, formatRelativeTime } from "@/lib/format";
import type { ApprovalItem, AuditLogEntry, SyncResult, TriagedEmail } from "@/lib/types";

type DraftFilter = "actionable" | "approved" | "completed" | "all";

interface DraftEdits {
  subject: string;
  draft_body: string;
}

export default function ApprovalInboxPage() {
  const { user, health, refreshUser } = useAuth();
  const [approvals, setApprovals] = useState<ApprovalItem[]>([]);
  const [messages, setMessages] = useState<TriagedEmail[]>([]);
  const [auditLogs, setAuditLogs] = useState<AuditLogEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const [syncing, setSyncing] = useState(false);
  const [lastSyncResult, setLastSyncResult] = useState<SyncResult | null>(null);
  const [banner, setBanner] = useState<{
    type: "success" | "error";
    text: string;
  } | null>(null);

  const [inboxFilter, setInboxFilter] = useState<DraftFilter>("actionable");
  const [calendarFilter, setCalendarFilter] = useState<DraftFilter>("actionable");
  const [edits, setEdits] = useState<Record<number, DraftEdits>>({});
  const [busyId, setBusyId] = useState<number | null>(null);
  const [rejectingId, setRejectingId] = useState<number | null>(null);
  const [rejectReason, setRejectReason] = useState("");

  const loadInboxData = useCallback(async () => {
    setLoading(true);
    try {
      const [approvalsRes, messagesRes, logsRes] = await Promise.all([
        api.getApprovals(),
        api.getMessages(),
        api.getAuditLogs(25, 0),
      ]);
      setApprovals(approvalsRes);
      setMessages(messagesRes);
      setAuditLogs(logsRes);

      setEdits((prev) => {
        const next = { ...prev };
        for (const item of approvalsRes) {
          if (!next[item.id]) {
            next[item.id] = {
              subject: item.subject ?? "",
              draft_body: item.draft_body ?? "",
            };
          }
        }
        return next;
      });
    } catch (err) {
      const msg =
        err instanceof ApiError ? err.detail : "Failed to load Approval Inbox.";
      setBanner({ type: "error", text: msg });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (user) {
      void loadInboxData();
    }
  }, [user, loadInboxData]);

  const messageById = useMemo(() => {
    const map = new Map<number, TriagedEmail>();
    for (const m of messages) {
      map.set(m.id, m);
    }
    return map;
  }, [messages]);

  const inboxApprovals = useMemo(
    () =>
      approvals.filter(
        (item) =>
          item.action_type === "gmail_send_draft" &&
          !(
            item.status === "escalated" ||
            (item.sensitivity_level === "SENSITIVE" &&
              item.status === "pending_approval")
          )
      ),
    [approvals]
  );

  const calendarApprovals = useMemo(
    () =>
      approvals.filter(
        (item) => item.action_type === "calendar_create_event"
      ),
    [approvals]
  );

  const filterApprovals = useCallback(
    (items: ApprovalItem[], mode: DraftFilter) => {
      switch (mode) {
        case "actionable":
          return items.filter(
            (i) =>
              i.status === "pending_approval" ||
              i.status === "approved" ||
              i.status === "escalated"
          );
        case "approved":
          return items.filter((i) => i.status === "approved");
        case "completed":
          return items.filter(
            (i) =>
              i.status === "executed" ||
              i.status === "rejected" ||
              i.status === "failed"
          );
        default:
          return items;
      }
    },
    []
  );

  const filteredInboxApprovals = useMemo(
    () => filterApprovals(inboxApprovals, inboxFilter),
    [filterApprovals, inboxApprovals, inboxFilter]
  );

  const filteredCalendarApprovals = useMemo(
    () => filterApprovals(calendarApprovals, calendarFilter),
    [filterApprovals, calendarApprovals, calendarFilter]
  );

  const kpis = useMemo(() => {
    const pendingInboxCount = inboxApprovals.filter(
      (i) => i.status === "pending_approval" || i.status === "approved"
    ).length;
    const pendingCalendarCount = calendarApprovals.filter(
      (i) =>
        i.status === "pending_approval" ||
        i.status === "approved" ||
        i.status === "escalated"
    ).length;
    const primaryCount = messages.length;

    const latestMessageDate = messages.reduce<string | null>((latest, m) => {
      if (!latest) return m.created_at;
      return new Date(m.created_at) > new Date(latest) ? m.created_at : latest;
    }, null);

    const lastSync =
      lastSyncResult?.synced_at ?? latestMessageDate ?? health?.last_poll_at ?? null;
    return {
      pendingInboxCount,
      pendingCalendarCount,
      primaryCount,
      lastSync,
    };
  }, [
    inboxApprovals,
    calendarApprovals,
    messages,
    lastSyncResult,
    health?.last_poll_at,
  ]);

  async function handleSync() {
    setSyncing(true);
    setBanner(null);
    try {
      const res = await api.syncGmail();
      setLastSyncResult({
        ...res,
        synced_at: res.synced_at ?? new Date().toISOString(),
      });
      await Promise.all([loadInboxData(), refreshUser()]);
      const count =
        res.synced_messages ?? res.processed_count ?? res.new_messages ?? 0;
      const staged = res.routine_staged ?? res.drafts_staged ?? 0;
      const escalated = res.sensitive_escalated ?? res.escalated_count ?? 0;
      setBanner({
        type: "success",
        text: `Inbox synced cleanly (${count} message${
          count === 1 ? "" : "s"
        } processed: ${staged} draft${staged === 1 ? "" : "s"} staged, ${escalated} escalated).`,
      });
    } catch (err) {
      const msg =
        err instanceof ApiError ? err.detail : "Gmail sync failed.";
      setBanner({ type: "error", text: msg });
    } finally {
      setSyncing(false);
    }
  }

  async function handleApproveOnly(item: ApprovalItem) {
    setBusyId(item.id);
    setBanner(null);
    try {
      const isCalendar = item.action_type === "calendar_create_event";
      const edit = edits[item.id];
      const payload =
        !isCalendar && item.action_type === "gmail_send_draft" && edit
          ? { subject: edit.subject, draft_body: edit.draft_body }
          : {};
      const saved = await api.approveItem(item.id, payload);
      setEdits((prev) => ({
        ...prev,
        [item.id]: {
          subject: saved.subject ?? "",
          draft_body: saved.draft_body ?? "",
        },
      }));
      await loadInboxData();
      setBanner({
        type: "success",
        text: isCalendar
          ? `Calendar invite #${item.id} approved and ready to create.`
          : `Draft #${item.id} approved and ready for sending.`,
      });
    } catch (err) {
      const msg =
        err instanceof ApiError ? err.detail : "Failed to approve item.";
      setBanner({ type: "error", text: msg });
    } finally {
      setBusyId(null);
    }
  }

  async function handleApproveAndSend(item: ApprovalItem) {
    setBusyId(item.id);
    setBanner(null);
    try {
      const isCalendar = item.action_type === "calendar_create_event";
      const edit = edits[item.id];
      const hasChanges =
        !isCalendar &&
        edit &&
        (edit.subject !== (item.subject ?? "") ||
          edit.draft_body !== (item.draft_body ?? ""));

      if (item.status !== "approved" || hasChanges) {
        await api.approveItem(
          item.id,
          !isCalendar && edit
            ? { subject: edit.subject, draft_body: edit.draft_body }
            : {}
        );
      }

      const executed = await api.executeApproval(item.id);
      await loadInboxData();
      setBanner({
        type: "success",
        text: isCalendar
          ? `Calendar invite #${item.id} approved and created (${executed.staged_event?.summary ?? "event"}).`
          : `Draft #${item.id} approved and sent to ${item.recipient_email ?? "recipient"}.`,
      });
    } catch (err) {
      const msg =
        err instanceof ApiError ? err.detail : "Failed to approve & execute.";
      setBanner({ type: "error", text: msg });
    } finally {
      setBusyId(null);
    }
  }

  async function handleRejectSubmit(itemId: number) {
    const reason = rejectReason.trim() || "Rejected by principal";
    setBusyId(itemId);
    setBanner(null);
    try {
      await api.rejectItem(itemId, { rejection_reason: reason });
      setRejectingId(null);
      setRejectReason("");
      await loadInboxData();
      setBanner({
        type: "success",
        text: `Action #${itemId} rejected and logged.`,
      });
    } catch (err) {
      const msg =
        err instanceof ApiError ? err.detail : "Failed to reject item.";
      setBanner({ type: "error", text: msg });
    } finally {
      setBusyId(null);
    }
  }

  function updateEdit(id: number, field: keyof DraftEdits, value: string) {
    setEdits((prev) => ({
      ...prev,
      [id]: {
        subject: prev[id]?.subject ?? "",
        draft_body: prev[id]?.draft_body ?? "",
        [field]: value,
      },
    }));
  }

  return (
    <div className="space-y-6">
      {/* Header & Sync Action */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold text-navy-900 tracking-tight">
            Principal Approval Inbox
          </h1>
          <p className="text-sm text-slate-600 mt-0.5">
            Browse your synced primary inbox mails and approve staged Gmail
            drafts before anything is sent.
          </p>
        </div>

        <div className="flex items-center gap-2.5">
          <button
            type="button"
            onClick={() => void loadInboxData()}
            disabled={loading || syncing}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 px-3.5 py-2 text-xs font-medium text-slate-700 transition-colors disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            <span>Refresh</span>
          </button>

          <button
            type="button"
            onClick={() => void handleSync()}
            disabled={syncing || !user?.google_connected}
            className="inline-flex items-center gap-2 rounded-lg bg-navy-900 hover:bg-navy-800 text-white px-4 py-2 text-xs font-medium shadow-sm transition-colors disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${syncing ? "animate-spin" : ""}`} />
            <span>{syncing ? "Syncing Inbox..." : "Sync Inbox"}</span>
          </button>
        </div>
      </div>

      {health?.last_error && (
        <div className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900 flex items-start gap-2.5">
          <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5 text-amber-700" />
          <div>
            <p className="font-medium">Background Gmail sync error</p>
            <p className="text-xs mt-0.5 text-amber-800">{health.last_error}</p>
          </div>
        </div>
      )}

      {banner && (
        <div
          className={`rounded-xl border px-4 py-3 text-sm flex items-center justify-between gap-3 ${
            banner.type === "success"
              ? "bg-emerald-50 border-emerald-200 text-emerald-900"
              : "bg-red-50 border-red-200 text-red-900"
          }`}
        >
          <span>{banner.text}</span>
          <button
            type="button"
            onClick={() => setBanner(null)}
            className="text-xs font-medium underline opacity-80 hover:opacity-100"
          >
            Dismiss
          </button>
        </div>
      )}

      {/* KPI Summary Cards */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
        <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-slate-500 uppercase tracking-wider">
              Inbox Approvals
            </span>
            <FileEdit className="h-4 w-4 text-navy-700" />
          </div>
          <p className="text-2xl font-semibold text-navy-900 mt-2 tabular-nums">
            {kpis.pendingInboxCount}
          </p>
          <p className="text-xs text-slate-500 mt-1">
            Staged Gmail drafts awaiting sign-off
          </p>
        </div>

        <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-slate-500 uppercase tracking-wider">
              Calendar Approvals
            </span>
            <Calendar className="h-4 w-4 text-crimson-600" />
          </div>
          <p className="text-2xl font-semibold text-navy-900 mt-2 tabular-nums">
            {kpis.pendingCalendarCount}
          </p>
          <p className="text-xs text-slate-500 mt-1">
            Staged calendar invites awaiting approval
          </p>
        </div>

        <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-slate-500 uppercase tracking-wider">
              Primary Mails
            </span>
            <Inbox className="h-4 w-4 text-navy-700" />
          </div>
          <p className="text-2xl font-semibold text-navy-900 mt-2 tabular-nums">
            {kpis.primaryCount}
          </p>
          <p className="text-xs text-slate-500 mt-1">
            Synced primary inbox messages
          </p>
        </div>

        <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-slate-500 uppercase tracking-wider">
              Last Sync
            </span>
            <Clock className="h-4 w-4 text-slate-500" />
          </div>
          <p className="text-lg font-semibold text-navy-900 mt-2 truncate">
            {formatRelativeTime(kpis.lastSync)}
          </p>
          <p className="text-xs text-slate-500 mt-1 truncate">
            {kpis.lastSync ? formatDateTime(kpis.lastSync) : "Run Sync Inbox to fetch"}
          </p>
        </div>
      </div>

      {/* Calendar Invite Approvals */}
      <section className="bg-white rounded-xl border border-slate-200 shadow-sm overflow-hidden">
        <div className="px-5 py-4 border-b border-slate-200 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <Calendar className="h-5 w-5 text-crimson-600 shrink-0" />
            <div>
              <div className="flex items-center gap-2">
                <h2 className="text-sm font-semibold text-navy-900">
                  Calendar Approvals
                </h2>
                <span className="inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-semibold bg-navy-900 text-white tabular-nums">
                  {filteredCalendarApprovals.length}
                </span>
              </div>
              <p className="text-xs text-slate-600">
                Review clash-free Google Calendar invites before creating them on
                your schedule.
              </p>
            </div>
          </div>

          <ApprovalFilterTabs
            value={calendarFilter}
            completedLabel="Created / Rejected"
            onChange={setCalendarFilter}
          />
        </div>

        {loading && calendarApprovals.length === 0 ? (
          <div className="px-5 py-8 text-center text-sm text-slate-500">
            Loading staged calendar invites...
          </div>
        ) : filteredCalendarApprovals.length === 0 ? (
          <div className="px-5 py-8 text-center text-sm text-slate-500">
            No calendar approvals in this view.
          </div>
        ) : (
          <div className="divide-y divide-slate-200">
            {filteredCalendarApprovals.map((item) => (
              <div key={item.id} className="p-5">
                <CalendarEventApprovalCard
                  item={item}
                  busy={busyId === item.id}
                  rejecting={rejectingId === item.id}
                  rejectReason={rejectReason}
                  onApproveAndCreate={() => void handleApproveAndSend(item)}
                  onApproveOnly={() => void handleApproveOnly(item)}
                  onStartReject={() => {
                    setRejectingId(item.id);
                    setRejectReason("");
                  }}
                  onCancelReject={() => {
                    setRejectingId(null);
                    setRejectReason("");
                  }}
                  onRejectReasonChange={setRejectReason}
                  onConfirmReject={() => void handleRejectSubmit(item.id)}
                />
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Inbox Draft Approvals */}
      <section className="bg-white rounded-xl border border-slate-200 shadow-sm overflow-hidden">
        <div className="px-5 py-4 border-b border-slate-200 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <Mail className="h-5 w-5 text-navy-800 shrink-0" />
            <div>
              <div className="flex items-center gap-2">
                <h2 className="text-sm font-semibold text-navy-900">
                  Inbox Approvals
                </h2>
                <span className="inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-semibold bg-navy-900 text-white tabular-nums">
                  {filteredInboxApprovals.length}
                </span>
              </div>
              <p className="text-xs text-slate-600">
                Edit staged Gmail reply drafts, approve for staging, or approve
                &amp; send.
              </p>
            </div>
          </div>

          <ApprovalFilterTabs
            value={inboxFilter}
            completedLabel="Sent / Rejected"
            onChange={setInboxFilter}
          />
        </div>

        {loading && inboxApprovals.length === 0 ? (
          <div className="px-5 py-8 text-center text-sm text-slate-500">
            Loading staged Gmail drafts...
          </div>
        ) : filteredInboxApprovals.length === 0 ? (
          <div className="px-5 py-8 text-center text-sm text-slate-500">
            No inbox draft approvals in this view.
          </div>
        ) : (
          <div className="divide-y divide-slate-200">
            {filteredInboxApprovals.map((item) => {
              const linked = item.triaged_email_id
                ? messageById.get(item.triaged_email_id)
                : undefined;
              const currentEdit = edits[item.id] ?? {
                subject: item.subject ?? "",
                draft_body: item.draft_body ?? "",
              };
              const isEditable =
                item.status === "pending_approval" || item.status === "approved";

              return (
                <div key={item.id} className="p-5 space-y-4">
                  <div className="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-2">
                    <div className="space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-semibold bg-slate-100 text-navy-800 border border-slate-200">
                          <ShieldCheck className="h-3 w-3 text-emerald-600" />
                          ROUTINE
                        </span>
                        <StatusPill status={item.status} />
                        {item.gmail_draft_id && (
                          <span className="text-[11px] font-mono text-slate-500 bg-slate-50 border border-slate-200 px-2 py-0.5 rounded">
                            Draft: {item.gmail_draft_id}
                          </span>
                        )}
                        {item.gmail_thread_id && (
                          <span className="text-[11px] font-mono text-slate-500">
                            Thread: {item.gmail_thread_id}
                          </span>
                        )}
                      </div>

                      <p className="text-xs text-slate-600">
                        To:{" "}
                        <span className="font-medium text-slate-900">
                          {item.recipient_email ||
                            linked?.sender_email ||
                            "Recipient"}
                        </span>
                        {linked?.subject ? (
                          <>
                            {" • "}Original:{" "}
                            <span className="italic">{linked.subject}</span>
                          </>
                        ) : null}
                      </p>
                    </div>

                    <span className="text-xs text-slate-400">
                      Created {formatDateTime(item.created_at)}
                    </span>
                  </div>

                  {linked?.redacted_summary && (
                    <div className="rounded-lg bg-slate-50 border border-slate-200 px-3.5 py-2.5 text-xs text-slate-700">
                      <span className="font-semibold text-slate-900">
                        Thread Context:{" "}
                      </span>
                      {linked.redacted_summary}
                    </div>
                  )}

                  <div className="grid grid-cols-1 gap-3">
                    <div>
                      <label
                        htmlFor={`subject-${item.id}`}
                        className="block text-[11px] font-semibold uppercase tracking-wider text-slate-500 mb-1"
                      >
                        Reply Subject
                      </label>
                      <input
                        id={`subject-${item.id}`}
                        type="text"
                        disabled={!isEditable || busyId === item.id}
                        value={currentEdit.subject}
                        onChange={(e) =>
                          updateEdit(item.id, "subject", e.target.value)
                        }
                        className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:outline-none focus:ring-2 focus:ring-navy-800 disabled:bg-slate-50 disabled:text-slate-600"
                      />
                    </div>

                    <div>
                      <label
                        htmlFor={`body-${item.id}`}
                        className="block text-[11px] font-semibold uppercase tracking-wider text-slate-500 mb-1"
                      >
                        Draft Reply Preview
                      </label>
                      <textarea
                        id={`body-${item.id}`}
                        rows={4}
                        disabled={!isEditable || busyId === item.id}
                        value={currentEdit.draft_body}
                        onChange={(e) =>
                          updateEdit(item.id, "draft_body", e.target.value)
                        }
                        className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 leading-relaxed focus:outline-none focus:ring-2 focus:ring-navy-800 disabled:bg-slate-50 disabled:text-slate-600"
                      />
                    </div>
                  </div>

                  {item.rejection_reason && (
                    <p className="text-xs text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-2">
                      Rejection reason: {item.rejection_reason}
                    </p>
                  )}

                  {isEditable && (
                    <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <button
                          type="button"
                          disabled={busyId === item.id}
                          onClick={() => void handleApproveOnly(item)}
                          className="inline-flex items-center gap-1.5 rounded-lg border border-navy-800 bg-white hover:bg-slate-50 text-navy-900 px-3.5 py-2 text-xs font-medium transition-colors disabled:opacity-50"
                        >
                          <Check className="h-3.5 w-3.5" />
                          <span>
                            {item.status === "approved" ? "Save Edits" : "Approve"}
                          </span>
                        </button>

                        <button
                          type="button"
                          disabled={busyId === item.id}
                          onClick={() => void handleApproveAndSend(item)}
                          className="inline-flex items-center gap-1.5 rounded-lg bg-navy-900 hover:bg-navy-800 text-white px-4 py-2 text-xs font-medium shadow-sm transition-colors disabled:opacity-50"
                        >
                          <Send className="h-3.5 w-3.5 text-crimson-600" />
                          <span>
                            {item.status === "approved"
                              ? "Send Approved Draft"
                              : "Approve & Send"}
                          </span>
                        </button>
                      </div>

                      {rejectingId === item.id ? (
                        <div className="flex flex-wrap items-center gap-2">
                          <input
                            type="text"
                            value={rejectReason}
                            onChange={(e) => setRejectReason(e.target.value)}
                            placeholder="Rejection reason..."
                            className="rounded-lg border border-slate-300 px-3 py-1.5 text-xs w-56 focus:outline-none focus:ring-2 focus:ring-navy-800"
                          />
                          <button
                            type="button"
                            disabled={busyId === item.id}
                            onClick={() => void handleRejectSubmit(item.id)}
                            className="rounded-lg bg-crimson-600 hover:bg-crimson-700 text-white px-3 py-1.5 text-xs font-medium"
                          >
                            Confirm Reject
                          </button>
                          <button
                            type="button"
                            onClick={() => {
                              setRejectingId(null);
                              setRejectReason("");
                            }}
                            className="rounded-lg border border-slate-200 px-3 py-1.5 text-xs text-slate-600 hover:bg-slate-50"
                          >
                            Cancel
                          </button>
                        </div>
                      ) : (
                        <button
                          type="button"
                          disabled={busyId === item.id}
                          onClick={() => {
                            setRejectingId(item.id);
                            setRejectReason("");
                          }}
                          className="inline-flex items-center gap-1.5 rounded-lg border border-red-200 bg-white hover:bg-red-50 text-crimson-700 px-3.5 py-2 text-xs font-medium transition-colors disabled:opacity-50"
                        >
                          <XCircle className="h-3.5 w-3.5" />
                          <span>Reject</span>
                        </button>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </section>

      {/* Primary Mails */}
      <section className="bg-white rounded-xl border border-slate-200 shadow-sm overflow-hidden">
        <div className="px-5 py-4 border-b border-slate-200 flex items-center justify-between gap-4">
          <div className="flex items-center gap-2.5">
            <Inbox className="h-5 w-5 text-navy-800 shrink-0" />
            <div>
              <h2 className="text-sm font-semibold text-navy-900">
                Primary Mails
              </h2>
              <p className="text-xs text-slate-600">
                Synced primary inbox emails for your account.
              </p>
            </div>
          </div>
          <span className="inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-semibold bg-navy-900 text-white tabular-nums">
            {messages.length}
          </span>
        </div>

        {loading && messages.length === 0 ? (
          <div className="px-5 py-8 text-center text-sm text-slate-500">
            Loading primary mails...
          </div>
        ) : messages.length === 0 ? (
          <div className="px-5 py-8 text-center text-sm text-slate-500">
            No primary mails synced yet. Click Sync Inbox to fetch messages.
          </div>
        ) : (
          <div className="divide-y divide-slate-200">
            {messages.map((msg) => (
              <div
                key={msg.id}
                className="px-5 py-4 flex flex-col sm:flex-row sm:items-start sm:justify-between gap-3 hover:bg-slate-50/70 transition-colors"
              >
                <div className="space-y-1 min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <h3 className="text-sm font-semibold text-navy-900 truncate">
                      {msg.subject || "(No Subject)"}
                    </h3>
                    <span
                      className={`inline-flex items-center px-2 py-0.5 rounded text-[11px] font-medium ${
                        msg.classification === "SENSITIVE"
                          ? "bg-red-50 text-red-700 border border-red-200"
                          : "bg-slate-100 text-slate-700 border border-slate-200"
                      }`}
                    >
                      {msg.classification}
                    </span>
                    <span className="text-[11px] font-mono text-slate-500">
                      {msg.triage_status}
                    </span>
                  </div>
                  <p className="text-xs text-slate-600">
                    From:{" "}
                    <span className="font-medium text-slate-800">
                      {msg.sender_name || msg.sender_email}
                    </span>
                    {msg.sender_name && msg.sender_email
                      ? ` <${msg.sender_email}>`
                      : ""}
                  </p>
                  {msg.redacted_summary && (
                    <p className="text-xs text-slate-500 line-clamp-2">
                      {msg.redacted_summary}
                    </p>
                  )}
                </div>

                <span className="text-xs text-slate-400 whitespace-nowrap shrink-0">
                  {formatDateTime(msg.received_at)}
                </span>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Recent Audit Log */}
      <section className="bg-white rounded-xl border border-slate-200 shadow-sm overflow-hidden">
        <div className="px-5 py-4 border-b border-slate-200 flex items-center justify-between">
          <div>
            <h2 className="text-sm font-semibold text-navy-900">
              Recent Audit Log
            </h2>
            <p className="text-xs text-slate-600">
              Immutable trail of triage decisions, draft staging, approvals,
              and gated sends.
            </p>
          </div>
          <span className="text-xs font-mono text-slate-500">
            {auditLogs.length} entries
          </span>
        </div>

        <div className="overflow-x-auto">
          <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
            <thead className="bg-slate-50 text-slate-500 uppercase tracking-wider text-[11px]">
              <tr>
                <th className="px-5 py-3 font-semibold">Correlation ID</th>
                <th className="px-5 py-3 font-semibold">Action Type</th>
                <th className="px-5 py-3 font-semibold">Sensitivity Level</th>
                <th className="px-5 py-3 font-semibold">Approval Status</th>
                <th className="px-5 py-3 font-semibold">Created At</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100 bg-white">
              {auditLogs.length === 0 ? (
                <tr>
                  <td
                    colSpan={5}
                    className="px-5 py-8 text-center text-slate-500"
                  >
                    No audit records yet.
                  </td>
                </tr>
              ) : (
                auditLogs.map((log) => (
                  <tr key={log.id} className="hover:bg-slate-50/70">
                    <td
                      className="px-5 py-3 font-mono text-[11px] text-slate-600"
                      title={log.correlation_id}
                    >
                      {log.correlation_id}
                    </td>
                    <td className="px-5 py-3 font-medium text-slate-900">
                      {log.action_type}
                    </td>
                    <td className="px-5 py-3">
                      <span
                        className={`inline-flex items-center px-2 py-0.5 rounded text-[11px] font-semibold ${
                          log.sensitivity_level === "SENSITIVE"
                            ? "bg-red-100 text-red-800"
                            : log.sensitivity_level === "SYSTEM"
                            ? "bg-slate-100 text-slate-700"
                            : "bg-blue-50 text-blue-800"
                        }`}
                      >
                        {log.sensitivity_level}
                      </span>
                    </td>
                    <td className="px-5 py-3 font-mono text-[11px] text-slate-700">
                      {log.approval_status}
                    </td>
                    <td className="px-5 py-3 text-slate-500 whitespace-nowrap">
                      {formatDateTime(log.created_at)}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}

function ApprovalFilterTabs({
  value,
  completedLabel,
  onChange,
}: {
  value: DraftFilter;
  completedLabel: string;
  onChange: (next: DraftFilter) => void;
}) {
  return (
    <div className="inline-flex rounded-lg border border-slate-200 bg-slate-50 p-0.5">
      {(
        [
          { id: "actionable", label: "Actionable" },
          { id: "approved", label: "Approved" },
          { id: "completed", label: completedLabel },
          { id: "all", label: "All" },
        ] as const
      ).map((tab) => (
        <button
          key={tab.id}
          type="button"
          onClick={() => onChange(tab.id)}
          className={`px-3 py-1 rounded-md text-xs font-medium transition-colors ${
            value === tab.id
              ? "bg-white text-navy-900 shadow-sm"
              : "text-slate-600 hover:text-navy-900"
          }`}
        >
          {tab.label}
        </button>
      ))}
    </div>
  );
}

function StatusPill({ status }: { status: ApprovalItem["status"] }) {
  const styles: Record<ApprovalItem["status"], string> = {
    pending_approval: "bg-amber-50 text-amber-800 border-amber-200",
    approved: "bg-blue-50 text-blue-800 border-blue-200",
    executed: "bg-emerald-50 text-emerald-800 border-emerald-200",
    rejected: "bg-slate-100 text-slate-600 border-slate-200",
    escalated: "bg-red-50 text-red-800 border-red-200",
    failed: "bg-red-100 text-red-900 border-red-300",
  };
  return (
    <span
      className={`inline-flex items-center px-2 py-0.5 rounded-md text-[11px] font-medium border ${
        styles[status] ?? "bg-slate-100 text-slate-700 border-slate-200"
      }`}
    >
      {status}
    </span>
  );
}
