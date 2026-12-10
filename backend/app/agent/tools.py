
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import re
from typing import Callable, Literal

from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import models as core, repository as repo
from ..application_center.metrics import PREPARING, analytics
from ..application_center.models import SubmissionAttempt
from ..application_center.packages import approved_claims, generate_text, review_context
from ..application_center.schemas import GenerateInput as CoverInput
from ..application_center.workflow import followup_state, legacy_submitted, previous_attempts
from ..discovery.providers import PROVIDERS, DiscoveryError, extract_requirements, level_for
from ..discovery.models import JobDiscovery, JobSource
from ..discovery.relevance import discovery_records, enrollment_check, graduation_check, too_experienced
from ..discovery.service import DiscoveryBusy
from ..matching import experience_days, match, skill_key
from ..resume import tailoring
from ..resume.models import ResumeEvidenceApproval, ResumeVersion
from ..resume.schemas import GenerateInput, SECTIONS, TargetInput
from ..schemas import Input
from ..vault.embeddings import EmbeddingUnavailable
from ..vault.models import EvidenceRecord, EvidenceRejection
from ..vault.retrieval import EvidenceRetriever
from .models import AgentPackage
from ..discovery.platforms import NAMES, job_platforms
from .schemas import (
    AnalyticsOutput, Budget, CountArgs, DiscoveryOutput, DraftOutput, EvidenceArgs, EvidenceOutput, EvidenceRef,
    GapsOutput, HistoryOutput, InterviewOutput, JobResult, JobsOutput, ProfileOutput, RequirementsOutput, SearchArgs,
)


@dataclass
class Context:
    db: Session
    task_id: int
    outputs: dict
    budget: Budget
    embedder: object
    discovery: object
    checkpoint: Callable[[], None]
    progress: Callable | None = None

    def jobs(self, tool, key="jobs"):
        return [JobResult.model_validate(item) for item in self.outputs[tool].get(key, [])]


@dataclass(frozen=True)
class Tool:
    description: str
    arguments: type[BaseModel]
    output: type[BaseModel]
    effect: Literal["read", "public_discovery", "local_draft"]
    timeout: int
    run: Callable
    retryable: bool = False

    @property
    def permission(self):
        return {"read": "inspect_local", "public_discovery": "refresh_enabled_public_boards",
                "local_draft": "create_local_drafts"}[self.effect]


class ToolError(ValueError):
    """An expected error that can be shown to the local user."""


def read_profile(ctx, _):
    profile = repo.get_profile(ctx.db)
    return ProfileOutput(present=bool(profile), skills=len(profile.skills) if profile else 0,
                         projects=len(profile.projects) if profile else 0)


def discover(ctx, _):
    enabled = ctx.db.scalar(select(func.count()).select_from(JobSource).where(JobSource.enabled.is_(True)))
    try:
        result = ctx.discovery.fetch_all(limit=ctx.budget.max_sources, checkpoint=ctx.checkpoint, progress=ctx.progress)
    except (DiscoveryBusy, DiscoveryError) as error:
        return DiscoveryOutput(sources=[], errors=[str(error)], imported=0, enabled=enabled)
    return DiscoveryOutput(sources=result["sources"], errors=result["errors"], imported=result["new"],
                           enabled=enabled, seen=sum(result[key] for key in ("new", "updated", "previous")),
                           limited=result.get("limited", False))


def eligible_for_draft(db, job):
    application = job.application
    if not application or application.applied_on or application.status not in PREPARING or legacy_submitted(db, job):
        return False
    attempts = previous_attempts(db, job, application, None)
    if any(a.state in {"sent", "confirmed", "pending", "uncertain"} for a in attempts):
        return False
    # A previous email to the same employer and role may have used a different recipient.
    return db.scalar(select(SubmissionAttempt.id).where(
        SubmissionAttempt.company_key == repo.normalized(job.company),
        SubmissionAttempt.title_key == repo.normalized(job.title),
        SubmissionAttempt.state.in_(("sent", "confirmed", "pending", "uncertain")),
    ).limit(1)) is None


INDIA_LOCATIONS = ["Hyderabad", "India", "Bengaluru", "Bangalore", "Mumbai", "Chennai", "Pune", "Delhi", "New Delhi",
                   "Delhi NCR", "NCR", "Gurugram", "Gurgaon", "Noida", "Kolkata", "Ahmedabad", "Coimbatore", "Kochi",
                   "Karnataka", "Telangana"]
