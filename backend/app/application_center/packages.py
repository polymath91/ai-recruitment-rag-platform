import json
from datetime import date
from hashlib import sha256
from io import BytesIO
from xml.sax.saxutils import escape

from docx import Document
from docx.shared import Mm, Pt
from fastapi import HTTPException
from pypdf import PdfReader
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate
from sqlalchemy import select

from .. import models as core, repository as repo
from ..discovery.models import JobDiscovery
from ..discovery.providers import DiscoveryError, safe_application_url
from ..discovery.relevance import Ranking
from ..matching import match
from ..resume.exporting import filename_for, make_pdf, pdf_fonts
from ..resume.models import ApplicationResume, ResumeVersion
from ..resume.providers import HTTPGenerationProvider, ProviderFailure, configuration
from ..resume.tailoring import SUSPICIOUS, terms_in, validate_approved_evidence
from ..vault.service import begin_vault_write
from .models import ApplicationApproval, ApplicationPackage, CandidateLinks, CoverLetterVersion, EmailDraft, GmailGrant


def fingerprint(data):
    return sha256(json.dumps(data, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":")).encode()).hexdigest()


def sha(content):
    return sha256(content).hexdigest()


def job_and_application(db, job_id):
    job = db.get(core.Job, job_id)
    if job is None or job.application is None:
        raise HTTPException(404, "Application not found.")
    return job, job.application


def linked_resume(db, job, application):
    link = db.get(ApplicationResume, application.id)
    resume = db.get(ResumeVersion, link.version_id) if link else None
    if not resume or resume.job_id != job.id or resume.status != "approved":
        raise HTTPException(409, "Attach an approved tailored resume for this job in the application tracker first.")
    validate_approved_evidence(db, resume)
    return resume


def get_package(db, application):
    return db.scalar(select(ApplicationPackage).where(ApplicationPackage.application_id == application.id))


def get_drafts(db, package):
    cover = db.scalar(select(CoverLetterVersion).where(
        CoverLetterVersion.package_id == package.id, CoverLetterVersion.revision == package.revision,
    ))
    email = db.scalar(select(EmailDraft).where(
        EmailDraft.package_id == package.id, EmailDraft.revision == package.revision,
    ))
    return cover, email


def last_approval(db, package):
    return db.scalar(select(ApplicationApproval).where(ApplicationApproval.package_id == package.id)
                     .order_by(ApplicationApproval.id.desc()).limit(1))


def approved_claims(resume):
    return [
        {"text": line["text"], "citations": [cite for cite in line["citations"] if cite["approved"]]}
        for section in ("projects", "experience", "skills", "achievements", "certifications")
        for line in resume.content.get(section, [])
        if any(cite["approved"] for cite in line["citations"]) and not SUSPICIOUS.search(line["text"])
    ]


