"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  Bot,
  Check,
  CheckCircle2,
  Mail,
  MessageSquarePlus,
  Send,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  User,
  Wrench,
  XCircle,
} from "lucide-react";
import { ApiError, api } from "@/lib/api";
import { useAuth } from "@/lib/auth-context";
import { useChatSession } from "@/lib/chat-session-context";
import { formatDateTime } from "@/lib/format";
import { CalendarEventApprovalCard } from "@/components/CalendarEventApprovalCard";
import { FormattedMessage } from "@/components/FormattedMessage";
import type { ApprovalItem, ChatMessage } from "@/lib/types";

interface StreamStep {
  id: string;
  label: string;
  done: boolean;
}

interface DraftEditState {
  subject: string;
  draft_body: string;
}

const QUICK_PROMPTS = [
  "List top 5 today's emails",
  "What's on my calendar today?",
  "Give me today's daily brief",
  "Show my reply template",
];

export default function AssistantChatPage() {
  const { user, health } = useAuth();
  const {
    activeSessionId,
    setActiveSessionId,
    startNewChat,
    refreshSessions,
  } = useChatSession();
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [approvals, setApprovals] = useState<Record<number, ApprovalItem>>({});
  const [edits, setEdits] = useState<Record<number, DraftEditState>>({});
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(true);
  const [sending, setSending] = useState(false);
  const [streamSteps, setStreamSteps] = useState<StreamStep[]>([]);
  const [busyApprovalId, setBusyApprovalId] = useState<number | null>(null);
  const [rejectingId, setRejectingId] = useState<number | null>(null);
  const [rejectReason, setRejectReason] = useState("");
  const [banner, setBanner] = useState<{
    type: "success" | "error";
    text: string;
  } | null>(null);

  const bottomRef = useRef<HTMLDivElement | null>(null);

  const syncApprovalsIntoState = useCallback(
    (incoming: Record<string, ApprovalItem> | Record<number, ApprovalItem>) => {
      const normalized: Record<number, ApprovalItem> = {};
      for (const [k, item] of Object.entries(incoming)) {
        const numId = Number(k);
        if (!Number.isNaN(numId) && item) {
          normalized[numId] = item;
        }
      }
      setApprovals((prev) => ({ ...prev, ...normalized }));
      setEdits((prev) => {
        const next = { ...prev };
        for (const item of Object.values(normalized)) {
          if (!next[item.id]) {
            next[item.id] = {
              subject: item.subject ?? "",
              draft_body: item.draft_body ?? "",
            };
          }
        }
        return next;
      });
    },
    []
  );

  const loadHistory = useCallback(async () => {
    setLoading(true);
    try {
      const data = await api.getChatHistory(50, activeSessionId);
      setMessages(data.messages);
      syncApprovalsIntoState(data.approvals);
      if (!activeSessionId && data.session_id) {
        setActiveSessionId(data.session_id);
      }
    } catch (err) {
      setBanner({
        type: "error",
        text: err instanceof ApiError ? err.detail : "Failed to load chat history.",
      });
    } finally {
      setLoading(false);
    }
  }, [activeSessionId, setActiveSessionId, syncApprovalsIntoState]);

  useEffect(() => {
    if (user) {
      void loadHistory();
    }
  }, [user, loadHistory]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages.length, sending]);

  async function submitPrompt(promptText: string) {
    const trimmed = promptText.trim();
    if (!trimmed || sending) return;

    setSending(true);
    setStreamSteps([{ id: "init", label: "Understanding your request...", done: false }]);
    setBanner(null);
    setInput("");
    try {
      const res = await api.streamChatMessage(
        trimmed,
        (evt) => {
          if (evt.type === "status" && evt.label) {
            setStreamSteps((prev) => {
              const marked = prev.map((s) => ({ ...s, done: true }));
              return [
                ...marked.filter((s) => s.id !== `status-${evt.step}`),
                { id: `status-${evt.step ?? Date.now()}`, label: evt.label!, done: false },
              ];
            });
          } else if (evt.type === "tool_start" && evt.label) {
            setStreamSteps((prev) => [
              ...prev.map((s) => ({ ...s, done: true })),
              {
                id: `tool-${evt.tool}-${prev.length}`,
                label: evt.label!,
                done: false,
              },
            ]);
          } else if (evt.type === "tool_done" && evt.label) {
            setStreamSteps((prev) => {
              if (prev.length === 0) return prev;
              const next = [...prev];
              next[next.length - 1] = {
                ...next[next.length - 1],
                label: evt.label!,
                done: true,
              };
              return next;
            });
          }
        },
        activeSessionId
      );
      if (res.session_id && res.session_id !== activeSessionId) {
        setActiveSessionId(res.session_id);
      }
      setMessages((prev) => [...prev, res.user_message, res.assistant_message]);
      if (res.approval_item) {
        syncApprovalsIntoState({ [res.approval_item.id]: res.approval_item });
      }
      void refreshSessions();
    } catch (err) {
      setInput(trimmed);
      setBanner({
        type: "error",
        text: err instanceof ApiError ? err.detail : "Assistant request failed.",
      });
    } finally {
      setSending(false);
      setStreamSteps([]);
    }
  }

  async function handleNextChat() {
    setBanner(null);
    try {
      await startNewChat();
      setMessages([]);
    } catch (err) {
      setBanner({
        type: "error",
        text: err instanceof ApiError ? err.detail : "Failed to start next chat.",
      });
    }
  }

  async function handleApproveAndSend(item: ApprovalItem) {
    setBusyApprovalId(item.id);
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
        const approved = await api.approveItem(
          item.id,
          !isCalendar && edit
            ? { subject: edit.subject, draft_body: edit.draft_body }
            : {}
        );
        syncApprovalsIntoState({ [approved.id]: approved });
      }

      const executed = await api.executeApproval(item.id);
      syncApprovalsIntoState({ [executed.id]: executed });
      setBanner({
        type: "success",
        text: isCalendar
          ? `Approved & created Google Calendar event "${executed.staged_event?.summary ?? executed.subject ?? `#${executed.id}`}".`
          : `Approved & sent email to ${executed.recipient_email ?? "recipient"}.`,
      });
    } catch (err) {
      setBanner({
        type: "error",
        text: err instanceof ApiError ? err.detail : "Failed to approve and execute.",
      });
    } finally {
      setBusyApprovalId(null);
    }
  }

  async function handleApproveOnly(item: ApprovalItem) {
    setBusyApprovalId(item.id);
    setBanner(null);
    try {
      const isCalendar = item.action_type === "calendar_create_event";
      const edit = edits[item.id];
      const saved = await api.approveItem(
        item.id,
        !isCalendar && edit
          ? { subject: edit.subject, draft_body: edit.draft_body }
          : {}
      );
      syncApprovalsIntoState({ [saved.id]: saved });
      setBanner({
        type: "success",
        text: isCalendar
          ? `Calendar invite #${saved.id} approved and ready to create.`
          : `Draft #${saved.id} approved and staged for sending.`,
      });
    } catch (err) {
      setBanner({
        type: "error",
        text: err instanceof ApiError ? err.detail : "Failed to approve item.",
      });
    } finally {
      setBusyApprovalId(null);
    }
  }

  async function handleReject(itemId: number) {
    setBusyApprovalId(itemId);
    setBanner(null);
    try {
      const rejected = await api.rejectItem(itemId, {
        rejection_reason: rejectReason.trim() || "Rejected from DeskSide Chat",
      });
      syncApprovalsIntoState({ [rejected.id]: rejected });
      setRejectingId(null);
      setRejectReason("");
      setBanner({
        type: "success",
        text: `Draft #${itemId} rejected and logged.`,
      });
    } catch (err) {
      setBanner({
        type: "error",
        text: err instanceof ApiError ? err.detail : "Failed to reject draft.",
      });
    } finally {
      setBusyApprovalId(null);
    }
  }

  function updateEdit(id: number, field: keyof DraftEditState, value: string) {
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
    <div className="flex flex-col h-[calc(100vh-7rem)] min-h-[540px] space-y-4">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 shrink-0">
        <div>
          <h1 className="text-2xl font-semibold text-navy-900 tracking-tight">
            DeskSide Chat
          </h1>
          <p className="text-sm text-slate-600 mt-0.5">
            Ask in plain English to help you draft emails, events and much more. Review and edit before sending.
          </p>
        </div>

        <div className="flex items-center gap-2">
          <Link
            href="/inbox"
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 px-3 py-2 text-xs font-medium text-slate-700 transition-colors"
          >
            <Mail className="h-3.5 w-3.5 text-navy-800" />
            <span>Open Approval Inbox</span>
          </Link>
          <button
            type="button"
            onClick={() => void handleNextChat()}
            disabled={sending}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 px-3 py-2 text-xs font-medium text-slate-700 transition-colors disabled:opacity-50"
          >
            <MessageSquarePlus className="h-3.5 w-3.5 text-navy-800" />
            <span>Next Chat</span>
          </button>
        </div>
      </div>

      {health?.last_error && (
        <div className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900 flex items-start gap-2.5 shrink-0">
          <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5 text-amber-700" />
          <div>
            <p className="font-medium">Background Gmail sync error</p>
            <p className="text-xs mt-0.5 text-amber-800">{health.last_error}</p>
          </div>
        </div>
      )}

      {banner && (
        <div
          className={`rounded-xl border px-4 py-3 text-sm flex items-center justify-between gap-3 shrink-0 ${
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

      {/* Main Chat Container */}
      <div className="flex-1 bg-white rounded-2xl border border-slate-200 shadow-sm flex flex-col min-h-0 overflow-hidden">
        <div className="flex-1 overflow-y-auto p-5 space-y-5">
          {loading ? (
            <div className="py-16 text-center text-sm text-slate-500">
              Loading conversation...
            </div>
          ) : messages.length === 0 ? (
            <div className="max-w-xl mx-auto py-12 text-center space-y-4">
              <div className="inline-flex h-12 w-12 items-center justify-center rounded-2xl bg-navy-900 text-white shadow-sm">
                <Sparkles className="h-5 w-5 text-crimson-600" />
              </div>
              <div className="space-y-1.5">
                <h2 className="text-base font-semibold text-navy-900">
                  How can I help with your inbox today?
                </h2>
                <p className="text-xs text-slate-600 leading-relaxed">
                  Try querying today&apos;s emails or asking me to prepare a
                  reply using your configured salutation and signature template.
                </p>
              </div>
              <div className="flex flex-wrap items-center justify-center gap-2 pt-2">
                {QUICK_PROMPTS.map((q) => (
                  <button
                    key={q}
                    type="button"
                    disabled={sending}
                    onClick={() => void submitPrompt(q)}
                    className="rounded-full border border-slate-200 bg-slate-50 hover:bg-slate-100 px-3.5 py-1.5 text-xs font-medium text-navy-900 transition-colors"
                  >
                    {q}
                  </button>
                ))}
              </div>
            </div>
          ) : (
            messages.map((msg) => {
              const linkedApproval =
                msg.approval_id !== null ? approvals[msg.approval_id] : undefined;
              const isUser = msg.role === "user";

              return (
                <div
                  key={msg.id}
                  className={`flex gap-3 ${isUser ? "justify-end" : "justify-start"}`}
                >
                  {!isUser && (
                    <div className="h-8 w-8 rounded-lg bg-navy-900 text-white flex items-center justify-center shrink-0 mt-0.5">
                      <Bot className="h-4 w-4 text-crimson-600" />
                    </div>
                  )}

                  <div
                    className={`max-w-3xl space-y-3 ${
                      isUser ? "items-end flex flex-col" : "flex-1"
                    }`}
                  >
                    <div
                      className={`rounded-2xl px-4 py-3 text-sm leading-relaxed ${
                        isUser
                          ? "bg-navy-900 text-white rounded-tr-sm whitespace-pre-wrap"
                          : "bg-slate-50 border border-slate-200 text-slate-800 rounded-tl-sm"
                      }`}
                    >
                      {isUser ? (
                        msg.content
                      ) : (
                        <FormattedMessage content={msg.content} />
                      )}
                    </div>

                    {!isUser && msg.tool_calls && msg.tool_calls.length > 0 && (
                      <div className="flex flex-wrap items-center gap-1.5">
                        {msg.tool_calls.map((tc, idx) => (
                          <span
                            key={`${msg.id}-tool-${idx}`}
                            className="inline-flex items-center gap-1 rounded-md bg-slate-100 border border-slate-200 px-2 py-0.5 text-[11px] font-mono text-slate-600"
                          >
                            <Wrench className="h-3 w-3 text-navy-700" />
                            <span>{tc.name}</span>
                          </span>
                        ))}
                      </div>
                    )}

                    {/* Inline Approval / Escalation Card */}
                    {!isUser && linkedApproval && (
                      <InlineApprovalCard
                        item={linkedApproval}
                        edit={edits[linkedApproval.id]}
                        busy={busyApprovalId === linkedApproval.id}
                        rejecting={rejectingId === linkedApproval.id}
                        rejectReason={rejectReason}
                        onEditChange={(field, val) =>
                          updateEdit(linkedApproval.id, field, val)
                        }
                        onApproveAndSend={() =>
                          void handleApproveAndSend(linkedApproval)
                        }
                        onApproveOnly={() =>
                          void handleApproveOnly(linkedApproval)
                        }
                        onStartReject={() => {
                          setRejectingId(linkedApproval.id);
                          setRejectReason("");
                        }}
                        onCancelReject={() => {
                          setRejectingId(null);
                          setRejectReason("");
                        }}
                        onRejectReasonChange={setRejectReason}
                        onConfirmReject={() =>
                          void handleReject(linkedApproval.id)
                        }
                      />
                    )}

                    <span className="text-[11px] text-slate-400">
                      {formatDateTime(msg.created_at)}
                    </span>
                  </div>

                  {isUser && (
                    <div className="h-8 w-8 rounded-lg bg-slate-200 text-slate-700 flex items-center justify-center shrink-0 mt-0.5">
                      <User className="h-4 w-4" />
                    </div>
                  )}
                </div>
              );
            })
          )}

          {sending && (
            <div className="flex gap-3 justify-start">
              <div className="h-8 w-8 rounded-lg bg-navy-900 text-white flex items-center justify-center shrink-0">
                <Bot className="h-4 w-4 text-crimson-600 animate-pulse" />
              </div>
              <div className="rounded-2xl rounded-tl-sm bg-slate-50 border border-slate-200 px-4 py-3 text-xs text-slate-700 space-y-2 min-w-[260px]">
                {streamSteps.map((step) => (
                  <div key={step.id} className="flex items-center gap-2">
                    {step.done ? (
                      <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600 shrink-0" />
                    ) : (
                      <span className="h-3.5 w-3.5 rounded-full border-2 border-navy-800 border-t-transparent animate-spin shrink-0" />
                    )}
                    <span
                      className={
                        step.done
                          ? "text-slate-500"
                          : "font-medium text-navy-900"
                      }
                    >
                      {step.label}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}
          <div ref={bottomRef} />
        </div>

        {/* Input Form */}
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void submitPrompt(input);
          }}
          className="border-t border-slate-200 bg-slate-50/80 p-4 space-y-2.5 shrink-0"
        >
          {messages.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5">
              {QUICK_PROMPTS.map((q) => (
                <button
                  key={q}
                  type="button"
                  disabled={sending}
                  onClick={() => void submitPrompt(q)}
                  className="rounded-full border border-slate-200 bg-white hover:bg-slate-100 px-2.5 py-1 text-[11px] font-medium text-slate-700 transition-colors disabled:opacity-50"
                >
                  {q}
                </button>
              ))}
            </div>
          )}

          <div className="flex items-end gap-2.5">
            <textarea
              rows={2}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  void submitPrompt(input);
                }
              }}
              placeholder={
                user?.google_connected
                  ? 'Ask e.g. "list top 5 today\'s emails" or "reply to #1 that this is scheduled for tomorrow"...'
                  : "Connect Gmail in Rules & Settings to query your inbox..."
              }
              disabled={sending}
              className="flex-1 resize-none rounded-xl border border-slate-300 bg-white px-3.5 py-2.5 text-sm text-slate-900 placeholder:text-slate-400 focus:outline-none focus:ring-2 focus:ring-navy-800 disabled:bg-slate-100"
            />
            <button
              type="submit"
              disabled={sending || !input.trim()}
              className="inline-flex items-center gap-1.5 rounded-xl bg-navy-900 hover:bg-navy-800 text-white px-4 py-2.5 text-sm font-medium shadow-sm transition-colors disabled:opacity-50 h-[42px]"
            >
              <Send className="h-4 w-4 text-crimson-600" />
              <span>Send</span>
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

function InlineApprovalCard({
  item,
  edit,
  busy,
  rejecting,
  rejectReason,
  onEditChange,
  onApproveAndSend,
  onApproveOnly,
  onStartReject,
  onCancelReject,
  onRejectReasonChange,
  onConfirmReject,
}: {
  item: ApprovalItem;
  edit?: DraftEditState;
  busy: boolean;
  rejecting: boolean;
  rejectReason: string;
  onEditChange: (field: keyof DraftEditState, value: string) => void;
  onApproveAndSend: () => void;
  onApproveOnly: () => void;
  onStartReject: () => void;
  onCancelReject: () => void;
  onRejectReasonChange: (val: string) => void;
  onConfirmReject: () => void;
}) {
  const isEscalated =
    item.action_type === "gmail_escalated_review" ||
    item.status === "escalated" ||
    item.sensitivity_level === "SENSITIVE";

  if (item.action_type === "calendar_create_event" && !isEscalated) {
    return (
      <CalendarEventApprovalCard
        item={item}
        busy={busy}
        rejecting={rejecting}
        rejectReason={rejectReason}
        onApproveAndCreate={onApproveAndSend}
        onApproveOnly={onApproveOnly}
        onStartReject={onStartReject}
        onCancelReject={onCancelReject}
        onRejectReasonChange={onRejectReasonChange}
        onConfirmReject={onConfirmReject}
      />
    );
  }

  const isEditable =
    !isEscalated &&
    (item.status === "pending_approval" || item.status === "approved");

  const subjectVal = edit?.subject ?? item.subject ?? "";
  const bodyVal = edit?.draft_body ?? item.draft_body ?? "";

  if (isEscalated) {
    return (
      <div className="rounded-xl border border-red-200 bg-red-50/70 p-4 space-y-2">
        <div className="flex items-center justify-between gap-2">
          <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-red-900">
            <ShieldAlert className="h-4 w-4 text-crimson-600" />
            Human Checkpoint Escalated (SENSITIVE)
          </span>
          <span className="text-[11px] font-mono text-red-800 uppercase">
            #{item.id} • {item.status}
          </span>
        </div>
        <p className="text-xs text-red-900">
          <strong>Subject:</strong> {item.subject ?? "(No Subject)"}
        </p>
        {item.escalation_note && (
          <p className="text-xs text-red-800">{item.escalation_note}</p>
        )}
        <Link
          href="/inbox"
          className="inline-flex items-center gap-1 text-xs font-medium text-crimson-700 underline"
        >
          Review in Approval Inbox →
        </Link>
      </div>
    );
  }

  return (
    <div className="rounded-xl border border-slate-300 bg-white p-4 shadow-sm space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-2.5">
        <div className="flex items-center gap-2">
          <span className="inline-flex items-center gap-1 text-xs font-semibold text-navy-900">
            <ShieldCheck className="h-4 w-4 text-emerald-600" />
            Staged Gmail Draft Preview
          </span>
          <span className="rounded-md bg-slate-100 border border-slate-200 px-2 py-0.5 text-[11px] font-mono text-slate-700">
            #{item.id} • {item.status}
          </span>
        </div>
        <span className="text-xs text-slate-600">
          To: <strong className="text-slate-900">{item.recipient_email}</strong>
        </span>
      </div>

      <div className="space-y-2.5">
        <div>
          <label className="block text-[11px] font-semibold uppercase tracking-wider text-slate-500 mb-1">
            Subject
          </label>
          <input
            type="text"
            value={subjectVal}
            disabled={!isEditable || busy}
            onChange={(e) => onEditChange("subject", e.target.value)}
            className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-xs text-slate-900 focus:outline-none focus:ring-2 focus:ring-navy-800 disabled:bg-slate-50"
          />
        </div>

        <div>
          <label className="block text-[11px] font-semibold uppercase tracking-wider text-slate-500 mb-1">
            Final Email (Template with Salutation &amp; Signature)
          </label>
          <textarea
            rows={6}
            value={bodyVal}
            disabled={!isEditable || busy}
            onChange={(e) => onEditChange("draft_body", e.target.value)}
            className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs text-slate-900 leading-relaxed focus:outline-none focus:ring-2 focus:ring-navy-800 disabled:bg-slate-50"
          />
        </div>
      </div>

      {item.status === "executed" && (
        <div className="inline-flex items-center gap-1.5 text-xs font-medium text-emerald-800 bg-emerald-50 border border-emerald-200 rounded-lg px-3 py-1.5">
          <CheckCircle2 className="h-4 w-4 text-emerald-600" />
          <span>Approved and sent via Gmail.</span>
        </div>
      )}

      {item.status === "rejected" && (
        <div className="text-xs text-slate-600 bg-slate-100 rounded-lg px-3 py-1.5">
          Rejected{item.rejection_reason ? `: ${item.rejection_reason}` : "."}
        </div>
      )}

      {isEditable && (
        <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={busy}
              onClick={onApproveAndSend}
              className="inline-flex items-center gap-1.5 rounded-lg bg-navy-900 hover:bg-navy-800 text-white px-3.5 py-2 text-xs font-medium shadow-sm transition-colors disabled:opacity-50"
            >
              <Send className="h-3.5 w-3.5 text-crimson-600" />
              <span>Approve &amp; Send</span>
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={onApproveOnly}
              className="inline-flex items-center gap-1.5 rounded-lg border border-navy-800 bg-white hover:bg-slate-50 text-navy-900 px-3 py-2 text-xs font-medium transition-colors disabled:opacity-50"
            >
              <Check className="h-3.5 w-3.5" />
              <span>{item.status === "approved" ? "Save Edits" : "Approve Only"}</span>
            </button>
          </div>

          {rejecting ? (
            <div className="flex items-center gap-2">
              <input
                type="text"
                value={rejectReason}
                onChange={(e) => onRejectReasonChange(e.target.value)}
                placeholder="Reason..."
                className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs w-44"
              />
              <button
                type="button"
                disabled={busy}
                onClick={onConfirmReject}
                className="rounded-lg bg-crimson-600 text-white px-2.5 py-1.5 text-xs font-medium"
              >
                Confirm
              </button>
              <button
                type="button"
                onClick={onCancelReject}
                className="rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs text-slate-600"
              >
                Cancel
              </button>
            </div>
          ) : (
            <button
              type="button"
              disabled={busy}
              onClick={onStartReject}
              className="inline-flex items-center gap-1 rounded-lg border border-red-200 bg-white hover:bg-red-50 text-crimson-700 px-3 py-2 text-xs font-medium transition-colors disabled:opacity-50"
            >
              <XCircle className="h-3.5 w-3.5" />
              <span>Reject</span>
            </button>
          )}
        </div>
      )}
    </div>
  );
}
