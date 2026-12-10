"use client";

import { useEffect, useRef, useState } from "react";
import { api, errorMessage, formatDate } from "../lib";
import { Field, Notice, TextLink } from "../ui";

type Row = { id: number; title: string; company: string; location: string; published_at?: string; discovered_on?: string;
  application_url?: string; source?: string; platform_names?: string[]; origin?: string; score?: number; assessed_weight?: number;
  experience?: string; matched_skills?: string[]; missing_skills?: string[]; reasons: string[]; filter_gaps?: string[] };
type Task = { id: number; status: string; progress?: { done: number; total: number; company: string; found: number };
  events: { tool: string; status: string }[]; result: { discovered?: number; relevant?: number;
    jobs?: Row[]; needs_verification?: Row[]; near?: Row[]; discovery_errors?: string[]; sources?: unknown[] } };
type History = { task: Task | null; freshness_hours: number };
const active = (task: Task | null | undefined) => task?.status === "queued" || task?.status === "running";
const stages: Record<string, string> = { read_profile: "Reading preferences", discover_jobs: "Searching employer boards",
  search_jobs: "Filtering local postings", analyze_requirements: "Reading requirements", check_eligibility: "Checking eligibility",
  rank_jobs: "Ranking matches", search_evidence: "Checking supporting evidence" };

