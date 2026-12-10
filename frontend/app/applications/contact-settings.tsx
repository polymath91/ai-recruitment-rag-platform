"use client";

import { useSearchParams } from "next/navigation";
import Link from "next/link";
import { Suspense, type FormEvent, useState } from "react";
import { api, errorMessage } from "../lib";
import { Field, formData, Notice, useData } from "../ui";
import { type GmailStatus, displayedTime } from "./center-types";

function ConsentOutcome() {
  const params = useSearchParams();
  return params.get("gmail") === "error" ? <Notice error="Gmail authorization could not complete. Check consent, callback settings, and the selected account." /> : null;
}

export function GmailSettings() {
  const { data, error, reload } = useData<GmailStatus>("/application-center/gmail");
  const reminders = useData<{ enabled: boolean }>("/application-center/reminders");
  const [issue, setIssue] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);

  async function disconnect() {
    if (!window.confirm("Disconnect all Gmail permissions from HirePilot?")) return;
    setBusy(true);
    setIssue("");
    setNote("");
    try {
      const result = await api<{ revoked: boolean }>("/application-center/gmail", { method: "DELETE" });
      setNote(result.revoked ? "Gmail disconnected." : "Local Gmail access removed. Check Google Account permissions to confirm revocation.");
      reload();
    } catch (failure) {
      setIssue(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return <section className="surface panel stack mt-4" id="gmail-connection" aria-label="Gmail and reminders">
    <h2 className="heading-6">Gmail connection</h2>
    <details className="body-6">
      <summary className="title-4">Gmail setup instructions</summary>
      <ol className="list-decimal pl-4 mt-2">
        <li>Enable Gmail API in Google Cloud and create an OAuth client of type Desktop app. Add your account as a test user if the consent app is in testing.</li>
        <li>Set <code>HIREPILOT_GMAIL_CLIENT_ID</code>, <code>HIREPILOT_GMAIL_CLIENT_SECRET</code>, and <code>HIREPILOT_GMAIL_TOKEN_KEY</code> in the backend environment. The token key is a Fernet key.</li>
        <li>Restart HirePilot. For job alerts, choose <strong>Connect Gmail reading</strong> and approve the read-only grant. Sending has a separate permission.</li>
        <li>In Gmail, create the <code>HirePilot-Job-Alerts</code> label and apply it to relevant alerts. Open <Link className="text-link" href="/jobs/discover#gmail-job-alerts">Gmail job alerts</Link> and choose <strong>Read labeled job alerts</strong>.</li>
      </ol>
    </details>
    <Suspense><ConsentOutcome /></Suspense>
    {issue && <Notice error={issue} />}
    {note && <p className="body-6 success" role="status">{note}</p>}
    {!data ? <Notice error={error} retry={reload} /> : !data.configured
      ? <p className="body-6 muted">Gmail is disconnected. Configure Desktop OAuth credentials and an encryption key in the backend environment to connect. You can submit through the official portal or export an approved email as EML without connecting Gmail.</p>
      : <>
        <ul className="stack">{(["send", "read"] as const).map((permission) => <li className="section-bar" key={permission}>
          <div><p className="title-4">{permission === "send" ? "Send approved emails" : "Read labeled job alerts and replies in saved application threads"}</p>
            <p className="caption-4 muted">{data.grants[permission]
              ? data.grants[permission].account + " · Access token expires " + displayedTime(data.grants[permission].expires_at)
              : "Disconnected"}</p></div>
          <a className="button button-sm" href={data.connect[permission]}>
            {data.grants[permission] ? "Reconnect" : "Connect"} {permission === "send" ? "sending" : "Gmail reading"}
          </a>
        </li>)}</ul>
        {!!Object.keys(data.grants).length && <div><button className="button button-sm" disabled={busy}
          onClick={disconnect}>Disconnect Gmail</button></div>}
      </>}
    <h3 className="title-3">Local follow up reminders</h3>
    <p className="body-6 muted">Add a reminder to the application timeline when a follow up becomes due while the backend is open.</p>
    {!reminders.data ? <Notice error={reminders.error} retry={reminders.reload} /> : <label className="studio-check body-6">
      <input type="checkbox" checked={reminders.data.enabled} disabled={busy} onChange={async (event) => {
        setBusy(true);
        setIssue("");
        try {
          await api("/application-center/reminders", { method: "PUT", body: JSON.stringify({ enabled: event.target.checked }) });
          reminders.reload();
        } catch (failure) { setIssue(errorMessage(failure)); } finally { setBusy(false); }
      }} /> Enable local reminders
    </label>}
  </section>;
}

export function CandidateLinksEditor() {
  const { data, error, reload } = useData<{ portfolio: string | null; github: string | null; linkedin?: string | null; has_profile: boolean }>(
    "/application-center/profile-links",
  );
  const [issue, setIssue] = useState("");
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const value = formData(event.currentTarget);
    setIssue("");
    setSaved(false);
    setBusy(true);
    try {
      await api("/application-center/profile-links", { method: "PUT",
        body: JSON.stringify({ portfolio: value("portfolio") || null, github: value("github") || null, linkedin: value("linkedin") || null }) });
      setSaved(true);
    } catch (failure) { setIssue(errorMessage(failure)); } finally { setBusy(false); }
  }
  return <section className="surface panel stack mt-4" aria-label="Links for applications">
    <h2 className="heading-6">Links for applications</h2>
    {!data ? <Notice error={error} retry={reload} /> : !data.has_profile
      ? <div className="stack"><p className="body-6 muted">Save the candidate profile before adding portfolio links.</p>
        <div><button className="button button-sm" onClick={reload}>Refresh profile</button></div></div>
      : <form onSubmit={save} className="stack">
        <div className="form-grid">
          <Field label="Portfolio URL"><input name="portfolio" type="url" maxLength={2048} defaultValue={data.portfolio || ""} /></Field>
          <Field label="GitHub URL"><input name="github" type="url" maxLength={2048} defaultValue={data.github || ""} /></Field>
          <Field label="LinkedIn URL"><input name="linkedin" type="url" maxLength={2048} defaultValue={data.linkedin || ""} /></Field>
        </div>
        {issue && <Notice error={issue} />}
        {saved && <p role="status" className="body-6 success">Application links saved.</p>}
        <div><button className="button button-sm" disabled={busy}>Save application links</button></div>
      </form>}
  </section>;
}
