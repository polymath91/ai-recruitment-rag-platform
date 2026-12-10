import re
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlsplit

from sqlalchemy import or_, select
from sqlalchemy.orm import selectinload

from . import models as m
from .schemas import JobInput, ProfileInput, Status


def normalized(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def unique_tags(values):
    tags = {}
    for value in values:
        tags.setdefault(normalized(value), value)
    return list(tags.values())


def url_key(value: str) -> str:
    url = urlsplit(value)
    host = url.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    if url.port and (url.scheme, url.port) not in {("http", 80), ("https", 443)}:
        host = f"{host}:{url.port}"
    tracking = {"gclid", "fbclid", "msclkid"}
    query = sorted(
        (key, val) for key, val in parse_qsl(url.query, keep_blank_values=True)
        if not key.casefold().startswith("utm_") and key.casefold() not in tracking
    )
    path = re.sub(r"%[\da-fA-F]{2}", lambda match: match[0].upper(), url.path)
    return host + (path.rstrip("/") or "/") + (f"?{urlencode(query)}" if query else "")


def get_profile(session):
    return session.get(m.Profile, 1)


def profile_data(profile, *, include_search_preferences=False) -> dict:
    preferences = {entry.kind: entry.value for entry in profile.preferences if entry.kind in {"job_type", "freshness"}}
    result = ProfileInput.model_validate({
        **{key: getattr(profile, key) for key in (
            "name", "email", "phone", "summary", "remote_preference", "experience_level",
        )},
        "skills": [entry.name for entry in profile.skills],
        "education": [
            {key: getattr(entry, key) for key in ("institution", "field", "degree", "graduation_year")}
            for entry in profile.education
        ],
        "experience": [
            {key: getattr(entry, key) for key in (
                "title", "organization", "kind", "start_date", "end_date", "description",
            )}
            for entry in profile.experience
        ],
        "projects": [
            {"name": entry.name, "description": entry.description, "skills": [tag.name for tag in entry.skills]}
            for entry in profile.projects
        ],
        "target_roles": [entry.value for entry in profile.preferences if entry.kind == "role"],
        "preferred_locations": [entry.value for entry in profile.preferences if entry.kind == "location"],
        "job_type": preferences.get("job_type", "any"),
        "freshness_days": int(preferences.get("freshness", 0)),
    })
    return result.model_dump(exclude=None if include_search_preferences else {"job_type", "freshness_days"})


def save_profile(session, data: ProfileInput):
    profile = get_profile(session) or m.Profile(id=1)
    for key, value in data.model_dump(exclude={
        "skills", "education", "experience", "projects", "target_roles", "preferred_locations", "job_type", "freshness_days",
    }).items():
        setattr(profile, key, value)
    skills = {row.name: row for row in profile.skills}
    profile.skills = [skills.get(name) or m.Skill(name=name) for name in unique_tags(data.skills)]
    def keep_rows(rows, model, entries):
        fields = type(entries[0]).model_fields if entries else ()
        existing = {}
        for row in rows:
            existing.setdefault(tuple(getattr(row, field) for field in fields), []).append(row)
        kept = []
        for item in entries:
            matching = existing.get(tuple(getattr(item, field) for field in fields))
            kept.append(matching.pop(0) if matching else model(**item.model_dump()))
        return kept

    profile.education = keep_rows(profile.education, m.Education, data.education)
    profile.experience = keep_rows(profile.experience, m.Experience, data.experience)
    projects = {(row.name, row.description, tuple(tag.name for tag in row.skills)): row for row in profile.projects}
    profile.projects = [
        projects.pop((entry.name, entry.description, tuple(unique_tags(entry.skills))), None) or
        m.Project(name=entry.name, description=entry.description, skills=[m.ProjectSkill(name=name) for name in unique_tags(entry.skills)])
        for entry in data.projects
    ]
    extras = {entry.kind: entry.value for entry in profile.preferences if entry.kind not in {"role", "location"}}
    for field, kind in (("job_type", "job_type"), ("freshness_days", "freshness")):
        if field in data.model_fields_set:
            extras[kind] = str(getattr(data, field))
    existing_preferences = {(entry.kind, entry.value): entry for entry in profile.preferences}
    profile.preferences = [
        existing_preferences.get((kind, value)) or m.Preference(kind=kind, value=value)
        for kind, values in (("role", data.target_roles), ("location", data.preferred_locations),
                             *((kind, [value]) for kind, value in extras.items()))
        for value in unique_tags(values)
    ]
    profile.updated_at = m.utc_now()
    session.add(profile)
    session.flush()
    return profile


def assign_job(job: m.Job, data: JobInput, *, title_key: str | None = None):
    fields = data.model_dump(include={"title", "company", "description", "location", "work_mode", "source", "discovered_on"})
    for key, value in fields.items():
        setattr(job, key, value)
    job.company_key = normalized(data.company)
    job.title_key = title_key or normalized(data.title)
    job.application_url = str(data.application_url) if data.application_url else None
    job.url_key = url_key(job.application_url) if job.application_url else None
    required_keys = {normalized(skill) for skill in data.required_skills}
    requirements = [
        m.JobRequirement(kind=kind, value=value, mandatory=kind == "required_skill")
        for kind, skills in (("required_skill", data.required_skills), ("preferred_skill", data.preferred_skills))
        for value in unique_tags(skills)
        if kind == "required_skill" or normalized(value) not in required_keys
    ]
    if data.minimum_years is not None or data.experience_requirements:
        requirements.append(m.JobRequirement(
            kind="experience", value=data.experience_requirements,
            minimum_years=data.minimum_years, mandatory=data.minimum_years is not None,
        ))
    if data.minimum_degree:
        requirements.append(m.JobRequirement(kind="degree", value=data.minimum_degree, mandatory=True))
    if data.education_requirements:
        requirements.append(m.JobRequirement(kind="education_notes", value=data.education_requirements, mandatory=False))
    job.requirements = requirements
    job.updated_at = m.utc_now()
    if job.application is None:
        job.application = m.Application(status=Status.DISCOVERED, notes="", activities=[
            m.Activity(kind="job_added", new_status=Status.DISCOVERED),
        ])


def application_data(application):
    return {key: getattr(application, key) for key in ("status", "notes", "applied_on", "follow_up_on")}


def job_data(job: m.Job) -> dict:
    result = {key: getattr(job, key) for key in (
        "id", "title", "company", "description", "location", "work_mode", "source", "application_url", "discovered_on",
    )}
    requirements = {entry.kind: entry for entry in job.requirements}
    experience = requirements.get("experience")
    result.update(
        required_skills=[entry.value for entry in job.requirements if entry.kind == "required_skill"],
        preferred_skills=[entry.value for entry in job.requirements if entry.kind == "preferred_skill"],
        experience_requirements=experience.value if experience else "",
        minimum_years=float(experience.minimum_years) if experience and experience.minimum_years is not None else None,
        minimum_degree=requirements["degree"].value if "degree" in requirements else None,
        education_requirements=requirements["education_notes"].value if "education_notes" in requirements else "",
        application=application_data(job.application),
    )
    return result


def jobs_query(q="", location="", status=None, work_mode=None):
    query = select(m.Job).options(selectinload(m.Job.requirements), selectinload(m.Job.application))
    if q:
        query = query.where(or_(
            m.Job.title.icontains(q, autoescape=True), m.Job.company.icontains(q, autoescape=True),
            m.Job.description.icontains(q, autoescape=True), m.Job.source.icontains(q, autoescape=True),
            m.Job.requirements.any(m.JobRequirement.value.icontains(q, autoescape=True)),
        ))
    if location:
        query = query.where(m.Job.location.icontains(location, autoescape=True))
    if status:
        query = query.where(m.Job.application.has(m.Application.status == status))
    if work_mode:
        query = query.where(m.Job.work_mode == work_mode)
    return query.order_by(m.Job.discovered_on.desc(), m.Job.id.desc())
