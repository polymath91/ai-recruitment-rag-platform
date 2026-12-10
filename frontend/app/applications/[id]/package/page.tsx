"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { type FormEvent, useRef, useState } from "react";
import { api, errorMessage, formatDate } from "../../../lib";
import { Field, formData, Notice, Options, PageHeader, StatusBadge, useData } from "../../../ui";
import { methods, type Method, type Providers } from "../../../resume-studio/studio";
import { type CenterDetail, type DraftPackage, type GmailStatus, displayedTime, followupLabels, replyTypes } from "../../center-types";
import { ScreeningAnswers } from "../../screening-answers";
import { BrowserCandidate } from "../../browser-candidate";
import { IntegratedApplication } from "../../integrated-application";
import ResumeWorkspace from "../../../resume-studio/workspace";

const labels: Record<string, string> = {
  pending: "Sending", uncertain: "Delivery uncertain", sent: "Sent through Gmail", confirmed: "User confirmed",
  failed: "Failed", portal: "Official portal", gmail: "Gmail", manual_email: "External email",
  job_added: "Job added", status_changed: "Tracker status changed", details_updated: "Tracker details updated",
};

type Channel = "gmail" | "portal" | "manual_email";
type SendKeys = Partial<Record<Channel, { id: number; key: string }>>;

