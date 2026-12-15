"use client";

import React, { useState } from "react";
import { CalendarOff, LogOut, RefreshCw } from "lucide-react";
import { getGoogleSignInUrl } from "@/lib/api";
import { useAuth } from "@/lib/auth-context";

export function CalendarReconnectBanner({
  reason,
}: {
  reason?: string | null;
}) {
  const { signOut } = useAuth();
  const [signingOut, setSigningOut] = useState(false);

  async function handleReauth() {
    setSigningOut(true);
    try {
      await signOut();
    } finally {
      window.location.href = getGoogleSignInUrl();
    }
  }

  return (
    <div className="rounded-xl border border-amber-300 bg-amber-50 p-6 space-y-4">
      <div className="flex items-start gap-3">
        <div className="h-10 w-10 rounded-lg bg-amber-100 border border-amber-200 flex items-center justify-center text-amber-800 shrink-0">
          <CalendarOff className="h-5 w-5" />
        </div>
        <div className="space-y-1">
          <h2 className="text-base font-semibold text-navy-900">
            Google Calendar Permissions Required
          </h2>
          <p className="text-xs text-amber-900 leading-relaxed max-w-2xl">
            {reason ||
              "Your current Google session does not include Calendar scopes (calendar.readonly and calendar.events). Sign out and sign back in with Google to grant Calendar access."}
          </p>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-3">
        <button
          type="button"
          disabled={signingOut}
          onClick={() => void handleReauth()}
          className="inline-flex items-center gap-2 rounded-lg bg-navy-900 hover:bg-navy-800 text-white px-4 py-2 text-xs font-medium shadow-sm transition-colors disabled:opacity-50"
        >
          {signingOut ? (
            <RefreshCw className="h-3.5 w-3.5 animate-spin" />
          ) : (
            <LogOut className="h-3.5 w-3.5 text-crimson-600" />
          )}
          <span>Sign Out &amp; Reconnect Google Calendar</span>
        </button>

        <a
          href={getGoogleSignInUrl()}
          className="inline-flex items-center gap-1.5 rounded-lg border border-amber-300 bg-white hover:bg-amber-100/60 text-amber-950 px-3.5 py-2 text-xs font-medium transition-colors"
        >
          <span>Re-authorize Now</span>
        </a>
      </div>
    </div>
  );
}
