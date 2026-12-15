"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  Clock,
  KeyRound,
  Plus,
  Save,
  ShieldCheck,
  Trash2,
  Unplug,
} from "lucide-react";
import { ApiError, api, getGoogleSignInUrl } from "@/lib/api";
import { useAuth } from "@/lib/auth-context";
import type { AssistantRules } from "@/lib/types";

const COMMON_TIMEZONES = [
  "Asia/Kolkata",
  "UTC",
  "America/New_York",
  "America/Chicago",
  "America/Los_Angeles",
  "Europe/London",
  "Europe/Berlin",
  "Asia/Singapore",
];

const BUILT_IN_GUARDRAILS = [
  "Payments, invoices, banking & wire transfers",
  "Flights, hotels & travel itineraries",
  "Legal contracts, NDAs & HR matters",
  "Passwords, OTPs & credential requests",
];

export default function RulesSettingsPage() {
  const { user, health, refreshUser } = useAuth();
  const [rules, setRules] = useState<AssistantRules>({
    access_permissions: {
      gmail_read: true,
      gmail_draft: true,
      gmail_send_requires_approval: true,
      calendar_read: true,
      calendar_write: true,
    },
    sensitivity_keywords: [],
    vip_senders: [],
    reply_templates: {},
    daily_brief_time: "08:30",
    timezone: "Asia/Kolkata",
  });
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [disconnecting, setDisconnecting] = useState(false);
  const [confirmDisconnect, setConfirmDisconnect] = useState(false);
  const [banner, setBanner] = useState<{
    type: "success" | "error";
    text: string;
  } | null>(null);

  const [newKeyword, setNewKeyword] = useState("");
  const [newVip, setNewVip] = useState("");
  const [newTemplateKey, setNewTemplateKey] = useState("");
  const [newTemplateBody, setNewTemplateBody] = useState("");

  const loadRules = useCallback(async () => {
    setLoading(true);
    try {
      const data = await api.getRules();
      setRules({
        access_permissions: data.access_permissions ?? {},
        sensitivity_keywords: data.sensitivity_keywords ?? [],
        vip_senders: data.vip_senders ?? [],
        reply_templates: data.reply_templates ?? {},
        daily_brief_time: data.daily_brief_time ?? "08:30",
        timezone: data.timezone ?? "Asia/Kolkata",
      });
    } catch (err) {
      setBanner({
        type: "error",
        text:
          err instanceof ApiError ? err.detail : "Failed to load assistant rules.",
      });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (user) {
      void loadRules();
    }
  }, [user, loadRules]);

  async function handleSaveRules(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true);
    setBanner(null);
    try {
      const updated = await api.updateRules({
        access_permissions: rules.access_permissions,
        sensitivity_keywords: rules.sensitivity_keywords,
        vip_senders: rules.vip_senders,
        reply_templates: rules.reply_templates,
        daily_brief_time: rules.daily_brief_time,
        timezone: rules.timezone,
      });
      setRules(updated);
      setBanner({
        type: "success",
        text: "Rules & Settings saved cleanly.",
      });
    } catch (err) {
      setBanner({
        type: "error",
        text: err instanceof ApiError ? err.detail : "Failed to save rules.",
      });
    } finally {
      setSaving(false);
    }
  }

  async function handleDisconnectGoogle() {
    setDisconnecting(true);
    setBanner(null);
    try {
      await api.disconnectGoogle();
      setConfirmDisconnect(false);
      await refreshUser();
      setBanner({
        type: "success",
        text: "Google Gmail OAuth connection disconnected.",
      });
    } catch (err) {
      setBanner({
        type: "error",
        text:
          err instanceof ApiError
            ? err.detail
            : "Failed to disconnect Google account.",
      });
    } finally {
      setDisconnecting(false);
    }
  }

  function addKeyword() {
    const trimmed = newKeyword.trim().toLowerCase();
    if (!trimmed) return;
    if (!rules.sensitivity_keywords.includes(trimmed)) {
      setRules((prev) => ({
        ...prev,
        sensitivity_keywords: [...prev.sensitivity_keywords, trimmed],
      }));
    }
    setNewKeyword("");
  }

  function removeKeyword(kw: string) {
    setRules((prev) => ({
      ...prev,
      sensitivity_keywords: prev.sensitivity_keywords.filter((k) => k !== kw),
    }));
  }

  function addVip() {
    const trimmed = newVip.trim().toLowerCase();
    if (!trimmed) return;
    if (!rules.vip_senders.includes(trimmed)) {
      setRules((prev) => ({
        ...prev,
        vip_senders: [...prev.vip_senders, trimmed],
      }));
    }
    setNewVip("");
  }

  function removeVip(vip: string) {
    setRules((prev) => ({
      ...prev,
      vip_senders: prev.vip_senders.filter((v) => v !== vip),
    }));
  }

  function addTemplate() {
    const key = newTemplateKey.trim();
    const body = newTemplateBody.trim();
    if (!key || !body) return;
    setRules((prev) => ({
      ...prev,
      reply_templates: {
        ...prev.reply_templates,
        [key]: body,
      },
    }));
    setNewTemplateKey("");
    setNewTemplateBody("");
  }

  function updateTemplateBody(key: string, body: string) {
    setRules((prev) => ({
      ...prev,
      reply_templates: {
        ...prev.reply_templates,
        [key]: body,
      },
    }));
  }

  function removeTemplate(key: string) {
    setRules((prev) => {
      const next = { ...prev.reply_templates };
      delete next[key];
      return { ...prev, reply_templates: next };
    });
  }

  const displayedScopes =
    user?.scopes && user.scopes.length > 0
      ? user.scopes
      : [
          "gmail.readonly",
          "gmail.compose",
          "calendar.readonly",
          "calendar.events",
        ];

  const calendarReadEnabled =
    rules.access_permissions?.calendar_read ?? true;
  const calendarWriteEnabled =
    rules.access_permissions?.calendar_write ?? true;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-navy-900 tracking-tight">
          Rules &amp; Settings
        </h1>
        <p className="text-sm text-slate-600 mt-0.5">
          Manage Google OAuth connection, deterministic sensitivity keywords,
          VIP senders, standard reply templates, and daily brief schedule.
        </p>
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

      {/* Google Gmail Connection Status */}
      <section className="bg-white rounded-xl border border-slate-200 shadow-sm p-6 space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-4">
          <div className="space-y-1">
            <div className="flex items-center gap-2">
              <KeyRound className="h-4 w-4 text-navy-800" />
              <h2 className="text-base font-semibold text-navy-900">
                Google Gmail &amp; Calendar Connection
              </h2>
              <span
                className={`inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-medium border ${
                  user?.google_connected
                    ? "bg-emerald-50 text-emerald-800 border-emerald-200"
                    : "bg-amber-50 text-amber-800 border-amber-200"
                }`}
              >
                {user?.google_connected ? "Gmail Connected" : "Disconnected"}
              </span>
              {user?.google_connected && (
                <span
                  className={`inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-medium border ${
                    user.calendar_connected
                      ? "bg-emerald-50 text-emerald-800 border-emerald-200"
                      : "bg-amber-50 text-amber-800 border-amber-200"
                  }`}
                >
                  {user.calendar_connected
                    ? "Calendar Connected"
                    : "Calendar Scope Missing"}
                </span>
              )}
            </div>
            <p className="text-xs text-slate-600">
              Principal Email:{" "}
              <span className="font-medium text-slate-900">{user?.email}</span>
            </p>
            <p className="text-xs text-slate-500">
              OAuth access &amp; refresh tokens remain encrypted server-side and
              are never exposed to the browser.
            </p>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            {user?.google_connected ? (
              confirmDisconnect ? (
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    disabled={disconnecting}
                    onClick={() => void handleDisconnectGoogle()}
                    className="rounded-lg bg-crimson-600 hover:bg-crimson-700 text-white px-3 py-1.5 text-xs font-medium disabled:opacity-50"
                  >
                    {disconnecting ? "Disconnecting..." : "Confirm Disconnect"}
                  </button>
                  <button
                    type="button"
                    onClick={() => setConfirmDisconnect(false)}
                    className="rounded-lg border border-slate-200 px-3 py-1.5 text-xs text-slate-600 hover:bg-slate-50"
                  >
                    Cancel
                  </button>
                </div>
              ) : (
                <button
                  type="button"
                  onClick={() => setConfirmDisconnect(true)}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-red-200 bg-white hover:bg-red-50 text-crimson-700 px-3.5 py-2 text-xs font-medium transition-colors"
                >
                  <Unplug className="h-3.5 w-3.5" />
                  <span>Disconnect</span>
                </button>
              )
            ) : (
              <a
                href={getGoogleSignInUrl()}
                className="inline-flex items-center gap-1.5 rounded-lg bg-navy-900 hover:bg-navy-800 text-white px-3.5 py-2 text-xs font-medium"
              >
                <span>Reconnect Google Gmail</span>
              </a>
            )}
          </div>
        </div>

        <div className="pt-2 border-t border-slate-100 flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs font-medium text-slate-500">
              Least-Privilege Scopes:
            </span>
            {displayedScopes.map((scope) => (
              <span
                key={scope}
                className="px-2.5 py-0.5 rounded-md bg-slate-100 border border-slate-200 font-mono text-[11px] text-slate-700"
              >
                {scope}
              </span>
            ))}
          </div>
          {user?.google_connected && !user.calendar_connected && (
            <a
              href={getGoogleSignInUrl()}
              className="text-xs font-medium text-crimson-700 hover:underline"
            >
              Re-authorize to grant Calendar scopes →
            </a>
          )}
        </div>
      </section>

      {/* Rules Form */}
      <form onSubmit={handleSaveRules} className="space-y-6">
        {/* Calendar & Access Permissions */}
        <section className="bg-white rounded-xl border border-slate-200 shadow-sm p-6 space-y-4">
          <div>
            <h2 className="text-base font-semibold text-navy-900">
              Calendar &amp; Assistant Access Permissions
            </h2>
            <p className="text-xs text-slate-600 mt-0.5">
              Control whether the Executive Assistant may read your Google
              Calendar or stage clash-free calendar invites for approval.
            </p>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <label className="flex items-start gap-3 rounded-lg border border-slate-200 bg-slate-50/70 p-3.5 cursor-pointer">
              <input
                type="checkbox"
                checked={calendarReadEnabled}
                onChange={(e) =>
                  setRules((prev) => ({
                    ...prev,
                    access_permissions: {
                      ...prev.access_permissions,
                      calendar_read: e.target.checked,
                    },
                  }))
                }
                className="mt-0.5 rounded border-slate-300 text-navy-900 focus:ring-navy-800"
              />
              <div>
                <span className="block text-xs font-semibold text-navy-900">
                  Calendar Read (<code className="font-mono">calendar_read</code>)
                </span>
                <span className="block text-[11px] text-slate-600 mt-0.5">
                  Allow reading upcoming events, free/busy availability, and
                  populating Today&apos;s Schedule in Daily Brief.
                </span>
              </div>
            </label>

            <label className="flex items-start gap-3 rounded-lg border border-slate-200 bg-slate-50/70 p-3.5 cursor-pointer">
              <input
                type="checkbox"
                checked={calendarWriteEnabled}
                onChange={(e) =>
                  setRules((prev) => ({
                    ...prev,
                    access_permissions: {
                      ...prev.access_permissions,
                      calendar_write: e.target.checked,
                    },
                  }))
                }
                className="mt-0.5 rounded border-slate-300 text-navy-900 focus:ring-navy-800"
              />
              <div>
                <span className="block text-xs font-semibold text-navy-900">
                  Calendar Invite Staging (<code className="font-mono">calendar_write</code>)
                </span>
                <span className="block text-[11px] text-slate-600 mt-0.5">
                  Allow staging clash-free meeting invites into your Approval
                  Inbox (events are never created without your explicit approval).
                </span>
              </div>
            </label>
          </div>
        </section>
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
          {/* Sensitivity Keywords Editor */}
          <section className="bg-white rounded-xl border border-slate-200 shadow-sm p-6 space-y-4">
            <div>
              <h2 className="text-base font-semibold text-navy-900">
                Sensitivity Keywords
              </h2>
              <p className="text-xs text-slate-600 mt-0.5">
                Matching emails are automatically tagged{" "}
                <code className="font-mono font-semibold">SENSITIVE</code>,
                escalated, and blocked from auto-drafting.
              </p>
            </div>

            <div className="rounded-lg bg-slate-50 border border-slate-200 p-3 space-y-1.5">
              <div className="flex items-center gap-1.5 text-xs font-semibold text-navy-900">
                <ShieldCheck className="h-3.5 w-3.5 text-emerald-600" />
                <span>Always-On Guardrail Categories</span>
              </div>
              <ul className="text-xs text-slate-600 space-y-0.5 pl-5 list-disc">
                {BUILT_IN_GUARDRAILS.map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            </div>

            <div className="flex gap-2">
              <input
                type="text"
                value={newKeyword}
                onChange={(e) => setNewKeyword(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    addKeyword();
                  }
                }}
                placeholder="Add custom keyword (e.g. acquisition, board)"
                className="flex-1 rounded-lg border border-slate-300 px-3 py-2 text-xs focus:outline-none focus:ring-2 focus:ring-navy-800"
              />
              <button
                type="button"
                onClick={addKeyword}
                className="inline-flex items-center gap-1 rounded-lg bg-navy-900 hover:bg-navy-800 text-white px-3 py-2 text-xs font-medium"
              >
                <Plus className="h-3.5 w-3.5" />
                <span>Add</span>
              </button>
            </div>

            <div className="flex flex-wrap gap-2">
              {rules.sensitivity_keywords.length === 0 ? (
                <span className="text-xs text-slate-400">
                  No custom keywords added yet.
                </span>
              ) : (
                rules.sensitivity_keywords.map((kw) => (
                  <span
                    key={kw}
                    className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-red-50 text-red-800 border border-red-200 text-xs font-medium"
                  >
                    <span>{kw}</span>
                    <button
                      type="button"
                      onClick={() => removeKeyword(kw)}
                      className="text-red-500 hover:text-red-800"
                      aria-label={`Remove keyword ${kw}`}
                    >
                      ×
                    </button>
                  </span>
                ))
              )}
            </div>
          </section>

          {/* VIP Senders & Poll / Daily Brief Settings */}
          <div className="space-y-6">
            <section className="bg-white rounded-xl border border-slate-200 shadow-sm p-6 space-y-4">
              <div>
                <h2 className="text-base font-semibold text-navy-900">
                  VIP Senders
                </h2>
                <p className="text-xs text-slate-600 mt-0.5">
                  Prioritize emails from key executives, board members, or
                  strategic partners.
                </p>
              </div>

              <div className="flex gap-2">
                <input
                  type="text"
                  value={newVip}
                  onChange={(e) => setNewVip(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      addVip();
                    }
                  }}
                  placeholder="founder@example.com or @boarddomain.com"
                  className="flex-1 rounded-lg border border-slate-300 px-3 py-2 text-xs focus:outline-none focus:ring-2 focus:ring-navy-800"
                />
                <button
                  type="button"
                  onClick={addVip}
                  className="inline-flex items-center gap-1 rounded-lg bg-navy-900 hover:bg-navy-800 text-white px-3 py-2 text-xs font-medium"
                >
                  <Plus className="h-3.5 w-3.5" />
                  <span>Add</span>
                </button>
              </div>

              <div className="flex flex-wrap gap-2">
                {rules.vip_senders.length === 0 ? (
                  <span className="text-xs text-slate-400">
                    No VIP senders configured.
                  </span>
                ) : (
                  rules.vip_senders.map((vip) => (
                    <span
                      key={vip}
                      className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-slate-100 text-navy-900 border border-slate-200 text-xs font-medium"
                    >
                      <span>{vip}</span>
                      <button
                        type="button"
                        onClick={() => removeVip(vip)}
                        className="text-slate-500 hover:text-slate-900"
                        aria-label={`Remove VIP ${vip}`}
                      >
                        ×
                      </button>
                    </span>
                  ))
                )}
              </div>
            </section>

            {/* Poll Interval & Daily Brief Schedule */}
            <section className="bg-white rounded-xl border border-slate-200 shadow-sm p-6 space-y-4">
              <div className="flex items-center justify-between">
                <div>
                  <h2 className="text-base font-semibold text-navy-900">
                    Daily Brief &amp; Sync Cadence
                  </h2>
                  <p className="text-xs text-slate-600 mt-0.5">
                    Configure morning brief delivery time, timezone, and review
                    background sync interval.
                  </p>
                </div>
                <div className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-slate-100 border border-slate-200 text-xs font-mono text-slate-700">
                  <Clock className="h-3.5 w-3.5 text-navy-800" />
                  <span>
                    Poll: {health?.poll_interval_seconds ?? 30}s
                  </span>
                </div>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <div>
                  <label
                    htmlFor="daily_brief_time"
                    className="block text-xs font-medium text-slate-700 mb-1"
                  >
                    Daily Brief Time
                  </label>
                  <input
                    id="daily_brief_time"
                    type="time"
                    value={rules.daily_brief_time}
                    onChange={(e) =>
                      setRules((prev) => ({
                        ...prev,
                        daily_brief_time: e.target.value,
                      }))
                    }
                    className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs focus:outline-none focus:ring-2 focus:ring-navy-800"
                  />
                </div>

                <div>
                  <label
                    htmlFor="timezone"
                    className="block text-xs font-medium text-slate-700 mb-1"
                  >
                    Timezone
                  </label>
                  <select
                    id="timezone"
                    value={
                      COMMON_TIMEZONES.includes(rules.timezone)
                        ? rules.timezone
                        : "custom"
                    }
                    onChange={(e) => {
                      if (e.target.value !== "custom") {
                        setRules((prev) => ({
                          ...prev,
                          timezone: e.target.value,
                        }));
                      }
                    }}
                    className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs bg-white focus:outline-none focus:ring-2 focus:ring-navy-800"
                  >
                    {COMMON_TIMEZONES.map((tz) => (
                      <option key={tz} value={tz}>
                        {tz}
                      </option>
                    ))}
                    {!COMMON_TIMEZONES.includes(rules.timezone) && (
                      <option value="custom">{rules.timezone}</option>
                    )}
                  </select>
                </div>
              </div>
            </section>
          </div>
        </div>

        {/* Standard Reply Templates Editor */}
        <section className="bg-white rounded-xl border border-slate-200 shadow-sm p-6 space-y-4">
          <div>
            <h2 className="text-base font-semibold text-navy-900">
              Standard Reply Templates
            </h2>
            <p className="text-xs text-slate-600 mt-0.5">
              Customize <code className="font-mono">salutation</code> and{" "}
              <code className="font-mono">signature</code> (supports{" "}
              <code className="font-mono">{"{recipient_name}"}</code> and{" "}
              <code className="font-mono">{"{principal_name}"}</code>) plus
              reusable reply guidance used by DeskSide Chat and Approval Inbox.
            </p>
          </div>

          <div className="space-y-3">
            {Object.entries(rules.reply_templates).map(([key, body]) => (
              <div
                key={key}
                className="rounded-lg border border-slate-200 bg-slate-50/60 p-3.5 space-y-2"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-mono text-xs font-semibold text-navy-900">
                    {key}
                  </span>
                  <button
                    type="button"
                    onClick={() => removeTemplate(key)}
                    className="inline-flex items-center gap-1 text-xs text-crimson-700 hover:underline"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                    <span>Delete</span>
                  </button>
                </div>
                <textarea
                  rows={2}
                  value={body}
                  onChange={(e) => updateTemplateBody(key, e.target.value)}
                  className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs text-slate-800 focus:outline-none focus:ring-2 focus:ring-navy-800"
                />
              </div>
            ))}
          </div>

          <div className="rounded-lg border border-dashed border-slate-300 p-4 space-y-3 bg-slate-50/40">
            <p className="text-xs font-semibold text-slate-700">
              Add New Reply Template
            </p>
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <input
                type="text"
                value={newTemplateKey}
                onChange={(e) => setNewTemplateKey(e.target.value)}
                placeholder="Template key (e.g. meeting_ack)"
                className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs focus:outline-none focus:ring-2 focus:ring-navy-800"
              />
              <input
                type="text"
                value={newTemplateBody}
                onChange={(e) => setNewTemplateBody(e.target.value)}
                placeholder="Template body guidance..."
                className="sm:col-span-2 rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs focus:outline-none focus:ring-2 focus:ring-navy-800"
              />
            </div>
            <button
              type="button"
              onClick={addTemplate}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white hover:bg-slate-50 px-3 py-1.5 text-xs font-medium text-slate-800"
            >
              <Plus className="h-3.5 w-3.5" />
              <span>Add Template</span>
            </button>
          </div>
        </section>

        <div className="flex items-center justify-end gap-3">
          <button
            type="submit"
            disabled={loading || saving}
            className="inline-flex items-center gap-2 rounded-lg bg-navy-900 hover:bg-navy-800 text-white px-5 py-2.5 text-sm font-medium shadow-sm transition-colors disabled:opacity-50"
          >
            <Save className="h-4 w-4 text-crimson-600" />
            <span>{saving ? "Saving Rules..." : "Save Rules & Settings"}</span>
          </button>
        </div>
      </form>
    </div>
  );
}
