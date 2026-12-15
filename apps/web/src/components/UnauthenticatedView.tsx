"use client";

import React, { useEffect, useState } from "react";
import {
  CalendarCheck2,
  CheckCircle2,
  Lock,
  MailCheck,
  ShieldAlert,
  ShieldCheck,
} from "lucide-react";
import { getGoogleSignInUrl } from "@/lib/api";

export function UnauthenticatedView({ error }: { error?: string | null }) {
  const signInUrl = getGoogleSignInUrl();
  const [authError, setAuthError] = useState<string | null>(null);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const paramErr = params.get("auth_error");
    if (paramErr) {
      setAuthError(`Google sign-in returned: ${paramErr}`);
    }
  }, []);

  const displayError = error || authError;

  return (
    <div className="min-h-[calc(100vh-4rem)] flex items-center justify-center px-4 py-12">
      <div className="w-full max-w-2xl bg-white rounded-2xl border border-slate-200 shadow-sm overflow-hidden">
        <div className="bg-navy-900 px-8 py-7 text-white border-b-4 border-crimson-600">
          <div className="flex items-center gap-3 mb-2">
            <span className="inline-flex items-center justify-center h-9 w-9 rounded-lg bg-crimson-600 text-white font-semibold text-sm">
              DS
            </span>
            <div>
              <p className="text-[11px] uppercase tracking-widest text-slate-300 font-semibold">
                Command Desk
              </p>
              <h1 className="text-2xl font-semibold tracking-tight">
                DeskSide
              </h1>
            </div>
          </div>
          <p className="text-sm text-slate-300 mt-2 max-w-xl leading-relaxed">
            Triage your inbox, stage templated Gmail replies, schedule clash-free
            Google Calendar invites, and review your executive daily brief—with
            strict human-in-the-loop guardrails.
          </p>
        </div>

        <div className="p-8 space-y-6">
          {displayError && (
            <div className="rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
              {displayError}
            </div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 hover:border-slate-300 transition-colors">
              <div className="inline-flex h-8 w-8 items-center justify-center rounded-lg bg-navy-900/10 text-navy-800 mb-2.5">
                <MailCheck className="h-4 w-4" />
              </div>
              <h2 className="text-sm font-semibold text-slate-900">
                Drafts Only, Never Auto-Sent
              </h2>
              <p className="text-xs text-slate-600 mt-1 leading-relaxed">
                Templated Gmail drafts and replies are staged for review until
                you explicitly click Approve &amp; Send.
              </p>
            </div>
            <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 hover:border-slate-300 transition-colors">
              <div className="inline-flex h-8 w-8 items-center justify-center rounded-lg bg-emerald-600/10 text-emerald-700 mb-2.5">
                <CalendarCheck2 className="h-4 w-4" />
              </div>
              <h2 className="text-sm font-semibold text-slate-900">
                Clash-Free Calendar Staging
              </h2>
              <p className="text-xs text-slate-600 mt-1 leading-relaxed">
                Checks your live schedule and free/busy availability first, then
                stages invites &amp; Meet links for approval.
              </p>
            </div>
            <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 hover:border-slate-300 transition-colors">
              <div className="inline-flex h-8 w-8 items-center justify-center rounded-lg bg-crimson-600/10 text-crimson-600 mb-2.5">
                <ShieldAlert className="h-4 w-4" />
              </div>
              <h2 className="text-sm font-semibold text-slate-900">
                Sensitive Checkpoints
              </h2>
              <p className="text-xs text-slate-600 mt-1 leading-relaxed">
                Payments, travel bookings, legal, and credentials are escalated
                to your Approval Inbox immediately.
              </p>
            </div>
            <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 hover:border-slate-300 transition-colors">
              <div className="inline-flex h-8 w-8 items-center justify-center rounded-lg bg-navy-900/10 text-navy-800 mb-2.5">
                <Lock className="h-4 w-4" />
              </div>
              <h2 className="text-sm font-semibold text-slate-900">
                Least-Privilege OAuth
              </h2>
              <p className="text-xs text-slate-600 mt-1 leading-relaxed">
                Tokens stay encrypted server-side; your browser uses only an
                HTTP-only session cookie.
              </p>
            </div>
          </div>

          <div className="rounded-xl border border-slate-200 bg-slate-50 px-5 py-4 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
            <div className="space-y-1.5">
              <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
                <ShieldCheck className="h-4 w-4 text-emerald-600" />
                <span>Principal Sign-In Required</span>
              </div>
              <p className="text-xs text-slate-600 leading-relaxed">
                Connect with Google OAuth (
                <code className="font-mono text-[11px] bg-white px-1 py-0.5 rounded border border-slate-200">gmail.readonly</code>,{" "}
                <code className="font-mono text-[11px] bg-white px-1 py-0.5 rounded border border-slate-200">gmail.compose</code>,{" "}
                <code className="font-mono text-[11px] bg-white px-1 py-0.5 rounded border border-slate-200">calendar.readonly</code>,{" "}
                <code className="font-mono text-[11px] bg-white px-1 py-0.5 rounded border border-slate-200">calendar.events</code>
                ) to open DeskSide.
              </p>
            </div>

            <a
              href={signInUrl}
              className="inline-flex items-center justify-center gap-2.5 rounded-lg bg-navy-900 hover:bg-navy-800 text-white px-5 py-2.5 text-sm font-medium shadow-sm transition-colors whitespace-nowrap"
            >
              <CheckCircle2 className="h-4 w-4 text-crimson-600" />
              <span>Sign in with Google</span>
            </a>
          </div>
        </div>
      </div>
    </div>
  );
}
