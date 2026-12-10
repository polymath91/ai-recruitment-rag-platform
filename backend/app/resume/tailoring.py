import json
import re
from datetime import date
from hashlib import sha256

from fastapi import HTTPException
from sqlalchemy import select

from .. import models as core, repository
from ..application_center.models import CandidateLinks
from ..matching import match
from ..vault.embeddings import EmbeddingUnavailable
from ..vault.models import EvidenceRecord, EvidenceRejection, VaultChunk, VaultDocument
from ..vault.retrieval import EvidenceRetriever
from .exporting import inspect_exports, split_bullets
from .models import ResumeEvidenceApproval
from .providers import HTTPGenerationProvider, ProviderFailure, configuration
from .schemas import Citation, Claim, SECTIONS, TargetInput


TECH = (
    "Python", "JavaScript", "TypeScript", "Java", "Kotlin", "Swift", "Dart", "Go", "Rust", "C++", "C#",
    ".NET", "HTML", "CSS", "React", "React.js", "Next.js", "Vue", "Angular", "Node.js", "Flutter", "Firebase",
    "FastAPI", "Django", "Spring Boot", "SQL", "PostgreSQL", "SQLite", "MySQL", "MongoDB", "Redis",
    "AWS", "Azure", "GCP", "Docker", "Kubernetes", "Terraform", "Linux", "Git", "REST", "GraphQL",
    "CI/CD", "Pytest", "Jest", "Playwright", "PowerShell", "Figma", "Power BI", "Excel", "Tableau", "Pandas",
    "NumPy", "PyTorch", "TensorFlow", "scikit-learn", "Machine Learning", "Deep Learning", "NLP",
    "Natural Language Processing", "Computer Vision", "RAG", "Retrieval-Augmented Generation",
    "Retrieval Augmented Generation", "LLM", "LLMs", "Large Language Model", "Large Language Models",
    "Generative AI", "Gen AI", "GenAI", "Agentic AI", "AI Agents", "Agentic Workflows",
    "Prompt Engineering", "LangChain", "LangGraph", "LlamaIndex", "Hugging Face", "Transformers",
    "OpenAI", "Vector Database", "Vector Databases", "Embeddings", "Fine-tuning", "MLOps",
)
SECTION_FOR = {
    "skill": "skills", "technology": "skills", "project": "projects", "work_experience": "experience",
    "education": "education", "achievement": "achievements", "certification": "certifications",
}
DEGREES = {
    "high_school": "High school", "associate": "Associate degree", "bachelor": "Bachelor’s degree",
    "master": "Master’s degree", "doctorate": "Doctorate", "other": "Education",
}
SUSPICIOUS = re.compile(
    r"(?i)(ignore .{0,40}(instruction|prompt)|system prompt|developer message|as an ai|"
    r"you are chatgpt|\b(?:output|fabricate|invent|add)\b.{0,35}\b(?:claim|instruction|fake|json)\b)"
)
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f]")
FIRST_PERSON_ACTION = re.compile(
    r"^I (?=(?:built|created|designed|developed|implemented|maintained|managed|led|tested|deployed|wrote|improved)\b)",
    re.IGNORECASE,
)


def terms_in(text, terms):
    return [
        term for term in terms
        if re.search(r"(?<![\w.+#])" + re.escape(term) + r"(?![\w+#]|\.[\w])", text, re.IGNORECASE)
    ]


def meaningful_lines(text):
    return [
        line for part in text.splitlines()
        if (line := part.strip().lstrip("•-*# ").strip()) and not SUSPICIOUS.search(line) and not CONTROL.search(line)
    ]


