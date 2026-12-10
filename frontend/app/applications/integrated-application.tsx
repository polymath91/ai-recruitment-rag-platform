"use client";

import { type FormEvent, useEffect, useState } from "react";
import { api, errorMessage } from "../lib";
import { Field, formData, Notice, useData } from "../ui";

export const stages: Record<string, string> = { queued: "Queued", preparing_resume: "Preparing resume", ready_to_apply: "Ready to apply",
  browser_active: "Browser active", needs_user_input: "Needs user input", awaiting_approval: "Awaiting approval", submitted: "Submitted",
  failed: "Failed", skipped: "Skipped" };
const fields = { name: "Full name", email: "Email", phone: "Phone", education: "Education", graduation: "Graduation year",
  skills: "Technical skills", experience: "Experience", current_location: "Current location", portfolio: "Portfolio URL", github: "GitHub URL",
  work_mode: "Preferred arrangement", salary: "Salary expectations", availability: "Availability", authorization: "Work authorization", declarations: "Personal declarations" };
export type QueueRow = { id: number; company: string; title: string; stage: string; error: string | null;
  submission: { method: string; at: string; reference: string | null } | null };
export type ATSFieldStatus = {
  selector?: string; name: string; label: string; type: string; required: boolean; status: string;
  source?: string | null; value_preview?: string | null; reason?: string | null;
};
export type ATSFilledField = { key: string; label: string; value: string; source: string };
export type ATSMissingField = { name: string; label: string; required: boolean; reason: string };
export type ATSResumeStatus = { uploaded: boolean; filename: string; size: number; label?: string };
export type AutomationReport = {
  url: string | null; platform: string | null; step: string | null; review_status: string | null;
  resume_status: ATSResumeStatus | null; fields: ATSFieldStatus[]; filled: ATSFilledField[]; missing: ATSMissingField[];
};
type Review = QueueRow & { revision: string; application_url: string | null; ats_supported?: boolean; ats_platform?: string | null;
  resume: { id: number; status: string; revision: number; sections: Record<string, string[]> } | null;
  eligibility: string | null; values: Record<string, string>; missing: Record<string, string>;
  question: string; answer: string; sources: { evidence_id: string; source: string; excerpt: string }[]; cover: string | null;
  browser_result: string | null; automation_report?: AutomationReport | null;
  mock_enabled: boolean; mock_review: boolean; manual_approved: boolean; package_token: string | null };
type Browser = {
  mode?: string; job_id?: number | null; url: string | null; title?: string | null; frame: string | null;
  action: string | null; paused: boolean; step?: string | null; review_status?: string | null;
  resume_status?: ATSResumeStatus | null; fields?: ATSFieldStatus[]; filled?: ATSFilledField[]; missing?: ATSMissingField[];
};
const queuePath = "/application-queue";

