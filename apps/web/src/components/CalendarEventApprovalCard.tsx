"use client";

import React from "react";
import {
  Calendar,
  CalendarCheck2,
  Check,
  CheckCircle2,
  ExternalLink,
  MapPin,
  Users,
  Video,
  XCircle,
} from "lucide-react";
import { formatDateTime } from "@/lib/format";
import type { ApprovalItem } from "@/lib/types";

interface CalendarEventApprovalCardProps {
  item: ApprovalItem;
  busy: boolean;
  rejecting: boolean;
  rejectReason: string;
  onApproveAndCreate: () => void;
  onApproveOnly: () => void;
  onStartReject: () => void;
  onCancelReject: () => void;
  onRejectReasonChange: (value: string) => void;
  onConfirmReject: () => void;
}

export function CalendarEventApprovalCard({
  item,
  busy,
  rejecting,
  rejectReason,
  onApproveAndCreate,
  onApproveOnly,
  onStartReject,
  onCancelReject,
  onRejectReasonChange,
  onConfirmReject,
}: CalendarEventApprovalCardProps) {
  const ev = item.staged_event;
  const isEditable =
    item.status === "pending_approval" || item.status === "approved";

  const summary = ev?.summary || item.subject || "Staged Calendar Event";
  const attendeesList =
    ev?.attendees && ev.attendees.length > 0
      ? ev.attendees
      : item.recipient_email
      ? item.recipient_email
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean)
      : [];

  return (
    <div className="rounded-xl border border-slate-300 bg-white p-4 sm:p-5 shadow-sm space-y-3.5">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-navy-900">
            <Calendar className="h-4 w-4 text-navy-800" />
            <span>Staged Calendar Invite</span>
          </span>
          <span className="inline-flex items-center px-2 py-0.5 rounded-md text-[11px] font-semibold bg-slate-100 text-navy-800 border border-slate-200">
            {item.sensitivity_level}
          </span>
          <span className="rounded-md bg-slate-100 border border-slate-200 px-2 py-0.5 text-[11px] font-mono text-slate-700">
            #{item.id} • {item.status}
          </span>
          {ev?.add_google_meet && (
            <span className="inline-flex items-center gap-1 rounded-md bg-blue-50 border border-blue-200 px-2 py-0.5 text-[11px] font-medium text-blue-800">
              <Video className="h-3 w-3" />
              <span>Google Meet</span>
            </span>
          )}
        </div>

        <span className="text-xs text-slate-400">
          Created {formatDateTime(item.created_at)}
        </span>
      </div>

      <div className="space-y-2">
        <h3 className="text-sm font-semibold text-navy-900">{summary}</h3>

        {ev ? (
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-xs text-slate-700 bg-slate-50 border border-slate-200 rounded-lg p-3">
            <div>
              <span className="font-semibold text-slate-900">Start: </span>
              <span>{formatDateTime(ev.start_time)}</span>
            </div>
            <div>
              <span className="font-semibold text-slate-900">End: </span>
              <span>{formatDateTime(ev.end_time)}</span>
            </div>
            <div>
              <span className="font-semibold text-slate-900">Timezone: </span>
              <span className="font-mono text-[11px]">{ev.timezone}</span>
            </div>
            <div>
              <span className="font-semibold text-slate-900">
                Clash Check:{" "}
              </span>
              <span className="text-emerald-700 font-medium">
                Verified free ({formatDateTime(ev.freebusy_checked_at)})
              </span>
            </div>
            {ev.location && (
              <div className="sm:col-span-2 flex items-center gap-1.5">
                <MapPin className="h-3.5 w-3.5 text-slate-500 shrink-0" />
                <span>{ev.location}</span>
              </div>
            )}
            {attendeesList.length > 0 && (
              <div className="sm:col-span-2 flex items-start gap-1.5">
                <Users className="h-3.5 w-3.5 text-slate-500 shrink-0 mt-0.5" />
                <span>{attendeesList.join(", ")}</span>
              </div>
            )}
            {ev.description && (
              <div className="sm:col-span-2 text-slate-600 pt-1 border-t border-slate-200/80 whitespace-pre-wrap">
                {ev.description}
              </div>
            )}
          </div>
        ) : (
          <div className="text-xs text-slate-600 bg-slate-50 border border-slate-200 rounded-lg p-3 space-y-1">
            {attendeesList.length > 0 && (
              <p>
                <strong>Attendees:</strong> {attendeesList.join(", ")}
              </p>
            )}
            {item.draft_body && (
              <p className="whitespace-pre-wrap">{item.draft_body}</p>
            )}
          </div>
        )}
      </div>

      {item.status === "executed" && (
        <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-3.5 py-2.5 space-y-1.5">
          <div className="flex items-center gap-1.5 text-xs font-semibold text-emerald-900">
            <CheckCircle2 className="h-4 w-4 text-emerald-600" />
            <span>Approved &amp; Created in Google Calendar</span>
            {ev?.google_event_id && (
              <span className="font-mono text-[11px] text-emerald-800 ml-1">
                (ID: {ev.google_event_id})
              </span>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-3 text-xs">
            {ev?.html_link && (
              <a
                href={ev.html_link}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1 font-medium text-navy-900 hover:underline"
              >
                <ExternalLink className="h-3.5 w-3.5" />
                <span>Open in Google Calendar</span>
              </a>
            )}
            {ev?.meet_link && (
              <a
                href={ev.meet_link}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1 font-medium text-blue-800 hover:underline"
              >
                <Video className="h-3.5 w-3.5" />
                <span>Join Google Meet</span>
              </a>
            )}
          </div>
        </div>
      )}

      {item.status === "rejected" && (
        <div className="text-xs text-slate-600 bg-slate-100 rounded-lg px-3 py-2">
          Rejected{item.rejection_reason ? `: ${item.rejection_reason}` : "."}
        </div>
      )}

      {isEditable && (
        <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={busy}
              onClick={onApproveAndCreate}
              className="inline-flex items-center gap-1.5 rounded-lg bg-navy-900 hover:bg-navy-800 text-white px-3.5 py-2 text-xs font-medium shadow-sm transition-colors disabled:opacity-50"
            >
              <CalendarCheck2 className="h-3.5 w-3.5 text-crimson-600" />
              <span>
                {item.status === "approved"
                  ? "Create Approved Event"
                  : "Approve & Create Event"}
              </span>
            </button>

            {item.status !== "approved" && (
              <button
                type="button"
                disabled={busy}
                onClick={onApproveOnly}
                className="inline-flex items-center gap-1.5 rounded-lg border border-navy-800 bg-white hover:bg-slate-50 text-navy-900 px-3 py-2 text-xs font-medium transition-colors disabled:opacity-50"
              >
                <Check className="h-3.5 w-3.5" />
                <span>Approve Only</span>
              </button>
            )}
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
