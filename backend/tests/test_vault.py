from hashlib import sha256
from io import BytesIO
from urllib.parse import quote
from zipfile import ZipFile

import numpy as np
import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import Base, make_engine
from app.main import create_app
from app.repository import save_profile
from app.schemas import ProfileInput
from app.vault.embeddings import EmbeddingUnavailable, LocalEmbedder, MODEL_FILES, model_path
from app.vault.models import EvidenceRecord, VaultChunk, VaultDocument


class FixtureEmbedder:
    model_id = "fixture-v1"
    unavailable = False

    def encode(self, texts):
        if self.unavailable:
            raise EmbeddingUnavailable("Test model unavailable.")
        groups = (("aws", "cloud", "ec2"), ("flutter", "firebase", "mobile"), ("design", "brochure"))
        return np.array([
            [float(any(term in text.casefold() for term in group)) for group in groups]
            for text in texts
        ])


@pytest.fixture
def engine(tmp_path, monkeypatch):
    monkeypatch.setenv("HIREPILOT_DATABASE_URL", f"sqlite:///{(tmp_path / 'vault.sqlite3').as_posix()}")
    return make_engine()


@pytest.fixture
def embedder():
    return FixtureEmbedder()


@pytest.fixture
def client(engine, embedder):
    with TestClient(create_app(engine, embedder)) as api:
        yield api


def docx_bytes(body):
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        archive.writestr("word/document.xml", body)
    return output.getvalue()


def pdf_bytes():
    writer = PdfWriter()
    for lines in (("Technical Skills", "AWS, Python"), ("Education", "Example University")):
        page = writer.add_blank_page(width=612, height=792)
        font = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        })
        stream = DecodedStreamObject()
        stream.set_data(
            ("BT /F1 12 Tf 50 700 Td (" + lines[0] + ") Tj 0 -20 Td (" + lines[1] + ") Tj ET").encode("ascii")
        )
        page.replace_contents(stream)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def upload(client, name, content, document_type="resume", content_type="application/octet-stream"):
    return client.post(
        "/api/vault/documents", params={"document_type": document_type},
        headers={"X-Document-Name": quote(name, safe=""), "Content-Type": content_type}, content=content,
    )


def detail(client, document_id):
    response = client.get(f"/api/vault/documents/{document_id}")
    assert response.status_code == 200, response.text
    return response.json()


def search(client, query, **filters):
    response = client.post("/api/vault/search", json={"query": query, "filters": filters})
    assert response.status_code == 200, response.text
    return response.json()


DOCX = """<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
<w:body><w:p><w:r><w:t>Skills</w:t></w:r></w:p>
<w:tbl><w:tr><w:tc><w:p><w:r><w:t>AWS, Python</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:body></w:document>"""


def test_openapi_remains_available_for_local_launcher(client):
    response = client.get("/openapi.json")
    assert response.status_code == 200
    schema = response.json()
    assert schema["info"]["title"] == "HirePilot AI"
    assert "application/octet-stream" in schema["paths"]["/api/vault/documents"]["post"]["requestBody"]["content"]