LOCATION_ALIASES = {
    "india": INDIA_LOCATIONS,
    "bangalore": ("Bangalore", "Bengaluru"),
    "bengaluru": ("Bangalore", "Bengaluru"),
    "gurgaon": ("Gurgaon", "Gurugram", "Delhi NCR"),
    "gurugram": ("Gurgaon", "Gurugram", "Delhi NCR"),
    "delhi": ("Delhi", "New Delhi", "Delhi NCR"),
    "new delhi": ("Delhi", "New Delhi", "Delhi NCR"),
    "noida": ("Noida", "Delhi NCR"),
    "delhi ncr": ("Delhi NCR", "Delhi", "New Delhi", "Gurgaon", "Gurugram", "Noida", "NCR"),
}
SOFTWARE_ROLE_TERMS = ("software development", "software engineering", "software engineer", "software developer", "SDE")
SUPPORT_ROLE_TERMS = ("technical support", "tech support", "IT support", "service desk", "support engineer")
ROLE_ALIASES = (
    ("Applied AI", ("AI Engineer", "AI Engineering", "AI Intern", "AI/ML", "Artificial Intelligence", "machine learning", "ML Engineer")),
    ("Generative AI", ("Gen AI", "GenAI", "LLM", "LLMs", "RAG")),
    ("AI Agent Development", ("AI agent", "AI agents", "agentic AI", "agentic workflows")),
    ("AI Automation", ("AI Automation", "Automation Engineer", "Automation Intern")),
    ("Backend Development", ("backend", "back end", "backend engineer", "backend developer")),
    ("Frontend Development", ("frontend", "front end", "front-end")),
    ("Full-Stack Development", ("full stack", "full-stack", "full stack developer", "full-stack developer")),
    ("Mobile Development", ("mobile", "Flutter", "Android", "iOS", "React Native")),
    ("Data Science", ("data scientist", "data science", "data analyst", "machine learning")),
    ("Python Development", ("Python",)),
    ("Flutter Development", ("Flutter",)),
    ("Application Support", ("product support", "IT support", "service desk", "application support", "production support", "cloud support")),
)
TECHNICAL_TITLE = re.compile(
    r"\b(?:software|developer|engineer|engineering|full.?stack|frontend|backend|mobile|data (?:science|engineer|analyst)|"
    r"automation|ai|machine learning|robotics|it intern|technical support|service desk|sde|qa)\b", re.I,
)


def location_matches(wanted, actual):
    return bool(tailoring.terms_in(actual, LOCATION_ALIASES.get(wanted.casefold(), [wanted])))


def expand_role_terms(roles, *, daily=False):
    role_terms = list(roles)
    target = "; ".join(roles)
    for equivalents in (SOFTWARE_ROLE_TERMS, SUPPORT_ROLE_TERMS):
        if tailoring.terms_in(target, equivalents):
            role_terms.extend(equivalents)
    if daily:
        for technology in tailoring.TECH:
            if technology.casefold() not in {"go", "rest", "excel", "swift"} and tailoring.terms_in(target, [technology]):
                role_terms.append(technology)
        for term, aliases in ROLE_ALIASES:
            if tailoring.terms_in(target, [term, *aliases]):
                role_terms.extend((term, *aliases))
    return list(dict.fromkeys(role_terms))


def publication_time(value):
    if not value:
        return datetime.min.replace(tzinfo=timezone.utc)
    published = datetime.fromisoformat(value)
    return published if published.tzinfo else published.replace(tzinfo=timezone.utc)