def generate_text(db, job, resume, data):
    profile = repo.get_profile(db)
    profile_data = repo.profile_data(profile) if profile else None
    name = (profile_data or {}).get("name") or next(
        (line["text"] for line in resume.content.get("contact", [])), "",
    )
    if not name.strip():
        raise HTTPException(422, "Add a candidate name to the profile or approved resume.")
    name, role, company = (" ".join(value.split()) for value in (name, job.title, job.company))
    if any(SUSPICIOUS.search(value) for value in (role, company, name)):
        raise HTTPException(422, "Review the job title, company, and candidate name before generating.")
    fields = repo.job_data(job)
    keywords = fields["required_skills"] + fields["preferred_skills"]
    catalog = sorted(approved_claims(resume), key=lambda item: -len(terms_in(item["text"], keywords)))[:30]
    method, notice = "deterministic", None
    if data.provider != "deterministic" and catalog:
        try:
            settings = configuration(data.provider)
            if settings.external and not data.authorize_external:
                raise HTTPException(403, "Confirm external sharing for this generation or use the deterministic option.")
            items = {str(i): item for i, item in enumerate(catalog)}
            plan = HTTPGenerationProvider(settings).plan(
                {"role": role, "company": company, "required": fields["required_skills"], "preferred": fields["preferred_skills"]},
                [{"id": key, "text": item["text"]} for key, item in items.items()],
            )
            if not plan.order or len(set(plan.order)) != len(plan.order) or any(key not in items for key in plan.order):
                raise ProviderFailure("Provider returned an invalid ranking. Used local drafting.")
            catalog = [items[key] for key in plan.order] + [item for key, item in items.items() if key not in plan.order]
            method = data.provider
        except ProviderFailure:
            notice = "The selected AI provider was unavailable. This draft uses local evidence ranking."
    # Select complete sourced statements so that omissions or paraphrases cannot change their meaning.
    highlights = [item for item in catalog if len(item["text"]) <= 320][:3]
    salutation = f"Dear {company} hiring team,"
    intro = f"I am applying for the {role} role at {company}."
    proof = [f"• {item['text']}" for item in highlights]
    focus = terms_in(" ".join(item["text"] for item in highlights), keywords)
    connection = ("The role’s focus on " + ", ".join(focus[:3]) + " is what drew me to this opportunity."
                  if focus else "I would welcome a conversation about the role and how I could contribute.")
    cover = "\n\n".join([salutation, intro, *(
        ["The following experience is relevant to the position:\n" + "\n".join(proof)] if proof else []
    ), connection, "Thank you for considering my application.", "Sincerely,\n" + name])
    email_intro = f"My name is {name}, and I am applying for the {role} role at {company}."
    email = ["Hello,", email_intro]
    if proof:
        email.append("Relevant highlights:\n" + "\n".join(proof[:1 if data.style == "short" else 2]))
    email.append(connection)
    links = db.get(CandidateLinks, profile.id) if profile else None
    if links:
        email.extend(label + " " + value for label, value in (
            ("Portfolio", links.portfolio), ("GitHub", links.github), ("LinkedIn", getattr(links, "linkedin", None)),
        ) if value)
    email.extend(["Thank you for your time.", "Best,\n" + name])
    return cover, "\n\n".join(email), f"Application for {role} · {name}"[:240], highlights, method, notice


def snapshot_review(db, job, profile, embedder):
    data = repo.job_data(job)
    data["match"] = match(data, profile, date.today())
    metadata = db.get(JobDiscovery, job.id)
    data = Ranking(db, embedder).evaluate(data, metadata, profile, detail=False)
    unresolved = [item for item in data["match"]["eligibility"] if item["status"] != "met"]
    return {
        "job": {"title": job.title, "company": job.company, "location": job.location, "description": job.description,
                "source": job.source, "application_url": job.application_url},
        "company_source_data": {key: metadata.details[key] for key in (
            "department", "employment_type", "published_at", "salary",
        ) if metadata and key in metadata.details},
        "match": data["match"], "relevance": data["relevance"], "mandatory_warnings": unresolved,
        "context_hash": review_context(db, job, profile),
    }


def review_context(db, job, profile):
    fields = {key: value for key, value in repo.job_data(job).items() if key != "application"}
    metadata = db.get(JobDiscovery, job.id)
    return fingerprint({"job": fields, "discovery": metadata.details if metadata else None,
                        "profile": repo.profile_data(profile) if profile else None})


def generate_package(db, job_id, data, embedder):
    job, application = job_and_application(db, job_id)
    resume = linked_resume(db, job, application)
    resume_id, revision = resume.id, resume.revision
    snapshot = snapshot_review(db, job, repo.get_profile(db), embedder)
    cover, message, subject, sources, method, notice = generate_text(db, job, resume, data)
    app_id = application.id
    db.rollback()
    begin_vault_write(db)
    job, application = job_and_application(db, job_id)
    current = linked_resume(db, job, application)
    if application.id != app_id or (current.id, current.revision) != (resume_id, revision):
        raise HTTPException(409, "The attached resume changed while drafting. Generate again.")
    if review_context(db, job, repo.get_profile(db)) != snapshot["context_hash"]:
        raise HTTPException(409, "The target job or candidate profile changed while drafting. Generate again.")
    package = get_package(db, application)
    recipient, include_cover = None, False
    if package is None:
        package = ApplicationPackage(application_id=application.id, revision=0)
        db.add(package)
    else:
        _, previous = get_drafts(db, package)
        recipient, include_cover = previous.recipient, previous.include_cover
    package.resume_id, package.resume_revision, package.review = resume_id, revision, snapshot
    package.revision += 1
    db.flush()
    db.add(CoverLetterVersion(package_id=package.id, revision=package.revision, text=cover, sources=sources,
                              candidate_edited=False, method=method))
    db.add(EmailDraft(package_id=package.id, revision=package.revision, recipient=recipient, subject=subject,
                      text=message, style=data.style, include_cover=include_cover, candidate_edited=False))
    db.commit()
    return present_package(db, job, application, package) | {"notice": notice}


