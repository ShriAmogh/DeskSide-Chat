export type SensitivityLevel = "ROUTINE" | "SENSITIVE";
export type AuditSensitivityLevel = SensitivityLevel | "SYSTEM";

export type ApprovalStatus =
  | "pending_approval"
  | "approved"
  | "rejected"
  | "escalated"
  | "executed"
  | "failed";

export type ApprovalActionType =
  | "gmail_send_draft"
  | "gmail_escalated_review"
  | "calendar_create_event";

export interface AuthMe {
  principal_id: string;
  email: string;
  display_name: string | null;
  google_connected: boolean;
  calendar_connected: boolean;
  scopes: string[];
}

export interface HealthStatus {
  status: string;
  poller_enabled?: boolean;
  poller_running?: boolean;
  poll_interval_seconds?: number;
  last_poll_at?: string | null;
  last_error?: string | null;
}

export interface TriagedEmail {
  id: number;
  principal_id: string;
  gmail_message_id: string;
  gmail_thread_id: string;
  sender_email: string;
  sender_name: string | null;
  subject: string;
  redacted_summary: string | null;
  received_at: string;
  classification: SensitivityLevel;
  sensitivity_reasons: string[];
  triage_status: "triaged" | "draft_staged" | "escalated" | "resolved" | "ignored";
  correlation_id: string;
  created_at: string;
}

export interface ApprovalItem {
  id: number;
  principal_id: string;
  triaged_email_id: number | null;
  action_type: ApprovalActionType;
  sensitivity_level: SensitivityLevel;
  status: ApprovalStatus;
  gmail_draft_id: string | null;
  gmail_thread_id: string | null;
  recipient_email: string | null;
  subject: string | null;
  draft_body: string | null;
  escalation_note: string | null;
  approved_by: string | null;
  approved_at: string | null;
  executed_at: string | null;
  rejection_reason: string | null;
  correlation_id: string;
  created_at: string;
  updated_at: string;
  // Optional enriched fields if returned by backend
  sender_email?: string | null;
  sender_name?: string | null;
  redacted_summary?: string | null;
  sensitivity_reasons?: string[];
  original_subject?: string | null;
  staged_event?: StagedCalendarEvent | null;
}

export interface AuditLogEntry {
  id: number;
  principal_id: string;
  correlation_id: string;
  action_type: string;
  sensitivity_level: AuditSensitivityLevel;
  approval_status: string;
  payload_summary: Record<string, unknown>;
  created_at: string;
}

export interface AssistantRules {
  principal_id?: string;
  access_permissions: Record<string, boolean>;
  sensitivity_keywords: string[];
  vip_senders: string[];
  reply_templates: Record<string, string>;
  daily_brief_time: string;
  timezone: string;
  updated_at?: string;
}

export interface DailyBriefCounts {
  total_triaged?: number;
  routine_count?: number;
  sensitive_count?: number;
  pending_approvals_count?: number;
  escalated_count?: number;
  escalated_checkpoints?: number;
  sent_count?: number;
  // Alternate keys some backends use
  routine?: number;
  sensitive?: number;
  pending_approvals?: number;
  escalated?: number;
  drafts_sent?: number;
  executed?: number;
}

export interface DailyBriefItem {
  id?: number | string;
  approval_id?: number;
  subject?: string;
  sender_email?: string;
  recipient_email?: string;
  reason?: string;
  escalation_note?: string;
  sensitivity_reasons?: string[];
  redacted_summary?: string;
  summary?: string;
  status?: string;
  created_at?: string;
  title?: string;
  detail?: string;
}

export interface DailyBrief {
  principal_id?: string;
  generated_at?: string;
  brief_date?: string;
  date?: string;
  timezone?: string;
  daily_brief_time?: string;
  summary?: string;
  counts?: DailyBriefCounts;
  // Flat count fallbacks
  total_triaged?: number;
  routine_count?: number;
  sensitive_count?: number;
  pending_approvals_count?: number;
  escalated_count?: number;
  sent_count?: number;
  escalated_items?: DailyBriefItem[];
  staged_drafts?: DailyBriefItem[];
  pending_drafts?: DailyBriefItem[];
  follow_up_items?: Array<DailyBriefItem | string>;
  follow_ups?: Array<DailyBriefItem | string>;
  follow_up_reminders?: Array<DailyBriefItem | string>;
  calendar_connected?: boolean;
  todays_events?: CalendarEventItem[];
  upcoming_prep_notes?: MeetingPrepNote[];
  calendar_phase_2_notice?: string | null;
  calendar_placeholder?: {
    phase?: string;
    status?: string;
    note?: string;
  };
}

