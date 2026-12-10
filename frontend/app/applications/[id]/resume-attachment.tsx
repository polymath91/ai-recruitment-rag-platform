"use client";

import Link from "next/link";
import { type FormEvent, useState } from "react";
import { api, errorMessage } from "../../lib";
import { Field, formData, Notice, useData } from "../../ui";
import type { Summary } from "../../resume-studio/studio";

export function ResumeAttachment({ jobId, onReady }: { jobId: number; onReady: () => void }) {
  const versions = useData<Summary[]>("/resume/versions?job_id=" + jobId);
  const linked = useData<{ version_id: number | null }>("/resume/applications/" + jobId);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState("");
  const [notice, setNotice] = useState("");
  const approved = versions.data?.filter((version) => version.status === "approved") ?? [];

  async function attach(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const value = formData(event.currentTarget);
    const markReady = value("mark_ready") === "on";
    setBusy(true);
    setFailure("");
    try {
      await api("/resume/applications/" + jobId, { method: "PUT", body: JSON.stringify({
        version_id: Number(value("resume_version")), mark_ready: markReady,
      }) });
      linked.reload();
      if (markReady) onReady();
      else setNotice("Approved resume attached.");
    } catch (error) {
      setFailure(errorMessage(error));
    } finally {
      setBusy(false);
    }
  }

  return <section className="surface panel stack mt-4">
    <h2 className="heading-6">Application resume</h2>
    <Link className="text-link button-sm" href={"/resume-studio?job=" + jobId}>Tailor resume for this job</Link>
    {(failure || versions.error || linked.error) && <Notice error={failure || versions.error || linked.error} />}
    {!versions.data || !linked.data ? <p className="body-6 muted">Checking approved versions…</p> : approved.length
      ? <form className="stack" onSubmit={attach} key={linked.data.version_id ?? "empty"}>
        <Field label="Approved resume"><select name="resume_version" defaultValue={linked.data.version_id ?? ""} required>
          <option value="">Choose an approved version</option>
          {approved.map((version) => <option value={version.id} key={version.id}>{version.title}</option>)}
        </select></Field>
        {linked.data.version_id && <div className="actions">
          <a className="text-link button-sm" download href={"/api/resume/versions/" + linked.data.version_id + "/export/pdf"}>Download attached PDF</a>
          <a className="text-link button-sm" download href={"/api/resume/versions/" + linked.data.version_id + "/export/docx"}>Download attached DOCX</a>
        </div>}
        <label className="studio-check body-6"><input type="checkbox" name="mark_ready" /> Also mark this application Ready to apply</label>
        {notice && <p className="body-6 success" role="status">{notice}</p>}
        <div><button className="button button-sm primary" disabled={busy}>Attach approved resume</button></div>
      </form>
      : <p className="body-6 muted">Approve a Resume Studio version for this job to attach it here.</p>}
  </section>;
}