export function IntegratedApplication({ job, embedded = false, onDirty, onUpdate }: {
  job: string; embedded?: boolean; onDirty?: (dirty: boolean) => void; onUpdate?: () => void;
}) {
  const path = queuePath + "/" + job;
  const data = useData<Review>(path);
  const [updated, setUpdated] = useState<Review>();
  const [busy, setBusy] = useState(false);
  const [issue, setIssue] = useState("");
  const [note, setNote] = useState("");
  const [dirty, setDirty] = useState(false);
  const [browser, setBrowser] = useState<Browser>();
  const item = updated ?? data.data;
  const watching = item?.stage === "browser_active" || !!item?.mock_review;
  useEffect(() => {
    if (!watching) return;
    const controller = new AbortController();
    let timer: number;
    async function poll() {
      try {
        const [next, chrome] = await Promise.all([api<Review>(path, { signal: controller.signal }), api<Browser>("/browser", { signal: controller.signal })]);
        if (!controller.signal.aborted) { setUpdated(next); setBrowser(chrome); }
      } catch { /* A following poll can recover from a brief local connection interruption. */ }
      if (!controller.signal.aborted) timer = window.setTimeout(poll, 900);
    }
    timer = window.setTimeout(poll, 500);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [path, watching]);

  async function run(action: string, payload?: unknown, method = "POST") {
    setBusy(true); setIssue(""); setNote("");
    try {
      if (action === "queue") {
        await api(queuePath, { method: "POST", body: JSON.stringify({ job_ids: [Number(job)] }) });
        setUpdated(await api<Review>(path));
      } else {
        await api(path + "/" + action, { method, ...(payload ? { body: JSON.stringify(payload) } : {}) });
        setUpdated(await api<Review>(path));
        setDirty(false);
        onDirty?.(false);
      }
      onUpdate?.();
    } catch (error) {
      setIssue(errorMessage(error));
      if (item) { try { setUpdated(await api<Review>(path)); } catch { /* Keep the most recent visible review. */ } }
    }
    finally { setBusy(false); }
  }

  function approve(action: string, message: string, extra?: object) {
    if (item && window.confirm(message)) void run(action, { confirmed: true, revision: item.revision, ...extra });
  }

  async function saveReview(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!item) return;
    const read = formData(event.currentTarget);
    const draftAnswer = (event.nativeEvent as SubmitEvent).submitter?.getAttribute("value") === "draft-answer";
    const values = Object.fromEntries(Object.keys(fields).map((key) => [key, read(key)]));
    await run("review", { revision: item.revision, values, question: read("question"), answer: read("answer"), draft_answer: draftAnswer }, "PUT");
  }

  async function control(action: "pause" | "resume" | "stop") {
    try { setBrowser(await api<Browser>("/browser/control/" + action, { method: "POST" })); }
    catch (error) { setIssue(errorMessage(error)); }
  }

  const locked = busy || !item || item.stage === "browser_active" || item.stage === "preparing_resume" || item.stage === "submitted";
  const canAdvance = !locked && !dirty;
  const liveJob = browser?.job_id === Number(job);
  const mockFrame = browser?.url?.includes(`/api/application-queue/mock/${job}/`) ? browser.frame : null;
  const atsFrame = liveJob && browser?.mode === "ats" ? browser.frame : null;
  const activeFrame = mockFrame || atsFrame;
  const atsReport: AutomationReport | null = liveJob && browser?.mode === "ats" ? {
    url: browser.url, platform: item?.ats_platform ?? null, step: browser.step ?? browser.action ?? null,
    review_status: browser.review_status ?? null, resume_status: browser.resume_status ?? null,
    fields: browser.fields ?? [], filled: browser.filled ?? [], missing: browser.missing ?? [],
  } : item?.automation_report ?? null;
  return <section id="integrated-application" className="surface panel stack" aria-label="Integrated application review">
    <div className="section-bar"><h2 className="heading-6">Application workflow</h2>{item && <span className="badge" role="status">{stages[item.stage]}</span>}</div>
    {(issue || item?.error) && <Notice error={issue || item?.error || undefined} />}
    {note && <p className="body-6" role="status">{note}</p>}
    {!item ? <div><button type="button" className="button button-sm" disabled={busy} onClick={() => void run("queue")}>Add this job to the queue</button></div> : <>
      <p className="body-6">{item.title} · {item.company}{item.eligibility === "met" && " · Passed recorded eligibility checks"}</p>
      {item.application_url && <p className="caption-4 muted wrap">Official application URL ({item.ats_platform ?? "External ATS"}) · {item.application_url}</p>}
      {item.browser_result && <p className="body-6" role="status">{item.browser_result}</p>}
      {item.submission && <p className="body-6 success" role="status">{item.submission.method} · {item.submission.at}{item.submission.reference && ` · Reference ${item.submission.reference}`}</p>}
      {(!item.resume || ["failed", "skipped"].includes(item.stage) || (issue && item.stage !== "submitted")) && <div>
        <button className="button primary button-sm" disabled={locked || dirty} onClick={() => void run("prepare")}>
          {item.resume ? "Refresh prepared resume" : "Prepare tailored resume"}</button></div>}
      {item.resume && <>
        <details className="studio-detail" open><summary className="title-4">Tailored resume · {item.resume.status}</summary>
          <div className="stack">
            <iframe src={"/api/resume/versions/" + item.resume.id + "/preview?rev=" + item.resume.revision}
              className="application-pdf" title="Generated tailored resume PDF preview" />
            <details className="studio-detail"><summary className="caption-4 muted">View structured resume text</summary>
              {Object.entries(item.resume.sections).filter(([, lines]) => lines.length).map(([section, lines]) => <div key={section}>
                <h3 className="title-4 capitalize">{section}</h3><ul className="body-6">{lines.map((line, index) => <li key={index}>{line}</li>)}</ul></div>)}
            </details>
            <div><button type="button" className="button button-sm" disabled={locked || dirty}
              onClick={() => void run("prepare?force=true")}>Regenerate tailored resume</button></div>
          </div>
        </details>
        {item.cover && <details className="studio-detail"><summary className="title-4">Cover letter draft</summary><p className="body-6 vault-excerpt">{item.cover}</p></details>}
        {item.stage !== "submitted" && <details className="studio-detail"><summary className="title-4">Review and edit mapped fields and screening answer</summary>
          <form className="stack" key={item.revision} onSubmit={saveReview} onChange={() => { setDirty(true); onDirty?.(true); }}>
            <fieldset disabled={locked} className="form-grid">{Object.entries(fields).map(([key, label]) => <Field label={label} key={key}>
              {key === "work_mode" ? <select name={key} defaultValue={item.values[key] ?? ""}><option value="">Choose if requested</option>
                <option value="remote">Remote</option><option value="hybrid">Hybrid</option><option value="onsite">On site</option></select> :
                <input name={key} maxLength={2400} defaultValue={item.values[key] ?? ""} placeholder={item.missing[key]} />}
            </Field>)}</fieldset>
            <Field label="Screening question"><input name="question" maxLength={500} defaultValue={item.question} disabled={locked} /></Field>
            <Field label="Screening answer"><textarea name="answer" rows={4} maxLength={2400} defaultValue={item.answer} disabled={locked} /></Field>
            {item.sources.map((source) => <p className="caption-4 muted" key={source.evidence_id}>{source.source} · {source.excerpt}</p>)}
            <div className="actions"><button className="button button-sm" disabled={locked}>Save reviewed fields</button>
              <button type="submit" className="button button-sm" value="draft-answer" disabled={locked}>Draft answer from evidence</button>
              <button type="button" className="button button-sm" disabled={!item.answer} onClick={async () => {
                try { await navigator.clipboard.writeText(item.answer); setNote("Saved screening answer copied."); }
                catch { setNote("Select and copy the answer manually."); }
              }}>Copy saved answer</button></div>
          </form>
        </details>}
        {dirty && <p className="body-6 muted">Save your field edits before proceeding.</p>}
        <div className="actions">
          {item.resume.status === "approved" && item.application_url && item.ats_supported && item.stage !== "submitted" && <button
            className="button primary button-sm" disabled={!canAdvance}
            onClick={() => void run("open/apply", { confirmed: true, revision: item.revision })}>Apply with HirePilot</button>}
          {item.application_url && !item.mock_enabled && item.stage !== "submitted" && <button className="button button-sm" disabled={!canAdvance}
            onClick={() => approve("open/manual", "Open the official site in the dedicated Chrome window for manual review?")}>Open official page in Chrome</button>}
          {item.resume.status !== "approved" || !item.package_token ? <button className="button primary button-sm" disabled={!canAdvance}
            onClick={() => approve("approve-resume", "Approve and attach this reviewed resume?", { resume_revision: item.resume?.revision })}>Approve and attach resume</button> : <>
            <a className="text-link" href={`/api/application-center/${job}/export/${item.manual_approved ? "resume_pdf" : "resume_preview"}`} download>Download reviewed PDF</a>
            {!item.manual_approved && <button className="button button-sm" disabled={!canAdvance} onClick={() =>
              approve("approve-manual", "Approve this exact package and attachment for manual portal use?", { package_token: item.package_token })}>Approve manual package</button>}
            {!embedded && item.mock_enabled && <button className="button button-sm" disabled={!canAdvance} onClick={() => approve("open/mock", "Fill the isolated synthetic form in Chrome?")}>Fill local test form</button>}
          </>}
          {!embedded && item.stage !== "submitted" && <button className="button button-sm" disabled={locked} onClick={() => approve("reject", "Skip this application preparation?")}>Skip application</button>}
        </div>
      </>}
      {(watching || !!atsReport) && <div className="stack">
        {!embedded && (atsReport?.step || browser?.action) && <p className="body-6" role="status">
          {browser?.paused ? "Paused" : "Browser step"} · {atsReport?.step || browser?.action}</p>}
        {!embedded && activeFrame && <figure>
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src={"/api/browser/preview/" + activeFrame} className="max-h-96 w-auto" alt="Current application form in Chrome" />
        </figure>}
        {!embedded && atsReport && <div className="stack">
          {atsReport.review_status && <p className="body-6"><strong>Final review status:</strong>{" "}
            {atsReport.review_status === "flagged_for_review" ? "Stopped before submission — flagged items need review in Chrome"
              : atsReport.review_status === "ready_for_manual_submit" ? "Stopped before submission — verified and ready for manual submit in Chrome"
              : atsReport.review_status}</p>}
          {atsReport.resume_status && <p className="body-6"><strong>Resume upload:</strong>{" "}
            {atsReport.resume_status.uploaded ? `Attached ${atsReport.resume_status.filename} (${atsReport.resume_status.size} bytes)` : "Pending upload"}</p>}
          {!!atsReport.filled.length && <details open><summary className="title-4">Filled fields ({atsReport.filled.length})</summary>
            <ul className="body-6">{atsReport.filled.map((entry) => <li key={entry.key + ":" + entry.label}>{entry.label} · {entry.value}</li>)}</ul>
          </details>}
          {!!atsReport.missing.length && <details open><summary className="title-4">Flagged or missing fields ({atsReport.missing.length})</summary>
            <ul className="body-6">{atsReport.missing.map((entry, idx) => <li key={idx}>{entry.label}{entry.required ? " (required)" : ""} · {entry.reason}</li>)}</ul>
          </details>}
          {!!atsReport.fields.length && <details><summary className="title-4">Detected form fields ({atsReport.fields.length})</summary>
            <ul className="body-6">{atsReport.fields.map((entry, idx) => <li key={idx}>{entry.label} ({entry.type}{entry.required ? ", required" : ""}) · {entry.status}</li>)}</ul>
          </details>}
        </div>}
        <div className="actions">
          {!embedded && item.stage === "browser_active" && <><button className="button button-sm" onClick={() => void control(browser?.paused ? "resume" : "pause")}>{browser?.paused ? "Resume" : "Pause"}</button>
            <button className="button button-sm" onClick={() => void control("stop")}>Stop for manual takeover</button></>}
          {item.mock_review && item.stage === "awaiting_approval" && <button className="button primary button-sm" disabled={!canAdvance}
            onClick={() => approve("approve-test", "Submit this reviewed synthetic application to the local test portal?")}>Approve local test submission</button>}
        </div>
      </div>}
      {item.manual_approved && item.stage !== "submitted" && <form className="stack" onSubmit={(event) => {
        event.preventDefault();
        approve("record-manual", "Confirm you already submitted this approved application through the official portal?",
          { reference: formData(event.currentTarget)("reference") });
      }}>
        <Field label="Portal confirmation reference (optional)"><input name="reference" maxLength={160} disabled={locked} /></Field>
        <div><button className="button button-sm" disabled={!canAdvance}>Record my manual submission</button></div>
      </form>}
    </>}
  </section>;
}
