"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  Calendar,
  CalendarPlus,
  CheckCircle2,
  Clock,
  ExternalLink,
  MapPin,
  NotebookPen,
  RefreshCw,
  SearchCheck,
  Users,
  Video,
} from "lucide-react";
import { CalendarReconnectBanner } from "@/components/CalendarReconnectBanner";
import { ApiError, api } from "@/lib/api";
import { useAuth } from "@/lib/auth-context";
import { formatDateTime } from "@/lib/format";
import type {
  AvailabilityCheckResult,
  CalendarClashDetail,
  CalendarEventItem,
  MeetingPrepNote,
  PrepNoteStatus,
  StagedCalendarEvent,
  SuggestedSlot,
} from "@/lib/types";

function toLocalDateTimeInput(date: Date): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(
    date.getDate()
  )}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function defaultStartEnd(): { start: string; end: string } {
  const now = new Date();
  now.setMinutes(now.getMinutes() + (30 - (now.getMinutes() % 30)), 0, 0);
  const end = new Date(now.getTime() + 30 * 60 * 1000);
  return {
    start: toLocalDateTimeInput(now),
    end: toLocalDateTimeInput(end),
  };
}

export default function CalendarPage() {
  const { user } = useAuth();
  const [events, setEvents] = useState<CalendarEventItem[]>([]);
  const [stagedEvents, setStagedEvents] = useState<StagedCalendarEvent[]>([]);
  const [prepNotes, setPrepNotes] = useState<MeetingPrepNote[]>([]);
  const [daysAhead, setDaysAhead] = useState<number>(7);
  const [noteFilter, setNoteFilter] = useState<PrepNoteStatus | "all">("active");
  const [loading, setLoading] = useState(true);
  const [scopeError, setScopeError] = useState<string | null>(null);
  const [banner, setBanner] = useState<{
    type: "success" | "error";
    text: string;
  } | null>(null);

  // Stage & Free/Busy form state
  const defaults = defaultStartEnd();
  const [summary, setSummary] = useState("");
  const [startLocal, setStartLocal] = useState(defaults.start);
  const [endLocal, setEndLocal] = useState(defaults.end);
  const [timezone, setTimezone] = useState("Asia/Kolkata");
  const [attendeesInput, setAttendeesInput] = useState("");
  const [location, setLocation] = useState("");
  const [description, setDescription] = useState("");
  const [addGoogleMeet, setAddGoogleMeet] = useState(true);
  const [checkingFreeBusy, setCheckingFreeBusy] = useState(false);
  const [staging, setStaging] = useState(false);
  const [availability, setAvailability] =
    useState<AvailabilityCheckResult | null>(null);
  const [clashDetail, setClashDetail] = useState<CalendarClashDetail | null>(
    null
  );

  // Prep note form state
  const [noteSummary, setNoteSummary] = useState("");
  const [noteEventId, setNoteEventId] = useState<string>("");
  const [noteEventStart, setNoteEventStart] = useState<string>("");
  const [noteReminderAt, setNoteReminderAt] = useState<string>("");
  const [noteText, setNoteText] = useState("");
  const [savingNote, setSavingNote] = useState(false);

  const loadCalendarData = useCallback(async () => {
    setLoading(true);
    setScopeError(null);
    try {
      const [rulesRes, stagedRes, notesRes] = await Promise.allSettled([
        api.getRules(),
        api.getStagedCalendarEvents(20, 0),
        api.getPrepNotes(noteFilter === "all" ? undefined : noteFilter, 50, 0),
      ]);

      if (rulesRes.status === "fulfilled" && rulesRes.value.timezone) {
        setTimezone(rulesRes.value.timezone);
      }
      if (stagedRes.status === "fulfilled") {
        setStagedEvents(stagedRes.value);
      }
      if (notesRes.status === "fulfilled") {
        setPrepNotes(notesRes.value);
      }

      if (user?.calendar_connected) {
        try {
          const evs = await api.getCalendarEvents({ days_ahead: daysAhead });
          setEvents(evs);
        } catch (err) {
          if (
            err instanceof ApiError &&
            err.status === 403 &&
            err.code === "calendar_scope_missing"
          ) {
            setScopeError(err.detail);
          } else {
            setBanner({
              type: "error",
              text:
                err instanceof ApiError
                  ? err.detail
                  : "Failed to load Google Calendar events.",
            });
          }
        }
      } else {
        setEvents([]);
      }
    } finally {
      setLoading(false);
    }
  }, [daysAhead, noteFilter, user?.calendar_connected]);

  useEffect(() => {
    if (user) {
      void loadCalendarData();
    }
  }, [user, loadCalendarData]);

  function applySuggestedSlot(slot: SuggestedSlot) {
    setStartLocal(toLocalDateTimeInput(new Date(slot.start_time)));
    setEndLocal(toLocalDateTimeInput(new Date(slot.end_time)));
    setClashDetail(null);
    setAvailability(null);
  }

  async function handleCheckAvailability() {
    if (!startLocal || !endLocal) {
      setBanner({
        type: "error",
        text: "Please select both start and end times.",
      });
      return;
    }
    setCheckingFreeBusy(true);
    setBanner(null);
    setClashDetail(null);
    try {
      const result = await api.checkCalendarFreeBusy({
        start_time: new Date(startLocal).toISOString(),
        end_time: new Date(endLocal).toISOString(),
        calendar_id: "primary",
        timezone,
      });
      setAvailability(result);
    } catch (err) {
      if (
        err instanceof ApiError &&
        err.status === 403 &&
        err.code === "calendar_scope_missing"
      ) {
        setScopeError(err.detail);
      } else {
        setBanner({
          type: "error",
          text:
            err instanceof ApiError
              ? err.detail
              : "Failed to check calendar availability.",
        });
      }
    } finally {
      setCheckingFreeBusy(false);
    }
  }

  async function handleStageEvent(e: React.FormEvent) {
    e.preventDefault();
    if (!summary.trim() || !startLocal || !endLocal) {
      setBanner({
        type: "error",
        text: "Event summary, start time, and end time are required.",
      });
      return;
    }
    setStaging(true);
    setBanner(null);
    setClashDetail(null);
    try {
      const attendees = attendeesInput
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);

      const outcome = await api.stageCalendarEvent({
        summary: summary.trim(),
        start_time: new Date(startLocal).toISOString(),
        end_time: new Date(endLocal).toISOString(),
        timezone,
        calendar_id: "primary",
        description: description.trim() || null,
        location: location.trim() || null,
        attendees,
        add_google_meet: addGoogleMeet,
      });

      setSummary("");
      setLocation("");
      setDescription("");
      setAttendeesInput("");
      setAvailability(outcome.availability);
      await loadCalendarData();
      setBanner({
        type: "success",
        text: `Staged "${outcome.staged_event.summary}" as Approval #${outcome.approval_item.id}. Review & click Approve & Create Event in Approval Inbox.`,
      });
    } catch (err) {
      if (err instanceof ApiError && err.status === 409 && err.data) {
        const data = err.data as unknown as CalendarClashDetail;
        setClashDetail({
          detail:
            data.detail ||
            err.detail ||
            "Requested slot conflicts with your existing schedule.",
          conflicting_events: data.conflicting_events ?? [],
          busy_intervals: data.busy_intervals ?? [],
          suggested_slots: data.suggested_slots ?? [],
        });
      } else if (
        err instanceof ApiError &&
        err.status === 403 &&
        err.code === "calendar_scope_missing"
      ) {
        setScopeError(err.detail);
      } else {
        setBanner({
          type: "error",
          text:
            err instanceof ApiError
              ? err.detail
              : "Failed to stage calendar invite.",
        });
      }
    } finally {
      setStaging(false);
    }
  }

  async function handleCreatePrepNote(e: React.FormEvent) {
    e.preventDefault();
    if (!noteSummary.trim() || !noteText.trim()) {
      setBanner({
        type: "error",
        text: "Meeting title and prep notes are required.",
      });
      return;
    }
    setSavingNote(true);
    setBanner(null);
    try {
      await api.createPrepNote({
        google_event_id: noteEventId.trim() || null,
        event_summary: noteSummary.trim(),
        event_start: noteEventStart
          ? new Date(noteEventStart).toISOString()
          : null,
        prep_notes: noteText.trim(),
        reminder_at: noteReminderAt
          ? new Date(noteReminderAt).toISOString()
          : null,
      });
      setNoteSummary("");
      setNoteEventId("");
      setNoteEventStart("");
      setNoteReminderAt("");
      setNoteText("");
      await loadCalendarData();
      setBanner({
        type: "success",
        text: "Meeting prep note saved.",
      });
    } catch (err) {
      setBanner({
        type: "error",
        text:
          err instanceof ApiError
            ? err.detail
            : "Failed to save meeting prep note.",
      });
    } finally {
      setSavingNote(false);
    }
  }

  async function handleUpdateNoteStatus(
    noteId: number,
    status: PrepNoteStatus
  ) {
    try {
      await api.updatePrepNoteStatus(noteId, status);
      await loadCalendarData();
    } catch (err) {
      setBanner({
        type: "error",
        text:
          err instanceof ApiError
            ? err.detail
            : "Failed to update prep note status.",
      });
    }
  }

  function prefillPrepNoteFromEvent(ev: CalendarEventItem) {
    setNoteEventId(ev.id);
    setNoteSummary(ev.summary);
    setNoteEventStart(toLocalDateTimeInput(new Date(ev.start_time)));
  }

  const showReconnect = !user?.calendar_connected || scopeError !== null;

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold text-navy-900 tracking-tight">
            Google Calendar &amp; Prep Notes
          </h1>
          <p className="text-sm text-slate-600 mt-0.5">
            Inspect your schedule, verify clash-free free/busy availability,
            stage meeting invites for explicit approval, and track prep notes.
          </p>
        </div>

        <button
          type="button"
          onClick={() => void loadCalendarData()}
          disabled={loading}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 px-3.5 py-2 text-xs font-medium text-slate-700 transition-colors disabled:opacity-50 self-start sm:self-auto"
        >
          <RefreshCw
            className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`}
          />
          <span>Refresh Calendar</span>
        </button>
      </div>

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

      {showReconnect && <CalendarReconnectBanner reason={scopeError} />}

      {/* Agenda + Stage Invite Grid */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-6">
        {/* Upcoming Agenda */}
        <section className="xl:col-span-7 bg-white rounded-xl border border-slate-200 shadow-sm overflow-hidden">
          <div className="px-5 py-4 border-b border-slate-200 flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2.5">
              <Calendar className="h-5 w-5 text-navy-800" />
              <div>
                <h2 className="text-sm font-semibold text-navy-900">
                  Today &amp; Upcoming Agenda
                </h2>
                <p className="text-xs text-slate-600">
                  Live schedule from your primary Google Calendar.
                </p>
              </div>
            </div>

            <div className="inline-flex rounded-lg border border-slate-200 bg-slate-50 p-0.5">
              {[
                { days: 1, label: "Today" },
                { days: 7, label: "7 Days" },
                { days: 14, label: "14 Days" },
              ].map((opt) => (
                <button
                  key={opt.days}
                  type="button"
                  onClick={() => setDaysAhead(opt.days)}
                  className={`px-3 py-1 rounded-md text-xs font-medium transition-colors ${
                    daysAhead === opt.days
                      ? "bg-white text-navy-900 shadow-sm"
                      : "text-slate-600 hover:text-navy-900"
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          </div>

          {!user?.calendar_connected ? (
            <div className="px-5 py-10 text-center text-sm text-slate-500">
              Connect Google Calendar permissions above to view your agenda.
            </div>
          ) : loading && events.length === 0 ? (
            <div className="px-5 py-10 text-center text-sm text-slate-500">
              Loading calendar events...
            </div>
          ) : events.length === 0 ? (
            <div className="px-5 py-10 text-center text-sm text-slate-500">
              No scheduled events found in the next {daysAhead} day
              {daysAhead === 1 ? "" : "s"}.
            </div>
          ) : (
            <div className="divide-y divide-slate-200">
              {events.map((ev) => (
                <div
                  key={ev.id}
                  className="p-4 sm:px-5 hover:bg-slate-50/70 transition-colors flex flex-col sm:flex-row sm:items-start sm:justify-between gap-3"
                >
                  <div className="space-y-1.5 min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <h3 className="text-sm font-semibold text-navy-900">
                        {ev.summary}
                      </h3>
                      {ev.is_all_day && (
                        <span className="px-2 py-0.5 rounded bg-slate-100 border border-slate-200 text-[10px] font-medium text-slate-700">
                          All Day
                        </span>
                      )}
                      {ev.transparency === "transparent" && (
                        <span className="px-2 py-0.5 rounded bg-slate-100 text-[10px] font-medium text-slate-500">
                          Free / Transparent
                        </span>
                      )}
                    </div>

                    <div className="flex flex-wrap items-center gap-3 text-xs text-slate-600">
                      <span className="inline-flex items-center gap-1">
                        <Clock className="h-3.5 w-3.5 text-slate-400" />
                        {formatDateTime(ev.start_time)} –{" "}
                        {formatDateTime(ev.end_time)}
                      </span>
                      {ev.location && (
                        <span className="inline-flex items-center gap-1">
                          <MapPin className="h-3.5 w-3.5 text-slate-400" />
                          {ev.location}
                        </span>
                      )}
                      {ev.attendees.length > 0 && (
                        <span className="inline-flex items-center gap-1">
                          <Users className="h-3.5 w-3.5 text-slate-400" />
                          {ev.attendees.length} attendee
                          {ev.attendees.length === 1 ? "" : "s"}
                        </span>
                      )}
                    </div>

                    <div className="flex flex-wrap items-center gap-3 text-xs">
                      {ev.meet_link && (
                        <a
                          href={ev.meet_link}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="inline-flex items-center gap-1 text-blue-700 hover:underline font-medium"
                        >
                          <Video className="h-3.5 w-3.5" />
                          <span>Join Meet</span>
                        </a>
                      )}
                      {ev.html_link && (
                        <a
                          href={ev.html_link}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="inline-flex items-center gap-1 text-slate-600 hover:underline"
                        >
                          <ExternalLink className="h-3.5 w-3.5" />
                          <span>Open Event</span>
                        </a>
                      )}
                    </div>
                  </div>

                  <button
                    type="button"
                    onClick={() => prefillPrepNoteFromEvent(ev)}
                    className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 px-2.5 py-1.5 text-[11px] font-medium text-navy-900 shrink-0 self-start"
                  >
                    <NotebookPen className="h-3 w-3" />
                    <span>Add Prep Note</span>
                  </button>
                </div>
              ))}
            </div>
          )}
        </section>

        {/* Check Availability & Stage Invite */}
        <section className="xl:col-span-5 bg-white rounded-xl border border-slate-200 shadow-sm p-5 space-y-4">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <CalendarPlus className="h-5 w-5 text-navy-800" />
              <div>
                <h2 className="text-sm font-semibold text-navy-900">
                  Check Availability &amp; Stage Invite
                </h2>
                <p className="text-xs text-slate-600">
                  Always checks schedule &amp; free/busy first; requires your
                  approval before creating.
                </p>
              </div>
            </div>
          </div>

          <form onSubmit={handleStageEvent} className="space-y-3">
            <div>
              <label className="block text-[11px] font-semibold uppercase tracking-wider text-slate-500 mb-1">
                Meeting Title *
              </label>
              <input
                type="text"
                value={summary}
                onChange={(e) => setSummary(e.target.value)}
                placeholder="e.g. Board Sync with CFO"
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs focus:outline-none focus:ring-2 focus:ring-navy-800"
              />
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label className="block text-[11px] font-semibold uppercase tracking-wider text-slate-500 mb-1">
                  Start Time *
                </label>
                <input
                  type="datetime-local"
                  value={startLocal}
                  onChange={(e) => setStartLocal(e.target.value)}
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs focus:outline-none focus:ring-2 focus:ring-navy-800"
                />
              </div>
              <div>
                <label className="block text-[11px] font-semibold uppercase tracking-wider text-slate-500 mb-1">
                  End Time *
                </label>
                <input
                  type="datetime-local"
                  value={endLocal}
                  onChange={(e) => setEndLocal(e.target.value)}
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs focus:outline-none focus:ring-2 focus:ring-navy-800"
                />
              </div>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label className="block text-[11px] font-semibold uppercase tracking-wider text-slate-500 mb-1">
                  Attendees (comma-separated)
                </label>
                <input
                  type="text"
                  value={attendeesInput}
                  onChange={(e) => setAttendeesInput(e.target.value)}
                  placeholder="alice@acme.com, bob@acme.com"
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs focus:outline-none focus:ring-2 focus:ring-navy-800"
                />
              </div>
              <div>
                <label className="block text-[11px] font-semibold uppercase tracking-wider text-slate-500 mb-1">
                  Location
                </label>
                <input
                  type="text"
                  value={location}
                  onChange={(e) => setLocation(e.target.value)}
                  placeholder="Conference Room / Remote"
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs focus:outline-none focus:ring-2 focus:ring-navy-800"
                />
              </div>
            </div>

            <div>
              <label className="block text-[11px] font-semibold uppercase tracking-wider text-slate-500 mb-1">
                Agenda / Description
              </label>
              <textarea
                rows={2}
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                placeholder="Optional meeting agenda..."
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs focus:outline-none focus:ring-2 focus:ring-navy-800"
              />
            </div>

            <label className="flex items-center gap-2 text-xs text-slate-700 cursor-pointer">
              <input
                type="checkbox"
                checked={addGoogleMeet}
                onChange={(e) => setAddGoogleMeet(e.target.checked)}
                className="rounded border-slate-300 text-navy-900 focus:ring-navy-800"
              />
              <Video className="h-3.5 w-3.5 text-blue-700" />
              <span>Attach Google Meet video conferencing link</span>
            </label>

            <div className="flex flex-wrap items-center gap-2 pt-1">
              <button
                type="button"
                disabled={checkingFreeBusy || !user?.calendar_connected}
                onClick={() => void handleCheckAvailability()}
                className="inline-flex items-center gap-1.5 rounded-lg border border-navy-800 bg-white hover:bg-slate-50 text-navy-900 px-3.5 py-2 text-xs font-medium transition-colors disabled:opacity-50"
              >
                <SearchCheck className="h-3.5 w-3.5" />
                <span>
                  {checkingFreeBusy ? "Checking..." : "Check Free Slots"}
                </span>
              </button>

              <button
                type="submit"
                disabled={staging || !user?.calendar_connected}
                className="inline-flex items-center gap-1.5 rounded-lg bg-navy-900 hover:bg-navy-800 text-white px-4 py-2 text-xs font-medium shadow-sm transition-colors disabled:opacity-50"
              >
                <CalendarPlus className="h-3.5 w-3.5 text-crimson-600" />
                <span>{staging ? "Staging..." : "Stage Meeting Invite"}</span>
              </button>
            </div>
          </form>

          {/* Availability Result */}
          {availability && !clashDetail && (
            <div
              className={`rounded-lg border p-3.5 space-y-2 text-xs ${
                availability.is_free
                  ? "bg-emerald-50 border-emerald-200 text-emerald-900"
                  : "bg-amber-50 border-amber-200 text-amber-900"
              }`}
            >
              <div className="flex items-center gap-1.5 font-semibold">
                {availability.is_free ? (
                  <>
                    <CheckCircle2 className="h-4 w-4 text-emerald-600" />
                    <span>Slot is free and clash-free!</span>
                  </>
                ) : (
                  <>
                    <AlertTriangle className="h-4 w-4 text-amber-700" />
                    <span>Schedule conflict detected in this window</span>
                  </>
                )}
              </div>

              {!availability.is_free &&
                availability.conflicting_events.length > 0 && (
                  <ul className="space-y-1 pl-4 list-disc">
                    {availability.conflicting_events.map((c) => (
                      <li key={c.id}>
                        <strong>{c.summary}</strong> ({formatDateTime(c.start_time)}{" "}
                        – {formatDateTime(c.end_time)})
                      </li>
                    ))}
                  </ul>
                )}

              {!availability.is_free &&
                availability.suggested_slots.length > 0 && (
                  <div className="space-y-1.5 pt-1">
                    <p className="font-semibold">Suggested Free Slots:</p>
                    <div className="flex flex-wrap gap-1.5">
                      {availability.suggested_slots.map((slot, idx) => (
                        <button
                          key={idx}
                          type="button"
                          onClick={() => applySuggestedSlot(slot)}
                          className="rounded-md border border-amber-300 bg-white hover:bg-amber-100 px-2.5 py-1 text-[11px] font-medium text-navy-900"
                        >
                          {formatDateTime(slot.start_time)} –{" "}
                          {formatDateTime(slot.end_time)}
                        </button>
                      ))}
                    </div>
                  </div>
                )}
            </div>
          )}

          {/* 409 Clash Response */}
          {clashDetail && (
            <div className="rounded-lg border border-red-200 bg-red-50 p-3.5 space-y-2 text-xs text-red-900">
              <div className="flex items-center gap-1.5 font-semibold">
                <AlertTriangle className="h-4 w-4 text-crimson-600 shrink-0" />
                <span>Booking Blocked — Schedule Clash (409)</span>
              </div>
              <p>{clashDetail.detail}</p>

              {clashDetail.conflicting_events.length > 0 && (
                <ul className="space-y-1 pl-4 list-disc">
                  {clashDetail.conflicting_events.map((c) => (
                    <li key={c.id}>
                      <strong>{c.summary}</strong> ({formatDateTime(c.start_time)} –{" "}
                      {formatDateTime(c.end_time)})
                    </li>
                  ))}
                </ul>
              )}

              {clashDetail.suggested_slots.length > 0 && (
                <div className="space-y-1.5 pt-1">
                  <p className="font-semibold">
                    Click a free slot to apply it:
                  </p>
                  <div className="flex flex-wrap gap-1.5">
                    {clashDetail.suggested_slots.map((slot, idx) => (
                      <button
                        key={idx}
                        type="button"
                        onClick={() => applySuggestedSlot(slot)}
                        className="rounded-md border border-red-200 bg-white hover:bg-red-100 px-2.5 py-1 text-[11px] font-medium text-navy-900"
                      >
                        {formatDateTime(slot.start_time)} –{" "}
                        {formatDateTime(slot.end_time)}
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}
        </section>
      </div>

      {/* Staged Calendar Invites & Meeting Prep Notes */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-6">
        {/* Staged Invites */}
        <section className="xl:col-span-5 bg-white rounded-xl border border-slate-200 shadow-sm overflow-hidden">
          <div className="px-5 py-4 border-b border-slate-200 flex items-center justify-between">
            <div>
              <h2 className="text-sm font-semibold text-navy-900">
                Staged Calendar Invites
              </h2>
              <p className="text-xs text-slate-600">
                Invites staged for approval or already committed.
              </p>
            </div>
            <Link
              href="/inbox"
              className="text-xs font-medium text-navy-800 hover:underline"
            >
              Manage in Inbox →
            </Link>
          </div>

          {stagedEvents.length === 0 ? (
            <div className="px-5 py-8 text-center text-xs text-slate-500">
              No staged calendar invites yet.
            </div>
          ) : (
            <div className="divide-y divide-slate-200">
              {stagedEvents.map((st) => (
                <div key={st.id} className="p-4 space-y-1">
                  <div className="flex items-center justify-between gap-2">
                    <h3 className="text-xs font-semibold text-navy-900">
                      {st.summary}
                    </h3>
                    <span className="font-mono text-[11px] text-slate-500">
                      Approval #{st.approval_id}
                    </span>
                  </div>
                  <p className="text-xs text-slate-600">
                    {formatDateTime(st.start_time)} –{" "}
                    {formatDateTime(st.end_time)} ({st.timezone})
                  </p>
                  <div className="flex flex-wrap items-center gap-3 text-[11px]">
                    {st.google_event_id ? (
                      <span className="text-emerald-700 font-medium">
                        Committed ({st.google_event_id})
                      </span>
                    ) : (
                      <span className="text-amber-700 font-medium">
                        Awaiting approval
                      </span>
                    )}
                    {st.meet_link && (
                      <a
                        href={st.meet_link}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="text-blue-700 hover:underline"
                      >
                        Meet Link
                      </a>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>

        {/* Meeting Prep Notes & Reminders */}
        <section className="xl:col-span-7 bg-white rounded-xl border border-slate-200 shadow-sm p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <NotebookPen className="h-5 w-5 text-navy-800" />
              <div>
                <h2 className="text-sm font-semibold text-navy-900">
                  Meeting Prep Notes &amp; Reminders
                </h2>
                <p className="text-xs text-slate-600">
                  Capture talking points and reminders for upcoming meetings.
                </p>
              </div>
            </div>

            <div className="inline-flex rounded-lg border border-slate-200 bg-slate-50 p-0.5">
              {(["active", "completed", "dismissed", "all"] as const).map(
                (st) => (
                  <button
                    key={st}
                    type="button"
                    onClick={() => setNoteFilter(st)}
                    className={`px-2.5 py-1 rounded-md text-xs font-medium capitalize transition-colors ${
                      noteFilter === st
                        ? "bg-white text-navy-900 shadow-sm"
                        : "text-slate-600 hover:text-navy-900"
                    }`}
                  >
                    {st}
                  </button>
                )
              )}
            </div>
          </div>

          <form
            onSubmit={handleCreatePrepNote}
            className="rounded-lg border border-slate-200 bg-slate-50/70 p-4 space-y-3"
          >
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <input
                type="text"
                value={noteSummary}
                onChange={(e) => setNoteSummary(e.target.value)}
                placeholder="Meeting title *"
                className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs focus:outline-none focus:ring-2 focus:ring-navy-800"
              />
              <input
                type="datetime-local"
                value={noteEventStart}
                onChange={(e) => setNoteEventStart(e.target.value)}
                title="Event start time (optional)"
                className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs focus:outline-none focus:ring-2 focus:ring-navy-800"
              />
              <input
                type="datetime-local"
                value={noteReminderAt}
                onChange={(e) => setNoteReminderAt(e.target.value)}
                title="Reminder time (optional)"
                className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs focus:outline-none focus:ring-2 focus:ring-navy-800"
              />
            </div>

            <div className="flex flex-col sm:flex-row gap-2">
              <textarea
                rows={2}
                value={noteText}
                onChange={(e) => setNoteText(e.target.value)}
                placeholder="Prep notes, talking points, or documents to review..."
                className="flex-1 rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs focus:outline-none focus:ring-2 focus:ring-navy-800"
              />
              <button
                type="submit"
                disabled={savingNote}
                className="inline-flex items-center justify-center gap-1.5 rounded-lg bg-navy-900 hover:bg-navy-800 text-white px-4 py-2 text-xs font-medium shrink-0 self-end disabled:opacity-50"
              >
                <NotebookPen className="h-3.5 w-3.5 text-crimson-600" />
                <span>{savingNote ? "Saving..." : "Save Note"}</span>
              </button>
            </div>
          </form>

          {prepNotes.length === 0 ? (
            <p className="text-xs text-slate-500 text-center py-4">
              No {noteFilter === "all" ? "" : noteFilter} prep notes found.
            </p>
          ) : (
            <div className="divide-y divide-slate-200 border border-slate-200 rounded-lg overflow-hidden">
              {prepNotes.map((note) => (
                <div
                  key={note.id}
                  className="p-3.5 bg-white flex flex-col sm:flex-row sm:items-start sm:justify-between gap-3"
                >
                  <div className="space-y-1 min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-xs font-semibold text-navy-900">
                        {note.event_summary}
                      </span>
                      <span className="px-2 py-0.5 rounded bg-slate-100 border border-slate-200 text-[10px] font-mono text-slate-700">
                        {note.status}
                      </span>
                      {note.event_start && (
                        <span className="text-[11px] text-slate-500">
                          Meeting: {formatDateTime(note.event_start)}
                        </span>
                      )}
                      {note.reminder_at && (
                        <span className="text-[11px] text-amber-700 font-medium">
                          Reminder: {formatDateTime(note.reminder_at)}
                        </span>
                      )}
                    </div>
                    <p className="text-xs text-slate-700 whitespace-pre-wrap">
                      {note.prep_notes}
                    </p>
                  </div>

                  {note.status === "active" && (
                    <div className="flex items-center gap-1.5 shrink-0">
                      <button
                        type="button"
                        onClick={() =>
                          void handleUpdateNoteStatus(note.id, "completed")
                        }
                        className="rounded-md border border-emerald-200 bg-emerald-50 hover:bg-emerald-100 px-2.5 py-1 text-[11px] font-medium text-emerald-800"
                      >
                        Complete
                      </button>
                      <button
                        type="button"
                        onClick={() =>
                          void handleUpdateNoteStatus(note.id, "dismissed")
                        }
                        className="rounded-md border border-slate-200 bg-white hover:bg-slate-50 px-2.5 py-1 text-[11px] font-medium text-slate-600"
                      >
                        Dismiss
                      </button>
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