function DraftReview({ draft, path, busy, connected, submissionKey, mutate }: {
  draft: DraftPackage; path: string; busy: boolean; connected?: string;
  submissionKey: (channel: Channel, id: number, retry?: boolean) => string;
  mutate: (section: string, method: string, body: unknown, success: string) => Promise<unknown>;
}) {
  const [dirty, setDirty] = useState(false);
  const [preview, setPreview] = useState(false);
  const [method, setMethod] = useState<"email" | "portal">(draft.approval?.method ?? "email");
  const [clipboard, setClipboard] = useState("");

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const value = formData(event.currentTarget);
    await mutate("/draft", "PUT", { revision: draft.revision, recipient: value("recipient") || null,
      subject: value("subject"), email: value("email"), cover_letter: value("cover"), include_cover: value("attach") === "on" },
    "Draft saved. Review this revision before submitting.");
  }

  async function approve(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const value = formData(event.currentTarget);
    await mutate("/approve", "POST", {
      revision: draft.revision, review_token: draft.review_token, method, acknowledge_edits: value("edited") === "on",
      reapply: value("reapply") === "on",
    }, "Exact package approved. Confirm a submission method when you are ready.");
  }

  async function submit(channel: Channel) {
    const approval = draft.approval;
    if (approval === null || dirty) return;
    const prompt = channel === "gmail"
      ? "Send this approved email to " + draft.recipient + " for " + draft.target.job.title + " at " + draft.target.job.company +
          " with " + draft.resume_name + (draft.include_cover ? " and " + draft.cover_name : "") + "?"
      : "Confirm you already submitted this application for " + draft.target.job.title + " at " + draft.target.job.company +
          (channel === "portal" ? " through the official portal?" : " from your email client?");
    if (!window.confirm(prompt)) return;
    const result = await mutate("/submit", "POST", { approval_id: approval.id, digest: approval.digest,
      key: submissionKey(channel, approval.id), channel, confirmed: true }, "");
    if (result && typeof result === "object" && "state" in result && result.state === "failed") {
      submissionKey(channel, approval.id, true);
    }
  }

  async function copyEmail() {
    try {
      await navigator.clipboard.writeText(draft.subject + "\n\n" + draft.email);
      setClipboard("Saved email copied.");
    } catch { setClipboard("Select and copy the text from the email fields."); }
  }

  return <section className="surface panel stack" aria-label="Application composer and approval">
    <div className="section-bar"><h2 className="heading-6">Application composer</h2>
      <span className={"badge " + (draft.approval ? "positive" : "")}>{draft.approval ? "Approved" : "Pending review"}</span></div>
    <p className="caption-4 muted">Revision {draft.revision} · {draft.method} · {draft.style} email</p>
    {draft.notice && <p className="body-6 muted">{draft.notice}</p>}
    {draft.stale && <Notice error={draft.stale} />}
    <form className="stack" onSubmit={save} onChange={() => setDirty(true)}>
      <div className="form-grid">
        <Field label="Recipient"><input name="recipient" type="email" maxLength={320} defaultValue={draft.recipient || ""}
          placeholder="Enter a verified recruitment address" /></Field>
        <Field label="Email subject"><input name="subject" required maxLength={240} defaultValue={draft.subject} /></Field>
      </div>
      <Field label="Recruiter email"><textarea name="email" required maxLength={12000} rows={7} defaultValue={draft.email} /></Field>
      <Field label="Cover letter"><textarea name="cover" required maxLength={12000} rows={9} defaultValue={draft.cover_letter} /></Field>
      <label className="studio-check body-6"><input type="checkbox" name="attach" defaultChecked={draft.include_cover} />
        Attach cover letter PDF</label>
      <div className="actions">
        <button className="button primary button-sm" disabled={!dirty || busy}>Save application draft</button>
        <button className="button button-sm" type="button" disabled={dirty} onClick={copyEmail}>Copy email</button>
      </div>
      {clipboard && <p className="body-6 muted" role="status">{clipboard}</p>}
    </form>
    {dirty && <p className="body-6 muted">Save edits to refresh the approval preview.</p>}
    <div className="actions">
      {(["pdf", "docx", "txt"] as const).map((kind) => <a className="text-link button-sm" download
        key={kind} href={"/api" + path + "/export/" + kind}>Cover letter {kind.toUpperCase()}</a>)}
    </div>
    <details className="studio-detail"><summary className="title-4">Cover letter version history</summary>
      <ul className="stack">{draft.history.map((entry) => <li key={entry.revision}><details>
        <summary className="caption-4 muted">Revision {entry.revision} · {displayedTime(entry.created_at)}</summary>
        <p className="body-6 vault-excerpt">{entry.text}</p></details></li>)}</ul>
    </details>
    <section className="studio-detail stack" aria-label="Exact approval preview">
      <h3 className="title-3">Review exact application</h3>
      <dl className="application-review-list body-6">
        <dt>Target</dt><dd>{draft.target.job.title} · {draft.target.job.company}</dd>
        <dt>Recipient</dt><dd>{draft.recipient || "No email recipient supplied"}</dd>
        <dt>Sender</dt><dd>{draft.sender || "No sender configured"}</dd>
        <dt>Subject</dt><dd>{draft.subject}</dd>
        <dt>Resume</dt><dd>{draft.resume_name || "Approved resume required"}</dd>
        <dt>Cover letter attachment</dt><dd>{draft.include_cover ? draft.cover_name : "None selected"}</dd>
      </dl>
      {!draft.stale && <button type="button" className="button button-sm justify-self-start" onClick={() => setPreview(!preview)}>
        {preview ? "Hide resume preview" : "Preview resume PDF"}</button>}
      {preview && <iframe src={"/api" + path + "/export/resume_preview"} className="application-pdf" title="Reviewed resume PDF" />}
      <details open className="studio-detail"><summary className="title-4">Exact email body</summary>
        <pre className="vault-excerpt body-6">{draft.email}</pre></details>
      {!!draft.target.mandatory_warnings.length && <div>
        <h4 className="title-4">Mandatory eligibility review</h4>
        <ul className="studio-report-list body-6">{draft.target.mandatory_warnings.map((item) =>
          <li key={item.requirement}>{item.requirement} · {item.status.replaceAll("_", " ")}</li>)}</ul>
      </div>}
      <form className="stack" onSubmit={approve}>
        <Field label="Submission method"><select value={method} onChange={(event) => setMethod(event.target.value as "email" | "portal")}>
          <option value="email">Email application</option><option value="portal">Official application portal</option>
        </select></Field>
        {draft.candidate_edited && <label className="studio-check body-6"><input name="edited" type="checkbox" required />
          I reviewed the accuracy of my edits.</label>}
        <label className="studio-check body-6"><input name="reapply" type="checkbox" /> Approve an intentional reapplication if a previous submission exists</label>
        <div><button className="button primary button-sm" disabled={dirty || busy || !draft.review_token} type="submit">Approve exact application</button></div>
      </form>
      {draft.approval && !dirty && <div className="actions">
        <a className="text-link button-sm" download href={"/api" + path + "/export/resume_pdf"}>Download approved resume</a>
        {draft.include_cover && <a className="text-link button-sm" download href={"/api" + path + "/export/approved_cover"}>Download approved cover</a>}
        {draft.approval.method === "portal"
          ? <button className="button primary button-sm" disabled={busy} onClick={() => submit("portal")}>Confirm portal submission</button>
          : <>
            <a className="button button-sm" download href={"/api" + path + "/export/eml"}>Export approved EML</a>
            <button className="button button-sm" disabled={busy} onClick={() => submit("manual_email")}>Confirm external email sent</button>
            <button className="button primary button-sm" disabled={busy || !connected || connected !== draft.sender}
              onClick={() => submit("gmail")}>Confirm and send with Gmail</button>
            {!connected && <Link className="text-link button-sm" href="/settings">Connect Gmail</Link>}
          </>}
      </div>}
    </section>
  </section>;
}

