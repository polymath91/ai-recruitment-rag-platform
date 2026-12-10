from datetime import timezone
import os
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .. import models as core, repository
from ..application_center.models import ApplicationQueueItem, CandidateLinks
from ..schemas import Status
from ..vault.embeddings import Embedder
from ..vault.models import EvidenceRecord, EvidenceRejection
from ..vault.routes import PrivateJSON, provider, vault_session
from ..vault.service import begin_vault_write
from . import tailoring
from .exporting import clear_exports, filename_for, make_docx, make_pdf, store_export
from .models import ApplicationResume, ResumeEvidenceApproval, ResumeVersion
from .providers import ProviderFailure, configuration, provider_health
from .schemas import (
    ApproveEvidenceInput, AssociateInput, EditInput, GenerateInput, LocalModelInput, ProviderCheck, RegenerateInput, ReviewInput,
    SECTIONS, TargetInput,
)

router = APIRouter(prefix="/api/resume", tags=["Resume Studio"], default_response_class=PrivateJSON)

Database = Annotated[Session, Depends(vault_session)]
EmbeddingProvider = Annotated[Embedder, Depends(provider)]


def find_version(db, version_id, *, write=False):
    version = db.get(ResumeVersion, version_id, with_for_update=write)
    if not version:
        raise HTTPException(404, "Resume version not found.")
    return version


def summary(version):
    return {
        **{key: getattr(version, key) for key in ("id", "job_id", "candidate_id", "title", "template", "one_page", "method",
                                                   "status", "revision")},
        "role": version.context["role"], "company": version.context["company"],
        "created_at": version.created_at.replace(tzinfo=timezone.utc),
        "updated_at": version.updated_at.replace(tzinfo=timezone.utc),
    }


def present(db, version):
    content = tailoring.recheck_claims(db, version.content)
    profile = repository.get_profile(db)
    links = db.get(CandidateLinks, profile.id) if profile else None
    return {
        **summary(version), "context": version.context, "content": content, "explanation": version.explanation,
        "quality": tailoring.quality(
            content, version.context, version.one_page,
            template=version.template, profile=profile, links=links,
        ),
    }


def require_revision(version, revision):
    if version.revision != revision:
        raise HTTPException(409, "This version was changed in another tab. Reload it before editing.")


def invalidate_job_approvals(db, job_id):
    if not job_id:
        return
    application = db.scalar(select(core.Application).where(core.Application.job_id == job_id))
    if application and not application.applied_on:
        db.execute(delete(ApplicationResume).where(ApplicationResume.application_id == application.id))
        if application.status == Status.READY:
            application.status = Status.PREPARING
    item = db.get(ApplicationQueueItem, job_id)
    if item and not item.submission and item.stage != "submitted":
        item.attachment = None
        item.review = {k: v for k, v in item.review.items() if k not in {"manual", "mock", "browser_result"}}
        if item.stage in {"ready_to_apply", "awaiting_approval"}:
            item.stage = "needs_user_input"


def detach(db, version):
    db.execute(delete(ApplicationResume).where(ApplicationResume.version_id == version.id))
    invalidate_job_approvals(db, version.job_id)


@router.get("/providers")
def available_providers():
    settings = {"deterministic": {"available": True, "external": False}}
    for name in ("ollama", "openai_compatible"):
        try:
            config = configuration(name)
            settings[name] = {"available": True, "external": config.external, "model": config.model}
        except ProviderFailure:
            settings[name] = {"available": False, "external": name == "openai_compatible"}
    return settings


@router.post("/providers/check")
def check_provider(data: ProviderCheck):
    try:
        config = configuration(data.provider, require_model=data.provider != "ollama")
        if config.external and not data.authorize_external:
            raise HTTPException(403, "Authorize a model-list request to the configured endpoint first.")
        return provider_health(data.provider)
    except ProviderFailure as error:
        raise HTTPException(422, str(error)) from None


@router.put("/providers/ollama/model")
def select_local_model(data: LocalModelInput):
    try:
        health = provider_health("ollama")
    except ProviderFailure as error:
        raise HTTPException(422, str(error)) from None
    if data.model not in health["models"]:
        raise HTTPException(422, "Choose an installed model from the Ollama connection test.")
    os.environ["HIREPILOT_OLLAMA_MODEL"] = data.model
    return {"model": data.model}


