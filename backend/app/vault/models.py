from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..db import Base
from ..models import utc_now


class VaultDocument(Base):
    __tablename__ = "vault_documents"
    __table_args__ = (
        CheckConstraint("status IN ('ready', 'failed')", name="ck_vault_document_status"),
        CheckConstraint("size_bytes > 0", name="ck_vault_document_size"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    document_type: Mapped[str] = mapped_column(String(24), index=True)
    file_format: Mapped[str] = mapped_column(String(8))
    content_hash: Mapped[str] = mapped_column(String(64), unique=True)
    size_bytes: Mapped[int]
    source_content: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    extracted_text: Mapped[str] = mapped_column(Text, deferred=True)
    status: Mapped[str] = mapped_column(String(12))
    processing_error: Mapped[str | None] = mapped_column(String(250))
    manual_evidence_type: Mapped[str | None] = mapped_column(String(24))
    ingested_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    processed_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    chunks: Mapped[list["VaultChunk"]] = relationship(
        cascade="all, delete-orphan", passive_deletes=True, order_by="VaultChunk.ordinal",
    )


class VaultChunk(Base):
    __tablename__ = "vault_chunks"
    __table_args__ = (
        UniqueConstraint("document_id", "ordinal", name="uq_vault_chunk_ordinal"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("vault_documents.id", ondelete="CASCADE"))
    ordinal: Mapped[int]
    excerpt: Mapped[str] = mapped_column(Text)
    page: Mapped[int | None]
    line_start: Mapped[int]
    line_end: Mapped[int]
    embedding_model: Mapped[str | None] = mapped_column(String(160), index=True)
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    evidence: Mapped[list["EvidenceRecord"]] = relationship(
        cascade="all, delete-orphan", passive_deletes=True, order_by="EvidenceRecord.id",
    )


class EvidenceRecord(Base):
    __tablename__ = "vault_evidence"
    __table_args__ = (
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="ck_vault_evidence_confidence"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    chunk_id: Mapped[int] = mapped_column(ForeignKey("vault_chunks.id", ondelete="CASCADE"), index=True)
    evidence_type: Mapped[str] = mapped_column(String(24), index=True)
    value: Mapped[str] = mapped_column(Text)
    excerpt: Mapped[str] = mapped_column(Text)
    line_start: Mapped[int]
    line_end: Mapped[int]
    confidence: Mapped[float]


class EvidenceRejection(Base):
    __tablename__ = "vault_evidence_rejections"

    evidence_id: Mapped[int] = mapped_column(ForeignKey("vault_evidence.id", ondelete="CASCADE"), primary_key=True)