@pytest.mark.parametrize(("filename", "create_content", "page"), [
    ("Resume PDF.pdf", pdf_bytes, 1),
    ("Resume Word.docx", lambda: docx_bytes(DOCX), None),
    ("Café Resume.txt", lambda: b"Technical Skills\r\nAWS, Python\r\n", None),
    ("Project.md", lambda: b"## Skills\n- AWS, Python", None),
])
def test_ingestion_and_source_provenance(client, filename, create_content, page):
    content = create_content()
    response = upload(client, filename, content)
    assert response.status_code == 201, response.text
    document = response.json()
    assert document["status"] == "ready"
    assert document["content_hash"] == sha256(content).hexdigest()
    assert document["size_bytes"] == len(content)
    assert document["ingested_at"].endswith("Z")
    assert response.headers["cache-control"] == "no-store"
    viewed = detail(client, document["id"])
    assert viewed["chunk_count"] == (2 if page else 1)
    assert "AWS, Python" in viewed["extracted_text"]
    evidence = next(item for item in viewed["evidence"] if item["value"] == "AWS")
    assert evidence["evidence_type"] == "skill"
    assert "AWS, Python" in evidence["excerpt"]
    assert evidence["confidence"] == 0.9
    assert evidence["source"] == {
        "document_id": document["id"], "name": filename, "document_type": "resume",
        "page": page, "line_start": 2, "line_end": 2,
    }
    if page:
        second = next(item for item in viewed["evidence"] if item["evidence_type"] == "education")
        assert second["source"]["page"] == 2
        assert second["source"]["line_start"] == 2
    original = client.get(f"/api/vault/documents/{document['id']}/source")
    assert original.content == content
    assert original.headers["content-disposition"].startswith("attachment;")
    assert original.headers["x-content-type-options"] == "nosniff"


def test_hash_duplicate_under_another_filename_or_type(client):
    content = b"Skills: Flutter, Firebase"
    first = upload(client, "resume.txt", content)
    assert first.status_code == 201
    assert upload(client, "renamed.md", content, "project").status_code == 409
    assert len(client.get("/api/vault/documents").json()) == 1
    assert upload(client, "resume.txt", content + b", Dart").status_code == 201


def test_chunk_boundaries_and_unicode_normalization(client, engine):
    long_line = "AWS " * 290 + "completed."
    content = ("Projects\r\nCafe\u0301 tool — preserve exact punctuation.\n\n" + long_line).encode()
    saved = upload(client, "project.txt", content, "project").json()
    with Session(engine) as session:
        chunks = list(session.scalars(select(VaultChunk).where(VaultChunk.document_id == saved["id"]).order_by(VaultChunk.ordinal)))
        assert len(chunks) >= 3
        assert all(len(chunk.excerpt) <= 700 for chunk in chunks)
        assert len({chunk.embedding_model for chunk in chunks if chunk.embedding}) == 1
        assert chunks[-1].line_end == 4
        assert "Café tool — preserve exact punctuation." in chunks[0].excerpt
        assert chunks[-1].excerpt.endswith("completed.")
    assert detail(client, saved["id"])["chunk_count"] == len(chunks)


def test_retrieval_returns_sources_scores_evidence_ids_and_applies_filters(client):
    relevant = upload(client, "Project.md", b"Projects\nBuilt a mobile inventory using Firebase and Flutter.", "project").json()
    upload(client, "Other.txt", b"Achievements\nCreated a design brochure.", "text")
    expected = detail(client, relevant["id"])["evidence"][0]["id"]
    query = "Flutter Firebase production experience"
    results = search(client, query)
    assert results == search(client, query)
    assert len(results) == 1
    assert results[0]["source"]["document_id"] == relevant["id"]
    assert results[0]["score"] == 1
    assert results[0]["evidence_ids"] == [expected]
    assert "Built a mobile inventory" in results[0]["excerpt"]
    assert search(client, query, evidence_type="education") == []
    assert search(client, query, document_id=relevant["id"], document_type="project") == results
    assert client.post("/api/vault/search", json={"query": " ", "top_k": 31}).status_code == 422


def test_manual_entry_and_cascade_delete(client, engine):
    created = client.post("/api/vault/manual", json={
        "title": "Cloud deployment", "evidence_type": "work_experience",
        "text": "Deployed a production API on AWS.\nPreserved logs on EC2.",
    })
    assert created.status_code == 201, created.text
    doc = created.json()
    evidence = detail(client, doc["id"])["evidence"]
    assert len(evidence) == 2
    assert all(item["confidence"] == 1 for item in evidence)
    assert evidence[1]["source"]["line_start"] == 2
    assert search(client, "cloud", evidence_type="work_experience")[0]["evidence_ids"] == [item["id"] for item in evidence]
    assert client.delete(f"/api/vault/documents/{doc['id']}").status_code == 204
    assert client.get(f"/api/vault/documents/{doc['id']}/source").status_code == 404
    assert search(client, "AWS") == []
    with Session(engine) as session:
        assert all(session.scalar(select(func.count()).select_from(model)) == 0
                   for model in (VaultDocument, VaultChunk, EvidenceRecord))


