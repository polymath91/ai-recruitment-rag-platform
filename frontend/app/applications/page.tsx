"use client";

import { ListChecksIcon, PencilSimpleIcon } from "@phosphor-icons/react";
import Link from "next/link";
import { useState } from "react";
import { formatDate, statuses } from "../lib";
import { Empty, Field, Notice, Options, PageHeader, StatusBadge, TextLink, useData } from "../ui";
import { type CenterList, type Queue, queues, followupLabels } from "./center-types";
import { LiveControlCenter } from "./live-control-center";

export default function Applications() {
  const { data, error, reload } = useData<CenterList>("/application-center");
  const [search, setSearch] = useState("");
  const [queue, setQueue] = useState<Queue | "">("");
  const [status, setStatus] = useState("");
  const [minimum, setMinimum] = useState("");
  const jobs = data?.jobs.filter((job) => {
    const inQueue = {
      preparation: job.stage === "preparation", pending_review: job.stage === "pending_review",
      approved: job.stage === "approved", submitted: Boolean(job.applied_on), responses: job.status === "response_received",
      interviews: job.status === "interview", offers: job.status === "offer", rejections: job.status === "rejected",
      followups: job.due, archived: job.status === "archived",
    };
    return (!queue || inQueue[queue]) && (!status || job.status === status)
      && (minimum === "" || (job.relevance !== null && job.relevance >= Number(minimum)))
      && [job.title, job.company, job.notes].join(" ").toLowerCase().includes(search.trim().toLowerCase());
  }) || [];
  return <>
    <PageHeader title="Application Center" description="Prepare applications, review approvals, and track submissions and follow ups."
      action={<Link href="/analytics" className="button button-sm">Application analytics</Link>} />
    <LiveControlCenter onUpdate={reload} />
    {data && <><section className="application-queues mb-4" aria-label="Application queues">
      {(Object.entries(queues) as [Queue, string][]).map(([key, title]) => <button key={key} type="button"
        className="surface metric application-queue" aria-pressed={queue === key} onClick={() => setQueue(queue === key ? "" : key)}>
        <span className="heading-6">{data.counts[key]}</span><span className="caption-4 muted">{title}</span>
      </button>)}
    </section>
    <section className="surface panel form-grid mb-4" aria-label="Application filters">
      <Field label="Search applications"><input type="search" value={search} onChange={(event) => setSearch(event.target.value)}
        placeholder="Role, company or notes" /></Field>
      <Field label="Tracker status"><select value={status} onChange={(event) => setStatus(event.target.value)}>
        <option value="">All statuses</option><Options values={statuses} /></select></Field>
      <Field label="Minimum job relevance"><input type="number" min="0" max="100" value={minimum}
        onChange={(event) => setMinimum(event.target.value)} /></Field>
      <div className="actions self-end"><button className="button button-sm" onClick={() => { setSearch(""); setStatus(""); setMinimum(""); setQueue(""); }}>
        Clear filters</button></div>
    </section></>}
    {!data ? <Notice error={error} retry={reload} /> : <section className="surface table-panel" aria-label="Application tracker">
      <div className="panel-heading panel-inset"><h2 className="heading-6">Application tracker</h2><p className="caption-4 muted">{jobs.length} shown</p></div>
      {jobs.length ? <div className="table-scroll" tabIndex={0} role="region" aria-label="Applications table">
        <table><thead><tr><th>Role</th><th>Status</th><th>Relevance</th><th>Applied</th><th>Follow up</th><th>Notes</th><th>Actions</th></tr></thead>
          <tbody>{jobs.map((entry) => <tr key={entry.id}>
            <td><Link href={"/jobs/" + entry.id} className="job-link title-4">{entry.title}</Link><p className="caption-5 muted">{entry.company}</p></td>
            <td><StatusBadge status={entry.status} />{["approved", "pending_review"].includes(entry.stage) &&
              <p className="caption-5 muted">{entry.stage === "approved" ? "Package approved" : "Package pending review"}</p>}</td>
            <td>{entry.relevance ?? "—"}</td>
            <td>{entry.applied_on ? formatDate(entry.applied_on) : "—"}</td>
            <td>{entry.follow_up_on ? formatDate(entry.follow_up_on) : "—"}{entry.followup_state &&
              <p className="caption-5">{followupLabels[entry.followup_state]}</p>}</td>
            <td className="notes-cell"><span className="line-clamp-2">{entry.notes || "—"}</span></td>
            <td><div className="actions"><Link className="button button-sm" aria-label={"Edit application for " + entry.title} href={"/applications/" + entry.id}><PencilSimpleIcon size={16} /> Edit</Link>
              <Link className="text-link button-sm" href={"/applications/" + entry.id + "/package"}>Package</Link></div></td>
          </tr>)}</tbody></table>
      </div> : <Empty icon={<ListChecksIcon size={22} />} title={data.jobs.length ? "No applications match these filters" : "No applications to track"}
        text={data.jobs.length ? "Choose a different queue or clear your filters." : "Every job you add starts here with the Discovered status."}
        action={!data.jobs.length && <TextLink href="/jobs/new">Add a job</TextLink>} />}
    </section>}
  </>;
}