export function DailySearch({ afterSearch }: { afterSearch: () => void }) {
  const mounted = useRef(false);
  const [task, setTask] = useState<Task | null>();
  const [hours, setHours] = useState(0);
  const [cutoffClock, setCutoffClock] = useState(() => Date.now());
  const [busy, setBusy] = useState(false);
  const [issue, setIssue] = useState("");
  const [note, setNote] = useState("");
  const [selection, setSelection] = useState<number[]>([]);
  const [saved, setSaved] = useState<number[]>([]);

  async function start() {
    setBusy(true); setIssue(""); setNote(""); setSelection([]); setCutoffClock(Date.now());
    try {
      const run = await api<{ id: number }>("/agent/daily-search", { method: "POST" });
      setTask(await api<Task>("/agent/tasks/" + run.id));
    } catch (error) { setIssue(errorMessage(error)); setTask((previous) => previous ?? null); }
    finally { setBusy(false); }
  }

  useEffect(() => {
    if (mounted.current) return;
    mounted.current = true;
    const url = new URL(window.location.href);
    const autoStart = url.searchParams.has("start");
    if (autoStart) {
      url.searchParams.delete("start");
      window.history.replaceState(window.history.state, "", url);
    }
    void api<History>("/agent/daily-search").then((data) => {
      setHours(data.freshness_hours);
      if (autoStart && !active(data.task)) void start();
      else setTask(data.task);
    }, (error) => { setIssue(errorMessage(error)); setTask(null); });
  }, []);

  const running = active(task);
  const taskId = task?.id;
  const complete = useRef(afterSearch);
  useEffect(() => { complete.current = afterSearch; }, [afterSearch]);
  useEffect(() => {
    if (!taskId || !running) return;
    const controller = new AbortController();
    let timer: number;
    async function poll() {
      try {
        const current = await api<Task>("/agent/tasks/" + taskId, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setTask(current);
        if (!active(current)) { setCutoffClock(Date.now()); complete.current(); return; }
      } catch (error) { if (!controller.signal.aborted) setIssue(errorMessage(error)); }
      if (!controller.signal.aborted) timer = window.setTimeout(poll, 750);
    }
    timer = window.setTimeout(poll, 500);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [taskId, running]);

  async function queue(prepare: boolean) {
    setBusy(true); setIssue(""); setNote("");
    try {
      const payload = JSON.stringify({ job_ids: selection });
      const path = "/agent/tasks/" + taskId;
      const result = await api<{ job_ids: number[] }>(path + "/queue-selected", { method: "POST", body: payload });
      if (prepare) {
        let prepared = 0;
        for (const id of result.job_ids) {
          try { await api(`/application-queue/${id}/prepare`, { method: "POST" }); prepared++; }
          catch { /* Failed entries remain in the queue with their current status. */ }
        }
        setNote(`${prepared} of ${result.job_ids.length} selected applications prepared for review.`);
      } else setNote(`${result.job_ids.length} selected in the application queue.`);
    } catch (error) { setIssue(errorMessage(error)); }
    finally { setBusy(false); }
  }

  async function save(id: number) {
    setIssue("");
    try {
      await api("/discovery/jobs/" + id + "/action", { method: "POST", body: JSON.stringify({ action: "save" }) });
      setSaved((previous) => [...previous, id]);
    } catch (error) { setIssue(errorMessage(error)); }
  }

  const inRange = (row: Row) => hours === 0 || (!!row.published_at && Date.parse(row.published_at) >= cutoffClock - hours * 3_600_000 && Date.parse(row.published_at) <= cutoffClock);
  const result = task?.result;
  const eligible = (result?.jobs ?? []).filter(inRange);
  const uncertain = (result?.needs_verification ?? []).filter(inRange);
  const near = (result?.near ?? []).filter(inRange);

  function row(job: Row, selectable: boolean) {
    const reasons = [...(job.filter_gaps ?? []), ...job.reasons, ...(job.missing_skills?.length ? ["Missing skills: " + job.missing_skills.join(", ")] : [])];
    return <li className="vault-document stack" key={job.id}>
      <div className="section-bar"><div><h4 className="title-4">{job.title} · {job.company}</h4>
        <p className="caption-4 muted">{[job.location, ...new Set([...(job.platform_names ?? []), job.source]),
          job.origin === "public_board" ? "Public board" : "Reviewed import"].filter(Boolean).join(" · ")}</p></div>
        {selectable && <label className="studio-check body-6"><input type="checkbox" aria-label={`Select ${job.title} at ${job.company}`}
          checked={selection.includes(job.id)} onChange={(event) => setSelection(event.target.checked ? [...selection, job.id] : selection.filter((id) => id !== job.id))} /> Select</label>}
      </div>
      <p className="body-6">{job.published_at ? `Published ${formatDate(job.published_at)}` : "Publication date unknown"}
        {job.discovered_on && ` · Discovered ${formatDate(job.discovered_on)}`}
        {job.score != null && ` · ${job.score} match points${job.assessed_weight != null ? ` from ${job.assessed_weight} assessable points` : ""}`}</p>
      <p className="body-6 muted">{job.experience || "Experience requirements not specified"}
        {!!job.matched_skills?.length && ` · Matched skills: ${job.matched_skills.join(", ")}`}</p>
      {!!reasons.length && <p className="body-6">{reasons.join(" · ")}</p>}
      <div className="actions"><TextLink href={"/jobs/" + job.id}>View job</TextLink>
        {job.application_url && <a className="button button-sm" href={job.application_url} target="_blank" rel="noopener noreferrer">Official application page</a>}
        <button className="button button-sm" disabled={saved.includes(job.id)} onClick={() => void save(job.id)}>{saved.includes(job.id) ? "Saved" : "Save job"}</button>
      </div>
    </li>;
  }

  return <section className="surface panel stack mb-4" aria-label="Daily job search">
    <div className="section-bar"><h2 className="heading-6">Daily job search</h2>
      <button className="button primary button-sm" disabled={busy || running || task === undefined} onClick={() => void start()}>{running ? "Searching…" : "Start Job Search"}</button></div>
    <p className="body-6 muted">Search saved roles and locations across enabled public employer boards.</p>
    <div className="actions"><TextLink href="/jobs/discover#manual-import">Import a reviewed job</TextLink>
      <TextLink href="/jobs/discover#optional-job-search">Search optional providers</TextLink>
      <TextLink href="/settings#browser-platforms">Open job platforms</TextLink></div>
    {issue && <Notice error={issue} />}
    {note && <p className="body-6" role="status">{note} <TextLink href="/applications">Open application queue</TextLink></p>}
    {running && <p className="body-6" role="status">{task?.progress
      ? `${task.progress.done} of ${task.progress.total} boards processed · ${task.progress.company} · ${task.progress.found} postings seen`
      : stages[task?.events.findLast((event) => event.status === "running")?.tool ?? ""] ?? "Starting discovery"}</p>}
    {task && !running && <>
      <p className="body-6" role="status">{task.status.replaceAll("_", " ")} · {result?.sources?.length ?? 0} boards searched · {result?.discovered ?? 0} postings returned · {result?.relevant ?? 0} matched filters</p>
      {!!result?.discovery_errors?.length && <details><summary className="title-4">Source issues</summary><ul className="body-6">
        {result.discovery_errors.map((error, index) => <li key={index}>{error}</li>)}</ul></details>}
      <Field label="Publication date"><select value={hours} onChange={(event) => { setHours(Number(event.target.value)); setCutoffClock(Date.now()); setSelection([]); }}>
        <option value={0}>All available jobs</option><option value={24}>Last 24 hours</option><option value={72}>Last 3 days</option>
        <option value={168}>Last 7 days</option><option value={336}>Last 14 days</option><option value={720}>Last 30 days</option>
      </select></Field>
      <p className="caption-4 muted">Publication filters exclude listings with an unknown publication date.</p>
      <h3 className="title-4">Confirmed eligible ({eligible.length})</h3>
      {eligible.length ? <>
        <div className="actions"><button className="button button-sm" onClick={() => setSelection(eligible.map((job) => job.id))}>Select eligible jobs</button>
          <button className="button button-sm" disabled={busy || !selection.length} onClick={() => void queue(false)}>Add to application queue</button>
          <button className="button button-sm" disabled={busy || !selection.length} onClick={() => void queue(true)}>Prepare applications</button>
        </div>
        <ul className="stack">{eligible.map((job) => row(job, true))}</ul>
      </> : <p className="body-6 muted">No confirmed eligible jobs in this publication window.</p>}
      {[{ label: "Eligibility needs review", rows: uncertain }, { label: "Near matches", rows: near }].map((group) =>
        <details className="studio-detail" key={group.label}><summary className="title-4">{group.label} ({group.rows.length})</summary>
          <ul className="stack">{group.rows.map((job) => row(job, false))}</ul></details>)}
    </>}
  </section>;
}
