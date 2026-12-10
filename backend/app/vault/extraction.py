import re
from dataclasses import dataclass, field

from .parsing import SourcePage


CHUNK_CHARS = 700
LABELS = {
    "skills": "skill", "technical skills": "skill", "core skills": "skill",
    "projects": "project", "personal projects": "project", "selected projects": "project",
    "experience": "work_experience", "work experience": "work_experience",
    "professional experience": "work_experience", "employment": "work_experience",
    "internships": "work_experience", "education": "education", "academic background": "education",
    "achievements": "achievement", "awards": "achievement", "honors": "achievement",
    "technologies": "technology", "tech stack": "technology", "tools": "technology",
    "certifications": "certification", "certificates": "certification", "certification": "certification",
}
NEUTRAL_HEADINGS = {
    "about", "contact", "interests", "languages", "objective", "overview", "profile",
    "references", "summary", "professional summary", "volunteering",
}


@dataclass(frozen=True)
class EvidenceDraft:
    evidence_type: str
    value: str
    excerpt: str
    line_start: int
    line_end: int
    confidence: float


@dataclass(frozen=True)
class ChunkDraft:
    excerpt: str
    page: int | None
    line_start: int
    line_end: int
    evidence: list[EvidenceDraft] = field(default_factory=list)


def split_long_line(line: str):
    while len(line) > CHUNK_CHARS:
        boundary = line.rfind(" ", 0, CHUNK_CHARS + 1)
        if boundary <= 0:
            boundary = CHUNK_CHARS
        yield line[:boundary]
        line = line[boundary:].lstrip()
    if line:
        yield line


def classify(line, context, fallback):
    clean = re.sub(r"^(?:#{1,6}\s+|[-*•]\s+)", "", line).strip()
    label, separator, inline = clean.partition(":")
    heading = label.strip("*_ ").casefold()
    if heading in LABELS:
        category = LABELS[heading]
        return category, inline.strip("*_ ") if separator else "", (category, 0.90)
    if heading in NEUTRAL_HEADINGS or line.startswith("#"):
        return None, "", fallback
    return context[0], clean, context


def chunk_and_extract(pages: list[SourcePage], document_type: str, manual_type: str | None = None) -> list[ChunkDraft]:
    defaults = {"project": ("project", 0.65), "certificate": ("certification", 0.70)}
    fallback = defaults.get(document_type, (None, 0.0))
    context = fallback
    chunks = []
    for page in pages:
        lines: list[tuple[int, str]] = []
        evidence: list[EvidenceDraft] = []
        length = 0
        for number, line in enumerate(page.text.split("\n"), 1):
            if not line:
                continue
            for fragment in split_long_line(line):
                if lines and length + len(fragment) + 1 > CHUNK_CHARS:
                    chunks.append(ChunkDraft("\n".join(value for _, value in lines), page.number,
                                             lines[0][0], lines[-1][0], evidence))
                    lines, evidence, length = [], [], 0
                lines.append((number, fragment))
                length += len(fragment) + 1
                if manual_type:
                    category, value, confidence = manual_type, fragment, 1.0
                else:
                    category, value, context = classify(fragment, context, fallback)
                    confidence = context[1]
                if category and value:
                    values = re.split(r"[,;•]| \| ", value) if category in {"skill", "technology"} and not manual_type else [value]
                    evidence.extend(
                        EvidenceDraft(category, part.strip(), fragment, number, number, confidence)
                        for part in values if part.strip()
                    )
        if lines:
            chunks.append(ChunkDraft("\n".join(value for _, value in lines), page.number,
                                     lines[0][0], lines[-1][0], evidence))
    return chunks