def search_jobs(ctx, data):
    query = repo.jobs_query()
    if data.daily:
        query = query.outerjoin(JobDiscovery, JobDiscovery.job_id == core.Job.id).order_by(None).order_by(
            JobDiscovery.details["published_at"].as_string().desc().nulls_last(), core.Job.discovered_on.desc(), core.Job.id.desc())
    if data.job_id:
        query = query.where(core.Job.id == data.job_id)
    if data.job_ids:
        query = query.where(core.Job.id.in_(data.job_ids))
    rows = list(ctx.db.scalars(query.limit(ctx.budget.max_jobs + 1)))
    capped, rows = len(rows) > ctx.budget.max_jobs, rows[:ctx.budget.max_jobs]
    metadata = discovery_records(ctx.db, [job.id for job in rows])
    profile = repo.get_profile(ctx.db)
    project_skills = [skill.name for project in profile.projects for skill in project.skills] if profile else []
    india_search = any(tailoring.terms_in(place, INDIA_LOCATIONS) for place in data.locations)
    specific_locations = [place for place in data.locations if place.casefold() != "india"]
    role_terms = expand_role_terms(data.roles, daily=data.daily)
    results, near, seen, exclusions = [], [], set(), Counter()
    for job in rows:
        ctx.checkpoint()
        record = metadata.get(job.id)
        if not data.job_id and record and (record.unavailable or record.dismissed):
            exclusions["Unavailable or dismissed"] += 1
            continue
        if data.new_application and not eligible_for_draft(ctx.db, job):
            exclusions["Already applied or past preparation"] += 1
            continue
        level = (record.details.get("level") if record else None) or level_for(job.title)
        if not level and re.search(r"\bfreshers?\b", job.title, re.I):
            level = "entry"
        minimum = next((row.minimum_years for row in job.requirements if row.kind == "experience"), None)
        if not data.job_id and not data.level and too_experienced(level, profile):
            exclusions["Above candidate experience level"] += 1
            continue
        if not level and minimum is not None and minimum <= 1:
            level = "entry"
        gaps = []
        details = record.details if record else {}
        if data.level and level != data.level:
            gaps.append("Internship instead of entry-level employment" if level == "internship" and data.level == "entry"
                        else "Experience level differs" if level else "Experience level not specified")
        if data.locations or data.remote:
            location_match = any(location_matches(place, job.location) for place in data.locations)
            remote_match = job.work_mode == "remote" or (
                job.work_mode == "unspecified" and bool(tailoring.terms_in(job.location, ["remote"]))
            )
            if not (location_match or data.remote and remote_match):
                gaps.append("Outside requested location or work arrangement")
            elif data.remote and remote_match and india_search and not location_match and re.search(
                r"\b(?:united states|u\.s\. only|us only|usa|canada|united kingdom|uk only|europe|australia)\b", job.location, re.I
            ) and not tailoring.terms_in(job.location, ["India"]):
                gaps.append("Remote region needs confirmation")
        if data.daily:
            is_remote = job.work_mode == "remote" or bool(tailoring.terms_in(job.location, ["remote"]))
            if data.work_mode != "any" and job.work_mode != data.work_mode:
                gaps.append("Preferred work arrangement differs or is unspecified")
            if is_remote and india_search and not location_matches("India", job.location) and "Remote region needs confirmation" not in gaps:
                if not re.search(r"\b(?:remote\s*(?:from|in|within|[-–,:])\s*india|india[-–,: ]+remote)\b", job.description, re.I):
                    gaps.append("Remote region needs confirmation")
            employment = re.sub(r"[^a-z]", "", (details.get("employment_type") or "").casefold())
            if data.job_type == "internship" and level != "internship" and "intern" not in employment:
                gaps.append("Internship status differs or is unspecified")
            if data.job_type == "full_time" and (level == "internship" or employment != "fulltime"):
                gaps.append("Full-time status differs or is unspecified")
        skills = [entry.value for entry in job.requirements if entry.kind in {"required_skill", "preferred_skill"}]
        searchable = " ".join([job.title, *skills])
        if TECHNICAL_TITLE.search(job.title) or job.title.casefold().strip() in {"intern", "internship"}:
            searchable += " " + job.description
        if role_terms and not tailoring.terms_in(searchable, role_terms):
            gaps.append("None of the requested roles or technologies found")
        if data.projects_only and not tailoring.terms_in(" ".join([job.title, *skills]), project_skills):
            exclusions["No match to candidate projects"] += 1
            continue
        identity = job.url_key or (job.company_key, repo.normalized(job.title), repo.normalized(job.location))
        if identity in seen:
            exclusions["Duplicate posting"] += 1
            continue
        seen.add(identity)
        view = {}
        if data.daily:
            platforms = set(job_platforms(job.application_url, job.source)) | set(details.get("platforms", []))
            matched_specific = any(location_matches(place, job.location) for place in specific_locations)
            matched_location = matched_specific or any(location_matches(place, job.location) for place in data.locations)
            view = {"source": job.source, "origin": "public_board" if record and record.provider in PROVIDERS else "reviewed_import",
                    "platform_names": [NAMES[name] for name in sorted(platforms) if name in NAMES],
                    "published_at": details.get("published_at"), "discovered_on": job.discovered_on.isoformat(),
                    "experience": (next((row.value for row in job.requirements if row.kind == "experience"), "") or
                                   (f"Minimum {minimum:g} years" if minimum is not None else ""))[:400],
                    "application_url": job.application_url,
                    "preference_rank": (4 if matched_specific else 3 if matched_location else 2 if is_remote else 0) +
                                       (3 if level in {"internship", "entry"} else 0) +
                                       (2 if tailoring.terms_in(job.title, role_terms) else 0)}
        item = JobResult(id=job.id, title=job.title, company=job.company, location=job.location, filter_gaps=gaps, **view)
        exclusions.update(gaps)
        if not gaps:
            results.append(item)
        elif len(gaps) == 1 and (data.roles or data.locations or data.remote) and level not in {"senior", "mid"}:
            near.append(item)
    if data.job_id and not results:
        raise ToolError("Choose an existing job from Jobs and include its ID.")
    if data.job_ids:
        missing = len(set(data.job_ids) - {job.id for job in rows})
        if missing:
            exclusions["Selected job no longer exists"] = missing
    # Bound fallback evaluation while prioritizing internship and known-level alternatives.
    if data.daily:
        near.sort(key=lambda item: (publication_time(item.published_at), item.preference_rank), reverse=True)
    else:
        near.sort(key=lambda item: (item.filter_gaps != ["Internship instead of entry-level employment"], item.id))
    return JobsOutput(jobs=results, near=near[:30], exclusions=dict(exclusions), scanned=len(rows), capped=capped)


