"use client";

import React, { createContext, useCallback, useContext, useEffect, useState } from "react";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth-context";
import type { ChatSession } from "@/lib/types";

interface ChatSessionContextValue {
  sessions: ChatSession[];
  activeSessionId: string | null;
  setActiveSessionId: (id: string | null) => void;
  refreshSessions: () => Promise<ChatSession[]>;
  startNewChat: () => Promise<ChatSession | null>;
}

const ChatSessionContext = createContext<ChatSessionContextValue>({
  sessions: [],
  activeSessionId: null,
  setActiveSessionId: () => {},
  refreshSessions: async () => [],
  startNewChat: async () => null,
});

export function ChatSessionProvider({ children }: { children: React.ReactNode }) {
  const { user } = useAuth();
  const [sessions, setSessions] = useState<ChatSession[]>([]);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);

  const refreshSessions = useCallback(async () => {
    if (!user) return [];
    try {
      const list = await api.listChatSessions(30);
      setSessions(list);
      setActiveSessionId((prev) => prev ?? (list[0]?.id ?? null));
      return list;
    } catch {
      return [];
    }
  }, [user]);

  useEffect(() => {
    if (user) {
      void refreshSessions();
    } else {
      setSessions([]);
      setActiveSessionId(null);
    }
  }, [user, refreshSessions]);

  const startNewChat = useCallback(async () => {
    if (!user) return null;
    const created = await api.createChatSession("New Chat");
    setSessions((prev) => [created, ...prev.filter((s) => s.id !== created.id)]);
    setActiveSessionId(created.id);
    return created;
  }, [user]);

  return (
    <ChatSessionContext.Provider
      value={{
        sessions,
        activeSessionId,
        setActiveSessionId,
        refreshSessions,
        startNewChat,
      }}
    >
      {children}
    </ChatSessionContext.Provider>
  );
}

export function useChatSession() {
  return useContext(ChatSessionContext);
}
