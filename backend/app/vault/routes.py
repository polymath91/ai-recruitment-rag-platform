from typing import Annotated
from urllib.parse import quote, unquote

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from . import service
from .embeddings import Embedder, EmbeddingUnavailable
from .models import VaultDocument
from .parsing import MAX_UPLOAD_BYTES, DocumentError, document_name, file_format
from .retrieval import EvidenceRetriever
from .schemas import DocumentDetail, DocumentSummary, EvidenceCorrection, EvidenceReview, ManualInput, SearchHit, SearchInput, UploadType


class PrivateJSON(JSONResponse):
    def init_headers(self, headers=None):
        super().init_headers({**(headers or {}), "Cache-Control": "no-store"})


router = APIRouter(prefix="/api/vault", tags=["Knowledge Vault"], default_response_class=PrivateJSON)


def vault_session(request: Request):
    with Session(request.app.state.engine) as session:
        yield session


def provider(request: Request) -> Embedder:
    return request.app.state.vault_embedder


Database = Annotated[Session, Depends(vault_session)]
Provider = Annotated[Embedder, Depends(provider)]


def get_document(session: Session, document_id: int, *, for_update: bool = False):
    document = session.get(VaultDocument, document_id, with_for_update=for_update)
    if document is None:
        raise HTTPException(404, "Document not found.")
    return document


def add_document(session, embedder, **values):
    try:
        return service.ingest(session, embedder, **values)
    except service.DuplicateDocument as error:
        raise HTTPException(409, "A document with identical content is already in your vault.") from error
    except DocumentError as error:
        raise HTTPException(422, str(error)) from error


@router.get("/documents", response_model=list[DocumentSummary])
def list_documents(session: Database):
    documents = session.scalars(select(VaultDocument).order_by(VaultDocument.ingested_at.desc(), VaultDocument.id.desc()))
    return [service.summarize(document) for document in documents]


async def read_document_upload(request, encoded_name, *, formats=None):
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/octet-stream":
        raise HTTPException(415, "Send the original file as application/octet-stream.")
    try:
        name = document_name(unquote(encoded_name, errors="strict"))
    except (DocumentError, UnicodeError) as error:
        raise HTTPException(422, "Invalid document name.") from error
    format_name = file_format(name)
    if format_name is None:
        raise HTTPException(415, "Supported files are PDF, DOCX, UTF-8 text, and Markdown.")
    if formats is not None and format_name not in formats:
        raise HTTPException(415, "Upload a PDF or DOCX resume.")
    content = bytearray()
    async for block in request.stream():
        if len(content) + len(block) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "Files may be up to 8 MiB.")
        content.extend(block)
    if not content:
        raise HTTPException(422, "The uploaded file is empty.")
    return name, format_name, bytes(content)


@router.post("/documents", status_code=201, response_model=DocumentSummary,
             openapi_extra={"requestBody": {"required": True, "content": {
                 "application/octet-stream": {"schema": {"type": "string", "format": "binary"}},
             }}})
async def upload_document(
    request: Request,
    document_type: UploadType,
    encoded_name: Annotated[str, Header(alias="X-Document-Name", min_length=1, max_length=2400)],
):
    name, format_name, content = await read_document_upload(request, encoded_name)

    def process():
        with Session(request.app.state.engine) as session:
            return add_document(session, provider(request), name=name, document_type=document_type,
                                format_name=format_name, content=content)

    return await run_in_threadpool(process)


@router.post("/manual", status_code=201, response_model=DocumentSummary)
def create_manual(data: ManualInput, session: Database, embedder: Provider):
    return add_document(session, embedder, name=data.title, document_type="manual", format_name="txt",
                        content=data.text.encode("utf-8"), manual_type=data.evidence_type)


@router.get("/documents/{document_id}", response_model=DocumentDetail)
def document_detail(document_id: int, session: Database):
    document = service.details(session, document_id)
    if document is None:
        raise HTTPException(404, "Document not found.")
    return document


@router.get("/documents/{document_id}/source", response_class=Response)
def original_source(document_id: int, session: Database):
    document = get_document(session, document_id)
    filename = "manual-evidence.txt" if document.document_type == "manual" else document.name
    return Response(document.source_content, media_type="application/octet-stream", headers={
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename, safe=""),
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    })


@router.put("/documents/{document_id}/evidence/{evidence_id}")
def review_evidence(document_id: int, evidence_id: int, data: EvidenceReview, session: Database):
    service.begin_vault_write(session)
    if service.evidence_in_document(session, document_id, evidence_id) is None:
        raise HTTPException(404, "Evidence record not found in this document.")
    service.set_review(session, evidence_id, data.decision)
    session.commit()
    return {"id": evidence_id, "review": data.decision}


@router.post("/documents/{document_id}/evidence/{evidence_id}/correction", status_code=201, response_model=DocumentSummary)
def correct_evidence(document_id: int, evidence_id: int, data: EvidenceCorrection, session: Database, embedder: Provider):
    original = service.evidence_in_document(session, document_id, evidence_id)
    if original is None:
        raise HTTPException(404, "Evidence record not found in this document.")
    name = get_document(session, document_id).name
    try:
        return add_document(session, embedder, name=("Correction for " + name)[:190], document_type="manual",
                            format_name="txt", content=data.text.encode("utf-8"), manual_type=original.evidence_type,
                            replaces=(document_id, evidence_id))
    except LookupError as error:
        raise HTTPException(409, str(error)) from None


@router.post("/documents/{document_id}/reprocess", response_model=DocumentSummary)
def reprocess_document(document_id: int, session: Database, embedder: Provider):
    try:
        result = service.reprocess(session, embedder, get_document(session, document_id))
    except DocumentError as error:
        raise HTTPException(422, str(error)) from error
    except EmbeddingUnavailable as error:
        raise HTTPException(503, str(error)) from error
    if result is None:
        raise HTTPException(404, "Document not found.")
    return result


@router.delete("/documents/{document_id}", status_code=204, response_class=Response)
def delete_document(document_id: int, session: Database):
    service.begin_vault_write(session)
    session.delete(get_document(session, document_id, for_update=True))
    session.commit()
    return Response(status_code=204)


@router.post("/search", response_model=list[SearchHit])
def search(data: SearchInput, session: Database, embedder: Provider):
    try:
        return EvidenceRetriever(session, embedder).retrieve_evidence(data.query, data.filters, data.top_k)
    except EmbeddingUnavailable as error:
        raise HTTPException(503, str(error)) from error
