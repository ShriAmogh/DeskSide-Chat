import type { Metadata } from "next";
import "./globals.css";
import { AuthProvider } from "@/lib/auth-context";
import { ChatSessionProvider } from "@/lib/chat-session-context";
import { AppShell } from "@/components/AppShell";

export const metadata: Metadata = {
  title: "DeskSide | Executive Assistant",
  description:
    "Human-in-the-loop Executive Assistant workspace for Gmail triage, approval staging, daily briefs, and guardrail rules.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en">
      <body className="font-sans antialiased">
        <AuthProvider>
          <ChatSessionProvider>
            <AppShell>{children}</AppShell>
          </ChatSessionProvider>
        </AuthProvider>
      </body>
    </html>
  );
}
