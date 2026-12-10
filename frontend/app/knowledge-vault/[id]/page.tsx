"use client";

import { ArrowLeftIcon, DownloadSimpleIcon } from "@phosphor-icons/react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { type FormEvent, useState } from "react";
import { api, errorMessage, formatDate } from "../../lib";
import { Field, Notice, PageHeader, TextLink, useData } from "../../ui";
import { documentTypes, evidenceTypes, sourceLocation, type Evidence, type VaultDetail, type VaultDocument } from "../vault";

export default function VaultDocumentPage() {
  const { id } = useParams<{ id: string }>();
  const { data, error, reload } = useData<VaultDetail>("/vault/documents/" + id);
  const [decisions, setDecisions] = useState<Record<number, Evidence["review"]>>({});
  const [busy, setBusy] = useState(false);
  const [issue, setIssue] = useState("");
  const [correction, setCorrection] = useState<number>();

  async function review(item: Evidence, decision: Evidence["review"]) {
    await api("/vault/documents/" + id + "/evidence/" + item.id, {
      method: "PUT", body: JSON.stringify({ decision }),
    });
    setDecisions((current) => ({ ...current, [item.id]: decision }));
  }

  async function perform(task: () => Promise<void>) {
    setBusy(true);
    setIssue("");
    try { await task(); } catch (failure) { setIssue(errorMessage(failure)); } finally { setBusy(false); }
  }

  async function correct(event: FormEvent<HTMLFormElement>, item: Evidence) {
    event.preventDefault();
    const text = String(new FormData(event.currentTarget).get("text") ?? "").trim();
    await perform(async () => {
      const revised = await api<VaultDocument>("/vault/documents/" + id + "/evidence/" + item.id + "/correction",
        { method: "POST", body: JSON.stringify({ text }) });
      setCorrection(revised.id);
      setDecisions((current) => ({ ...current, [item.id]: "rejected" }));
    });
  }
  return <>
    <Link className="back-link button-sm" href="/knowledge-vault"><ArrowLeftIcon size={16} /> Knowledge Vault</Link>
    {!data ? <Notice error={error} retry={reload} /> : <>
      <PageHeader title={data.name} description={documentTypes[data.document_type] + " · Added " + formatDate(data.ingested_at)}
        action={<a className="button button-sm" href={"/api/vault/documents/" + data.id + "/source"} download>
          <DownloadSimpleIcon size={17} /> Download source
        </a>} />
      {data.processing_error && <div className="mb-4"><Notice error={data.processing_error} /></div>}
      <div className="detail-grid">
        <section className="surface panel stack" aria-labelledby="vault-evidence-heading">
          <div className="section-bar"><h2 className="heading-6" id="vault-evidence-heading">Extracted evidence</h2>
            <span className="caption-4 muted">{data.evidence.length} {data.evidence.length === 1 ? "record" : "records"}</span></div>
          <p className="body-6 muted">Extraction confidence reflects how the source passage was categorized.</p>
          {issue && <Notice error={issue} />}
          {correction && <TextLink href={"/knowledge-vault/" + correction}>Review the corrected evidence</TextLink>}
          {data.evidence.length ? <ul className="stack vault-results">
            {data.evidence.map((item) => {
              const decision = decisions[item.id] ?? item.review;
              return <li key={item.id} className="vault-result">
              <div className="section-bar"><span className="badge accent">{evidenceTypes[item.evidence_type]}</span>
                <span className="caption-4 muted">Evidence #{item.id} · {decision}</span></div>
              <p className="title-4 wrap">{item.value}</p>
              {item.value !== item.excerpt && <blockquote className="vault-excerpt body-6">{item.excerpt}</blockquote>}
              <p className="caption-4 muted">{sourceLocation(item.source)} · {Math.round(item.confidence * 100)}% extraction confidence</p>
              <div className="flex flex-wrap gap-2">
                {decision !== "approved" && <button className="button button-sm" disabled={busy}
                  onClick={() => void perform(() => review(item, "approved"))}>Approve evidence</button>}
                {decision !== "rejected" && <button className="button button-sm" disabled={busy}
                  onClick={() => void perform(() => review(item, "rejected"))}>Reject evidence</button>}
                {decision !== "unreviewed" && <button className="button button-sm" disabled={busy}
                  onClick={() => void perform(() => review(item, "unreviewed"))}>Clear review</button>}
              </div>
              <details><summary className="title-4">Correct extraction</summary>
                <form className="stack mt-2" onSubmit={(event) => void correct(event, item)}>
                  <p className="body-6 muted">Save your correction as an unreviewed statement and reject the original extraction. The uploaded source stays intact.</p>
                  <Field label="Corrected statement"><textarea name="text" required maxLength={12000} defaultValue={item.value} /></Field>
                  <button className="button button-sm" disabled={busy}>Save correction</button>
                </form></details>
            </li>;
            })}
          </ul> : <p className="body-6 muted">No structured evidence was identified in this source.</p>}
        </section>
        <section className="surface panel stack" aria-labelledby="vault-text-heading">
          <div className="section-bar"><h2 className="heading-6" id="vault-text-heading">Extracted text</h2><span className="caption-4 muted">{data.chunk_count} passages</span></div>
          {data.extracted_text ? <pre className="vault-excerpt vault-full-text body-6" tabIndex={0} aria-label="Document text">{data.extracted_text}</pre>
            : <p className="body-6 muted">No readable text is available.</p>}
        </section>
      </div>
    </>}
  </>;
}
