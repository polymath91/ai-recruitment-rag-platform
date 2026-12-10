"use client";

import { ArrowClockwiseIcon, ArchiveIcon, MagnifyingGlassIcon, TrashIcon, UploadSimpleIcon } from "@phosphor-icons/react";
import Link from "next/link";
import { type FormEvent, useRef, useState } from "react";
import { api, errorMessage, formatDate } from "../lib";
import { Empty, Field, formData, Notice, Options, PageHeader, useData } from "../ui";
import { documentTypes, evidenceTypes, maxDocumentBytes, sourceLocation, uploadTypes, type SearchHit, type VaultDocument } from "./vault";

function AddEvidence({ onAdded }: { onAdded: (document: VaultDocument) => void }) {
  const [mode, setMode] = useState<"file" | "manual">("file");
  const [file, setFile] = useState<File | null>(null);
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const fileInput = useRef<HTMLInputElement>(null);

  function choose(files: FileList | null) {
    setFile(null);
    setError("");
    if (!files?.length) return;
    if (files.length !== 1) {
      setError("Choose one file at a time.");
      return;
    }
    const chosen = files[0];
    if (!/\.(pdf|docx|txt|md|markdown)$/i.test(chosen.name)) {
      setError("Choose a PDF, DOCX, text, or Markdown file.");
      return;
    }
    if (!chosen.size || chosen.size > maxDocumentBytes) {
      setError("Choose a nonempty file up to 8 MiB.");
      return;
    }
    setFile(chosen);
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const value = formData(form);
    if (mode === "file" && !file) {
      setError("Choose a file to add to the vault.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const saved = mode === "manual"
        ? await api<VaultDocument>("/vault/manual", { method: "POST", body: JSON.stringify({
          title: value("title"), evidence_type: value("evidence_type"), text: value("text"),
        }) })
        : await api<VaultDocument>("/vault/documents?document_type=" + encodeURIComponent(value("document_type")), {
          method: "POST", body: file, headers: {
            "Content-Type": "application/octet-stream", "X-Document-Name": encodeURIComponent(file!.name),
          },
        });
      setFile(null);
      form.reset();
      onAdded(saved);
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return <section className="surface panel stack" aria-labelledby="vault-add-heading">
    <h2 className="heading-6" id="vault-add-heading">Add evidence</h2>
    <div className="actions" role="group" aria-label="Evidence entry method">
      <button className="button button-sm" type="button" aria-pressed={mode === "file"} disabled={busy}
        onClick={() => { setMode("file"); setError(""); }}>Upload file</button>
      <button className="button button-sm" type="button" aria-pressed={mode === "manual"} disabled={busy}
        onClick={() => { setMode("manual"); setFile(null); setError(""); }}>Write evidence</button>
    </div>
    <form className="stack" onSubmit={submit} key={mode} aria-label={mode === "file" ? "Upload evidence" : "Enter evidence manually"}>
      {mode === "file" ? <>
        <Field label="Document type"><select name="document_type" disabled={busy}><Options values={uploadTypes} /></select></Field>
        <div className={"vault-drop" + (dragging ? " is-dragging" : "")}
          onDragOver={(event) => { event.preventDefault(); if (!busy) setDragging(true); }}
          onDragLeave={() => setDragging(false)}
          onDrop={(event) => {
            event.preventDefault();
            setDragging(false);
            if (!busy) {
              if (fileInput.current) fileInput.current.value = "";
              choose(event.dataTransfer.files);
            }
          }}>
          <UploadSimpleIcon size={23} aria-hidden="true" />
          <p className="title-4">Drop a document here</p>
          <label className="vault-file-label caption-4">
            <span>Choose a document file</span>
            <input ref={fileInput} type="file" accept=".pdf,.docx,.txt,.md,.markdown" disabled={busy}
              onChange={(event) => choose(event.currentTarget.files)} aria-describedby="vault-file-formats" />
          </label>
          {file && <p className="caption-4 wrap" role="status">{file.name}</p>}
          <p className="caption-5 muted" id="vault-file-formats">PDF, DOCX, TXT, or Markdown. Up to 8 MiB.</p>
        </div>
      </> : <>
        <Field label="Evidence title"><input name="title" required maxLength={190} disabled={busy} /></Field>
        <Field label="Evidence type"><select name="evidence_type" disabled={busy}><Options values={evidenceTypes} /></select></Field>
        <Field label="Supporting detail"><textarea name="text" rows={5} required maxLength={12000} disabled={busy}
          placeholder="Describe what you did and include concrete details you can verify." /></Field>
      </>}
      {error && <Notice error={error} />}
      <div><button className="button primary button-sm" disabled={busy}>
        {busy ? "Processing…" : mode === "file" ? "Add document" : "Save evidence"}
      </button></div>
    </form>
  </section>;
}

function SearchEvidence({ hits, setHits }: {
  hits: SearchHit[] | null; setHits: (hits: SearchHit[] | null) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const value = formData(event.currentTarget);
    setBusy(true);
    setError("");
    setHits(null);
    try {
      setHits(await api<SearchHit[]>("/vault/search", { method: "POST", body: JSON.stringify({
        query: value("query"), filters: {
          document_type: value("document_type") || null, evidence_type: value("evidence_type") || null,
        },
      }) }));
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return <section className="surface panel stack" aria-labelledby="vault-search-heading">
    <div><h2 className="heading-6" id="vault-search-heading">Search evidence</h2>
      <p className="body-6 muted">Find supporting passages from your vault by meaning.</p></div>
    <form className="vault-search" onSubmit={search}>
      <Field label="Search query"><input name="query" type="search" required maxLength={500} placeholder="Where have I used AWS?" /></Field>
      <Field label="Document type"><select name="document_type"><option value="">All documents</option><Options values={documentTypes} /></select></Field>
      <Field label="Evidence type"><select name="evidence_type"><option value="">All evidence</option><Options values={evidenceTypes} /></select></Field>
      <button className="button primary button-sm" disabled={busy}><MagnifyingGlassIcon size={17} /> {busy ? "Searching…" : "Search"}</button>
    </form>
    {error && <Notice error={error} />}
    {hits !== null && <div className="stack">
      <p className="caption-4 muted" role="status">{hits.length
        ? hits.length + (hits.length === 1 ? " supporting passage" : " supporting passages")
        : "No supporting passages found. Try a different query or filter."}</p>
      <ul className="stack vault-results">
        {hits.map((hit) => <li key={hit.chunk_id} className="vault-result">
          <div className="section-bar">
            <Link className="job-link title-4 wrap" href={"/knowledge-vault/" + hit.source.document_id}>{hit.source.name}</Link>
            <span className="badge accent">Similarity {hit.score.toFixed(2)}</span>
          </div>
          <p className="caption-4 muted">{sourceLocation(hit.source)}</p>
          <blockquote className="vault-excerpt body-6">{hit.excerpt}</blockquote>
          {!!hit.evidence_ids.length && <p className="caption-5 muted wrap">Evidence IDs {hit.evidence_ids.map((id) => "#" + id).join(", ")}</p>}
        </li>)}
      </ul>
    </div>}
  </section>;
}

export default function VaultPage() {
  const { data, error, reload } = useData<VaultDocument[]>("/vault/documents");
  const [hits, setHits] = useState<SearchHit[] | null>(null);
  const [busy, setBusy] = useState<number | null>(null);
  const [failure, setFailure] = useState("");
  const [notice, setNotice] = useState("");

  async function runAction(document: VaultDocument, action: "delete" | "reprocess") {
    if (action === "delete" && !window.confirm("Delete this source and its extracted evidence from the vault?")) return;
    setBusy(document.id);
    setFailure("");
    setNotice("");
    try {
      const path = "/vault/documents/" + document.id;
      if (action === "delete") {
        await api(path, { method: "DELETE" });
        setNotice("Document deleted.");
      } else {
        const result = await api<VaultDocument>(path + "/reprocess", { method: "POST" });
        setNotice(result.status === "ready" ? "Document reprocessed." : "Reprocessing finished with an issue.");
      }
      setHits((current) => current?.filter((hit) => hit.source.document_id !== document.id) ?? null);
      reload();
    } catch (issue) {
      setFailure(errorMessage(issue));
    } finally {
      setBusy(null);
    }
  }

  return <>
    <PageHeader title="Knowledge Vault" description="Keep the source material behind your skills, projects, and experience in one local workspace." />
    <div className="stack">
      <SearchEvidence hits={hits} setHits={setHits} />
      <div className="detail-grid">
        <section className="surface panel stack" aria-labelledby="vault-documents-heading">
          <div className="section-bar">
            <h2 className="heading-6" id="vault-documents-heading">Documents</h2>
            {data && <span className="caption-4 muted">{data.length} {data.length === 1 ? "source" : "sources"}</span>}
          </div>
          {notice && <p className="body-6" role="status">{notice}</p>}
          {failure && <Notice error={failure} />}
          {!data ? <Notice error={error} retry={reload} /> : !data.length
            ? <Empty icon={<ArchiveIcon size={22} />} title="No documents in your vault"
              text="Add a source file or write down a piece of evidence to get started." />
            : <ul className="vault-documents">
              {data.map((document) => <li key={document.id} className="vault-document">
                <div className="section-bar">
                  <Link className="job-link title-4 wrap" href={"/knowledge-vault/" + document.id}>{document.name}</Link>
                  <span className={"badge " + (busy === document.id ? "" : document.status === "ready" ? "positive" : "negative")}>
                    {busy === document.id ? "Working…" : document.status === "ready" ? "Ready" : "Processing failed"}
                  </span>
                </div>
                <p className="caption-4 muted">{documentTypes[document.document_type]} · {document.file_format.toUpperCase()} · {formatDate(document.ingested_at)}</p>
                {document.processing_error && <p className="caption-4 muted wrap">{document.processing_error}</p>}
                <div className="actions">
                  <button className="button button-sm" disabled={busy !== null} onClick={() => runAction(document, "reprocess")}
                    aria-label={"Reprocess " + document.name}><ArrowClockwiseIcon size={16} /> Reprocess</button>
                  <button className="button button-sm danger" disabled={busy !== null} onClick={() => runAction(document, "delete")}
                    aria-label={"Delete " + document.name}><TrashIcon size={16} /> Delete</button>
                </div>
              </li>)}
            </ul>}
        </section>
        <AddEvidence onAdded={(document) => {
          setNotice(document.status === "ready" ? "Source added to the vault." : "Source saved. See its processing status for details.");
          reload();
        }} />
      </div>
    </div>
  </>;
}