export interface SyncResult {
  principal_id?: string;
  synced_messages?: number;
  routine_staged?: number;
  sensitive_escalated?: number;
  skipped_existing?: number;
  used_fallback?: boolean;
  correlation_id?: string;
  status?: string;
  synced_at?: string;
  processed_count?: number;
  new_messages?: number;
  drafts_staged?: number;
  escalated_count?: number;
  history_id?: string | null;
  detail?: string;
}

export interface ApprovePayload {
  subject?: string;
  draft_body?: string;
}

export interface RejectPayload {
  rejection_reason: string;
}

export interface ChatEmailRef {
  index: number;
  gmail_message_id: string;
  gmail_thread_id: string;
  subject: string;
  sender_email: string;
  sender_name: string | null;
  received_at: string | null;
}

export interface ChatToolCall {
  name: string;
  args?: Record<string, unknown>;
}

export interface ChatMessage {
  id: number;
  principal_id: string;
  role: "user" | "assistant";
  content: string;
  tool_calls: ChatToolCall[];
  email_refs: ChatEmailRef[];
  approval_id: number | null;
  correlation_id: string;
  created_at: string;
}

export interface ChatSession {
  id: string;
  principal_id: string;
  title: string;
  created_at: string;
  updated_at: string;
}

export interface ChatHistoryResponse {
  session_id?: string | null;
  messages: ChatMessage[];
  approvals: Record<string, ApprovalItem>;
}

export interface ChatTurnResponse {
  session_id?: string | null;
  user_message: ChatMessage;
  assistant_message: ChatMessage;
  approval_item: ApprovalItem | null;
}

export interface ChatStreamEvent {
  type: "status" | "tool_start" | "tool_done" | "done" | "error";
  step?: string;
  tool?: string;
  label?: string;
  data?: ChatTurnResponse;
  detail?: string;
}

export type PrepNoteStatus = "active" | "completed" | "dismissed";

export interface CalendarEventItem {
  id: string;
  calendar_id: string;
  summary: string;
  description: string | null;
  location: string | null;
  start_time: string;
  end_time: string;
  is_all_day: boolean;
  transparency: string;
  status: string;
  html_link: string | null;
  meet_link: string | null;
  attendees: string[];
}

export interface BusyInterval {
  start: string;
  end: string;
}

export interface SuggestedSlot {
  start_time: string;
  end_time: string;
}

export interface AvailabilityCheckResult {
  calendar_id: string;
  time_min: string;
  time_max: string;
  is_free: boolean;
  conflicting_events: CalendarEventItem[];
  busy_intervals: BusyInterval[];
  suggested_slots: SuggestedSlot[];
  checked_at: string;
}

export interface CalendarStageRequest {
  summary: string;
  start_time: string;
  end_time: string;
  timezone?: string | null;
  calendar_id?: string;
  description?: string | null;
  location?: string | null;
  attendees?: string[];
  add_google_meet?: boolean;
  triaged_email_id?: number | null;
}

export interface StagedCalendarEvent {
  id: number;
  principal_id: string;
  approval_id: number;
  triaged_email_id: number | null;
  calendar_id: string;
  summary: string;
  description: string | null;
  location: string | null;
  start_time: string;
  end_time: string;
  timezone: string;
  attendees: string[];
  add_google_meet: boolean;
  freebusy_checked_at: string;
  google_event_id: string | null;
  html_link: string | null;
  meet_link: string | null;
  created_at: string;
  updated_at: string;
}

export interface CalendarStageOutcome {
  approval_item: ApprovalItem;
  staged_event: StagedCalendarEvent;
  availability: AvailabilityCheckResult;
}

export interface CalendarClashDetail {
  detail: string;
  conflicting_events: CalendarEventItem[];
  busy_intervals: BusyInterval[];
  suggested_slots: SuggestedSlot[];
}

export interface MeetingPrepNote {
  id: number;
  principal_id: string;
  google_event_id: string | null;
  event_summary: string;
  event_start: string | null;
  prep_notes: string;
  reminder_at: string | null;
  status: PrepNoteStatus;
  correlation_id: string;
  created_at: string;
  updated_at: string;
}

export interface MeetingPrepNoteCreate {
  google_event_id?: string | null;
  event_summary: string;
  event_start?: string | null;
  prep_notes: string;
  reminder_at?: string | null;
}
