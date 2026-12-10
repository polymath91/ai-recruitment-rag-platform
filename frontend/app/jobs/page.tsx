"use client";

import { ArrowClockwiseIcon, BriefcaseIcon, MagnifyingGlassIcon, PlusIcon } from "@phosphor-icons/react";
import Link from "next/link";
import { type FormEvent, useState } from "react";
import { errorMessage, formatDate, modes, statuses, type Job } from "../lib";
import { Empty, Field, formData, Notice, Options, PageHeader, StatusBadge, useData } from "../ui";
import { DiscoveryFeedback, levels, providers, runDiscovery, type DiscoveryReport } from "./discover/discovery";
import { platforms } from "./discover/lead-search";
import AgentWorkspace from "../ai-agent/workspace";
import { DailySearch } from "./daily-search";

export default function JobsPage() {
  const [query, setQuery] = useState("");
  const [report, setReport] = useState<DiscoveryReport>();
  const [refreshError, setRefreshError] = useState("");
  const [refreshing, setRefreshing] = useState(false);
  const [showPreparation, setShowPreparation] = useState(false);
  const { data, error, reload } = useData<Job[]>("/jobs?" + (query || "availability=open"));
  function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const value = formData(event.currentTarget);
    const query = new URLSearchParams();
    for (const key of ["q", "location", "work_mode", "status", "sort", "company", "source", "platform", "level", "max_years",
      "skills", "min_relevance", "new_only", "availability", "use_preferences"]) {
      if (value(key)) query.set(key, value(key));
    }
    setQuery(query.toString());
  }
  async function refresh() {
    setRefreshing(true);
    setReport(undefined);
    setRefreshError("");
    try {
      setReport(await runDiscovery<DiscoveryReport>());
      reload();
    } catch (failure) {
      setRefreshError(errorMessage(failure));
    } finally {
      setRefreshing(false);
    }
  }
  return <>
    <PageHeader title="Find Jobs" description="Find opportunities, review matches, and prepare applications." action={
      <div className="actions">
        <Link href="/jobs/discover" className="button primary button-sm">Discover Jobs</Link>
        <button type="button" className="button button-sm" disabled={refreshing} onClick={refresh}>
          <ArrowClockwiseIcon size={17} /> {refreshing ? "Refreshing…" : "Refresh Sources"}</button>
        <Link href="/jobs/new" className="button button-sm"><PlusIcon size={18} /> Add job</Link>
      </div>
    } />
    <DailySearch afterSearch={reload} />
    {refreshError && <div className="mb-4"><Notice error={refreshError} /></div>}
    {report && <div className="mb-4"><DiscoveryFeedback report={report} /></div>}
    <details className="surface panel stack mb-4" onToggle={(event) => { if (event.currentTarget.open) setShowPreparation(true); }}>
      <summary className="title-4">Search and prepare a batch</summary>
      {showPreparation && <AgentWorkspace embedded />}
    </details>
    <section className="surface panel filters" aria-label="Job filters">
      <form onSubmit={search} onReset={() => setQuery("")}>
        <div className="filter-grid">
          <Field label="Search jobs"><input type="search" name="q" placeholder="Title, company, skill…" maxLength={160} /></Field>
          <Field label="Location"><input name="location" placeholder="Any location" maxLength={160} /></Field>
          <Field label="Work arrangement"><select name="work_mode"><option value="">Any arrangement</option><Options values={modes} /></select></Field>
          <Field label="Status"><select name="status"><option value="">Any status</option><Options values={statuses} /></select></Field>
          <Field label="Sort by"><select name="sort"><Options values={{ newest: "Newest discovered", relevance: "Highest relevance",
            oldest: "Oldest discovered", company: "Company", match: "Highest profile match" }} /></select></Field>
        </div>
        <details className="studio-detail mt-3">
          <summary className="title-4">Discovery filters</summary>
          <div className="form-grid">
            <Field label="Company"><input name="company" maxLength={200} /></Field>
            <Field label="Source"><select name="source"><option value="">All sources</option><Options values={providers} /></select></Field>
            <Field label="Platform"><select name="platform"><option value="">All platforms</option><Options values={platforms} /></select></Field>
            <Field label="Experience level"><select name="level"><option value="">Any level</option><Options values={levels} /></select></Field>
            <Field label="Maximum required years"><input type="number" name="max_years" min={0} max={80} step=".1" /></Field>
            <Field label="Skills"><input name="skills" placeholder="Python, SQL" maxLength={360} /></Field>
            <Field label="Minimum relevance"><input type="number" name="min_relevance" min={0} max={100} step=".1" /></Field>
            <Field label="Availability"><select name="availability"><option value="open">Open or unverified</option>
              <option value="all">Include unavailable listings</option><option value="unavailable">Potentially unavailable</option>
              <option value="dismissed">Dismissed</option></select></Field>
            <label className="studio-check body-6"><input type="checkbox" name="new_only" value="true" /> Discovered in the last 7 days</label>
          </div>
        </details>
        <label className="studio-check body-6"><input type="checkbox" name="use_preferences" value="true" /> Use my saved job preferences</label>
        <div className="actions"><button className="button button-sm" disabled={!data && !error}><MagnifyingGlassIcon size={17} /> Apply filters</button>
          <button type="reset" className="button button-sm quiet">Reset</button></div>
      </form>
    </section>
    {!data ? <Notice error={error} retry={reload} /> : <section className="surface table-panel" aria-label="Job results">
      <div className="panel-heading panel-inset"><h2 className="heading-6">{data.length} {data.length === 1 ? "job" : "jobs"}</h2></div>
      {data.length ? <div className="table-scroll" tabIndex={0} role="region" aria-label="Jobs table">
        <table><thead><tr><th>Role</th><th>Location</th><th>Discovered</th><th>Relevance</th><th>Status</th></tr></thead>
          <tbody>{data.map((job) => <tr key={job.id}>
            <td><Link className="job-link title-4" href={"/jobs/" + job.id}>{job.title}</Link><p className="caption-5 muted">{job.company}
              {job.platforms?.length ? " · " + job.platforms.map((platform) => platforms[platform]).join(", ") :
                job.discovery && " · " + providers[job.discovery.provider]}{job.experience_level && " · " + levels[job.experience_level]}</p></td>
            <td>{job.location || "Unspecified"}{job.work_mode !== "unspecified" && <p className="caption-5 muted">{modes[job.work_mode as keyof typeof modes]}</p>}</td>
            <td>{formatDate(job.discovered_on)}</td>
            <td>{job.relevance?.score == null ? <span className="muted">Unscored</span> : <span className={"badge " + (job.match.strong ? "positive" : "")}>{job.relevance.score} / 100</span>}</td>
            <td><StatusBadge status={job.application.status} />
              {job.discovery?.unavailable && <p className="caption-5 muted">Potentially unavailable</p>}
              {job.discovery?.dismissed && <p className="caption-5 muted">Dismissed</p>}</td>
          </tr>)}</tbody></table>
      </div> : <Empty icon={<BriefcaseIcon size={22} />} title={query ? "No matching jobs" : "No jobs added"}
        text={query ? "Try a different search or reset your filters." : "Create your first job record to start comparing opportunities."} />}
    </section>}
  </>;
}
