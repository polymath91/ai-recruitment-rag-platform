"use client";

import { ArrowLeftIcon } from "@phosphor-icons/react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { type FormEvent, useState } from "react";
import { api, errorMessage, statuses, type Application, type Job } from "../../lib";
import { Field, formData, Notice, Options, PageHeader, useData } from "../../ui";
import { ResumeAttachment } from "./resume-attachment";

function ApplicationEditor({ job }: { job: Job }) {
  const [application, setApplication] = useState(job.application);
  const [revision, setRevision] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);
  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const value = formData(event.currentTarget);
    setBusy(true);
    setError("");
    setSaved(false);
    try {
      const updated = await api<Application>("/applications/" + job.id, {
        method: "PUT", body: JSON.stringify({
          status: value("status"), notes: value("notes"),
          applied_on: value("applied_on") || null, follow_up_on: value("follow_up_on") || null,
        }),
      });
      setApplication(updated);
      setRevision((current) => current + 1);
      setSaved(true);
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }
  return <form className="surface panel stack" onSubmit={save}>
    <div className="form-grid" key={revision}>
      <Field label="Application status"><select name="status" defaultValue={application.status}><Options values={statuses} /></select></Field>
      <Field label="Application date"><input name="applied_on" type="date" defaultValue={application.applied_on ?? ""} /></Field>
      <Field label="Follow up date"><input name="follow_up_on" type="date" defaultValue={application.follow_up_on ?? ""} /></Field>
      <Field label="Notes" wide><textarea name="notes" rows={6} maxLength={12000} defaultValue={application.notes} /></Field>
    </div>
    {error && <Notice error={error} />}
    {saved && <p className="body-6 success" role="status">Application updated.</p>}
    <div className="actions"><button className="button primary button-sm" disabled={busy}>{busy ? "Saving…" : "Save application"}</button>
      <Link href="/applications" className="button button-sm">Back to tracker</Link></div>
  </form>;
}

export default function ApplicationPage() {
  const { id } = useParams<{ id: string }>();
  const { data, error, reload } = useData<Job>("/jobs/" + id);
  const [resumeNotice, setResumeNotice] = useState(false);
  return <>
    <Link className="back-link button-sm" href="/applications"><ArrowLeftIcon size={16} /> All applications</Link>
    {!data ? <Notice error={error} retry={reload} /> : <>
      <PageHeader title="Update application" description={data.title + " · " + data.company}
        action={<Link className="button primary button-sm" href={"/applications/" + id + "/package"}>Application package</Link>} />
      {resumeNotice && <p role="status" className="body-6 success mb-4">Resume attached and application marked Ready to apply.</p>}
      <ApplicationEditor key={id} job={data} />
      <ResumeAttachment jobId={data.id} onReady={() => { setResumeNotice(true); reload(); }} />
    </>}
  </>;
}
