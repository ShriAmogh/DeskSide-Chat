import type {
  ApprovalItem,
  ApprovePayload,
  AssistantRules,
  AuditLogEntry,
  AuthMe,
  AvailabilityCheckResult,
  CalendarEventItem,
  CalendarStageOutcome,
  CalendarStageRequest,
  ChatHistoryResponse,
  ChatSession,
  ChatStreamEvent,
  ChatTurnResponse,
  DailyBrief,
  HealthStatus,
  MeetingPrepNote,
  MeetingPrepNoteCreate,
  PrepNoteStatus,
  RejectPayload,
  StagedCalendarEvent,
  SyncResult,
  TriagedEmail,
} from "./types";

export const API_URL = (() => {
  if (process.env.NEXT_PUBLIC_API_URL !== undefined) {
    return process.env.NEXT_PUBLIC_API_URL.replace(/\/+$/, "");
  }
  if (
    typeof window !== "undefined" &&
    window.location.hostname !== "localhost" &&
    window.location.hostname !== "127.0.0.1"
  ) {
    return "";
  }
  if (process.env.VERCEL || process.env.NODE_ENV === "production") {
    return "";
  }
  return "http://localhost:8000";
})();

export class ApiError extends Error {
  status: number;
  detail: string;
  correlationId?: string | null;
  code?: string;
  data?: Record<string, unknown>;

  constructor(
    status: number,
    detail: string,
    correlationId?: string | null,
    code?: string,
    data?: Record<string, unknown>
  ) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.correlationId = correlationId;
    this.code = code;
    this.data = data;
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const response = await fetch(`${API_URL}${path}`, {
    ...init,
    headers,
    credentials: "include",
    cache: "no-store",
  });

  const correlationId = response.headers.get("X-Correlation-ID");

  if (!response.ok) {
    let detail = `Request failed with status ${response.status}`;
    let code: string | undefined;
    let payloadData: Record<string, unknown> | undefined;
    try {
      const data = await response.json();
      if (data && typeof data === "object") {
        payloadData = data as Record<string, unknown>;
      }
      if (typeof data?.code === "string") {
        code = data.code;
      }
      if (typeof data?.detail === "string") {
        detail = data.detail;
      } else if (Array.isArray(data?.detail)) {
        detail = data.detail
          .map((item: { msg?: string }) => item.msg || JSON.stringify(item))
          .join("; ");
      } else if (typeof data?.message === "string") {
        detail = data.message;
      }
    } catch {
      // Ignore JSON parse failure on error responses
    }
    throw new ApiError(response.status, detail, correlationId, code, payloadData);
  }

  if (response.status === 204) {
    return undefined as T;
  }

  const text = await response.text();
  if (!text) {
    return undefined as T;
  }
  return JSON.parse(text) as T;
}

function unwrapList<T>(data: T[] | { items?: T[]; data?: T[]; logs?: T[]; messages?: T[]; approvals?: T[] }): T[] {
  if (Array.isArray(data)) {
    return data;
  }
  if (data.items && Array.isArray(data.items)) return data.items;
  if (data.approvals && Array.isArray(data.approvals)) return data.approvals;
  if (data.messages && Array.isArray(data.messages)) return data.messages;
  if (data.logs && Array.isArray(data.logs)) return data.logs;
  if (data.data && Array.isArray(data.data)) return data.data;
  return [];
}

export function getGoogleSignInUrl(): string {
  return `${API_URL}/api/v1/auth/google/start?redirect=1`;
}