@router.post("/analyze")
def analyze(data: TargetInput, db: Database, embedder: EmbeddingProvider):
    profile = repository.get_profile(db)
    context = tailoring.analyze_target(db, data, profile)
    evidence, issue = tailoring.suggest_evidence(db, embedder, context)
    return {"target": context, "evidence": evidence, "retrieval_issue": issue}


@router.post("/evidence/approve")
def approve_evidence(data: ApproveEvidenceInput, db: Database):
    ids = set(data.evidence_ids)
    begin_vault_write(db)
    records = db.scalars(select(EvidenceRecord.id).where(EvidenceRecord.id.in_(ids))).all()
    if set(records) != ids:
        raise HTTPException(409, "Some evidence has changed. Analyze the job again.")
    if db.scalar(select(EvidenceRejection.evidence_id).where(EvidenceRejection.evidence_id.in_(ids)).limit(1)):
        raise HTTPException(409, "A record was rejected in Knowledge Vault. Review it there before approving.")
    existing = set(db.scalars(select(ResumeEvidenceApproval.evidence_id).where(ResumeEvidenceApproval.evidence_id.in_(ids))))
    db.add_all(ResumeEvidenceApproval(evidence_id=item) for item in ids - existing)
    db.commit()
    return {"approved_ids": sorted(ids)}


@router.get("/versions")
def versions(db: Database, job_id: int | None = None):
    query = select(ResumeVersion).order_by(ResumeVersion.updated_at.desc(), ResumeVersion.id.desc())
    if job_id is not None:
        query = query.where(ResumeVersion.job_id == job_id)
    return [summary(version) for version in db.scalars(query)]


@router.post("/versions", status_code=201)
def generate(data: GenerateInput, db: Database):
    profile = repository.get_profile(db)
    target = tailoring.analyze_target(db, data.target, profile)
    content, method, explanation = tailoring.create_draft(db, profile, target, data, data.one_page)
    version = ResumeVersion(
        candidate_id=profile.id if profile else None, job_id=target["job_id"], context=target,
        title=(target["role"] + " · " + target["company"])[:240], template=data.template, one_page=data.one_page,
        content=content, method=method, explanation=explanation,
    )
    db.add(version)
    invalidate_job_approvals(db, target["job_id"])
    db.commit()
    return present(db, version)


@router.get("/versions/{version_id}")
def read_version(version_id: int, db: Database):
    return present(db, find_version(db, version_id))


@router.put("/versions/{version_id}")
def save_version(version_id: int, data: EditInput, db: Database):
    begin_vault_write(db)
    version = find_version(db, version_id, write=True)
    require_revision(version, data.revision)
    originals = {section: {item["text"]: item for item in version.content.get(section, [])} for section in SECTIONS}
    profile = repository.get_profile(db)
    links = db.get(CandidateLinks, profile.id) if profile else None
    for section, claim in tailoring.profile_catalog(profile, links):
        originals[section].setdefault(claim.text, claim.model_dump())
    version.content = {
        section: [
            originals[section].get(line, {"text": line, "citations": []}) for line in data.sections.get(section, [])
        ] for section in SECTIONS
    }
    version.title, version.template, version.one_page = data.title, data.template, data.one_page
    version.status = "draft"
    version.revision += 1
    detach(db, version)
    db.commit()
    clear_exports(version_id)
    return present(db, version)


@router.post("/versions/{version_id}/review")
def review_version(version_id: int, data: ReviewInput, db: Database):
    begin_vault_write(db)
    version = find_version(db, version_id, write=True)
    require_revision(version, data.revision)
    content = tailoring.recheck_claims(db, version.content)
    if data.decision == "approved":
        profile = repository.get_profile(db)
        links = db.get(CandidateLinks, profile.id) if profile else None
        quality = tailoring.quality(
            content, version.context, version.one_page,
            template=version.template, profile=profile, links=links,
        )
        if quality["unsupported"] or quality["unreviewed"]:
            raise HTTPException(422, "Remove or support unverified statements before approving this version.")
        if not content.get("contact") or not any(content.get(section) for section in SECTIONS if section != "contact"):
            raise HTTPException(422, "Add candidate contact details and at least one supported resume statement before approval.")
    else:
        detach(db, version)
    version.content, version.status = content, data.decision
    version.revision += 1
    db.commit()
    if data.decision == "rejected":
        clear_exports(version_id)
    return present(db, version)