export default function ApplicationPackagePage() {
  const { id } = useParams<{ id: string }>();
  const path = "/application-center/" + id;
  const [showResume, setShowResume] = useState(false);
  const { data, error, reload } = useData<CenterDetail>(path);
  const gmail = useData<GmailStatus>("/application-center/gmail");
  const providers = useData<Providers>("/resume/providers");
  const [busy, setBusy] = useState(false);
  const [issue, setIssue] = useState("");
  const [notice, setNotice] = useState("");
  const [method, setMethod] = useState<Method>("deterministic");
  const keys = useRef<SendKeys>({});

  function submissionKey(channel: Channel, approvalId: number, retry = false) {
    const saved = keys.current[channel];
    if (!retry && saved?.id === approvalId) return saved.key;
    const key = crypto.randomUUID();
    keys.current[channel] = { id: approvalId, key };
    return key;
  }

  async function mutate(section: string, httpMethod: string, body: unknown, message: string): Promise<unknown> {
    setBusy(true);
    setIssue("");
    setNotice("");
    try {
      const result = await api<Record<string, unknown>>(path + section, { method: httpMethod,
        ...(body === undefined ? {} : { body: JSON.stringify(body) }) });
      reload();
      setNotice(message || (result && typeof result.state === "string"
        ? labels[result.state] || result.state : ""));
      return result;
    } catch (failure) {
      setIssue(errorMessage(failure));
      if (section === "/submit") reload();
    } finally {
      setBusy(false);
    }
  }

  async function generate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (data?.package && !window.confirm("Generate a new draft revision? Earlier cover letter versions remain in history.")) return;
    const value = formData(event.currentTarget);
    await mutate("/generate", "POST", { style: value("style"), provider: method, authorize_external: value("consent") === "on" },
      "Application drafts generated. Enter a verified recipient for email or choose the official portal.");
  }

  return <>
    <Link className="back-link button-sm" href={"/applications/" + id}>← Back to application tracker</Link>
    <PageHeader title="Application package" description={data ? data.title + " · " + data.company : "Prepare, review, and record a submission."} />
    {notice && <p role="status" className="body-6 success mb-4">{notice}</p>}
    {issue && <div className="mb-4"><Notice error={issue} /></div>}
    {!data ? <Notice error={error} retry={reload} /> : <div className="stack">
      <IntegratedApplication key={id} job={id} />
      <section className="surface panel stack" id="tailor-resume">
        <div className="section-bar"><h2 className="heading-6">Tailored resume</h2>
          <button className="button button-sm" type="button" aria-expanded={showResume} onClick={() => setShowResume(!showResume)}>
            {showResume ? "Hide resume workspace" : "Tailor or review resume"}</button></div>
        {showResume && <ResumeWorkspace key={id} applicationJob={id} />}
      </section>
      <ScreeningAnswers key={id} path={path} />
      <BrowserCandidate key={"mapping-" + id} job={id} />
      <div className="detail-grid">
        <div className="stack">
          <section className="surface panel stack">
            <div className="section-bar"><h2 className="heading-6">Job and package</h2><StatusBadge status={data.tracker.status} /></div>
            <div className="actions">
              <Link className="text-link button-sm" href={"/jobs/" + id}>View job and match</Link>
              <Link className="text-link button-sm" href={"/applications/" + id}>Manage resume attachment</Link>
              <a className="button button-sm" href="#integrated-application">Apply or open in Chrome</a>
            </div>
            {data.application_url && <p className="caption-4 muted wrap">Official application URL · {data.application_url}</p>}
            {data.package ? <div className="stack">
              <p className="body-6 muted">Source {data.package.target.job.source || "Unspecified"}
                {data.package.target.job.location && " · " + data.package.target.job.location}</p>
              {Object.entries(data.package.target.company_source_data).map(([key, value]) =>
                <p className="caption-4 muted wrap" key={key}>{key.replaceAll("_", " ")} · {value}</p>)}
              <p className="body-6">Profile match {data.package.target.match.score ?? "Unscored"} · Combined relevance {data.package.target.relevance?.score ?? "Unscored"}</p>
              <details className="studio-detail"><summary className="title-4">Job details and match breakdown</summary>
                <p className="body-6 vault-excerpt">{data.package.target.job.description}</p>
                <ul className="studio-report-list body-6">{Object.entries(data.package.target.match.breakdown).map(([key, score]) =>
                  <li key={key}>{key} · {score.points ?? "Unscored"} / {score.weight}</li>)}</ul>
              </details>
              <details className="studio-detail"><summary className="title-4">Evidence supporting this application</summary>
                {data.package.sources.length ? <ul className="stack">{data.package.sources.map((claim) =>
                  <li key={claim.text}><p className="title-4 wrap">{claim.text}</p>
                    {claim.citations.map((cite, index) => <div key={index} className="studio-citation caption-4">
                      <p>{cite.document_id ? <Link className="job-link" href={"/knowledge-vault/" + cite.document_id}>{cite.source}</Link> : cite.source}
                        {cite.page != null && " · Page " + cite.page}{cite.line_start != null && " · Line " + cite.line_start}</p>
                      <p>{cite.excerpt}</p><p className="muted wrap">SHA-256 {cite.document_hash}</p>
                    </div>)}
                  </li>)}</ul> : <p className="body-6 muted">No cited highlights were selected.</p>}
              </details>
            </div> : <p className="body-6 muted">Attach an approved resume in the application tracker, then generate drafts.</p>}
            <form className="stack" onSubmit={generate}>
              <Field label="Recruiter email style"><select name="style" defaultValue={data.package?.style ?? "standard"}>
                <option value="standard">Standard</option><option value="short">Short</option>
              </select></Field>
              <Field label="Drafting provider"><select value={method} onChange={(event) => setMethod(event.target.value as Method)}>
                {Object.entries(methods).map(([key, title]) =>
                  <option key={key} value={key} disabled={key !== "deterministic" && !providers.data?.[key as Method].available}>{title}</option>)}
              </select></Field>
              {providers.data?.[method]?.external && <label className="studio-check body-6"><input type="checkbox" name="consent" required />
                Send the approved resume statements and job terms to this provider for ranking once.</label>}
              <div><button className="button primary button-sm" disabled={busy}>{data.package ? "Generate new draft revision" : "Generate application package"}</button></div>
            </form>
          </section>
          <section className="surface panel stack">
            <h2 className="heading-6">Submission history</h2>
            {data.attempts.length ? <ul className="stack">{data.attempts.map((attempt) => <li className="vault-result" key={attempt.id}>
              <div className="section-bar"><p className="title-4">{labels[attempt.channel]} · {labels[attempt.state]}</p>
                <time className="caption-4 muted">{displayedTime(attempt.updated_at)}</time></div>
              {attempt.recipient && <p className="body-6 wrap">{attempt.recipient}</p>}
              {attempt.provider_message_id && <p className="caption-4 muted wrap">Gmail message {attempt.provider_message_id}</p>}
              {attempt.error && <p className="body-6 muted">{attempt.error}</p>}
              {attempt.state === "uncertain" && <div className="actions">
                {(["sent", "not_sent"] as const).map((outcome) => <button key={outcome} className="button button-sm" disabled={busy}
                  onClick={() => { if (window.confirm("Record this verified delivery outcome?")) {
                    mutate("/attempts/" + attempt.id + "/reconcile", "POST", { outcome, confirmed: true }, "Submission outcome reconciled.");
                  } }}>{outcome === "sent" ? "Verify as sent" : "Verify as not sent"}</button>)}
              </div>}
            </li>)}</ul> : <p className="body-6 muted">No package submissions recorded.</p>}
          </section>
        </div>
        {data.package ? <DraftReview key={data.package.revision + ":" + data.package.approval?.id} draft={data.package} path={path}
          busy={busy} connected={gmail.data?.grants.send?.account} submissionKey={submissionKey} mutate={mutate} />
          : <section className="surface panel"><h2 className="heading-6">Application composer</h2><p className="body-6 muted mt-2">
            The cover letter, email, source evidence, and exact approval preview appear here after generation.</p></section>}
      </div>
      <div className="detail-grid">
        <section className="surface panel stack">
          <div className="section-bar"><h2 className="heading-6">Recruiter replies</h2>
            <button disabled={busy || !gmail.data?.grants.read} className="button button-sm" onClick={async () => {
              const result = await mutate("/replies/sync", "POST", undefined, "") as { found?: number; errors?: string[]; message?: string } | undefined;
              if (result) setNotice(result.message ?? (result.found ?? 0) + " new replies found." +
                (result.errors?.length ? " " + result.errors.join(" ") : ""));
            }}>Check saved Gmail threads</button></div>
          {!gmail.data?.grants.read && <Link href="/settings" className="text-link button-sm">Connect Gmail reply reading</Link>}
          {!data.replies.length && <p className="body-6 muted">No replies recorded. Checks are limited to saved Gmail threads from this application.</p>}
          {data.replies.map((reply) => <form key={reply.id + ":" + reply.reviewed} className="vault-result" onSubmit={(event) => {
            event.preventDefault();
            const value = formData(event.currentTarget);
            mutate("/replies/" + reply.id, "PUT", { classification: value("classification"), update_tracker: value("tracker") === "on" }, "Reply classification reviewed.");
          }}>
            <p className="title-4 wrap">{reply.subject || "No subject"}</p>
            <p className="caption-4 muted wrap">{reply.sender} · {displayedTime(reply.received_at)} · {reply.reviewed ? "Reviewed" : "Suggested classification"}</p>
            <Field label="Reply classification"><select name="classification" defaultValue={reply.reviewed ?? reply.detected}><Options values={replyTypes} /></select></Field>
            <label className="studio-check body-6"><input type="checkbox" name="tracker" /> Also update the application tracker</label>
            <div><button className="button button-sm" disabled={busy}>Save reply review</button></div>
          </form>)}
        </section>
        <section className="surface panel stack">
          <h2 className="heading-6">Follow ups</h2>
          {data.tracker.follow_up_on && <p className="body-6">Next follow up {formatDate(data.tracker.follow_up_on)}
            {data.followup_state && " · " + followupLabels[data.followup_state]}</p>}
          <form className="stack" onSubmit={(event) => {
            event.preventDefault();
            const value = formData(event.currentTarget);
            const action = (event.nativeEvent as SubmitEvent).submitter?.getAttribute("value") || "schedule";
            mutate("/follow-up", "POST", { action, due_on: value("date") || null, include_closed: value("closed") === "on" },
              { schedule: "Follow up scheduled.", draft: "Follow up draft saved.", complete: "Follow up completed." }[action] || "Follow up updated.");
          }}>
            <Field label="Follow up date"><input type="date" name="date" defaultValue={data.tracker.follow_up_on || ""} /></Field>
            <label className="studio-check body-6"><input type="checkbox" name="closed" /> Include this application if closed</label>
            <div className="actions">
              <button name="action" value="schedule" className="button button-sm" disabled={busy}>Schedule follow up</button>
              <button name="action" value="draft" className="button button-sm" disabled={busy}>Draft follow up email</button>
              <button name="action" value="complete" className="button button-sm" disabled={busy || !data.tracker.follow_up_on}>Mark complete</button>
            </div>
          </form>
          {data.followups.filter((entry) => entry.text).map((entry) => <details key={entry.id} className="studio-detail">
            <summary className="title-4">{entry.subject} · {displayedTime(entry.created_at)}</summary>
            <pre className="vault-excerpt body-6">{entry.text}</pre>
          </details>)}
        </section>
      </div>
      <section className="surface panel stack">
        <h2 className="heading-6">Application timeline</h2>
        {data.timeline.length ? <ol className="activity">{data.timeline.map((item) => <li key={item.id}>
          <span className="body-6">{labels[item.type] || item.type} · {labels[item.status] || item.status.replaceAll("_", " ") || "recorded"}</span>
          <time className="caption-4 muted">{displayedTime(item.at)}</time>
        </li>)}</ol> : <p className="body-6 muted">No history to display.</p>}
      </section>
    </div>}
  </>;
}