def requirements(ctx, _):
    jobs, nearby, analyzed = [], [], {}
    profile = repo.get_profile(ctx.db)
    for item in ctx.jobs("search_jobs") + ctx.jobs("search_jobs", "near"):
        ctx.checkpoint()
        if not ctx.db.get(core.Job, item.id):
            continue
        target = tailoring.analyze_target(ctx.db, TargetInput(job_id=item.id), profile)
        analyzed[item.id] = {key: target[key] for key in ("required", "preferred")}
        (nearby if item.filter_gaps else jobs).append(item)
    return RequirementsOutput(jobs=jobs, near=nearby, requirements=analyzed)


def verified_vault_skills(db):
    rows = db.execute(select(EvidenceRecord, ResumeEvidenceApproval.evidence_id).outerjoin(
        ResumeEvidenceApproval, ResumeEvidenceApproval.evidence_id == EvidenceRecord.id,
    ).where(EvidenceRecord.evidence_type.in_(("skill", "technology")),
            EvidenceRecord.id.not_in(select(EvidenceRejection.evidence_id))))
    verified, uncertain = set(), set()
    for evidence, approval in rows:
        if tailoring.SUSPICIOUS.search(evidence.excerpt) or not tailoring.supports_text(evidence.value, evidence.excerpt):
            continue
        (verified if approval else uncertain).add(skill_key(evidence.value))
    return verified, uncertain