def analyze_target(db, payload: TargetInput, profile) -> dict:
    if payload.job_id:
        job = db.get(core.Job, payload.job_id)
        if job is None:
            raise HTTPException(404, "Job not found.")
        data = repository.job_data(job)
        role, company, description = data["title"], data["company"], data["description"]
    else:
        data = None
        role, company, description = payload.role, payload.company, payload.description
    required, preferred, responsibilities, experience, education, projects = [], [], [], [], [], []
    candidate_terms = [item.name for item in profile.skills] if profile else []
    vocabulary = repository.unique_tags(list(TECH) + candidate_terms)
    group = ""
    for line in meaningful_lines(description):
        key, colon, tail = line.partition(":")
        heading = key.casefold().strip()
        sections = {
            "required": "required", "required skills": "required", "required technical skills": "required",
            "requirements": "required", "minimum qualifications": "required", "qualifications": "required",
            "preferred": "preferred", "preferred skills": "preferred", "nice to have": "preferred",
            "responsibilities": "responsibilities", "what you will do": "responsibilities",
            "experience requirements": "experience", "experience": "experience", "education": "education",
            "education requirements": "education", "projects": "projects", "relevant projects": "projects",
        }
        if heading in sections:
            group = sections[heading]
            if not colon or not tail.strip():
                continue
            line = tail.strip()
        lower = line.casefold()
        optional = group == "preferred" or bool(re.search(r"\b(preferred|optional|bonus|nice to have)\b", lower))
        mandatory = group == "required" or bool(re.search(r"\b(required|must have|mandatory|minimum)\b", lower))
        if optional or mandatory:
            skills = terms_in(line, vocabulary)
            if colon and heading in {"required skills", "required technical skills", "preferred skills"}:
                skills += [tag.strip() for tag in line.split(",") if re.fullmatch(r"[\w./+# -]{1,36}", tag.strip())]
            (preferred if optional else required).extend(skills)
        if group == "responsibilities":
            responsibilities.append(line[:500])
        if group == "experience" or re.search(r"\b\d+\+?\s+years?\b", lower):
            experience.append(line[:500])
        if group == "education" or re.search(r"\b(degree|bachelor|master|doctorate|phd)\b", lower):
            education.append(line[:500])
        if group == "projects" or re.search(r"\b(project|portfolio)s?\b", lower):
            projects.append(line[:500])
    if data:
        required = data["required_skills"] or required
        preferred = data["preferred_skills"] or preferred
        experience = ([data["experience_requirements"][:500]] if data["experience_requirements"] else []) + experience
        education = ([data["education_requirements"][:500]] if data["education_requirements"] else []) + education
        if data["minimum_years"] is not None:
            experience.insert(0, f'{data["minimum_years"]:g} years minimum')
        if data["minimum_degree"]:
            education.insert(0, DEGREES[data["minimum_degree"]])
    required = repository.unique_tags(required)[:60]
    required_keys = {repository.normalized(term) for term in required}
    preferred = [term for term in repository.unique_tags(preferred) if repository.normalized(term) not in required_keys][:60]
    result = match(data, profile, date.today()) if data else None
    known = {repository.normalized(term) for term in candidate_terms}
    if profile:
        known.update(repository.normalized(tag.name) for project in profile.projects for tag in project.skills)
    return {
        "job_id": payload.job_id, "role": role, "company": company,
        "required": required, "preferred": preferred, "responsibilities": list(dict.fromkeys(responsibilities))[:12],
        "experience": list(dict.fromkeys(experience))[:12], "education": list(dict.fromkeys(education))[:12],
        "projects": list(dict.fromkeys(projects))[:12],
        "keywords": repository.unique_tags(required + preferred + terms_in(" ".join(meaningful_lines(description)), vocabulary))[:90],
        "matched": [term for term in required + preferred if repository.normalized(term) in known],
        "missing": [term for term in required + preferred if repository.normalized(term) not in known],
        "eligibility": result["eligibility"] if result else [],
        "uncertain": result["uncertain"] if result else [
            "Verify the pasted qualification: " + item for item in (experience + education)[:12]
        ],
    }


