import type { Application, Job } from "../lib";

export const queues = {
  preparation: "Preparation queue", pending_review: "Pending review", approved: "Approved",
  submitted: "Submitted", responses: "Responses received", interviews: "Interviews",
  offers: "Offers", rejections: "Rejections", followups: "Follow ups due", archived: "Archived",
} as const;
export type Queue = keyof typeof queues;
export const followupLabels = { upcoming: "Upcoming", due_today: "Due today", overdue: "Overdue" } as const;
type FollowupState = keyof typeof followupLabels | null;
export type CenterList = { counts: Record<Queue, number>; jobs: (Application & {
  stage: string; due: boolean; relevance: number | null; followup_state: FollowupState;
})[] };

export const replyTypes = {
  interview: "Interview invitation", acknowledgment: "Acknowledgment", rejection: "Rejection",
  information_request: "Information request", uncertain: "Needs review",
} as const;
export type GmailStatus = {
  configured: boolean;
  grants: { send?: { account: string; expires_at: string }; read?: { account: string; expires_at: string } };
  connect: { send?: string; read?: string };
};
export type DraftPackage = {
  revision: number; resume_id: number | null;
  target: { job: { title: string; company: string; location: string; source: string; description: string; application_url: string | null };
    company_source_data: Record<string, string>; match: Job["match"]; relevance: Job["relevance"];
    mandatory_warnings: { requirement: string; status: string }[] };
  cover_letter: string; history: { revision: number; text: string; method: string; created_at: string }[];
  recipient: string | null; subject: string; email: string; style: "short" | "standard";
  include_cover: boolean; candidate_edited: boolean; stale: string | null;
  sources: { text: string; citations: { source: string; excerpt: string; document_id: number | null;
    document_hash: string; page: number | null; line_start: number | null }[] }[];
  method: string; review_token: string | null; sender: string | null; resume_name: string | null; cover_name: string | null;
  notice?: string | null;
  approval: { id: number; digest: string; method: "email" | "portal"; created_at: string; reapply: boolean } | null;
};
export type CenterDetail = {
  job_id: number; title: string; company: string; application_url: string | null;
  tracker: Omit<Application, "id" | "title" | "company">;
  followup_state: FollowupState;
  package: DraftPackage | null;
  attempts: { id: number; channel: string; state: string; recipient: string | null; error: string | null;
    provider_thread_id: string | null; provider_message_id: string | null; updated_at: string }[];
  replies: { id: number; sender: string; subject: string; detected: keyof typeof replyTypes;
    reviewed: keyof typeof replyTypes | null; received_at: string }[];
  followups: { id: number; kind: string; due_on: string | null; subject: string | null; text: string | null; created_at: string }[];
  timeline: { id: string; type: string; status: string; at: string }[];
};

export function displayedTime(value: string) {
  return new Date(/(?:Z|[+-]\d{2}:\d{2})$/.test(value) ? value : value + "Z")
    .toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}