export const api = {
  getHealth: () => request<HealthStatus>("/health"),

  getMe: () => request<AuthMe>("/api/v1/auth/me"),

  logout: () => request<{ status?: string }>("/api/v1/auth/logout", { method: "POST" }),

  disconnectGoogle: () =>
    request<{ status?: string; google_connected?: boolean }>("/api/v1/auth/google", {
      method: "DELETE",
    }),

  syncGmail: () =>
    request<SyncResult>("/api/v1/gmail/sync", {
      method: "POST",
    }),

  getMessages: async (): Promise<TriagedEmail[]> => {
    const res = await request<TriagedEmail[] | { items?: TriagedEmail[]; messages?: TriagedEmail[] }>(
      "/api/v1/gmail/messages"
    );
    return unwrapList(res);
  },

  getApprovals: async (status?: string, limit = 200): Promise<ApprovalItem[]> => {
    const params = new URLSearchParams({ limit: String(limit) });
    if (status) params.set("status", status);
    const res = await request<ApprovalItem[] | { items?: ApprovalItem[]; approvals?: ApprovalItem[] }>(
      `/api/v1/approvals?${params.toString()}`
    );
    return unwrapList(res);
  },

  approveItem: (approvalId: number, payload?: ApprovePayload) =>
    request<ApprovalItem>(`/api/v1/approvals/${approvalId}/approve`, {
      method: "POST",
      body: JSON.stringify(payload ?? {}),
    }),

  rejectItem: (approvalId: number, payload: RejectPayload) =>
    request<ApprovalItem>(`/api/v1/approvals/${approvalId}/reject`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  executeApproval: (approvalId: number) =>
    request<ApprovalItem>(`/api/v1/approvals/${approvalId}/execute`, {
      method: "POST",
    }),

  getDailyBrief: () => request<DailyBrief>("/api/v1/brief/daily"),

  getRules: () => request<AssistantRules>("/api/v1/rules"),

  updateRules: (rules: Partial<AssistantRules>) =>
    request<AssistantRules>("/api/v1/rules", {
      method: "PUT",
      body: JSON.stringify(rules),
    }),

  getAuditLogs: async (limit = 50, offset = 0): Promise<AuditLogEntry[]> => {
    const res = await request<AuditLogEntry[] | { items?: AuditLogEntry[]; logs?: AuditLogEntry[] }>(
      `/api/v1/audit-logs?limit=${limit}&offset=${offset}`
    );
    return unwrapList(res);
  },

  listChatSessions: (limit = 30) =>
    request<ChatSession[]>(`/api/v1/chat/sessions?limit=${limit}`),

  createChatSession: (title?: string) =>
    request<ChatSession>("/api/v1/chat/sessions", {
      method: "POST",
      body: JSON.stringify(title ? { title } : {}),
    }),

  getChatHistory: (limit = 50, sessionId?: string | null) => {
    const qs = new URLSearchParams({ limit: String(limit) });
    if (sessionId) qs.set("session_id", sessionId);
    return request<ChatHistoryResponse>(`/api/v1/chat/messages?${qs.toString()}`);
  },

  sendChatMessage: (message: string, sessionId?: string | null) =>
    request<ChatTurnResponse>("/api/v1/chat/message", {
      method: "POST",
      body: JSON.stringify(sessionId ? { message, session_id: sessionId } : { message }),
    }),

  streamChatMessage: async (
    message: string,
    onEvent: (event: ChatStreamEvent) => void,
    sessionId?: string | null
  ): Promise<ChatTurnResponse> => {
    const response = await fetch(`${API_URL}/api/v1/chat/stream`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "include",
      cache: "no-store",
      body: JSON.stringify(sessionId ? { message, session_id: sessionId } : { message }),
    });

    if (!response.ok) {
      let detail = `Request failed with status ${response.status}`;
      try {
        const errData = await response.json();
        if (typeof errData?.detail === "string") detail = errData.detail;
      } catch {
        // ignore
      }
      throw new ApiError(response.status, detail, response.headers.get("X-Correlation-ID"));
    }

    if (!response.body) {
      return api.sendChatMessage(message, sessionId);
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let finalTurn: ChatTurnResponse | null = null;

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      const frames = buffer.split("\n\n");
      buffer = frames.pop() ?? "";

      for (const frame of frames) {
        for (const line of frame.split("\n")) {
          if (!line.startsWith("data:")) continue;
          const raw = line.slice(5).trim();
          if (!raw) continue;
          const evt = JSON.parse(raw) as ChatStreamEvent;
          onEvent(evt);
          if (evt.type === "error") {
            throw new ApiError(502, evt.detail || "Assistant streaming error");
          }
          if (evt.type === "done" && evt.data) {
            finalTurn = evt.data;
          }
        }
      }
    }

    if (!finalTurn) {
      throw new ApiError(502, "Stream ended without a final assistant response.");
    }
    return finalTurn;
  },

  clearChatHistory: () =>
    request<{ deleted: number }>("/api/v1/chat/messages", {
      method: "DELETE",
    }),

  getCalendarEvents: (params?: {
    time_min?: string;
    time_max?: string;
    days_ahead?: number;
    calendar_id?: string;
    max_results?: number;
  }) => {
    const qs = new URLSearchParams();
    if (params?.time_min) qs.set("time_min", params.time_min);
    if (params?.time_max) qs.set("time_max", params.time_max);
    if (params?.days_ahead !== undefined)
      qs.set("days_ahead", String(params.days_ahead));
    if (params?.calendar_id) qs.set("calendar_id", params.calendar_id);
    if (params?.max_results !== undefined)
      qs.set("max_results", String(params.max_results));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return request<CalendarEventItem[]>(`/api/v1/calendar/events${suffix}`);
  },

  checkCalendarFreeBusy: (payload: {
    start_time: string;
    end_time: string;
    calendar_id?: string;
    timezone?: string;
  }) =>
    request<AvailabilityCheckResult>("/api/v1/calendar/freebusy", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  stageCalendarEvent: (payload: CalendarStageRequest) =>
    request<CalendarStageOutcome>("/api/v1/calendar/stage", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  getStagedCalendarEvents: (limit = 50, offset = 0) =>
    request<StagedCalendarEvent[]>(
      `/api/v1/calendar/staged?limit=${limit}&offset=${offset}`
    ),

  getPrepNotes: (status?: PrepNoteStatus, limit = 50, offset = 0) => {
    const qs = new URLSearchParams({
      limit: String(limit),
      offset: String(offset),
    });
    if (status) qs.set("status", status);
    return request<MeetingPrepNote[]>(
      `/api/v1/calendar/prep-notes?${qs.toString()}`
    );
  },

  createPrepNote: (payload: MeetingPrepNoteCreate) =>
    request<MeetingPrepNote>("/api/v1/calendar/prep-notes", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  updatePrepNoteStatus: (noteId: number, status: PrepNoteStatus) =>
    request<MeetingPrepNote>(`/api/v1/calendar/prep-notes/${noteId}`, {
      method: "PATCH",
      body: JSON.stringify({ status }),
    }),
};