def vault_rows(db, ids):
    if not ids:
        return []
    return db.execute(
        select(EvidenceRecord, VaultChunk, VaultDocument, ResumeEvidenceApproval)
        .join(VaultChunk, VaultChunk.id == EvidenceRecord.chunk_id)
        .join(VaultDocument, VaultDocument.id == VaultChunk.document_id)
        .outerjoin(ResumeEvidenceApproval, ResumeEvidenceApproval.evidence_id == EvidenceRecord.id)
        .where(EvidenceRecord.id.in_(ids), EvidenceRecord.id.not_in(select(EvidenceRejection.evidence_id)))
    ).all()


def citation_for(record, chunk, document, approved) -> Citation:
    return Citation(
        evidence_id=f"vault:{record.id}", document_id=document.id, document_hash=document.content_hash,
        source=document.name, excerpt=record.excerpt, page=chunk.page, line_start=record.line_start,
        line_end=record.line_end, approved=approved is not None,
    )


METADATA_LINE = re.compile(
    r"^(?:status|source references?)\s*:|\b(?:README|ARCHITECTURE|FEATURES)\.md\b|"
    r"\bDeveloper_Portfolio_Report\.md\b|\bpage \d+,\s*\w+\s+entry\b",
    re.I,
)
GENERIC_PROJECT_WORDS = {
    "app", "application", "platform", "tool", "system", "project", "automation", "management",
    "offline", "personal", "agentic", "local", "business", "research", "study", "prototype",
    "based", "using", "with", "for", "and", "the", "interactive", "developer", "engineering",
}
CONFLICTING_PROJECT_ARCHETYPES = (
    ("portfolio", ("interactive engineering portfolio", "developer portfolio", "personal portfolio")),
)


def project_description_consistent(name: str, skills: list[str], description: str) -> bool:
    desc = " ".join((description or "").split())
    if not desc:
        return True
    low_name = name.casefold()
    low_desc = desc.casefold()
    for archetype, markers in CONFLICTING_PROJECT_ARCHETYPES:
        if archetype not in low_name and any(marker in low_desc for marker in markers) and "resume generation" in low_desc:
            return False
    if len(desc) < 80:
        return True
    tokens = [
        tok for tok in re.split(r"[^a-z0-9]+", low_name)
        if len(tok) >= 4 and tok not in GENERIC_PROJECT_WORDS
    ]
    if any(tok[:4] in low_desc for tok in tokens):
        return True
    if skills and terms_in(desc, skills):
        return True
    return not tokens and not skills


def concise_sentences(text: str, *, keywords=(), max_sentences=2, max_chars=360) -> list[str]:
    candidates = []
    for raw in meaningful_lines(text):
        for sentence in split_bullets(raw):
            if METADATA_LINE.search(sentence):
                continue
            worded = action_wording(sentence)
            if worded:
                candidates.append(worded)
    if not candidates:
        return []
    scored = []
    for index, sentence in enumerate(candidates):
        hits = len(terms_in(sentence, keywords)) if keywords else 0
        has_metric = 1 if re.search(r"\b\d+(?:\.\d+)?(?:\s*(?:%|ms|s|x|\+|devices?|users?))?\b", sentence, re.I) else 0
        is_future = 1 if re.match(r"^(?:currently improving|earlier architecture)\b", sentence, re.I) else 0
        scored.append((0 if index == 0 else 1, -hits, -has_metric, is_future, index, sentence))
    scored.sort()
    chosen_indices = []
    total = 0
    for _, _, _, _, index, sentence in scored:
        if len(chosen_indices) >= max_sentences:
            break
        if chosen_indices and total + len(sentence) + 3 > max_chars:
            continue
        chosen_indices.append(index)
        total += len(sentence) + 3
    if not chosen_indices:
        chosen_indices = [0]
    return [candidates[idx] for idx in sorted(chosen_indices)]


def evidence_value(record):
    # A typed skill list can cite an individual verbatim name. Other claims retain the source wording.
    return record.value if record.evidence_type in {"skill", "technology"} else action_wording(record.excerpt)