def eligibility(db, job, profile, verified, record=None):
    data = repo.job_data(job)
    extracted = extract_requirements(data["description"])
    data["required_skills"] = repo.unique_tags(data["required_skills"] + extracted["required_skills"])
    data["preferred_skills"] = repo.unique_tags(data["preferred_skills"] + extracted["preferred_skills"])
    if data["minimum_years"] is None:
        data["minimum_years"] = extracted["minimum_years"]
    if not data["minimum_degree"]:
        data["minimum_degree"] = extracted["minimum_degree"]
    result = match(data, profile, date.today())
    checks = result["eligibility"]
    graduation = graduation_check(extracted | (record.details if record else {}), profile)
    enrollment = enrollment_check(data["description"], profile)
    if graduation:
        checks.append(graduation)
    if enrollment:
        checks.append(enrollment)
    for check in checks:
        requirement = check["requirement"]
        if requirement.startswith("Required skill: ") and skill_key(requirement.removeprefix("Required skill: ")) in verified:
            check["status"] = "met"
    minimum = data["minimum_years"]
    specific_experience = re.search(r"\b(?:relevant|related|directly applicable)\s+experience\b",
                                    data["experience_requirements"] + "\n" + extracted["experience_requirements"], re.I)
    if minimum and specific_experience:
        for check in checks:
            if check["status"] != "met" or not check["requirement"].endswith("years of recorded experience"):
                continue
            terms = data["required_skills"] + data["preferred_skills"]
            related = [row for row in (profile.experience if profile else []) if tailoring.terms_in(
                " ".join([row.title, row.description]), terms
            )]
            if experience_days(related, date.today()) / 365.2425 < minimum:
                check.update(requirement="Minimum relevant experience needs verification", status="unverified")
    reasons = [check["requirement"] for check in checks if check["status"] != "met"]
    prose = data["experience_requirements"] if data["minimum_years"] is None else ""
    prose += data["education_requirements"] if not data["minimum_degree"] and not (graduation or enrollment) else ""
    if prose.strip() or (
        (extracted["experience_requirements"] and data["minimum_years"] is None)
        or (extracted["education_requirements"] and not data["minimum_degree"] and not (graduation or enrollment))
    ):
        reasons.append("Review unstructured experience or education requirements.")
    if re.search(r"\b(?:work authori[sz]ation|security clearance|citizenship|visa sponsorship|"
                 r"mandatory certification|required licen[cs]e)\b", data["description"], re.I):
        reasons.append("Confirm legally or professionally restricted requirements with the employer.")
    if record and record.provider in PROVIDERS and not checks and not reasons:
        reasons.append("The feed did not identify any verifiable mandatory qualifications. Review the full posting.")
    status = "not_met" if any(check["status"] == "not_met" for check in checks) else "uncertain" if reasons else "met"
    return status, reasons, result


def check_eligibility(ctx, _):
    jobs = ctx.jobs("analyze_requirements") + ctx.jobs("analyze_requirements", "near")
    profile = repo.get_profile(ctx.db)
    verified, pending = verified_vault_skills(ctx.db)
    metadata = discovery_records(ctx.db, [item.id for item in jobs])
    result, nearby = [], []
    for item in jobs:
        ctx.checkpoint()
        job = ctx.db.get(core.Job, item.id)
        if job:
            status, reasons, breakdown = eligibility(ctx.db, job, profile, verified, metadata.get(item.id))
            if status == "uncertain":
                reasons = [reason + " (unapproved Vault evidence)" if reason.startswith("Required skill: ")
                           and skill_key(reason.removeprefix("Required skill: ")) in pending else reason
                           for reason in reasons]
            details = {}
            if item.origin is not None:
                details.update(matched_skills=breakdown["matched_skills"], missing_skills=breakdown["missing_skills"],
                               assessed_weight=breakdown["assessed_weight"])
                if status == "met" and not profile:
                    status, reasons = "uncertain", ["Add your profile to verify eligibility."]
            (nearby if item.filter_gaps else result).append(
                item.model_copy(update={"eligibility": status, "reasons": reasons, "score": breakdown["score"], **details}))
    return JobsOutput(jobs=result, near=nearby)


def rank(ctx, data):
    evaluated = ctx.jobs("check_eligibility")
    if data.verification_only:
        review = sorted((job for job in evaluated if job.eligibility == "uncertain"),
                        key=lambda job: (-(job.score or 0), job.id))
        return JobsOutput(jobs=[], near=review[:data.count])
    result = [job for job in evaluated if job.eligibility == "met"]
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=7)
    def recent(job):
        return data.daily and cutoff <= publication_time(job.published_at) <= now
    result.sort(key=lambda job: (not recent(job), -(job.preference_rank if data.daily else 0), -(job.score or 0), job.id))
    near = [job for job in evaluated if job.eligibility == "uncertain"]
    if data.daily or not result:
        near.extend(job for job in ctx.jobs("check_eligibility", "near") if job.eligibility != "not_met")
    near.sort(key=lambda job: (bool(job.filter_gaps), not recent(job), -job.preference_rank, -(job.score or 0), job.id))
    if data.daily:
        return JobsOutput(jobs=result[:data.count], near=[job for job in near if job.filter_gaps][:30])
    return JobsOutput(jobs=result[:data.count], near=[job.model_copy(update={"eligibility": "uncertain"}) for job in near[:10]])


