export const sectionLabels = {
  contact: "Contact information", summary: "Professional Summary", skills: "Technical Skills",
  experience: "Work Experience", projects: "Relevant Projects", education: "Education",
  certifications: "Certifications", achievements: "Achievements",
} as const;
export const templates = { classic: "Classic ATS", modern: "Modern Professional", compact: "Compact Engineering" } as const;
export type Section = keyof typeof sectionLabels;
export type Template = keyof typeof templates;
export type Method = "deterministic" | "ollama" | "openai_compatible";

export interface Citation {
  evidence_id: string; document_id: number | null; document_hash: string; source: string; excerpt: string;
  page: number | null; line_start: number | null; line_end: number | null; approved: boolean;
}
export interface Claim { text: string; citations: Citation[] }
export interface Target {
  job_id: number | null; role: string; company: string; required: string[]; preferred: string[];
  responsibilities: string[]; experience: string[]; education: string[]; projects: string[];
  matched: string[]; missing: string[]; keywords: string[];
  eligibility: { requirement: string; status: string }[]; uncertain: string[];
}
export interface Analysis {
  target: Target;
  evidence: { id: number; kind: string; text: string; score: number; citation: Citation }[];
  retrieval_issue: string | null;
}
export interface Summary {
  id: number; title: string; template: Template; status: "draft" | "approved" | "rejected"; method: Method;
  company: string; role: string; job_id: number | null; updated_at: string; one_page: boolean; revision: number;
}
export interface Quality {
  required_supported: string[]; preferred_supported: string[]; missing: string[];
  unsupported: string[]; unreviewed: string[]; keyword_hits: string[]; keywords_total: number;
  project_coverage: string[]; eligibility: string[]; formatting: string[];
  checks?: {
    page_count: number; one_page_fit: boolean; text_overflow: boolean; unbalanced_second_page: boolean;
    section_spacing_ok: boolean; pdf_text_ok: boolean; pdf_docx_consistent: boolean;
    duplicate_content: string[]; project_consistency: string[]; missing_contact: string[];
  };
}
export interface Version extends Summary {
  quality: Quality; context: Target; content: Record<Section, Claim[]>; explanation: string[];
}
export type Providers = Record<Method, { available: boolean; external: boolean; model?: string }>;
export const methods: Record<Method, string> = {
  deterministic: "Deterministic", ollama: "Local Ollama", openai_compatible: "OpenAI compatible",
};
export const sections = Object.keys(sectionLabels) as Section[];

export function locationText(citation: Citation) {
  const parts = [];
  if (citation.page) parts.push("Page " + citation.page);
  if (citation.line_start) parts.push("Line " + citation.line_start);
  return parts.join(" · ");
}