@router.post("/versions/{version_id}/duplicate", status_code=201)
def duplicate_version(version_id: int, db: Database):
    source = find_version(db, version_id)
    version = ResumeVersion(
        candidate_id=source.candidate_id, job_id=source.job_id, title=(source.title[:232] + " (copy)"), template=source.template,
        one_page=source.one_page, context=source.context, content=source.content, explanation=source.explanation, method=source.method,
    )
    db.add(version)
    db.commit()
    return present(db, version)


@router.post("/versions/{version_id}/regenerate")
def regenerate(version_id: int, data: RegenerateInput, db: Database):
    source = find_version(db, version_id)
    revision, target, one_page = source.revision, source.context, source.one_page
    content, method, explanation = tailoring.create_draft(db, repository.get_profile(db), target, data, one_page)
    db.rollback()
    begin_vault_write(db)
    version = find_version(db, version_id, write=True)
    require_revision(version, revision)
    version.content = {**version.content, **{section: content[section] for section in data.sections}}
    version.method = method
    version.explanation = explanation + ["Replaced only the selected sections in this revision."]
    version.status = "draft"
    version.revision += 1
    detach(db, version)
    db.commit()
    clear_exports(version_id)
    return present(db, version)


@router.delete("/versions/{version_id}", status_code=204, response_class=Response)
def remove_version(version_id: int, db: Database):
    begin_vault_write(db)
    db.delete(find_version(db, version_id, write=True))
    db.commit()
    clear_exports(version_id)
    return Response(status_code=204)


@router.get("/versions/{version_id}/preview", response_class=Response)
def preview_version(version_id: int, db: Database):
    version = find_version(db, version_id)
    content = tailoring.recheck_claims(db, version.content)
    data = make_pdf(content, version.template, version.one_page)
    filename = filename_for(content, version.context, "pdf")
    return Response(data, media_type="application/pdf", headers={
        "Content-Disposition": "inline; filename*=UTF-8''" + quote(filename, safe=""),
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
    })


@router.get("/versions/{version_id}/export/{file_format}", response_class=Response)
def export_version(version_id: int, file_format: Literal["pdf", "docx"], db: Database):
    version = find_version(db, version_id)
    if version.status != "approved":
        raise HTTPException(409, "Approve this version before exporting.")
    tailoring.validate_approved_evidence(db, version)
    if file_format == "pdf":
        data = make_pdf(version.content, version.template, version.one_page)
        content_type = "application/pdf"
    else:
        data = make_docx(version.content, version.template, version.one_page)
        content_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    filename = filename_for(version.content, version.context, file_format)
    store_export(version_id, filename, data)
    return Response(data, media_type=content_type, headers={
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename, safe=""),
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
    })


def find_application(db, job_id):
    application = db.scalar(select(core.Application).where(core.Application.job_id == job_id))
    if application is None:
        raise HTTPException(404, "Application not found.")
    return application


@router.get("/applications/{job_id}")
def application_resume(job_id: int, db: Database):
    application = find_application(db, job_id)
    link = db.get(ApplicationResume, application.id)
    return {"version_id": link.version_id if link else None}


@router.put("/applications/{job_id}")
def associate_resume(job_id: int, data: AssociateInput, db: Database):
    begin_vault_write(db)
    application = find_application(db, job_id)
    version = find_version(db, data.version_id)
    if version.job_id != job_id or version.status != "approved":
        raise HTTPException(422, "Choose an approved resume for this job.")
    tailoring.validate_approved_evidence(db, version)
    link = db.get(ApplicationResume, application.id)
    if not link:
        link = ApplicationResume(application_id=application.id)
        db.add(link)
    modified = link.version_id != version.id
    link.version_id = version.id
    if data.mark_ready and application.status not in {Status.DISCOVERED, Status.SAVED, Status.PREPARING, Status.READY}:
        raise HTTPException(409, "This application has already moved beyond preparation. Attach the resume without changing its status.")
    if data.mark_ready and application.status != Status.READY:
        application.activities.append(core.Activity(kind="status_changed", previous_status=application.status, new_status=Status.READY))
        application.status = Status.READY
    elif modified:
        application.activities.append(core.Activity(kind="details_updated", previous_status=application.status, new_status=application.status))
    db.commit()
    return {"version_id": version.id, "status": application.status}
