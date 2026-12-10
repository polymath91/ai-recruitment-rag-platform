"use client";

import { ArrowLeftIcon, ArrowUpRightIcon, PencilSimpleIcon, TrashIcon } from "@phosphor-icons/react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { type FormEvent, useState } from "react";
import { api, degrees, errorMessage, formatDate, localDate, modes, tags, type Job, type JobInput, type Match } from "../../lib";
import { Field, formData, Notice, Options, PageHeader, StatusBadge, TextLink, useData } from "../../ui";
import { discoveryTime, levels } from "../discover/discovery";

const minimumDegrees = Object.fromEntries(Object.entries(degrees).filter(([key]) => key !== "other"));

function JobEditor({ job, cancel, saved }: { job?: Job; cancel: () => void; saved: (job: Job) => void }) {
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const value = formData(event.currentTarget);
    const payload: JobInput = {
      title: value("title"), company: value("company"), description: value("description"),
      required_skills: tags(value("required_skills")), preferred_skills: tags(value("preferred_skills")),
      experience_requirements: value("experience_requirements"), education_requirements: value("education_requirements"),
      minimum_years: value("minimum_years") === "" ? null : Number(value("minimum_years")),
      minimum_degree: value("minimum_degree") || null, location: value("location"),
      work_mode: value("work_mode"), source: value("source"), application_url: value("application_url") || null,
      discovered_on: value("discovered_on"),
    };
    setBusy(true);
    setFailure("");
    try {
      saved(await api<Job>(job ? "/jobs/" + job.id : "/jobs", {
        method: job ? "PUT" : "POST", body: JSON.stringify(payload),
      }));
    } catch (error) {
      setFailure(errorMessage(error));
    } finally {
      setBusy(false);
    }
  }

  return <form className="surface panel stack" onSubmit={submit}>
    <div className="form-grid">
      <Field label="Job title"><input name="title" defaultValue={job?.title} required maxLength={160} /></Field>
      <Field label="Company"><input name="company" defaultValue={job?.company} required maxLength={200} /></Field>
      <Field label="Job description" wide><textarea name="description" defaultValue={job?.description} required rows={7} maxLength={40000} /></Field>
      <Field label="Required skills (comma separated)"><input name="required_skills" defaultValue={job?.required_skills.join(", ")} /></Field>
      <Field label="Preferred skills (comma separated)"><input name="preferred_skills" defaultValue={job?.preferred_skills.join(", ")} /></Field>
      <Field label="Minimum years of experience"><input name="minimum_years" type="number" defaultValue={job?.minimum_years ?? ""} min={0} max={80} step="0.1" /></Field>
      <Field label="Minimum degree"><select name="minimum_degree" defaultValue={job?.minimum_degree ?? ""}>
        <option value="">Unspecified</option><Options values={minimumDegrees} />
      </select></Field>
      <Field label="Experience requirements"><textarea name="experience_requirements" defaultValue={job?.experience_requirements} maxLength={12000} /></Field>
      <Field label="Education requirements"><textarea name="education_requirements" defaultValue={job?.education_requirements} maxLength={12000} /></Field>
      <Field label="Location"><input name="location" defaultValue={job?.location} maxLength={160} /></Field>
      <Field label="Work arrangement"><select name="work_mode" defaultValue={job?.work_mode ?? "unspecified"}><Options values={modes} /></select></Field>
      <Field label="Job source"><input name="source" defaultValue={job?.source} maxLength={120} placeholder="Company careers page" /></Field>
      <Field label="Date discovered"><input name="discovered_on" type="date" defaultValue={job?.discovered_on ?? localDate()} required /></Field>
      <Field label="Original application URL" wide><input name="application_url" type="url" defaultValue={job?.application_url ?? ""} maxLength={2083} placeholder="https://" /></Field>
    </div>
    {failure && <Notice error={failure} />}
    <div className="actions">
      <button className="button primary button-sm" disabled={busy}>{busy ? "Saving…" : "Save job"}</button>
      <button className="button button-sm" type="button" onClick={cancel} disabled={busy}>Cancel</button>
    </div>
  </form>;
}

const matchLabels: Record<string, string> = {
  skills: "Technical skills", projects: "Relevant projects", experience: "Experience",
  education: "Education", location: "Location preference",
};
const outcome = { met: "Met", not_met: "Not met", unverified: "Unverified" };

