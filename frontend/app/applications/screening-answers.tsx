"use client";

import Link from "next/link";
import { type FormEvent, useState } from "react";
import { api, errorMessage } from "../lib";
import { Field, Notice } from "../ui";

type Answer = { answer: string | null; reason: string | null; sources: {
  evidence_id: string; document_id: number | null; text: string; source: string; excerpt: string; page: number | null;
}[] };

export function ScreeningAnswers({ path }: { path: string }) {
  const [question, setQuestion] = useState("");
  const [result, setResult] = useState<Answer>();
  const [busy, setBusy] = useState(false);
  const [issue, setIssue] = useState("");
  const [copy, setCopy] = useState("");

  async function prepare(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setResult(undefined);
    setIssue("");
    setCopy("");
    try {
      setResult(await api<Answer>(path + "/screening-answer", { method: "POST", body: JSON.stringify({ question }) }));
    } catch (failure) { setIssue(errorMessage(failure)); }
    finally { setBusy(false); }
  }

  return <section className="surface panel stack" id="screening-answers" aria-label="Screening answers">
    <h2 className="heading-6">Screening answers</h2>
    <p className="body-6 muted">Draft a copyable answer from your current profile and approved Vault evidence. Review it for the specific question before pasting.</p>
    <form className="stack" onSubmit={prepare}>
      <Field label="Screening question"><textarea value={question} rows={3} minLength={3} maxLength={500} required disabled={busy}
        onChange={(event) => { setQuestion(event.target.value); setResult(undefined); setCopy(""); }} /></Field>
      <div><button className="button button-sm" disabled={busy || question.trim().length < 3}>{busy ? "Finding evidence…" : "Prepare answer"}</button></div>
    </form>
    {issue && <Notice error={issue} />}
    {result?.reason && <p className="body-6" role="status">{result.reason}</p>}
    {result?.answer && <>
      <Field label="Answer for review"><textarea readOnly rows={6} value={result.answer} /></Field>
      <div><button type="button" className="button button-sm" onClick={async () => {
        try { await navigator.clipboard.writeText(result.answer!); setCopy("Answer copied."); }
        catch { setCopy("Select and copy the answer text manually."); }
      }}>Copy answer</button></div>
      {copy && <p className="body-6" role="status">{copy}</p>}
      <details className="studio-detail"><summary className="title-4">Supporting evidence</summary>
        {result.sources.map((source) => <div className="studio-citation caption-4" key={source.evidence_id}>
          <p>{source.document_id ? <Link className="text-link" href={"/knowledge-vault/" + source.document_id}>{source.source}</Link> : source.source}
            {source.page != null && " · Page " + source.page}</p><p>{source.excerpt}</p>
        </div>)}
      </details>
    </>}
  </section>;
}
