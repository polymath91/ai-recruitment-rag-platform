from dataclasses import dataclass
from datetime import timezone
from hashlib import sha256

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from ..models import utc_now
from ..resume.models import ResumeEvidenceApproval
from .embeddings import Embedder, EmbeddingUnavailable, unit_vectors
from .extraction import chunk_and_extract
from .models import VaultChunk, VaultDocument, EvidenceRecord, EvidenceRejection
from .parsing import parse_document
from .schemas import DocumentDetail, DocumentSummary, EvidenceView, Source


class DuplicateDocument(ValueError):
    pass


@dataclass
class DocumentIndex:
    text: str
    chunks: list[VaultChunk]
    error: str | None


def build_index(content: bytes, format_name: str, document_type: str, manual_type: str | None, embedder: Embedder) -> DocumentIndex:
    pages = parse_document(content, format_name)
    text = "\n\n".join(page.text for page in pages)
    drafts = chunk_and_extract(pages, document_type, manual_type)
    if not drafts:
        return DocumentIndex(text, [], "No readable text was found. Use a text based original or add the evidence manually.")

    error = None
    try:
        vectors = unit_vectors(embedder, [draft.excerpt for draft in drafts])
        if not vectors.any():
            error = "The local model could not index any of this text."
    except EmbeddingUnavailable as unavailable:
        error = str(unavailable)
        vectors = None

    chunks = []
    for position, draft in enumerate(drafts):
        vector = vectors[position] if vectors is not None else None
        indexed = vector is not None and bool(vector.any())
        chunks.append(VaultChunk(
            ordinal=position,
            excerpt=draft.excerpt,
            page=draft.page,
            line_start=draft.line_start,
            line_end=draft.line_end,
            embedding_model=embedder.model_id if indexed else None,
            embedding=vector.tobytes() if indexed else None,
            evidence=[
                EvidenceRecord(evidence_type=item.evidence_type, value=item.value, excerpt=item.excerpt,
                               line_start=item.line_start, line_end=item.line_end, confidence=item.confidence)
                for item in draft.evidence
            ],
        ))
    return DocumentIndex(text, chunks, error)


def apply_index(document: VaultDocument, index: DocumentIndex, *, preserve_records=False):
    document.extracted_text = index.text
    new_status = "failed" if index.error else "ready"
    document.status = new_status
    document.processing_error = index.error
    document.processed_at = utc_now()
    if preserve_records:
        for old, new in zip(document.chunks, index.chunks, strict=True):
            old.embedding, old.embedding_model = new.embedding, new.embedding_model
    else:
        document.chunks = index.chunks


def evidence_shape(chunks):
    return [(chunk.excerpt, chunk.page, chunk.line_start, chunk.line_end, [
        (row.evidence_type, row.value, row.excerpt, row.line_start, row.line_end, row.confidence)
        for row in chunk.evidence
    ]) for chunk in chunks]


def ingest(session: Session, embedder: Embedder, *, name: str, document_type: str, format_name: str,
           content: bytes, manual_type: str | None = None,
           replaces: tuple[int, int] | None = None) -> DocumentSummary:
    fingerprint = sha256(content).hexdigest()
    if session.scalar(select(VaultDocument.id).where(VaultDocument.content_hash == fingerprint)) is not None:
        raise DuplicateDocument
    session.rollback()
    index = build_index(content, format_name, document_type, manual_type, embedder)
    document = VaultDocument(
        name=name, document_type=document_type, file_format=format_name,
        content_hash=fingerprint, source_content=content, size_bytes=len(content), manual_evidence_type=manual_type,
    )
    apply_index(document, index)
    if replaces:
        begin_vault_write(session)
        original = evidence_in_document(session, *replaces)
        if original is None:
            raise LookupError("The original evidence changed. Reload the document.")
        set_review(session, original.id, "rejected")
    session.add(document)
    try:
        session.flush()
        summary = summarize(document)
        session.commit()
    except IntegrityError as error:
        session.rollback()
        if session.scalar(select(VaultDocument.id).where(VaultDocument.content_hash == fingerprint)) is None:
            raise
        raise DuplicateDocument from error
    return summary


def begin_vault_write(session: Session):
    if session.get_bind().dialect.name == "sqlite":
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")


def evidence_in_document(session, document_id, evidence_id):
    return session.scalar(select(EvidenceRecord).join(VaultChunk).where(
        EvidenceRecord.id == evidence_id, VaultChunk.document_id == document_id,
    ))


def set_review(session, evidence_id, decision):
    for model, label in ((ResumeEvidenceApproval, "approved"), (EvidenceRejection, "rejected")):
        existing = session.get(model, evidence_id)
        if label == decision and not existing:
            session.add(model(evidence_id=evidence_id))
        elif label != decision and existing:
            session.delete(existing)


def reprocess(session: Session, embedder: Embedder, document: VaultDocument) -> DocumentSummary | None:
    document_id = document.id
    content, format_name = document.source_content, document.file_format
    document_type, manual_type = document.document_type, document.manual_evidence_type
    session.rollback()
    index = build_index(content, format_name, document_type, manual_type, embedder)
    begin_vault_write(session)
    current = session.get(VaultDocument, document_id, with_for_update=True)
    if current is None:
        return None
    if index.error and current.status == "ready":
        raise EmbeddingUnavailable(index.error)
    unchanged = evidence_shape(current.chunks) == evidence_shape(index.chunks)
    if not unchanged:
        current.chunks.clear()
        session.flush()
    apply_index(current, index, preserve_records=unchanged)
    session.flush()
    summary = summarize(current)
    session.commit()
    return summary


def summarize(document: VaultDocument) -> DocumentSummary:
    return DocumentSummary(
        id=document.id, name=document.name, document_type=document.document_type, file_format=document.file_format,
        content_hash=document.content_hash, size_bytes=document.size_bytes, status=document.status,
        processing_error=document.processing_error, ingested_at=document.ingested_at.replace(tzinfo=timezone.utc),
        processed_at=document.processed_at.replace(tzinfo=timezone.utc),
    )


def source_for(document: VaultDocument, chunk: VaultChunk, evidence: EvidenceRecord | None = None) -> Source:
    span = evidence if evidence is not None else chunk
    return Source(
        document_id=document.id, name=document.name, document_type=document.document_type, page=chunk.page,
        line_start=span.line_start, line_end=span.line_end,
    )


def details(session: Session, document_id: int) -> DocumentDetail | None:
    query = select(VaultDocument).where(VaultDocument.id == document_id).options(
        selectinload(VaultDocument.chunks).selectinload(VaultChunk.evidence),
    )
    document = session.scalar(query)
    if document is None:
        return None
    ids = [item.id for chunk in document.chunks for item in chunk.evidence]
    approved = set(session.scalars(select(ResumeEvidenceApproval.evidence_id).where(
        ResumeEvidenceApproval.evidence_id.in_(ids)))) if ids else set()
    rejected = set(session.scalars(select(EvidenceRejection.evidence_id).where(
        EvidenceRejection.evidence_id.in_(ids)))) if ids else set()
    return DocumentDetail(
        **summarize(document).model_dump(),
        extracted_text=document.extracted_text,
        chunk_count=len(document.chunks),
        evidence=[
            EvidenceView(id=item.id, evidence_type=item.evidence_type, value=item.value, excerpt=item.excerpt,
                         confidence=item.confidence, source=source_for(document, chunk, item),
                         review="rejected" if item.id in rejected else "approved" if item.id in approved else "unreviewed")
            for chunk in document.chunks for item in chunk.evidence
        ],
    )
