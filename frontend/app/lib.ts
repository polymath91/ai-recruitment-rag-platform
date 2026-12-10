export const statuses = {
  discovered: "Discovered", saved: "Saved", preparing: "Preparing",
  ready_to_apply: "Ready to apply", applied: "Applied", response_received: "Response received",
  interview: "Interview", offer: "Offer", rejected: "Rejected", withdrawn: "Withdrawn", archived: "Archived",
} as const;
export type Status = keyof typeof statuses;

export const degrees = {
  high_school: "High school", associate: "Associate", bachelor: "Bachelor’s",
  master: "Master’s", doctorate: "Doctorate", other: "Other",
} as const;
export const modes = { unspecified: "Unspecified", remote: "Remote", hybrid: "Hybrid", onsite: "On site" } as const;

export interface ApplicationInput {
  status: Status;
  notes: string;
  applied_on: string | null;
  follow_up_on: string | null;
}
export interface Application extends ApplicationInput {
  id: number;
  title: string;
  company: string;
}

export interface JobInput {
  title: string;
  company: string;
  description: string;
  required_skills: string[];
  preferred_skills: string[];
  experience_requirements: string;
  education_requirements: string;
  minimum_years: number | null;
  minimum_degree: string | null;
  location: string;
  work_mode: string;
  source: string;
  application_url: string | null;
  platforms?: ("linkedin" | "naukri" | "indeed" | "internshala")[];
  discovered_on: string;
}
export interface Match {
  score: number | null;
  assessed_weight: number;
  strong: boolean;
  breakdown: Record<string, { points: number | null; weight: number }>;
  matched_skills: string[];
  missing_skills: string[];
  uncertain: string[];
  eligibility: { requirement: string; status: "met" | "not_met" | "unverified" }[];
}
export interface Job extends JobInput {
  id: number;
  match: Match;
  application: ApplicationInput;
  discovery?: {
    provider: "greenhouse" | "lever" | "manual" | "csv" | "json";
    last_seen: string;
    unavailable: boolean;
    dismissed: boolean;
    department?: string;
    employment_type?: string;
    salary?: string;
    published_at?: string;
    source_updated_at?: string;
    observations: { provider: string; board: string; external_id: string; last_seen: string; misses: number }[];
  } | null;
  experience_level?: "internship" | "entry" | "mid" | "senior" | null;
  profile_level?: string | null;
  relevance?: {
    score: number | null;
    profile_score: number | null;
    evidence_score: number | null;
    evidence: { chunk_id: number; score: number; source: { document_id: number; name: string }; excerpt: string }[];
  };
}

export interface Education { institution: string; field: string; degree: string; graduation_year: number | null }
export interface Experience {
  title: string; organization: string; kind: string; start_date: string; end_date: string | null; description: string;
}
export interface Project { name: string; description: string; skills: string[] }
export interface Profile {
  name: string; email: string | null; phone: string; summary: string; skills: string[];
  education: Education[]; experience: Experience[]; projects: Project[];
  target_roles: string[]; preferred_locations: string[]; remote_preference: string; experience_level: string;
  job_type: string; freshness_days: number;
}

interface Activity {
  id: number; job_id: number; title: string; company: string; kind: string;
  status: Status; created_at: string;
}
export interface DashboardData {
  total_jobs: number;
  strong_matches: number;
  eligible_matches: number;
  awaiting_review: number;
  agent_activity: { job_id: number; title: string; company: string; action: string | null } | null;
  saved_jobs: number;
  applications_submitted: number;
  prepared_applications: number;
  confirmed_submissions: number;
  interview_count: number;
  recent_application_activity: Activity[];
  recent_activity: Activity[];
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  const headers = new Headers(init?.headers);
  if (typeof init?.body === "string" && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  try {
    response = await fetch("/api" + path, {
      ...init,
      cache: "no-store",
      headers,
    });
  } catch {
    throw new Error("Could not reach HirePilot. Check that both local servers are running.");
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    const detail = body?.detail;
    const message = Array.isArray(detail)
      ? detail.map((item) => item.loc.slice(1).join(" · ").replaceAll("_", " ") + ". " + item.msg).join(" ")
      : detail;
    throw new Error(message || "Could not complete the request. Check the local backend and try again.");
  }
  return response.status === 204 ? undefined as T : response.json();
}

export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "Something went wrong.";
}

export function localDate(): string {
  const today = new Date();
  return [today.getFullYear(), today.getMonth() + 1, today.getDate()]
    .map((value) => String(value).padStart(2, "0")).join("-");
}

export function formatDate(value: string): string {
  return new Date(value.length === 10 ? value + "T00:00:00" : value).toLocaleDateString(undefined, {
    month: "short", day: "numeric", year: "numeric",
  });
}

export function tags(value: string): string[] {
  return value.split(",").map((item) => item.trim()).filter(Boolean);
}