def evidence(ctx, data):
    if data.query:
        try:
            hits = EvidenceRetriever(ctx.db, ctx.embedder).retrieve_evidence(data.query, top_k=6)
        except EmbeddingUnavailable:
            return EvidenceOutput(issue="Local semantic retrieval is unavailable.")
        scores = {evidence_id: hit.score for hit in reversed(hits) for evidence_id in hit.evidence_ids}
        refs = [EvidenceRef(id=row.id, document_id=doc.id, source=doc.name, page=chunk.page,
                            line_start=row.line_start, score=scores[row.id])
                for row, chunk, doc, _ in tailoring.vault_rows(ctx.db, list(scores))
                if not tailoring.SUSPICIOUS.search(row.excerpt)]
        return EvidenceOutput(matches=sorted(refs, key=lambda ref: (-ref.score, ref.id))[:20])
    by_job, issue = {}, None
    for item in ctx.jobs("rank_jobs"):
        ctx.checkpoint()
        if ctx.db.get(core.Job, item.id) is None:
            continue
        target = tailoring.analyze_target(ctx.db, TargetInput(job_id=item.id), repo.get_profile(ctx.db))
        hits, warning = tailoring.suggest_evidence(ctx.db, ctx.embedder, target, checkpoint=ctx.checkpoint)
        issue = issue or warning
        by_job[item.id] = [EvidenceRef(id=hit["id"], document_id=hit["citation"]["document_id"],
                                      source=hit["citation"]["source"], page=hit["citation"]["page"],
                                      line_start=hit["citation"]["line_start"], score=hit["score"]) for hit in hits[:12]]
    return EvidenceOutput(by_job=by_job, issue=issue)


def verify_draft(ctx, job, resume):
    if not job or not resume or resume.job_id != job.id or not eligible_for_draft(ctx.db, job):
        raise ToolError("This job or draft is no longer available for preparation.")
    record = discovery_records(ctx.db, [job.id]).get(job.id)
    profile = repo.get_profile(ctx.db)
    verified, _ = verified_vault_skills(ctx.db)
    if (record and (record.dismissed or record.unavailable)
            or eligibility(ctx.db, job, profile, verified, record)[0] != "met"):
        raise ToolError("Availability or mandatory eligibility could not be verified.")
    if resume.context.get("agent_context_hash") != review_context(ctx.db, job, profile):
        raise ToolError("The candidate profile or job changed. Plan a new draft.")
    return verify_claims(ctx.db, resume)


def verify_claims(db, resume):
    content = tailoring.recheck_claims(db, resume.content)
    quality = tailoring.quality(content, resume.context, resume.one_page)
    if quality["unsupported"] or quality["unreviewed"] or not content["contact"] or not approved_claims(resume):
        raise ToolError("Add a candidate profile and verified skills, projects, or experience before preparing this package.")
    # Agent drafts must still refer to live Vault evidence when they are put up for review.
    live_ids = set(db.scalars(select(ResumeEvidenceApproval.evidence_id).where(
        ResumeEvidenceApproval.evidence_id.in_({
            int(cite["evidence_id"].split(":")[1]) for lines in content.values() for line in lines
            for cite in line["citations"] if cite["evidence_id"].startswith("vault:")
        }))))
    if any(cite["evidence_id"].startswith("vault:") and int(cite["evidence_id"].split(":")[1]) not in live_ids
           for lines in content.values() for line in lines for cite in line["citations"]):
        raise ToolError("Supporting Vault evidence changed. Plan a new draft.")
    return sum(len(lines) for lines in content.values())


