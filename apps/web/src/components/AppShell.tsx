"use client";

import React, { useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  Calendar,
  ChevronDown,
  ChevronRight,
  FileText,
  Inbox,
  LogIn,
  LogOut,
  Menu,
  MessageSquare,
  Plus,
  ShieldCheck,
  SlidersHorizontal,
  X,
} from "lucide-react";
import { getGoogleSignInUrl } from "@/lib/api";
import { useAuth } from "@/lib/auth-context";
import { useChatSession } from "@/lib/chat-session-context";
import { UnauthenticatedView } from "./UnauthenticatedView";

const NAV_ITEMS = [
  { href: "/", label: "DeskSide Chat", icon: MessageSquare },
  { href: "/inbox", label: "Approval Inbox", icon: Inbox },
  { href: "/calendar", label: "Calendar", icon: Calendar },
  { href: "/brief", label: "Daily Brief", icon: FileText },
  { href: "/settings", label: "Rules & Settings", icon: SlidersHorizontal },
];

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const { user, health, loading, error, signOut } = useAuth();
  const { sessions, activeSessionId, setActiveSessionId, startNewChat } =
    useChatSession();
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const [sessionsOpen, setSessionsOpen] = useState(false);

  const handleSelectSession = (sessionId: string) => {
    setActiveSessionId(sessionId);
    setMobileMenuOpen(false);
    if (pathname !== "/") {
      router.push("/");
    }
  };

  const handleNewChat = async () => {
    await startNewChat();
    setMobileMenuOpen(false);
    if (pathname !== "/") {
      router.push("/");
    }
  };

  return (
    <div className="min-h-screen flex bg-slate-50 text-slate-900">
      {/* Desktop Sidebar */}
      <aside className="hidden lg:flex lg:flex-col lg:w-64 lg:fixed lg:inset-y-0 bg-navy-950 text-slate-100 border-r border-navy-800">
        <div className="px-6 py-5 border-b border-navy-800 flex items-center gap-3">
          <div className="h-9 w-9 rounded-lg bg-crimson-600 flex items-center justify-center text-white font-semibold text-sm shadow-sm">
            DS
          </div>
          <div>
            <p className="text-[10px] uppercase tracking-widest text-slate-400 font-semibold">
              Command Desk
            </p>
            <p className="text-sm font-semibold text-white leading-tight">
              DeskSide
            </p>
          </div>
        </div>

        <nav className="flex-1 px-3 py-5 space-y-1 overflow-y-auto">
          {NAV_ITEMS.map((item) => {
            const active =
              item.href === "/"
                ? pathname === "/"
                : pathname.startsWith(item.href);
            const Icon = item.icon;
            if (item.href === "/") {
              return (
                <div key={item.href} className="space-y-1">
                  <div
                    className={`flex items-center justify-between rounded-lg text-sm font-medium transition-colors ${
                      active
                        ? "bg-navy-800 text-white border-l-2 border-crimson-600"
                        : "text-slate-300 hover:bg-navy-900 hover:text-white"
                    }`}
                  >
                    <Link
                      href={item.href}
                      className="flex-1 flex items-center gap-3 px-3.5 py-2.5"
                    >
                      <Icon className="h-4 w-4 shrink-0" />
                      <span>{item.label}</span>
                    </Link>
                    {user && (
                      <button
                        type="button"
                        onClick={() => setSessionsOpen((v) => !v)}
                        aria-label="Toggle past chat sessions"
                        className="p-2 mr-1 rounded-md text-slate-400 hover:text-white hover:bg-navy-700/60 transition-colors"
                      >
                        {sessionsOpen ? (
                          <ChevronDown className="h-3.5 w-3.5" />
                        ) : (
                          <ChevronRight className="h-3.5 w-3.5" />
                        )}
                      </button>
                    )}
                  </div>
                  {user && sessionsOpen && (
                    <div className="pl-4 pr-1 py-1 space-y-0.5 max-h-56 overflow-y-auto">
                      <button
                        type="button"
                        onClick={() => void handleNewChat()}
                        className="w-full flex items-center gap-2 px-2.5 py-1.5 rounded-md text-xs font-medium text-emerald-300 hover:bg-navy-900 transition-colors"
                      >
                        <Plus className="h-3.5 w-3.5 shrink-0" />
                        <span>Next Chat</span>
                      </button>
                      {sessions.length === 0 ? (
                        <p className="px-2.5 py-1.5 text-[11px] text-slate-500">
                          No saved sessions yet
                        </p>
                      ) : (
                        sessions.map((s) => {
                          const isCurrent = s.id === activeSessionId && pathname === "/";
                          return (
                            <button
                              key={s.id}
                              type="button"
                              onClick={() => handleSelectSession(s.id)}
                              title={s.title}
                              className={`w-full text-left truncate px-2.5 py-1.5 rounded-md text-xs transition-colors ${
                                isCurrent
                                  ? "bg-navy-800/80 text-white font-medium"
                                  : "text-slate-400 hover:bg-navy-900 hover:text-slate-200"
                              }`}
                            >
                              {s.title}
                            </button>
                          );
                        })
                      )}
                    </div>
                  )}
                </div>
              );
            }
            return (
              <Link
                key={item.href}
                href={item.href}
                className={`flex items-center gap-3 px-3.5 py-2.5 rounded-lg text-sm font-medium transition-colors ${
                  active
                    ? "bg-navy-800 text-white border-l-2 border-crimson-600"
                    : "text-slate-300 hover:bg-navy-900 hover:text-white"
                }`}
              >
                <Icon className="h-4 w-4 shrink-0" />
                <span>{item.label}</span>
              </Link>
            );
          })}
        </nav>

        <div className="p-4 border-t border-navy-800 space-y-3">
          <div className="rounded-lg bg-navy-900/90 border border-navy-800 p-3">
            <div className="flex items-center gap-2 text-xs font-medium text-emerald-300">
              <ShieldCheck className="h-4 w-4 shrink-0" />
              <span>Approval Gate Active</span>
            </div>
            <p className="text-[11px] text-slate-400 mt-1 leading-relaxed">
              No autonomous sends. Sensitive mail is escalated before drafting.
            </p>
            {health?.poll_interval_seconds ? (
              <p className="text-[11px] text-slate-400 mt-1.5 font-mono">
                Poller: {health.poller_enabled ? `${health.poll_interval_seconds}s` : "manual"}
              </p>
            ) : null}
          </div>
        </div>
      </aside>

      {/* Mobile Drawer */}
      {mobileMenuOpen && (
        <div className="fixed inset-0 z-50 lg:hidden flex">
          <div
            className="fixed inset-0 bg-slate-950/50"
            onClick={() => setMobileMenuOpen(false)}
          />
          <aside className="relative w-64 max-w-xs bg-navy-950 text-slate-100 flex flex-col z-10">
            <div className="px-5 py-4 border-b border-navy-800 flex items-center justify-between">
              <span className="text-sm font-semibold text-white">DeskSide</span>
              <button
                type="button"
                onClick={() => setMobileMenuOpen(false)}
                className="p-1 text-slate-400 hover:text-white"
                aria-label="Close navigation menu"
              >
                <X className="h-5 w-5" />
              </button>
            </div>
            <nav className="flex-1 px-3 py-4 space-y-1">
              {NAV_ITEMS.map((item) => {
                const active =
                  item.href === "/"
                    ? pathname === "/"
                    : pathname.startsWith(item.href);
                const Icon = item.icon;
                return (
                  <Link
                    key={item.href}
                    href={item.href}
                    onClick={() => setMobileMenuOpen(false)}
                    className={`flex items-center gap-3 px-3.5 py-2.5 rounded-lg text-sm font-medium transition-colors ${
                      active
                        ? "bg-navy-800 text-white border-l-2 border-crimson-600"
                        : "text-slate-300 hover:bg-navy-900 hover:text-white"
                    }`}
                  >
                    <Icon className="h-4 w-4 shrink-0" />
                    <span>{item.label}</span>
                  </Link>
                );
              })}
            </nav>
          </aside>
        </div>
      )}

      {/* Main Content Column */}
      <div className="flex-1 lg:pl-64 flex flex-col min-w-0">
        {/* Top Bar */}
        <header className="sticky top-0 z-30 h-16 bg-white/95 backdrop-blur border-b border-slate-200 px-4 sm:px-6 lg:px-8 flex items-center justify-between gap-4">
          <div className="flex items-center gap-3 min-w-0">
            <button
              type="button"
              onClick={() => setMobileMenuOpen(true)}
              className="lg:hidden p-2 -ml-2 rounded-lg text-slate-600 hover:bg-slate-100"
              aria-label="Open navigation menu"
            >
              <Menu className="h-5 w-5" />
            </button>

            <nav className="hidden sm:flex lg:hidden items-center gap-1">
              {NAV_ITEMS.map((item) => {
                const active =
                  item.href === "/"
                    ? pathname === "/"
                    : pathname.startsWith(item.href);
                return (
                  <Link
                    key={item.href}
                    href={item.href}
                    className={`px-3 py-1.5 rounded-md text-xs font-medium ${
                      active
                        ? "bg-navy-900 text-white"
                        : "text-slate-600 hover:bg-slate-100"
                    }`}
                  >
                    {item.label}
                  </Link>
                );
              })}
            </nav>

            <div className="hidden lg:flex items-center gap-2 text-xs text-slate-500">
              <span className="font-semibold text-navy-900">
                {NAV_ITEMS.find((n) =>
                  n.href === "/" ? pathname === "/" : pathname.startsWith(n.href)
                )?.label ?? "Executive Assistant"}
              </span>
              <span>•</span>
              <span>Human Controlled Assistant</span>
            </div>
          </div>

          <div className="flex items-center gap-3 shrink-0">
            {user ? (
              <>
                <div className="hidden md:flex flex-col items-end">
                  <span className="text-xs font-medium text-slate-900 truncate max-w-[220px]">
                    {user.email}
                  </span>
                  {user.display_name && (
                    <span className="text-[11px] text-slate-500 truncate max-w-[220px]">
                      {user.display_name}
                    </span>
                  )}
                </div>

                <span
                  className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium border ${
                    user.google_connected
                      ? "bg-emerald-50 text-emerald-800 border-emerald-200"
                      : "bg-amber-50 text-amber-800 border-amber-200"
                  }`}
                >
                  <span
                    className={`h-1.5 w-1.5 rounded-full ${
                      user.google_connected ? "bg-emerald-500" : "bg-amber-500"
                    }`}
                  />
                  <span>
                    {user.google_connected ? "Gmail Connected" : "Gmail Disconnected"}
                  </span>
                </span>

                {user.calendar_connected ? (
                  <span className="hidden sm:inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium border bg-emerald-50 text-emerald-800 border-emerald-200">
                    <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" />
                    <span>Calendar Connected</span>
                  </span>
                ) : (
                  <a
                    href={getGoogleSignInUrl()}
                    title="Sign out and sign back in with Google to grant Calendar scopes"
                    className="hidden sm:inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium border bg-amber-50 text-amber-800 border-amber-200 hover:bg-amber-100 transition-colors"
                  >
                    <span className="h-1.5 w-1.5 rounded-full bg-amber-500" />
                    <span>Grant Calendar Access</span>
                  </a>
                )}

                <button
                  type="button"
                  onClick={() => void signOut()}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 text-xs font-medium text-slate-700 transition-colors"
                >
                  <LogOut className="h-3.5 w-3.5" />
                  <span>Sign out</span>
                </button>
              </>
            ) : (
              <a
                href={getGoogleSignInUrl()}
                className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg bg-navy-900 hover:bg-navy-800 text-white text-xs font-medium transition-colors"
              >
                <LogIn className="h-3.5 w-3.5" />
                <span>Sign in with Google</span>
              </a>
            )}
          </div>
        </header>

        {/* Page Body */}
        <main className="flex-1 px-4 sm:px-6 lg:px-8 py-6 max-w-7xl w-full mx-auto">
          {loading ? (
            <div className="py-20 flex flex-col items-center justify-center gap-3 text-slate-500">
              <div className="h-7 w-7 rounded-full border-2 border-navy-900 border-t-transparent animate-spin" />
              <p className="text-sm">Verifying principal session...</p>
            </div>
          ) : !user ? (
            <UnauthenticatedView error={error} />
          ) : (
            children
          )}
        </main>
      </div>
    </div>
  );
}