function MatchPanel({ result, relevance, level, profileLevel }: {
  result: Match; relevance: Job["relevance"]; level?: string; profileLevel?: string | null;
}) {
  return <section className="surface panel match-panel stack" id="match-breakdown" tabIndex={-1}>
    <div className="section-bar"><h2 className="heading-6">Match breakdown</h2>
      {result.strong && <span className="badge positive">Strong match</span>}</div>
    {relevance?.score != null && <div className="score"><span className="heading-3">{relevance.score}</span>
      <span className="caption-2 muted"> / 100 relevance</span></div>}
    {result.score === null ? <TextLink href="/profile">Add a candidate profile to evaluate structured requirements</TextLink>
      : <p className="body-6">Profile match {result.score} points · {result.assessed_weight} of 100 points assessable</p>}
    {level && <p className="body-6 muted">Role level {level}{profileLevel && " · Profile level " + profileLevel}</p>}
    {relevance?.evidence_score != null && <div className="stack">
      <p className="body-6">Vault evidence relevance {relevance.evidence_score} / 100</p>
      {relevance.profile_score !== null && <p className="caption-4 muted">Combined relevance uses 80% profile match and 20% Vault similarity.</p>}
      {relevance.evidence.map((hit) => <div className="vault-result" key={hit.chunk_id}>
        <TextLink href={"/knowledge-vault/" + hit.source.document_id}>{hit.source.name}</TextLink>
        <p className="body-6 muted vault-excerpt">{hit.excerpt}</p>
      </div>)}</div>}
    <dl className="breakdown">
      {Object.entries(result.breakdown).map(([key, item]) => <div key={key}><dt className="title-4">{matchLabels[key]}</dt>
        <dd className="caption-4 muted">{item.points === null ? "Unscored · " + item.weight + " possible" : item.points + " / " + item.weight}</dd>
        <progress aria-label={matchLabels[key]} value={item.points ?? 0} max={item.weight} />
      </div>)}
    </dl>
    <div><h3 className="title-3">Matched skills</h3><p className="body-6 muted wrap">{result.matched_skills.join(", ") || "None recorded."}</p></div>
    <div><h3 className="title-3">Missing skills</h3><p className="body-6 muted wrap">{result.missing_skills.join(", ") || "None identified."}</p></div>
    <div><h3 className="title-3">Mandatory eligibility</h3>
      {result.eligibility.length ? <ul className="eligibility">
        {result.eligibility.map((check) => <li key={check.requirement}><span className="body-6 wrap">{check.requirement}</span>
          <span className={"badge " + (check.status === "met" ? "positive" : check.status === "not_met" ? "negative" : "")}>{outcome[check.status]}</span></li>)}
      </ul> : <p className="body-6 muted">No structured mandatory requirements.</p>}
    </div>
    <div><h3 className="title-3">Needs manual review</h3>{result.uncertain.length
      ? <ul className="uncertain body-6 muted wrap">{result.uncertain.map((item) => <li key={item}>{item}</li>)}</ul>
      : <p className="body-6 muted">No uncertain requirements flagged.</p>}</div>
  </section>;
}