def draft_resumes(ctx, _):
    drafts, issues, checked = {}, {}, 0
    retrieved = ctx.outputs["search_evidence"]["by_job"]
    for item in ctx.jobs("rank_jobs"):
        ctx.checkpoint()
        try:
            with ctx.db.begin_nested():
                job = ctx.db.get(core.Job, item.id)
                profile = repo.get_profile(ctx.db)
                target = tailoring.analyze_target(ctx.db, TargetInput(job_id=item.id), profile)
                ids = [hit["id"] for hit in retrieved.get(str(item.id), [])]
                approved = set(ctx.db.scalars(select(ResumeEvidenceApproval.evidence_id).where(
                    ResumeEvidenceApproval.evidence_id.in_(ids))))
                one_page = bool(profile and profile.experience_level in {"student", "entry"})
                options = GenerateInput(target=TargetInput(job_id=item.id), one_page=one_page,
                                        evidence_ids=[id for id in ids if id in approved])
                content, method, explanation = tailoring.create_draft(ctx.db, profile, target, options, options.one_page)
                target["agent_context_hash"] = review_context(ctx.db, job, profile)
                version = ResumeVersion(candidate_id=profile.id if profile else None, job_id=item.id,
                                        context=target, title=f"{item.title} · {item.company}"[:240],
                                        template=options.template, one_page=options.one_page, content=content,
                                        method=method, explanation=explanation)
                checked += verify_draft(ctx, job, version)
                ctx.db.add(version)
                ctx.db.flush()
                drafts[item.id] = version.id
        except (HTTPException, ToolError):
            issues[item.id] = "A verified resume draft could not be created. Check the profile, selected job and evidence."
    return DraftOutput(drafts=drafts, issues=issues, claims_checked=checked)


def draft_cover(ctx, _):
    drafts = DraftOutput.model_validate(ctx.outputs["draft_resumes"])
    packages, issues, checked = {}, dict(drafts.issues), 0
    for job_id, resume_id in drafts.drafts.items():
        ctx.checkpoint()
        try:
            with ctx.db.begin_nested():
                job = ctx.db.get(core.Job, job_id)
                version = ctx.db.get(ResumeVersion, resume_id)
                count = verify_draft(ctx, job, version)
                if version.status != "draft":
                    raise ToolError("The resume changed. Review it in Resume Studio.")
                cover, email, subject, highlights, _, _ = generate_text(ctx.db, job, version, CoverInput())
                if not highlights or any(not any(tailoring.supports_text(row["text"], cite["excerpt"]) for cite in row["citations"])
                                         for row in highlights):
                    raise ToolError("The cover letter lacks verified highlights.")
                package = AgentPackage(task_id=ctx.task_id, job_id=job_id, resume_id=resume_id, resume_revision=version.revision,
                                       context_hash=version.context["agent_context_hash"], cover_letter=cover, email=email,
                                       subject=subject, claims_checked=count + len(highlights))
                ctx.db.add(package)
                ctx.db.flush()
                packages[job_id] = package.id
                checked += package.claims_checked
        except (HTTPException, ToolError):
            issues[job_id] = "The cover letter or email could not be grounded in verified resume evidence."
    return DraftOutput(drafts=drafts.drafts, packages=packages, issues=issues, claims_checked=checked)


def prepare_packages(ctx, _):
    result = DraftOutput.model_validate(ctx.outputs["draft_cover_letters"])
    packages, issues = {}, dict(result.issues)
    for job_id, package_id in result.packages.items():
        ctx.checkpoint()
        package = ctx.db.get(AgentPackage, package_id)
        version = ctx.db.get(ResumeVersion, package.resume_id) if package else None
        try:
            if not package or not version or version.revision != package.resume_revision:
                raise ToolError("Draft changed.")
            verify_draft(ctx, ctx.db.get(core.Job, job_id), version)
            packages[job_id] = package_id
        except ToolError:
            issues[job_id] = "The draft or supporting information changed before review."
    return DraftOutput(drafts=result.drafts, packages=packages, issues=issues, claims_checked=result.claims_checked)


def skill_gaps(ctx, _):
    skills, unreviewed = verified_vault_skills(ctx.db)
    profile = repo.get_profile(ctx.db)
    if profile:
        skills.update(repo.normalized(item.name) for item in profile.skills)
        skills.update(repo.normalized(tag.name) for item in profile.projects for tag in item.skills)
    frequencies, labels = Counter(), {}
    for row in ctx.outputs["analyze_requirements"]["requirements"].values():
        ctx.checkpoint()
        terms = {repo.normalized(term): term for term in row["required"] + row["preferred"]}
        frequencies.update(terms.keys())
        labels.update(terms)
    rows = [{"skill": labels[key], "requested": count,
             "status": "existing" if key in skills else "uncertain" if key in unreviewed or not (profile or skills) else "missing"}
            for key, count in sorted(frequencies.items(), key=lambda row: (-row[1], row[0]))[:40]]
    return GapsOutput(skills=rows, learning=[row["skill"] for row in rows if row["status"] == "missing"][:8])


