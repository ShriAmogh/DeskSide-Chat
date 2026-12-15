"use client";

import React, { createContext, useCallback, useContext, useEffect, useState } from "react";
import { ApiError, api } from "./api";
import type { AuthMe, HealthStatus } from "./types";

interface AuthContextValue {
  user: AuthMe | null;
  health: HealthStatus | null;
  loading: boolean;
  error: string | null;
  refreshUser: () => Promise<void>;
  signOut: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | undefined>(undefined);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<AuthMe | null>(null);
  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const refreshUser = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [meRes, healthRes] = await Promise.allSettled([api.getMe(), api.getHealth()]);
      if (healthRes.status === "fulfilled") {
        setHealth(healthRes.value);
      }
      if (meRes.status === "fulfilled") {
        setUser(meRes.value);
      } else {
        const err = meRes.reason;
        if (err instanceof ApiError && err.status === 401) {
          setUser(null);
        } else {
          setUser(null);
          setError(
            err instanceof Error
              ? err.message
              : "Unable to reach the Executive Assistant API."
          );
        }
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refreshUser();
  }, [refreshUser]);

  const signOut = useCallback(async () => {
    try {
      await api.logout();
    } finally {
      setUser(null);
    }
  }, []);

  return (
    <AuthContext.Provider value={{ user, health, loading, error, refreshUser, signOut }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used inside AuthProvider");
  }
  return ctx;
}