def save_drafts(db, job, application, data):
    package = get_package(db, application)
    if not package or package.revision != data.revision:
        raise HTTPException(409, "The draft changed. Reload it before saving.")
    cover, email = get_drafts(db, package)
    package.revision += 1
    db.add(CoverLetterVersion(package_id=package.id, revision=package.revision, text=data.cover_letter,
        sources=[item for item in cover.sources if item["text"] in data.cover_letter],
        candidate_edited=cover.candidate_edited or cover.text != data.cover_letter, method=cover.method))
    db.add(EmailDraft(package_id=package.id, revision=package.revision, recipient=data.recipient,
        subject=data.subject, text=data.email, style=email.style, include_cover=data.include_cover,
        candidate_edited=email.candidate_edited or (email.subject, email.text) != (data.subject, data.email)))
    db.commit()
    return present_package(db, job, application, package)


def review_payload(db, job, application, package, cover, email):
    resume = linked_resume(db, job, application)
    if (resume.id, resume.revision) != (package.resume_id, package.resume_revision):
        raise HTTPException(409, "The attached resume changed. Regenerate this application package.")
    if (job.title, job.company, job.application_url) != (
        package.review["job"]["title"], package.review["job"]["company"], package.review["job"]["application_url"],
    ):
        raise HTTPException(409, "The job title, company, or URL changed. Regenerate this application package.")
    profile = repo.get_profile(db)
    context = review_context(db, job, profile)
    if package.review.get("context_hash", context) != context:
        raise HTTPException(409, "The job requirements or candidate profile changed. Regenerate this application package.")
    grant = db.get(GmailGrant, "send")
    contents = {
        "application_id": application.id, "job_id": job.id, "role": job.title, "company": job.company,
        "url": job.application_url, "job_hash": fingerprint({k: v for k, v in repo.job_data(job).items() if k != "application"}),
        "resume_id": resume.id, "resume_revision": resume.revision, "resume_hash": fingerprint(resume.content),
        "revision": package.revision, "recipient": email.recipient, "subject": email.subject, "email": email.text,
        "cover_letter": cover.text, "include_cover": email.include_cover, "sender": grant.account if grant else profile.email if profile else None,
        "candidate_edited": cover.candidate_edited or email.candidate_edited,
        "warnings": package.review["mandatory_warnings"], "profile_hash": fingerprint(repo.profile_data(profile)) if profile else None,
        "resume_name": filename_for(resume.content, {"company": job.company, "role": job.title}, "pdf"),
        "cover_name": "Cover_Letter_" + filename_for(resume.content, {"company": job.company, "role": job.title}, "pdf").removesuffix("_Resume.pdf") + ".pdf",
    }
    return resume, contents


def present_package(db, job, application, package):
    if package is None:
        return None
    cover, email = get_drafts(db, package)
    approval = last_approval(db, package)
    try:
        _, payload = review_payload(db, job, application, package, cover, email)
        token, stale = fingerprint(payload), None
    except HTTPException as error:
        payload, token, stale = {}, None, error.detail
    active = approval and approval.revision == package.revision and token == approval.review_token
    return {
        "revision": package.revision, "resume_id": package.resume_id, "target": package.review, "cover_letter": cover.text,
        "history": [{"revision": entry.revision, "text": entry.text, "method": entry.method, "created_at": entry.created_at}
                     for entry in db.scalars(select(CoverLetterVersion).where(CoverLetterVersion.package_id == package.id)
                                             .order_by(CoverLetterVersion.revision.desc()))],
        "recipient": email.recipient, "subject": email.subject, "email": email.text, "style": email.style,
        "include_cover": email.include_cover, "candidate_edited": cover.candidate_edited or email.candidate_edited,
        "sources": cover.sources, "method": cover.method, "review_token": token, "stale": stale,
        "sender": payload.get("sender"), "resume_name": payload.get("resume_name"), "cover_name": payload.get("cover_name"),
        "approval": {"id": approval.id, "digest": approval.digest, "method": approval.snapshot["method"],
                     "created_at": approval.created_at, "reapply": approval.snapshot["reapply"]} if active else None,
    }