function JobDetail({ id }: { id: string }) {
  const router = useRouter();
  const { data, error, reload } = useData<Job>("/jobs/" + id);
  const [editing, setEditing] = useState(false);
  const [failure, setFailure] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const job = data;

  async function action(name: "save" | "dismiss" | "restore" | "archive" | "prepare") {
    setBusy(true);
    setFailure("");
    setNotice("");
    try {
      await api("/discovery/jobs/" + id + "/action", { method: "POST", body: JSON.stringify({ action: name }) });
      if (name === "prepare") router.push("/applications/" + id);
      else {
        setNotice({ save: "Job saved.", dismiss: "Opportunity dismissed.", restore: "Opportunity restored.", archive: "Opportunity archived." }[name]);
        reload();
      }
    } catch (error) {
      setFailure(errorMessage(error));
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    if (!window.confirm("Delete this job, its application record, and its activity history?")) return;
    setBusy(true);
    setFailure("");
    try {
      await api("/jobs/" + id, { method: "DELETE" });
      router.push("/jobs");
    } catch (error) {
      setFailure(errorMessage(error));
      setBusy(false);
    }
  }

  return <>
    <Link className="back-link button-sm" href="/jobs"><ArrowLeftIcon size={16} /> All jobs</Link>
    {!job ? <Notice error={error} retry={reload} /> : <>
      <PageHeader title={editing ? "Edit job" : job.title} description={[job.company, job.location].filter(Boolean).join(" · ")}
        action={!editing && <button className="button button-sm" onClick={() => { setNotice(""); setEditing(true); }}><PencilSimpleIcon size={17} /> Edit job</button>} />
      {notice && <p role="status" className="body-6 success mb-4">{notice}</p>}
      {editing ? <JobEditor job={job} cancel={() => setEditing(false)} saved={() => {
        setEditing(false); setNotice("Job saved."); reload();
      }} /> : <div className="detail-grid">
        <section className="surface panel stack">
          <div className="section-bar"><h2 className="heading-6">Job details</h2><StatusBadge status={job.application.status} /></div>
          <dl className="job-meta">
            <div><dt className="title-4">Discovered</dt><dd className="body-6 muted">{formatDate(job.discovered_on)}</dd></div>
            <div><dt className="title-4">Source</dt><dd className="body-6 muted wrap">{job.source || "Unspecified"}</dd></div>
            <div><dt className="title-4">Work arrangement</dt><dd className="body-6 muted">{modes[job.work_mode as keyof typeof modes]}</dd></div>
          </dl>
          {job.discovery && <div className="stack">
            <p className="caption-4 muted">Last seen {discoveryTime(job.discovery.last_seen)}
              {job.discovery.unavailable && " · Potentially unavailable"}
              {job.discovery.dismissed && " · Dismissed"}</p>
            <dl className="job-meta">
              {job.discovery.department && <div><dt className="title-4">Department</dt><dd className="body-6 muted wrap">{job.discovery.department}</dd></div>}
              {job.discovery.employment_type && <div><dt className="title-4">Employment type</dt><dd className="body-6 muted wrap">{job.discovery.employment_type}</dd></div>}
              {job.discovery.salary && <div><dt className="title-4">Published pay</dt><dd className="body-6 muted wrap">{job.discovery.salary}</dd></div>}
              {job.discovery.published_at && <div><dt className="title-4">Published</dt><dd className="body-6 muted">{formatDate(job.discovery.published_at)}</dd></div>}
              {job.discovery.source_updated_at && <div><dt className="title-4">Updated at source</dt><dd className="body-6 muted">{formatDate(job.discovery.source_updated_at)}</dd></div>}
            </dl>
            {!!job.discovery.observations.length && <details className="studio-detail"><summary className="title-4">Source identifiers</summary>
              {job.discovery.observations.map((item) => <p className="caption-4 muted wrap"
                key={item.provider + item.board + item.external_id}>{item.provider} · {item.board} · {item.external_id}</p>)}
            </details>}
          </div>}
          <div><h3 className="title-3">Description</h3><p className="body-6 job-description">{job.description}</p></div>
          <div className="actions">
            {job.application_url && <a className="button button-sm" href={job.application_url} target="_blank" rel="noopener noreferrer">Open official application page <ArrowUpRightIcon size={16} /></a>}
            <a className="button button-sm" href="#match-breakdown">View match breakdown</a>
            <TextLink href={"/applications/" + job.id}>Update application</TextLink>
            <Link className="button button-sm" href={"/applications/" + job.id + "/package#tailor-resume"}>Tailor resume</Link>
          </div>
          <div className="actions">
            <button className="button primary button-sm" disabled={busy || job.application.status === "saved"} onClick={() => action("save")}>Save job</button>
            <button className="button button-sm" disabled={busy} onClick={() => action("prepare")}>Prepare application</button>
            <button className="button button-sm" disabled={busy} onClick={() => action(job.discovery?.dismissed ? "restore" : "dismiss")}>
              {job.discovery?.dismissed ? "Restore opportunity" : "Dismiss"}</button>
            <button className="button button-sm" disabled={busy || job.application.status === "archived"} onClick={() => action("archive")}>Archive</button>
          </div>
          {failure && <Notice error={failure} />}
          <div><button className="button button-sm danger" disabled={busy} onClick={remove}><TrashIcon size={17} /> Delete job</button></div>
        </section>
        <MatchPanel result={job.match} relevance={job.relevance} level={job.experience_level ? levels[job.experience_level] : undefined}
          profileLevel={job.profile_level} />
      </div>}
    </>}
  </>;
}

export default function JobPage() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  return id === "new" ? <>
    <Link className="back-link button-sm" href="/jobs"><ArrowLeftIcon size={16} /> All jobs</Link>
    <PageHeader title="Add job" description="Enter the listing and any structured requirements you want HirePilot to check." />
    <JobEditor cancel={() => router.push("/jobs")} saved={(job) => router.replace("/jobs/" + job.id)} />
  </> : <JobDetail key={id} id={id} />;
}