def test_reprocess_recovers_failed_embedding_and_preserves_ready_index_on_failure(client, embedder):
    embedder.unavailable = True
    created = upload(client, "project.md", b"## Skills\nAWS, Python").json()
    assert created["status"] == "failed"
    assert detail(client, created["id"])["evidence"]
    assert search(client, "AWS") == []
    path = f"/api/vault/documents/{created['id']}/reprocess"
    embedder.unavailable = False
    rebuilt = client.post(path).json()
    assert rebuilt["status"] == "ready"
    assert rebuilt["ingested_at"] == created["ingested_at"]
    assert rebuilt["content_hash"] == created["content_hash"]
    hits = search(client, "AWS")
    assert hits
    embedder.unavailable = True
    assert client.post(path).status_code == 503
    assert detail(client, created["id"])["status"] == "ready"
    embedder.unavailable = False
    assert search(client, "AWS") == hits


@pytest.mark.parametrize(("filename", "content", "status"), [
    ("archive.zip", b"not supported", 415),
    ("fake.pdf", b"%PDF-1.7\ncorrupt data", 422),
    ("fake.docx", b"not a zip", 422),
    ("malformed.docx", docx_bytes("<invalid>"), 422),
    ("dtd.docx", docx_bytes('<!DOCTYPE w:document [<!ENTITY example "unsafe">]>' + DOCX), 422),
    ("bad.txt", b"binary\0data", 422),
    ("nonutf8.txt", b"\xff\xfe", 422),
    ("empty.txt", b"", 422),
    ("large.txt", b"x" * (8 * 1024 * 1024 + 1), 413),
])
def test_malformed_unsupported_and_oversized_files_are_rejected(client, filename, content, status):
    assert upload(client, filename, content).status_code == status
    assert client.get("/api/vault/documents").json() == []


def test_model_real_semantic_retrieval_without_shared_query_words(engine):
    if not all((model_path() / name).is_file() for name in MODEL_FILES):
        pytest.skip("Run local embedding model setup to exercise real semantic retrieval.")
    with TestClient(create_app(engine, LocalEmbedder())) as client:
        relevant = upload(client, "Infrastructure.md", b"## Projects\nAdministered virtual machines with Amazon EC2 and migrated customer data to S3.", "project")
        assert relevant.status_code == 201
        assert relevant.json()["status"] == "ready", relevant.text
        assert upload(client, "Portfolio.txt", b"Designed a company logo and prepared a print booklet.", "project").status_code == 201
        hits = search(client, "cloud hosting infrastructure")
        assert hits[0]["source"]["document_id"] == relevant.json()["id"]
        assert hits[0]["evidence_ids"]
        assert hits[0]["score"] > 0.15


def test_opening_existing_sprint_one_database_adds_only_vault_tables(engine, embedder):
    sprint_one_tables = [table for table in Base.metadata.sorted_tables if not table.name.startswith("vault_")]
    Base.metadata.create_all(engine, tables=sprint_one_tables)
    with Session(engine) as session:
        save_profile(session, ProfileInput(name="Existing candidate", skills=["Python"]))
        session.commit()
    with TestClient(create_app(engine, embedder)) as client:
        assert client.get("/api/profile").json()["skills"] == ["Python"]
        assert client.get("/api/vault/documents").json() == []
        assert upload(client, "source.txt", b"Skills: AWS").status_code == 201
        assert client.get("/api/profile").json()["name"] == "Existing candidate"
