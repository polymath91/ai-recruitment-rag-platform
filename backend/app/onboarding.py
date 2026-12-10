from hashlib import sha256
import json
import re
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import EmailStr, TypeAdapter, ValidationError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from . import repository as repo
from .application_center.models import CandidateLinks
from .application_center.schemas import LinksInput
from .discovery.providers import safe_application_url
from .resume.tailoring import TECH, meaningful_lines, terms_in
from .schemas import EducationInput, ExperienceInput, Input, ProfileInput, ProjectInput
from .vault.parsing import DocumentError, parse_document
from .vault.routes import PrivateJSON, read_document_upload, vault_session
from .vault.service import begin_vault_write


router = APIRouter(prefix="/api/profile", default_response_class=PrivateJSON)
SECTIONS = {"skills": {"skills", "technical skills", "technologies"}, "summary": {"summary", "professional summary", "profile"},
            "education": {"education", "academic background"}, "experience": {"experience", "work experience", "professional experience", "employment", "internships"},
            "projects": {"projects", "personal projects", "academic projects"}}
STOP_SECTIONS = {"certifications", "awards", "interests", "languages", "references", "achievements"}
DEGREES = {"bachelor": r"\bbachelor\w*|\bb\.?\s?(?:tech|eng|sc|e)(?![a-z])|\bbca\b",
           "master": r"\bmaster\w*|\bm\.?\s?(?:tech|eng|sc)(?![a-z])|\bmba\b|\bmca\b",
           "doctorate": r"\b(?:ph\.?d|doctorate)\b", "associate": r"\bassociate degree\b", "high_school": r"\bhigh school\b"}
ISO = r"\d{4}-\d{2}-\d{2}"
DATES = re.compile(rf"({ISO})\s*(?:to|[–—-])\s*({ISO}|present|current|ongoing)", re.I)
URL = re.compile(r"(?:https://|www\.|github\.com/|linkedin\.com/)[^\s<>{}|]+", re.I)
EMAIL = TypeAdapter(EmailStr)


class ResumeReview(Input):
    profile: ProfileInput
    links: LinksInput
    revision: str


def snapshot(session):
    profile = repo.get_profile(session)
    links = session.get(CandidateLinks, profile.id) if profile else None
    fields = {key: getattr(links, key) if links else None for key in ("portfolio", "github", "linkedin")}
    data = repo.profile_data(profile, include_search_preferences=True) if profile else None
    revision = sha256(json.dumps([data, fields, profile.updated_at if profile else None], sort_keys=True, default=str).encode()).hexdigest()
    return data, fields, revision


