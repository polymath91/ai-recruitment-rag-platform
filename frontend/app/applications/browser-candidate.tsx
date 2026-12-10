"use client";

import { useState } from "react";
import { api, errorMessage } from "../lib";
import { Notice } from "../ui";

type Mapping = { values: Record<string, string>; review: Record<string, string>; resume: { id: number; title: string } | null };
const labels: Record<string, string> = { name: "Full name", email: "Email", phone: "Phone", education: "Education",
  experience: "Experience", skills: "Technical skills", graduation: "Graduation year", portfolio: "Portfolio URL", github: "GitHub URL", resume: "Resume" };

export function BrowserCandidate({ job }: { job: string }) {
  const [mapping, setMapping] = useState<Mapping>();
  const [busy, setBusy] = useState(false);
  const [issue, setIssue] = useState("");

  async function load() {
    setBusy(true);
    setIssue("");
    try { setMapping(await api<Mapping>("/browser/candidate/" + job, { method: "POST", body: "{}" })); }
    catch (error) { setIssue(errorMessage(error)); }
    finally { setBusy(false); }
  }

  return <section className="surface panel stack" aria-label="Application field mapping">
    <h2 className="heading-6">Application field mapping</h2>
    <p className="body-6 muted">Review the candidate details you can enter manually. Use Screening answers for questions that require an evidence-grounded draft.</p>
    <div><button className="button button-sm" type="button" disabled={busy} onClick={() => void load()}>{busy ? "Loading…" : "Review candidate fields"}</button></div>
    {issue && <Notice error={issue} />}
    {mapping && <dl className="body-6 stack">
      {Object.entries(mapping.values).map(([key, value]) => <div key={key}><dt className="title-4">{labels[key]}</dt><dd className="wrap">{value}</dd></div>)}
      {mapping.resume && <div><dt className="title-4">Approved attachment</dt><dd>{mapping.resume.title}</dd></div>}
      {Object.entries(mapping.review).map(([key, reason]) => <div key={key}><dt className="title-4">{labels[key]} · Review</dt><dd>{reason}</dd></div>)}
    </dl>}
  </section>;
}