def cover_bytes(text, kind):
    if kind == "txt":
        return text.encode("utf-8")
    buffer = BytesIO()
    if kind == "docx":
        document = Document()
        page = document.sections[0]
        page.page_width, page.page_height = Mm(210), Mm(297)
        page.left_margin = page.right_margin = page.top_margin = page.bottom_margin = Mm(20)
        style = document.styles["Normal"]
        style.font.name, style.font.size = "Arial", Pt(11)
        for block in text.split("\n\n"):
            document.add_paragraph(block)
        document.save(buffer)
    else:
        style = ParagraphStyle("Cover", fontName=pdf_fonts()[0], fontSize=11, leading=15, spaceAfter=11)
        document = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm,
                                     topMargin=20 * mm, bottomMargin=20 * mm, title="Cover letter")
        document.build([Paragraph(escape(block).replace("\n", "<br/>"), style) for block in text.split("\n\n") if block.strip()])
    return buffer.getvalue()


def validate_pdf(blob):
    if not blob or not blob.startswith(b"%PDF-") or len(blob) > 15 * 1024 * 1024:
        raise HTTPException(409, "An attachment is missing, invalid, or exceeds the size limit.")
    try:
        reader = PdfReader(BytesIO(blob), strict=True)
        if reader.is_encrypted or not len(reader.pages):
            raise ValueError
    except Exception as error:
        raise HTTPException(409, "The approved attachment is not a readable PDF.") from error


def approve_package(db, job, application, data):
    package = get_package(db, application)
    if not package or package.revision != data.revision:
        raise HTTPException(409, "The draft changed. Reload it and review the latest content.")
    cover, email = get_drafts(db, package)
    resume, payload = review_payload(db, job, application, package, cover, email)
    if fingerprint(payload) != data.review_token:
        raise HTTPException(409, "The review details changed. Reload and review them again.")
    if data.method == "email" and not email.recipient:
        raise HTTPException(422, "Enter a verified recipient address before approving email.")
    if data.method == "portal":
        try:
            if not safe_application_url(job.application_url):
                raise DiscoveryError("Missing application portal.")
        except DiscoveryError as error:
            raise HTTPException(422, "Set a valid official application URL before approving a portal submission.") from error
    if payload["candidate_edited"] and not data.acknowledge_edits:
        raise HTTPException(422, "Confirm you reviewed the accuracy of your edits.")
    pdf = make_pdf(resume.content, resume.template, resume.one_page)
    letter = cover_bytes(cover.text, "pdf") if email.include_cover else None
    validate_pdf(pdf)
    if letter:
        validate_pdf(letter)
    payload.update({"method": data.method, "reapply": data.reapply, "resume_sha": sha(pdf),
                    "cover_sha": sha(letter) if letter else None})
    approval = ApplicationApproval(package_id=package.id, revision=package.revision, review_token=data.review_token,
        digest=fingerprint(payload), snapshot=payload, resume_pdf=pdf, cover_pdf=letter)
    db.add(approval)
    db.commit()
    return present_package(db, job, application, package)


def verified_approval(db, job, application, approval_id=None, digest=None):
    package = get_package(db, application)
    approval = last_approval(db, package) if package else None
    if not approval or (approval_id is not None and approval_id != approval.id):
        raise HTTPException(409, "Review and approve the current package first.")
    cover, email = get_drafts(db, package)
    _, current = review_payload(db, job, application, package, cover, email)
    if (package.revision != approval.revision or fingerprint(current) != approval.review_token
            or fingerprint(approval.snapshot) != approval.digest or (digest is not None and digest != approval.digest)):
        raise HTTPException(409, "The approved content or attached resume changed. Review and approve again.")
    pdf, letter = approval.resume_pdf, approval.cover_pdf
    if (not pdf or sha(pdf) != approval.snapshot["resume_sha"]
            or (sha(letter) if letter else None) != approval.snapshot["cover_sha"]):
        raise HTTPException(409, "The attachment integrity check failed. Approve the package again.")
    validate_pdf(pdf)
    if letter:
        validate_pdf(letter)
    return approval