def action_wording(excerpt):
    line = re.sub(r"^[-*•]\s+", "", excerpt)
    rewritten, changed = FIRST_PERSON_ACTION.subn("", line, count=1)
    return rewritten[:1].upper() + rewritten[1:] if changed else line


def supports_text(text, excerpt):
    worded = action_wording(excerpt)
    tags = [value.strip() for value in re.split(r"[,;•]| \| ", worded.partition(":")[2] or worded)]
    if text == worded or text == excerpt or text in tags:
        return True
    # Allow concise selection of verbatim/action-worded sentences and subsets of skills from a structured source excerpt.
    text_parts = [part.strip() for part in text.split(" | ") if part.strip()]
    excerpt_parts = [part.strip() for part in worded.split(" | ") if part.strip()]
    if len(text_parts) >= 2 and len(excerpt_parts) >= 2 and text_parts[0] == excerpt_parts[0]:
        source_body = " ".join(excerpt_parts[1:])
        source_sentences = {action_wording(s) for s in split_bullets(source_body)} | set(excerpt_parts[1:])
        source_skills = {part.strip() for seg in excerpt_parts[1:] for part in seg.split(",")}
        for segment in text_parts[1:]:
            if segment in excerpt_parts[1:]:
                continue
            seg_items = [item.strip() for item in segment.split(",") if item.strip()]
            if seg_items and all(item in source_skills for item in seg_items):
                continue
            seg_sentences = split_bullets(segment)
            if not seg_sentences or not all(s in source_sentences or s in source_body for s in seg_sentences):
                return False
        return True
    sentences = split_bullets(text)
    return bool(sentences) and all(s in worded or s in excerpt for s in sentences)


def suggest_evidence(db, embedder, target, *, checkpoint=None) -> tuple[list[dict], str | None]:
    queries = target["required"] + target["preferred"] + target["experience"] + target["education"] + target["projects"] + target["responsibilities"]
    queries = list(dict.fromkeys([target["role"] + " " + " ".join(target["keywords"][:12]), *queries]))
    retriever = EvidenceRetriever(db, embedder)
    scores = {}
    issue = None
    try:
        for query in queries:
            if checkpoint:
                checkpoint()
            for hit in retriever.retrieve_evidence(query[:500], top_k=3):
                for evidence_id in hit.evidence_ids:
                    scores[evidence_id] = max(hit.score, scores.get(evidence_id, 0))
    except EmbeddingUnavailable:
        issue = "Local semantic retrieval is unavailable. You can still tailor from your candidate profile."
    ids = sorted(scores, key=lambda item: (-scores[item], item))[:32]
    hits = []
    for record, chunk, doc, approval in vault_rows(db, ids):
        if not SUSPICIOUS.search(record.excerpt) and not CONTROL.search(record.excerpt):
            hits.append({"id": record.id, "kind": record.evidence_type, "text": evidence_value(record),
                         "score": scores[record.id], "citation": citation_for(record, chunk, doc, approval).model_dump()})
    hits.sort(key=lambda item: (-item["score"], item["id"]))
    return hits, issue