def interview(ctx, _):
    item = ctx.jobs("analyze_requirements")[0]
    profile = repo.get_profile(ctx.db)
    target = ctx.outputs["analyze_requirements"]["requirements"][str(item.id)]
    terms = [term for term in repo.unique_tags(target["required"] + target["preferred"])
             if not tailoring.SUSPICIOUS.search(term)][:5]
    questions = [f"How would you use {term} to solve a problem in this role? Explain the tradeoffs." for term in terms]
    for project in (profile.projects if profile else []):
        if tailoring.SUSPICIOUS.search(project.name):
            continue
        matches = tailoring.terms_in(" ".join(skill.name for skill in project.skills), terms)
        if matches:
            questions.append(f"What did you personally contribute to {project.name} using {matches[0]}? How did you verify the result?")
        if len(questions) >= 8:
            break
    if not questions:
        questions.append(f"Which past project best demonstrates a responsibility for the {item.title} role?")
    return InterviewOutput(job_id=item.id, questions=questions)


def history(ctx, _, *, due_only=False):
    rows, total = [], 0
    today = date.today()
    for job in ctx.db.scalars(repo.jobs_query()):
        ctx.checkpoint()
        app = job.application
        followup = followup_state(app, today)
        include = followup in {"due_today", "overdue"} if due_only else bool(app.applied_on)
        if not include:
            continue
        total += 1
        if len(rows) < 30:
            rows.append({"job_id": job.id, "title": job.title, "company": job.company, "status": app.status,
                         "follow_up_on": app.follow_up_on.isoformat() if app.follow_up_on else None, "followup": followup})
    return HistoryOutput(rows=rows, total=total)


REGISTRY = {
    "read_profile": Tool("Read the local candidate profile", Input, ProfileOutput, "read", 5, read_profile),
    "discover_jobs": Tool("Refresh enabled public job boards", Input, DiscoveryOutput, "public_discovery", 150, discover, True),
    "search_jobs": Tool("Search available jobs and remove duplicates", SearchArgs, JobsOutput, "read", 20, search_jobs),
    "analyze_requirements": Tool("Analyze requirements for the matching jobs", Input, RequirementsOutput, "read", 15, requirements),
    "check_eligibility": Tool("Verify mandatory skills, experience and education", Input, JobsOutput, "read", 25, check_eligibility),
    "rank_jobs": Tool("Rank jobs that pass eligibility checks", CountArgs, JobsOutput, "read", 5, rank),
    "search_evidence": Tool("Retrieve supporting evidence from Knowledge Vault", EvidenceArgs, EvidenceOutput, "read", 115, evidence),
    "identify_skill_gaps": Tool("Compare requested skills with verified and unreviewed evidence", Input, GapsOutput, "read", 30, skill_gaps),
    "draft_resumes": Tool("Create tailored Resume Studio drafts", Input, DraftOutput, "local_draft", 100, draft_resumes),
    "draft_cover_letters": Tool("Draft cover letters and emails from supported resume claims", Input, DraftOutput, "local_draft", 100, draft_cover),
    "prepare_packages": Tool("Recheck draft packages for human review", Input, DraftOutput, "read", 65, prepare_packages),
    "read_application_history": Tool("Read recorded application history", Input, HistoryOutput, "read", 20, history),
    "check_followups": Tool("Find applications due for follow-up", Input, HistoryOutput, "read", 20, lambda ctx, data: history(ctx, data, due_only=True)),
    "prepare_interview": Tool("Prepare questions from job requirements and candidate projects", Input, InterviewOutput, "read", 15, interview),
    "read_analytics": Tool("Read factual application analytics", Input, AnalyticsOutput, "read", 20, lambda ctx, _: analytics(ctx.db)),
}


def validate_step(step, permissions):
    tool = REGISTRY.get(step.tool)
    if not tool:
        raise ToolError("Unknown agent tool.")
    if tool.permission not in permissions:
        raise ToolError("The reviewed workflow does not permit this tool.")
    return tool, tool.arguments.model_validate(step.args)
