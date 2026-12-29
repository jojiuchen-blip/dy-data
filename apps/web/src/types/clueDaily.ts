export type DailyTarget = "live" | "test";

export interface DailyRobot {
  target: DailyTarget;
  version: number;
  name: string;
  group_name: string;
  webhook?: string;
  enabled: boolean;
  send_at: string | null;
}

export interface DailySendRequest {
  report_date: string;
  revision: number;
  version: number;
  digest: string;
  action: "send" | "retry" | "correct";
  confirm: true;
}

export interface DailyCounts {
  assigned: number;
  followed: number;
  pending: number;
  ended: number;
  unresolved: number;
  actions: number;
  tasks: number;
  backlog: number;
  overdue: number;
  numerator: number;
  denominator: number;
  appointment: number;
  further_follow_up: number;
  unreachable: number;
  lost: number;
  request_store_change: number;
  legacy: number;
  asof_followed: number;
  asof_pending: number;
  asof_ended: number;
  asof_unresolved: number;
  todo: number;
  waiting_first: number;
  waiting_more: number;
  waiting_contact: number;
  open_appointments: number;
  due_soon: number;
  cumulative: number;
  verified: number;
  linked_verified?: number;
  received: number;
}

interface OrganizationCounts extends DailyCounts {
  activated: number;
  eligible: number;
  month_numerator: number;
  month_cumulative: number;
  month_denominator: number;
}

export interface DailyStore extends OrganizationCounts {
  store_id: string;
  service_store_code?: string;
  name: string;
  region: string;
  rank: number | null;
}

export interface DailySummary extends OrganizationCounts {
  stores: number;
  affected: number;
  inactive_leads: number;
  inactive_new_stores: number;
  inactive_assigned: number;
  inactive_todo: number;
  existing_only: number;
}

export interface DailyOrganization extends DailySummary {
  region: string;
  rank: number | null;
}

export interface DailyOwners {
  account: string;
  report_date: string;
  publication_id: string;
  revision: number;
  source_date: string | null;
  names: Record<string, string>;
}

export interface DailyReport {
  activity_date: string;
  ranking_date: string;
  revision: number;
  publication_id: string;
  published_at: string;
  data_as_of: string | null;
  snapshot_at?: string;
  backfill_only?: boolean;
  month_start: string;
  total: DailySummary;
  centers: DailyOrganization[];
  districts: DailyOrganization[];
  regions: DailyOrganization[];
  stores: DailyStore[];
}

export interface DailyRecipients {
  account: string;
  report_date: string;
  publication_id: string;
  revision: number;
  version: string;
  source_date: string | null;
  matched: number;
  missing: number;
  branches: string[];
  managers: string[];
  mail: {
    owners?: Record<string, string>;
    ranking: Pick<DailyStore, "store_id" | "rank">[];
    total: DailyCounts & { stores: number; affected: number };
  };
  affected_leads: number;
  total_leads: number;
  issues: { store_id: string; reason: string; lead_count: number }[];
}

export interface DailyPoster {
  account: string;
  report_date: string;
  target: DailyTarget;
  revision: number;
  part: number;
  digest: string;
  html: string;
}

export interface DailyView {
  account: string;
  report_date: string;
  target: DailyTarget;
  blocked: string;
  report_blocked: string;
  mail_blocked: string;
  secret_ready: boolean;
  report: DailyReport | null;
  robots: DailyRobot[];
  preview: ({ correction: boolean; parts: string[]; digest: string } & (
    | { mode?: "text" }
    | { mode: "image"; revision: number; snapshot_at: string }
  )) | null;
  receipts: {
    revision: number;
    part: number;
    status: "queued" | "accepted" | "failed" | "unknown";
    group_name: string;
    updated_at: string;
    operator: string;
    attempts: number;
  }[];
}