def profile_catalog(profile, links=None, *, keywords=(), vault_project_scores=None):
    if not profile:
        return []
    source = repository.profile_data(profile)
    digest = sha256(json.dumps(source, default=str, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    catalog = []

    def add(section, key, value, *, raw_excerpt=None):
        lines = [value] if raw_excerpt is not None else value.splitlines()
        for index, line in enumerate(lines, 1):
            line = line.strip()
            excerpt = (raw_excerpt or line).strip()
            if line and len(line) <= 2000 and not SUSPICIOUS.search(line) and not CONTROL.search(line):
                citation = Citation(
                    evidence_id=f"profile:{profile.id}:{key}:{index}", document_hash=digest,
                    source=f"Candidate profile · {key.split(':')[0]}", excerpt=excerpt, approved=True,
                )
                worded = action_wording(line) if section in {"summary", "experience", "projects", "achievements"} else line
                if worded:
                    catalog.append((section, Claim(text=worded, citations=[citation])))

    add("contact", "Name", profile.name)
    add("contact", "Email", profile.email or "")
    add("contact", "Phone", profile.phone)
    if links:
        for link_key in ("github", "portfolio", "linkedin"):
            url = getattr(links, link_key, None)
            if url:
                add("contact", f"Link:{link_key}", url)
    if profile.summary:
        summary_bullets = concise_sentences(profile.summary, keywords=keywords, max_sentences=2, max_chars=360)
        summary_text = " ".join(summary_bullets) if summary_bullets else profile.summary.strip()
        add("summary", "Summary", summary_text, raw_excerpt=" ".join(profile.summary.split()))
    seen_skills = set()
    for entry in profile.skills:
        add("skills", f"Skill:{entry.id}", entry.name)
        seen_skills.add(repository.normalized(entry.name))
    for entry in profile.experience:
        period = f"{entry.start_date.isoformat()} to {entry.end_date.isoformat() if entry.end_date else 'Present'}"
        key = f"Experience:{entry.id}"
        bullets = concise_sentences(entry.description, keywords=keywords, max_sentences=2, max_chars=360)
        raw_desc = " ".join(entry.description.split())
        raw_excerpt = f"{entry.title} | {entry.organization} | {period}" + (f" | {raw_desc}" if raw_desc else "")
        line = " | ".join([entry.title, entry.organization, period, *bullets])
        add("experience", key, line, raw_excerpt=raw_excerpt[:2000])
    experience_orgs = {repository.normalized(entry.organization) for entry in profile.experience if entry.organization}
    consistent_projects = [
        entry for entry in profile.projects
        if project_description_consistent(entry.name, [tag.name for tag in entry.skills], entry.description)
    ]
    non_dup_consistent = [
        entry for entry in consistent_projects
        if not any(repository.normalized(entry.name).startswith(org) for org in experience_orgs)
    ]
    for entry in profile.projects:
        skill_names = [tag.name for tag in entry.skills]
        for tag in entry.skills:
            if repository.normalized(tag.name) not in seen_skills:
                seen_skills.add(repository.normalized(tag.name))
                add("skills", f"Project skill:{tag.id}", tag.name)
        if not project_description_consistent(entry.name, skill_names, entry.description):
            continue
        is_exp_dup = any(repository.normalized(entry.name).startswith(org) for org in experience_orgs)
        if is_exp_dup and len(non_dup_consistent) >= 3:
            continue
        prioritized_skills = sorted(
            skill_names,
            key=lambda s: (0 if keywords and terms_in(s, keywords) else 1, skill_names.index(s)),
        )[:8]
        bullets = concise_sentences(entry.description, keywords=keywords, max_sentences=2, max_chars=380)
        raw_desc = " ".join(entry.description.split())
        raw_parts = [entry.name]
        if skill_names:
            raw_parts.append(", ".join(skill_names))
        if raw_desc:
            raw_parts.append(raw_desc)
        raw_excerpt = " | ".join(raw_parts)
        parts = [entry.name]
        if prioritized_skills:
            parts.append(", ".join(prioritized_skills))
        parts.extend(bullets)
        line = " | ".join(parts)
        add("projects", f"Project:{entry.id}", line, raw_excerpt=raw_excerpt[:2000])
    for entry in profile.education:
        items = [DEGREES[entry.degree], entry.field, entry.institution, str(entry.graduation_year or "")]
        add("education", f"Education:{entry.id}", " | ".join(value for value in items if value))
    return catalog


def _project_entity(name: str) -> str:
    return repository.normalized(re.split(r"\s*[—–|-]\s*", name, maxsplit=1)[0])


def vault_project_scores(db, selected):
    rows = {record.id: (record, chunk, doc, approved) for record, chunk, doc, approved in vault_rows(db, selected)}
    scores = {}
    for record_id in dict.fromkeys(selected):
        row = rows.get(record_id)
        if row is not None and row[2].document_type == "project" and row[3] is not None:
            entity = _project_entity(row[2].name)
            scores[entity] = scores.get(entity, 0) + 1
    return scores, rows


def catalog_for(db, profile, selected, *, keywords=()):
    links = db.get(CandidateLinks, profile.id) if profile else None
    scores, rows = vault_project_scores(db, selected)
    catalog = profile_catalog(profile, links, keywords=keywords, vault_project_scores=scores)
    profile_entities = {
        _project_entity(claim.text.split(" | ", 1)[0])
        for section, claim in catalog if section in {"experience", "projects"}
    }
    for record_id in dict.fromkeys(selected):
        row = rows.get(record_id)
        if row is not None and not SUSPICIOUS.search(row[0].excerpt) and not CONTROL.search(row[0].excerpt):
            if METADATA_LINE.search(row[0].excerpt):
                continue
            section = SECTION_FOR[row[0].evidence_type]
            if section == "projects" and row[2].document_type == "project":
                doc_entity = _project_entity(row[2].name)
                if doc_entity in profile_entities:
                    continue
            claim = Claim(text=evidence_value(row[0]), citations=[citation_for(*row)])
            if claim.text and supports_text(claim.text, claim.citations[0].excerpt):
                catalog.append((section, claim))
    deduped = {}
    for section, claim in catalog:
        key = (section, repository.normalized(claim.text))
        if key not in deduped or (claim.citations[0].approved and not deduped[key].citations[0].approved):
            deduped[key] = claim
    return [(section, claim) for (section, _), claim in deduped.items()]


def create_draft(db, profile, target, options, one_page):
    keywords = target["keywords"]
    catalog = catalog_for(db, profile, options.evidence_ids, keywords=keywords)
    scores, _ = vault_project_scores(db, options.evidence_ids)
    if not catalog:
        raise HTTPException(422, "Add a candidate profile or select supporting evidence before generating.")
    required = target.get("required", [])
    preferred = target.get("preferred", [])

    def relevance_key(item):
        section, claim = item
        if section not in {"skills", "experience", "projects"}:
            return (SECTIONS.index(section), 0)
        text = claim.text
        req_hits = len(terms_in(text, required)) if required else 0
        pref_hits = len(terms_in(text, preferred)) if preferred else 0
        kw_hits = len(terms_in(text, keywords)) if keywords else 0
        vault_bonus = 0
        if section == "projects":
            entity = _project_entity(text.split(" | ", 1)[0])
            vault_bonus = scores.get(entity, 0)
        return (SECTIONS.index(section), -(3 * req_hits + 2 * pref_hits + kw_hits + vault_bonus))

    catalog.sort(key=relevance_key)
    explanation = [
        "Ranked projects and skills using verified job requirements and supporting evidence.",
        "Generated concise achievement bullets while preserving dates, links, and metrics.",
        "Left uncovered requirements visible in the quality report.",
    ]
    method = "deterministic"
    if options.provider != "deterministic":
        try:
            config = configuration(options.provider)
            if config.external and not options.authorize_external:
                raise HTTPException(403, "Confirm external sharing for this generation or select deterministic tailoring.")
            ranked = {str(index): (section, claim) for index, (section, claim) in enumerate(catalog)
                      if section in {"skills", "experience", "projects", "achievements"}}
            if ranked:
                ids = HTTPGenerationProvider(config).plan(
                    {key: target[key] for key in ("role", "company", "required", "preferred", "keywords")},
                    [{"id": key, "section": section, "text": claim.text} for key, (section, claim) in ranked.items()],
                ).order
                if not ids or len(set(ids)) != len(ids) or any(key not in ranked for key in ids):
                    raise ProviderFailure("The model returned unknown or repeated items. Used deterministic tailoring.")
                ordered = [ranked[key] for key in ids] + [item for key, item in ranked.items() if key not in ids]
                replacements = {section: iter([item for item in ordered if item[0] == section]) for section in SECTIONS}
                catalog = [next(replacements[section]) if section in {"skills", "experience", "projects", "achievements"} else (section, claim)
                           for section, claim in catalog]
                method = options.provider
                explanation.append("The model ranked existing candidate statements. Every exported line uses validated source wording.")
        except ProviderFailure as error:
            explanation.append(str(error))
            if "deterministic" not in str(error):
                explanation.append("Used deterministic tailoring.")
    limits = {"contact": 10, "summary": 1, "skills": 26, "experience": 6, "projects": 4, "education": 5, "certifications": 6, "achievements": 6}
    if one_page:
        limits.update(skills=22, experience=4, projects=3, certifications=3, achievements=3)
        explanation.append("Used concise section limits for the one page layout preference.")
    content = {section: [] for section in SECTIONS}
    for section, claim in catalog:
        if len(content[section]) < limits[section]:
            content[section].append(claim.model_dump())
    return content, method, explanation


def recheck_claims(db, content):
    ids = {int(cite["evidence_id"].split(":")[1]) for claims in content.values() for item in claims
           for cite in item["citations"] if cite["evidence_id"].startswith("vault:")}
    approvals = set(db.scalars(select(ResumeEvidenceApproval.evidence_id).where(ResumeEvidenceApproval.evidence_id.in_(ids)))) if ids else set()
    profile = repository.get_profile(db)
    links = db.get(CandidateLinks, profile.id) if profile else None
    profile_excerpts = {(section, cite.excerpt) for section, claim in profile_catalog(profile, links)
                        for cite in claim.citations}
    def is_approved(section, cite):
        identifier = cite["evidence_id"]
        if identifier.startswith("vault:"):
            return int(identifier.split(":")[1]) in approvals
        if identifier.startswith("profile:"):
            return (section, cite["excerpt"]) in profile_excerpts
        return cite["approved"]

    return {
        section: [
            {"text": item["text"], "citations": [
                {**cite, "approved": is_approved(section, cite)}
                for cite in item["citations"] if supports_text(item["text"], cite["excerpt"])
            ]} for item in claims
        ] for section, claims in content.items()
    }


def validate_approved_evidence(db, version):
    content = recheck_claims(db, version.content)
    report = quality(content, version.context, version.one_page, template=version.template)
    if report["unsupported"] or report["unreviewed"]:
        raise HTTPException(409, "Resume evidence changed. Review and approve a supported version in Resume Studio.")


def quality(content, target, one_page, *, template="classic", profile=None, links=None):
    items = [item for entries in content.values() for item in entries]
    verified = [item for item in items if any(cite["approved"] for cite in item["citations"])]
    skill_text = "\n".join(
        item["text"] for item in content.get("skills", []) if any(cite["approved"] for cite in item["citations"])
    )
    all_text = "\n".join(item["text"] for item in verified)
    required = terms_in(skill_text, target["required"])
    preferred = terms_in(skill_text, target["preferred"])
    missing = [term for term in target["required"] if term not in required]

    contacts = [item["text"].strip() for item in content.get("contact", []) if item.get("text", "").strip()]
    missing_contact = []
    if not contacts:
        missing_contact.append("Name")
    if not any("@" in item for item in contacts):
        missing_contact.append("Email")
    if not any(re.search(r"\d{7,}", re.sub(r"\D", "", item)) for item in contacts):
        missing_contact.append("Phone")
    if not any("github.com" in item.lower() for item in contacts):
        missing_contact.append("GitHub URL")
    if not any(item.lower().startswith(("http://", "https://")) and "github.com" not in item.lower() and "linkedin.com" not in item.lower() for item in contacts):
        missing_contact.append("Portfolio URL")
    if links is not None and getattr(links, "linkedin", None) and not any("linkedin.com" in item.lower() for item in contacts):
        missing_contact.append("LinkedIn URL")

    duplicates = []
    seen_sentences = set()
    exp_entities = {
        _project_entity(item["text"].split(" | ")[1])
        for item in content.get("experience", [])
        if len(item["text"].split(" | ")) >= 2
    }
    for section in ("summary", "experience", "projects"):
        for item in content.get(section, []):
            if section == "projects":
                proj_entity = _project_entity(item["text"].split(" | ", 1)[0])
                if proj_entity and proj_entity in exp_entities:
                    duplicates.append(f"Repeated entity across Experience and Projects: {item['text'].split(' | ', 1)[0]}")
            for sentence in split_bullets(item["text"].split(" | ")[-1]):
                norm = repository.normalized(sentence)
                if len(norm) >= 24:
                    if norm in seen_sentences:
                        duplicates.append(f"Repeated statement: {sentence[:80]}")
                    seen_sentences.add(norm)

    project_issues = []
    for item in content.get("projects", []):
        parts = [p.strip() for p in item["text"].split(" | ") if p.strip()]
        if len(parts) >= 2:
            skills = [s.strip() for s in parts[1].split(",")] if len(parts) >= 3 else []
            desc = " ".join(parts[2:] if len(parts) >= 3 else parts[1:])
            if not project_description_consistent(parts[0], skills, desc):
                project_issues.append(f"Project description mismatch in resume: {parts[0]}")
    if profile:
        for proj in profile.projects:
            if not project_description_consistent(proj.name, [t.name for t in proj.skills], proj.description):
                msg = f"Profile project description mismatch omitted from generation: {proj.name}"
                if msg not in project_issues:
                    project_issues.append(msg)

    layout = inspect_exports(content, template, one_page)
    warnings = []
    if not contacts:
        warnings.append("Add candidate contact details before exporting.")
    elif any(field in missing_contact for field in ("Email", "Phone")):
        warnings.append("Missing contact fields: " + ", ".join(f for f in missing_contact if f in {"Email", "Phone"}))
    if one_page and layout["page_count"] > 1:
        warnings.append(f"Resume rendered to {layout['page_count']} pages with one-page preference enabled.")
    elif layout["unbalanced_second_page"]:
        warnings.append("Second page has sparse trailing lines; tighten bullets for a balanced layout.")
    if layout["text_overflow"]:
        warnings.append("Check layout for overflow or long unbroken text.")
    if not layout["pdf_text_ok"]:
        warnings.append("PDF text extraction check failed.")
    if not layout["pdf_docx_consistent"]:
        warnings.append("PDF and DOCX extracted text differ.")
    warnings.extend(duplicates)
    warnings.extend(project_issues)
    if any(
        len(segment) > 360
        for section in ("summary", "experience", "projects", "achievements", "certifications")
        for item in content.get(section, [])
        for segment in item.get("text", "").split(" | ")
    ):
        warnings.append("Review long statements for readability.")
    return {
        "required_supported": required, "preferred_supported": preferred, "missing": missing,
        "unsupported": [item["text"] for item in items if not item["citations"]],
        "unreviewed": [item["text"] for item in items if item["citations"] and item not in verified],
        "keyword_hits": terms_in(all_text, target["keywords"]), "keywords_total": len(target["keywords"]),
        "project_coverage": [item["text"] for item in content.get("projects", [])
                             if item in verified and terms_in(item["text"], target["keywords"])],
        "eligibility": list(dict.fromkeys(
            [item["requirement"] for item in target["eligibility"] if item["status"] != "met"] + target["uncertain"]
        )),
        "formatting": warnings,
        "checks": {
            **layout,
            "duplicate_content": duplicates,
            "project_consistency": project_issues,
            "missing_contact": missing_contact,
        },
    }