def parse_profile(pages):
    groups = {key: [] for key in ("header", *SECTIONS)}
    section = "header"
    for line in meaningful_lines("\n".join(page.text for page in pages)):
        heading = line.casefold().rstrip(":")
        if match := next((key for key, labels in SECTIONS.items() if heading in labels), None):
            section = match
        elif heading in STOP_SECTIONS:
            section = "skip"
        elif section != "skip":
            groups[section].append(line)

    header = groups["header"][:12]
    result = {"summary": "\n".join(groups["summary"])[:12000], "skills": [], "education": [], "experience": [], "projects": []}
    unmatched, links = [], {}
    explicit = next((line.partition(":")[2].strip() for line in header
                     if line.partition(":")[0].casefold() in {"name", "full name"}), None)
    for line in ([explicit] if explicit else header[:1]):
        if (re.fullmatch(r"[^\W\d_]+(?:[ .’'\-]+[^\W\d_]+){1,4}", line) and len(line) <= 160
                and (explicit or not re.search(r"\b(?:resume|curriculum|vitae|engineer|developer|intern|student|designer|analyst|computer science)\b", line, re.I))):
            result["name"] = line
            break
    for raw in re.findall(r"[\w.+-]+@[\w.-]+\.[a-z]{2,}", "\n".join(header), re.I):
        try:
            result["email"] = EMAIL.validate_python(raw)
            break
        except ValidationError:
            continue
    for line in header:
        for raw in re.findall(r"(?<![\w/])\+?\d[\d ()-]{6,20}\d(?![\w/])", line):
            if 10 <= sum(char.isdigit() for char in raw) <= 15:
                result["phone"] = raw.strip()
                break
        if result.get("phone"):
            break
    for line in header:
        for raw in URL.findall(line):
            raw = raw.rstrip(".,;)]")
            url = raw if raw.lower().startswith("https://") else "https://" + raw
            try:
                if not safe_application_url(url) or len(url) > 2048:
                    continue
                host = urlsplit(url).hostname
                if host in {"github.com", "www.github.com"} and len(urlsplit(url).path.strip("/").split("/")) == 1 and urlsplit(url).path.strip("/"):
                    links.setdefault("github", url)
                elif host in {"linkedin.com", "www.linkedin.com"} and urlsplit(url).path.strip("/"):
                    links.setdefault("linkedin", url)
                elif re.search(r"\b(?:portfolio|website)\b", line, re.I):
                    links.setdefault("portfolio", url)
            except ValueError:
                continue
    for line in groups["skills"]:
        values = line.split(":", 1)[-1]
        result["skills"].extend(part.strip() for part in re.split(r"[,;|•]", values) if 0 < len(part.strip()) <= 120)
    result["skills"] = repo.unique_tags(result["skills"])[:60]

    # Pair adjacent degree and institution lines when both have explicit labels.
    education_lines = groups["education"]
    paired = []
    for line in education_lines:
        has_degree = any(re.search(pattern, line, re.I) for pattern in DEGREES.values())
        is_school = bool(re.search(r"\b(?:university|college|institute|school|academy)\b", line, re.I))
        if paired and "|" not in paired[-1] and "|" not in line and (
            has_degree and re.search(r"\b(?:university|college|institute|school|academy)\b", paired[-1], re.I)
            or is_school and any(re.search(pattern, paired[-1], re.I) for pattern in DEGREES.values())
        ):
            paired[-1] += " | " + line
        elif paired and " | " in paired[-1] and re.fullmatch(r"(?:expected |graduation\s*:?\s*)?(?:19|20)\d{2}", line, re.I):
            paired[-1] += " | " + line
        else:
            paired.append(line)
    groups["education"] = paired

    for key, model in (("education", EducationInput), ("experience", ExperienceInput), ("projects", ProjectInput)):
        for line in groups[key][:50]:
            columns = [part.strip() for part in re.split(r"\s*\|\s*|\s+[–—]\s+|\s+-\s+", line)]
            item = None
            if key == "education" and len(columns) > 1:
                degree_index = next(((i, code) for i, part in enumerate(columns) for code, pattern in DEGREES.items()
                                     if re.search(pattern, part, re.I)), None)
                if degree_index:
                    idx, degree = degree_index
                    institution = next((part for i, part in enumerate(columns) if i != idx and re.search(r"\b(?:university|college|institute|school|academy)\b", part, re.I)), None)
                    if not institution:
                        institution = next((part for i, part in enumerate(columns) if i != idx and re.search(r"[a-z]{3}", part, re.I)
                                            and not re.search(r"\b(?:computer science|engineering|graduation|expected|present)\b", part, re.I)), None)
                    if institution:
                        year_values = re.findall(r"\b(?:19|20)\d{2}\b", line)
                        expected = re.search(r"\b(?:expected(?: graduation)?|graduation(?: year)?)\s*:?\s*((?:19|20)\d{2})\b", line, re.I)
                        unlabeled_year = len(set(year_values)) == 1 and not re.search(r"\b(?:since|start(?:ed|ing)?|from|enrolled|present)\b", line, re.I)
                        year = expected[1] if expected else year_values[0] if unlabeled_year else None
                        field = re.sub(DEGREES[degree], "", columns[idx], count=1, flags=re.I).strip(" .,:-()")
                        field = re.sub(r"\s*\(?(?:expected|graduation).*?$", "", field, flags=re.I).strip(" .,:-()")
                        item = dict(institution=institution, degree=degree, field=field, graduation_year=int(year) if year else None)
            if key == "experience" and len(columns) >= 2 and (dates := DATES.search(line)) and dates.start() >= len(columns[0]) + len(columns[1]):
                after = line[dates.end():].strip(" |–—-")
                item = dict(title=columns[0], organization=columns[1], kind="internship" if re.search(r"\bintern(?:ship)?\b", columns[0], re.I) else "employment",
                            start_date=dates[1], end_date=dates[2] if dates[2][0].isdigit() else None, description=after)
            if key == "projects":
                parts = re.split(r"\s*:\s*", line, maxsplit=1) if len(columns) == 1 else columns
                if len(parts) > 1:
                    detail = " | ".join(parts[1:])
                    item = dict(name=parts[0], description=detail, skills=terms_in(detail, TECH))
            if item:
                try:
                    result[key].append(model.model_validate(item).model_dump())
                    continue
                except ValidationError:
                    pass
            unmatched.append({"section": key, "text": line[:300]})
    return result, links, unmatched[:30]


@router.post("/resume-preview")
async def resume_preview(request: Request, encoded_name: Annotated[str, Header(alias="X-Document-Name", min_length=1, max_length=2400)]):
    _, format_name, content = await read_document_upload(request, encoded_name, formats={"pdf", "docx"})

    def preview():
        try:
            pages = parse_document(content, format_name)
        except DocumentError as error:
            raise HTTPException(422, str(error)) from error
        if not any(page.text.strip() for page in pages):
            raise HTTPException(422, "Use a PDF or DOCX with selectable text.")
        with Session(request.app.state.engine) as session:
            saved, current_links, revision = snapshot(session)
        extracted, links, unmatched = parse_profile(pages)
        return {"extracted": extracted, "links": links, "unmatched": unmatched, "saved": saved,
                "saved_links": current_links, "revision": revision}

    return await run_in_threadpool(preview)


@router.put("/resume-review")
def save_resume_review(data: ResumeReview, session=Depends(vault_session)):
    begin_vault_write(session)
    if snapshot(session)[2] != data.revision:
        raise HTTPException(409, "Your saved profile changed. Preview the resume again to review the latest values.")
    profile = repo.save_profile(session, data.profile)
    links = session.get(CandidateLinks, profile.id) or CandidateLinks(profile_id=profile.id)
    links.portfolio = str(data.links.portfolio) if data.links.portfolio else None
    links.github = str(data.links.github) if data.links.github else None
    session.add(links)
    session.commit()
    return repo.profile_data(profile, include_search_preferences=True)
