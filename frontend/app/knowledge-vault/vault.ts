export const uploadTypes = {
  resume: "Resume", text: "Text or Markdown", project: "Project documentation", certificate: "Certificate",
} as const;

export const documentTypes = { ...uploadTypes, manual: "Manual evidence" } as const;

export const evidenceTypes = {
  skill: "Skill", project: "Project", work_experience: "Work experience", education: "Education",
  achievement: "Achievement", technology: "Technology", certification: "Certification",
} as const;

export interface VaultDocument {
  id: number;
  name: string;
  document_type: keyof typeof documentTypes;
  file_format: string;
  size_bytes: number;
  content_hash: string;
  ingested_at: string;
  processed_at: string;
  status: "ready" | "failed";
  processing_error: string | null;
}

export interface Source {
  document_id: number;
  name: string;
  document_type: keyof typeof documentTypes;
  page: number | null;
  line_start: number;
  line_end: number;
}

export interface Evidence {
  id: number;
  evidence_type: keyof typeof evidenceTypes;
  value: string;
  excerpt: string;
  confidence: number;
  source: Source;
  review: "unreviewed" | "approved" | "rejected";
}

export interface VaultDetail extends VaultDocument {
  extracted_text: string;
  chunk_count: number;
  evidence: Evidence[];
}

export interface SearchHit {
  chunk_id: number;
  score: number;
  source: Source;
  excerpt: string;
  evidence_ids: number[];
}

export function sourceLocation(source: Source) {
  const lines = source.line_start === source.line_end
    ? "Line " + source.line_start : "Lines " + source.line_start + "–" + source.line_end;
  return source.page === null ? lines : "Page " + source.page + " · " + lines;
}

export const maxDocumentBytes = 8 * 1024 * 1024;
