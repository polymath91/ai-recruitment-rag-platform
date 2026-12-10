
"use client";

import { ClockCounterClockwiseIcon, PaperPlaneTiltIcon, SparkleIcon } from "@phosphor-icons/react";
import Link from "next/link";
import { type FormEvent, useEffect, useState } from "react";
import { api, errorMessage } from "../lib";
import { Empty, Field, Notice, PageHeader, TextLink, useData } from "../ui";
import { type Method, type Providers } from "../resume-studio/studio";

type Summary = { id: number; goal: string; status: string; provider: Method; created_at: string; elapsed_ms: number };
type Step = { id: number; tool: string; description: string; effect: string; needs: number[]; timeout: number };
type Job = { id: number; title: string; company: string; location: string; score: number | null; eligibility: string; reasons: string[]; filter_gaps?: string[] };
type BoardResult = { id: number; company: string; status: string; error?: string | null };
type Evidence = { id: number; document_id: number; source: string; page: number | null; line_start: number | null };
type Output = {
  jobs?: Job[]; matches?: Evidence[]; by_job?: Record<string, Evidence[]>; issue?: string; errors?: string[];
  issues?: Record<string, string>; claims_checked?: number; imported?: number; limited?: boolean; capped?: boolean;
  sources?: BoardResult[]; enabled?: number; seen?: number;
  skills?: number | { skill: string; requested: number; status: string }[]; projects?: number; present?: boolean;
  learning?: string[]; questions?: string[]; total?: number; counts?: Record<string, number>;
  rows?: { job_id: number; title: string; company: string; status: string; follow_up_on: string | null }[];
};
type Execution = { id: number; step_id: number; tool: string; status: string; error: string | null; output: Output;
  duration_ms: number; verified: boolean };
type Task = Summary & {
  notice: string | null; cancel_requested: boolean; approved_at: string | null; retries_used: number;
  budget: { max_steps: number; timeout_seconds: number; max_sources: number; max_jobs: number; retries: number };
  intent: { workflow: string; roles: string[]; locations: string[]; remote: boolean; level: string | null; count: number;
    prohibited_actions?: string[]; verification_only?: boolean; job_ids?: number[] };
  plan: Step[]; events: Execution[];
  result: { jobs?: Job[]; packages?: Record<string, number>; issues?: Record<string, string>; budget_exhausted?: boolean;
    near?: Job[]; needs_verification?: Job[]; rejected?: Job[]; sources?: BoardResult[]; discovery_errors?: string[]; source_count?: number;
    discovered?: number; imported?: number; scanned?: number; relevant?: number; evaluated?: number; eligible?: number; resumes?: number;
    exclusions?: Record<string, number> };
};
type Package = { id: number; job_id: number; resume_id: number; job: string; company: string; subject: string;
  resume: Record<string, string[]>; cover_letter: string; email: string; claims_checked: number;
  location?: string; application_url?: string | null; missing_requirements?: string[] };

const labels: Record<string, string> = {
  planned: "Awaiting authorization", queued: "Queued", running: "Running", completed: "Completed",
  partial: "Partial results", failed: "Failed", interrupted: "Interrupted", cancelled: "Cancelled", skipped: "Skipped",
  no_matches: "No eligible matches", no_op: "No work needed",
  paused: "Paused",
};
const effects: Record<string, string> = {
  read: "Read local data", public_discovery: "Refresh public boards and import jobs", local_draft: "Write local drafts",
};
function active(task?: Summary) { return task?.status === "queued" || task?.status === "running"; }

function EvidenceLinks({ entries }: { entries: Evidence[] }) {
  return <ul className="agent-results">{entries.map((entry) =>
    <li key={entry.id}><TextLink href={"/knowledge-vault/" + entry.document_id}>
      {entry.source}{entry.page ? " · Page " + entry.page : ""}{entry.line_start ? " · Line " + entry.line_start : ""}
    </TextLink></li>)}</ul>;
}

function EventOutput({ event }: { event: Execution }) {
  const out = event.output;
  return <div className="agent-event-output body-6">
    {event.error && <p className="alert">{event.error}</p>}
    {out.issue && <p>{out.issue}</p>}
    {(out.errors ?? []).map((error) => <p key={error}>{error}</p>)}
    {out.present !== undefined && <p>{out.present ? "Profile found. " + out.skills + " skills and " + out.projects + " projects recorded."
      : "Add a candidate profile and verified evidence to prepare drafts."}</p>}
    {out.sources && <><p>{out.sources.length} of {out.enabled ?? out.sources.length} enabled boards contacted. {out.imported} new jobs imported. {out.limited ? "Source budget reached. " : ""}
      {out.sources.length === 0 && !out.errors?.length ? "No enabled boards. Using local jobs." : ""}</p>
      <ul className="agent-results">{out.sources.map((source) => <li key={source.id}>{source.company} · {source.status}{source.error && " · " + source.error}</li>)}</ul></>}
    {out.jobs && <><p>{out.jobs.length} {event.tool === "rank_jobs" ? "selected jobs" : "jobs checked"}.
      {out.capped && " Search budget reached."}</p>
      {(event.tool === "check_eligibility" || event.tool === "rank_jobs") && <ul className="agent-results">
        {out.jobs.map((job) => <li key={job.id}><Link href={"/jobs/" + job.id}>{job.title} · {job.company}</Link>
          {job.eligibility && <span className="muted"> · {job.eligibility.replaceAll("_", " ")}</span>}
          {job.reasons.length > 0 && <p>{job.reasons.join(" · ")}</p>}</li>)}</ul>}</>}
    {out.matches && event.tool === "search_evidence" && out.matches.length > 0 && <EvidenceLinks entries={out.matches} />}
    {!event.error && out.matches?.length === 0 && out.by_job && Object.values(out.by_job).every((items) => !items.length) &&
      <p>No Vault evidence matched. Verified profile statements remain available for drafting.</p>}
    {Object.entries(out.by_job ?? {}).filter(([, items]) => items.length).map(([id, items]) =>
      <div key={id}><p>Evidence for job #{id}</p><EvidenceLinks entries={items} /></div>)}
    {Object.entries(out.issues ?? {}).map(([id, issue]) => <p key={id}>Job #{id} · {issue}</p>)}
    {out.claims_checked !== undefined && <p>{out.claims_checked} sourced statements checked in this step.</p>}
    {Array.isArray(out.skills) && <ul className="agent-results">{out.skills.map((skill) =>
      <li key={skill.skill}>{skill.skill} · {skill.status} · {skill.requested} jobs</li>)}</ul>}
    {!!out.learning?.length && <p>Priority learning topics · {out.learning.join(", ")}</p>}
    {out.questions && <ol className="agent-results list-decimal">{out.questions.map((question) => <li key={question}>{question}</li>)}</ol>}
    {out.total !== undefined && <p>{out.total} {event.tool === "check_followups" ? "applications due for follow-up" : "recorded submissions"}.</p>}
    {out.rows && <ul className="agent-results">{out.rows.map((row) => <li key={row.job_id}>
      <TextLink href={"/applications/" + row.job_id}>{row.title} · {row.company}</TextLink>
      {row.follow_up_on && <span className="muted"> · Follow-up {row.follow_up_on}</span>}
    </li>)}</ul>}
    {out.counts && <ul className="agent-results">{Object.entries(out.counts).map(([key, value]) =>
      <li key={key}>{key.replaceAll("_", " ")} · {value}</li>)}</ul>}
  </div>;
}

function PackagePreview({ taskId, packageId }: { taskId: number; packageId: number }) {
  const view = useData<Package>("/agent/tasks/" + taskId + "/packages/" + packageId);
  const [copyStatus, setCopyStatus] = useState("");
  if (!view.data) return <Notice error={view.error} retry={view.reload} />;
  const pack = view.data;
  const answerSheet = [
    pack.job + " at " + pack.company,
    ...["contact", "education", "skills", "experience", "projects"].flatMap((section) => {
      const lines = pack.resume[section] ?? [];
      return lines.length ? [section[0].toUpperCase() + section.slice(1), ...lines, ""] : [];
    }),
  ].join("\n");
  return <article className="surface panel stack agent-preview" aria-label="Draft package preview">
    <div><h3 className="title-2">{pack.job} · {pack.company}</h3><p className="body-6 muted">
      {[pack.location, "Draft package", pack.claims_checked + " sourced statements checked"].filter(Boolean).join(" · ")}
    </p></div>
    {!!pack.missing_requirements?.length && <p className="body-6">Resume gaps · {pack.missing_requirements.join(", ")}</p>}
    <details open><summary className="title-4">Tailored resume</summary>
      {Object.entries(pack.resume).filter(([, lines]) => lines.length).map(([section, lines]) =>
        <div key={section} className="agent-event-output"><p className="title-4 capitalize">{section}</p>
          <ul className="agent-results body-6">{lines.map((line, index) => <li key={index}>{line}</li>)}</ul></div>)}</details>
    <details><summary className="title-4">Cover letter</summary><p className="body-6 agent-letter">{pack.cover_letter}</p></details>
    <details><summary className="title-4">Email draft</summary><p className="title-4 agent-event-output">{pack.subject}</p><p className="body-6 agent-letter">{pack.email}</p></details>
    <details><summary className="title-4">Portal answer sheet</summary>
      <div className="stack mt-2">
        <Field label="Candidate facts for the application form"><textarea rows={8} readOnly value={answerSheet} /></Field>
        <div><button className="button button-sm" onClick={async () => {
          try { await navigator.clipboard.writeText(answerSheet); setCopyStatus("Answer sheet copied."); }
          catch { setCopyStatus("Select and copy the answer text manually."); }
        }}>Copy answer sheet</button></div>
        {copyStatus && <p className="body-6 muted" role="status">{copyStatus}</p>}
      </div>
    </details>
    <div className="agent-actions">
      <TextLink href={"/resume-studio?version=" + pack.resume_id}>Review resume in Resume Studio</TextLink>
      <TextLink href={"/applications/" + pack.job_id}>Open application tracker</TextLink>
      <TextLink href={"/applications/" + pack.job_id + "/package#screening-answers"}>Prepare screening answers</TextLink>
      {pack.application_url && <a className="text-link button-sm" href={pack.application_url} target="_blank"
        rel="noopener noreferrer">Open official application portal</a>}
    </div>
    <p className="body-6 muted">Approve the resume in Resume Studio, then attach it in the tracker to continue in Application Center.</p>
  </article>;
}

export default function AgentPage({ embedded = false }: { embedded?: boolean }) {
  const commands = useData<{ commands: string[] }>("/agent/templates");
  const history = useData<Summary[]>("/agent/tasks");
  const providers = useData<Providers>(embedded ? null : "/resume/providers");
  const [goal, setGoal] = useState("");
  const [method, setMethod] = useState<Method>("deterministic");
  const [consent, setConsent] = useState(false);
  const [task, setTask] = useState<Task>();
  const [busy, setBusy] = useState(false);
  const [issue, setIssue] = useState("");
  const [preview, setPreview] = useState<number>();
  const [showCommands, setShowCommands] = useState(false);
  const taskId = task?.id;
  const running = active(task);
  const external = providers.data?.[method].external ?? false;

  useEffect(() => {
    const initial = new URLSearchParams(window.location.search).get("task");
    if (!initial || !/^\d+$/.test(initial)) return;
    const request = new AbortController();
    api<Task>("/agent/tasks/" + initial, { signal: request.signal }).then((result) => {
      if (!request.signal.aborted) setTask(result);
    }, (error) => {
      if (!request.signal.aborted) setIssue(errorMessage(error));
    });
    return () => request.abort();
  }, []);

  useEffect(() => {
    if (!taskId || !running) return;
    const controller = new AbortController();
    async function poll() {
      try {
        const updated = await api<Task>("/agent/tasks/" + taskId, { signal: controller.signal });
        if (!controller.signal.aborted) setTask(updated);
      } catch (error) {
        if (!controller.signal.aborted) setIssue(errorMessage(error));
      }
    }
    const timer = window.setInterval(poll, 500);
    return () => { window.clearInterval(timer); controller.abort(); };
  }, [taskId, running]);

  async function perform(action: () => Promise<void>) {
    setBusy(true);
    setIssue("");
    try { await action(); } catch (error) { setIssue(errorMessage(error)); } finally { setBusy(false); }
  }

  function refresh() { history.reload(); }

  async function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    await perform(async () => {
      const next = await api<Task>("/agent/tasks", { method: "POST",
        body: JSON.stringify({ goal, provider: method, authorize_external: consent }) });
      setTask(next);
      setPreview(undefined);
      setGoal("");
      refresh();
    });
  }

  async function open(id: number) {
    await perform(async () => {
      setTask(await api<Task>("/agent/tasks/" + id));
      setPreview(undefined);
    });
  }

  async function control(action: "execute" | "retry" | "cancel" | "pause") {
    if (!task) return;
    await perform(async () => {
      await api("/agent/tasks/" + task.id + "/" + action, { method: "POST",
        body: action === "cancel" || action === "pause" ? undefined : JSON.stringify({ approved: true }) });
      setTask(await api<Task>("/agent/tasks/" + task.id));
      refresh();
    });
  }

  const latest = new Map(task?.events.map((event) => [event.step_id, event]));
  const canRetry = !!task?.approved_at && ["partial", "failed", "cancelled", "interrupted", "paused"].includes(task.status)
    && task.retries_used < task.budget.retries && !task.result.budget_exhausted
    && task.plan.some((step) => !latest.get(step.id)?.verified);
  const jobs = task?.result.jobs ?? [];
  const packages = task?.result.packages ?? {};
  const near = (task?.result.near ?? []).filter((job) => task?.intent.verification_only || !task?.result.needs_verification?.some((review) => review.id === job.id));
  const verification = task?.result.needs_verification ?? [];
  const rejected = task?.result.rejected ?? [];
  const sourceCount = task?.result.source_count ?? task?.events.find((event) => event.tool === "discover_jobs")?.output.sources?.length;
  const boardResults = task?.result.sources ?? [];
  const rankingTask = task?.plan.some((step) => step.tool === "rank_jobs");
  const historicalEmpty = rankingTask && task?.status === "completed" && !jobs.length && !task.intent.verification_only;
  const [addedBoards, setAddedBoards] = useState(false);
  const [selection, setSelection] = useState<{ task: number; ids: number[] }>();
  const selected = selection?.task === task?.id ? selection?.ids ?? [] : [];
  const selectable = jobs.filter((job) => !packages[job.id]);

  function selectJobs(ids: number[]) {
    if (task) setSelection({ task: task.id, ids });
  }

  async function createBatch() {
    if (!task || !selected.length) return;
    await perform(async () => {
      const next = await api<Task>("/agent/tasks/" + task.id + "/prepare-selected", {
        method: "POST", body: JSON.stringify({ job_ids: selected }),
      });
      setTask(next);
      setPreview(undefined);
      refresh();
    });
  }

  async function addBoards() {
    await perform(async () => {
      await api("/discovery/sources/recommended", { method: "POST" });
      setAddedBoards(true);
      if (task) setGoal(task.goal);
    });
  }

  return <>
    {!embedded && <PageHeader title="AI Agent" description="Plan your job search, check eligibility, and prepare evidence grounded drafts for review." />}
    <div className="agent-layout">
      <div className="stack agent-main">
        <section className="surface panel stack" aria-label="Career goal">
          <form className="stack" onSubmit={create}>
            <Field label="What would you like to work on?"><textarea rows={3} value={goal} onChange={(event) => setGoal(event.target.value)}
              placeholder="Find remote Python developer internships…" required minLength={3} /></Field>
            {goal.trim().length > 500 && <p className="body-6" role="alert">Shorten the goal to 500 characters to create a plan. Your full text is still in the box.</p>}
            <div className="agent-actions"><button className="button primary button-sm" disabled={busy || goal.trim().length < 3 || goal.trim().length > 500 || (external && !consent)}>
              <PaperPlaneTiltIcon size={16} /> {busy ? "Working…" : "Create plan"}</button>
              {!embedded && <label className="agent-method body-6">Planner <select value={method}
                onChange={(event) => { setMethod(event.target.value as Method); setConsent(false); }}>
                <option value="deterministic">Command templates</option>
                {providers.data?.ollama.available && <option value="ollama">Local Ollama</option>}
                {providers.data?.openai_compatible.available && <option value="openai_compatible">OpenAI compatible</option>}
              </select></label>}
            </div>
            {external && <label className="body-6"><input type="checkbox" checked={consent} onChange={(event) => setConsent(event.target.checked)} />
              {" "}Share only this goal with the configured provider to interpret it.</label>}
          </form>
          <div className="agent-actions" aria-label="Suggested commands">
            {(commands.data?.commands ?? []).slice(0, showCommands ? undefined : 3).map((command, index) =>
              <button className="button button-sm" key={command} type="button" onClick={() => setGoal(command)}>
                {index === 0 ? "Find jobs and prepare packages" : command.replace(/\.$/, "")}</button>)}
            {(commands.data?.commands.length ?? 0) > 3 && <button className="button quiet button-sm" onClick={() => setShowCommands(!showCommands)}>
              {showCommands ? "Fewer commands" : "More commands"}</button>}
          </div>
        </section>

        {issue && <Notice error={issue} />}
        {!task ? <section className="surface"><Empty icon={<SparkleIcon size={21} />} title="Start with a career goal"
          text="Choose a suggested command or write your own. You can inspect the steps before authorizing them." /></section> :
          <section className="surface panel stack" aria-label="Current task">
            <div className="panel-heading"><div><p className="body-6 muted">Your goal</p><h2 className="title-2">{task.goal}</h2></div>
              <span className="badge accent" role="status">{historicalEmpty ? labels.no_matches : labels[task.status]}</span></div>
            {task.notice && <p className="body-6">{task.notice}</p>}
            <details open={task.status === "planned" || !embedded}><summary className="title-3">Execution plan</summary>
              {rankingTask && <p className="body-6">Roles {task.intent.roles.join(" or ") || "Any"} · Location {[
                ...task.intent.locations, ...(task.intent.remote ? ["Remote"] : []),
              ].join(" or ") || "Any"} · Experience {task.intent.level === "entry" ? "Entry level" : task.intent.level ?? "Any"} · Up to {task.intent.count} jobs</p>}
              <p className="body-6 muted">Planner {task.provider === "deterministic" ? "Command templates" : task.provider === "ollama" ? "Local Ollama" : "OpenAI compatible"}</p>
              {!!task.intent.prohibited_actions?.length && <p className="body-6">Excluded actions · {task.intent.prohibited_actions
                .map((action) => action.replaceAll("_", " ")).join(", ")}</p>}
              {!!task.intent.job_ids?.length && <p className="body-6">{task.intent.job_ids.length} selected jobs will be checked again before drafting.</p>}
              <p className="body-6 muted">{task.plan.length} steps · Up to {task.budget.timeout_seconds} seconds · Up to {task.budget.max_sources} public boards</p>
              <ol className="agent-steps">{task.plan.map((step) => <li key={step.id}>
                <span className="badge">{step.id}</span><div><p className="title-4">{step.description}</p>
                  <p className="body-6 muted">{effects[step.effect]}{step.needs.length > 0 && " · After " + step.needs.join(", ")}</p></div>
                {latest.has(step.id) && <span className="badge">{labels[latest.get(step.id)!.status]}</span>}
              </li>)}</ol>
            </details>
            {task.status === "planned" && <div className="agent-authorization stack">
              <p className="body-6">Authorize these steps to proceed. Submission and resume approvals require separate review.</p>
              {rankingTask && <p className="body-6">If no exact job qualifies, the agent can show jobs with one different search filter. Those jobs remain separate and receive no drafts.</p>}
              <div className="agent-actions"><button className="button primary button-sm" disabled={busy}
                onClick={() => void control("execute")}>Authorize and run</button></div>
            </div>}
            {(running || canRetry) && <div className="agent-actions">
              {running && <button className="button button-sm" disabled={busy || task.cancel_requested} onClick={() => void control("cancel")}>
                {task.cancel_requested ? "Stopping…" : "Cancel task"}</button>}
              {running && task.intent.workflow === "batch" && <button className="button button-sm" disabled={busy || task.cancel_requested}
                onClick={() => void control("pause")}>Pause batch</button>}
              {canRetry && <button className="button button-sm" disabled={busy} onClick={() => void control("retry")}>Resume unresolved steps</button>}
            </div>}
            {!running && task.result.budget_exhausted && <p className="body-6">The execution budget was reached. Completed steps are saved.</p>}
            {task.events.length > 0 && <details open={!embedded}><summary className="title-3">Search and preparation activity</summary><div className="agent-timeline">
              {task.events.map((event) => <details key={event.id}>
                <summary className="title-4">{task.plan.find((step) => step.id === event.step_id)?.description ?? event.tool}
                  <span className="body-6 muted"> · {labels[event.status]}{event.verified ? " · Verified" : ""} · {event.duration_ms} ms</span></summary>
                <EventOutput event={event} />
              </details>)}</div></details>}
            {!running && task.result.jobs && rankingTask && <div className="stack">
              <h3 className="title-3">Recommendations and draft packages</h3>
              {task.result.scanned !== undefined && <div className="body-6">
                <p>{boardResults.length} of {sourceCount} enabled boards searched · {boardResults.filter((board) => board.status === "success").length} complete · {task.result.discovered} postings seen · {task.result.imported} new</p>
                <p>{task.result.scanned} jobs scanned · {task.result.relevant ?? task.events.find((event) => event.tool === "search_jobs")?.output.jobs?.length ?? 0} matched search filters · {task.result.evaluated} evaluated · {task.result.eligible} eligible · {verification.length} need verification · {near.length} near matches shown · {rejected.length} rejected</p>
                <p>{task.result.resumes} resumes generated · {Object.keys(packages).length} application packages prepared</p>
              </div>}
              {(task.result.discovery_errors ?? []).map((error, index) => <p className="body-6" key={index}>{error}</p>)}
              {!!Object.keys(task.result.exclusions ?? {}).length && <details className="body-6"><summary>Search exclusions by reason</summary>
                <p className="muted">A job can miss more than one filter.</p>
                <ul className="agent-results">{Object.entries(task.result.exclusions ?? {}).map(([reason, count]) => <li key={reason}>{reason} · {count}</li>)}</ul>
              </details>}
              {jobs.length > 0 ? <p className="body-6 muted">{jobs.length} of {task.intent.count} requested jobs passed the recorded eligibility checks.</p>
                : <p className="body-6">{task.intent.verification_only ? "Showing jobs that need eligibility review."
                  : "No exact eligible jobs found. No resumes or packages were prepared."}</p>}
              {sourceCount === 0 && task.plan.some((step) => step.tool === "discover_jobs") && <div className="agent-actions">
                <button className="button button-sm" disabled={busy || addedBoards} onClick={() => void addBoards()}>Add recommended boards</button>
                <TextLink href="/jobs/discover">Manage sources or import a listing</TextLink>
                {addedBoards && <p className="body-6" role="status">Recommended boards added. Create a new plan to run your goal again.</p>}
              </div>}
              {selectable.length > 0 && task.intent.workflow !== "batch" && <div className="agent-actions">
                <button className="button button-sm" onClick={() => selectJobs(selectable.map((job) => job.id))}>Select all eligible</button>
                <button className="button button-sm" onClick={() => selectJobs(selectable.slice(0, 5).map((job) => job.id))}>Select top five</button>
                <button className="button primary button-sm" disabled={busy || !selected.length} onClick={() => void createBatch()}>
                  Plan preparation for {selected.length} selected
                </button>
              </div>}
              {jobs.map((job) => <div className="agent-result" key={job.id}>
                <div>
                  {!packages[job.id] && task.intent.workflow !== "batch" && <label className="agent-actions body-6">
                    <input type="checkbox" checked={selected.includes(job.id)} onChange={(event) => selectJobs(event.target.checked
                      ? [...selected, job.id] : selected.filter((id) => id !== job.id))} />
                    Select {job.title} at {job.company}
                  </label>}
                  <TextLink href={"/jobs/" + job.id}>{job.title} · {job.company}</TextLink>
                  <p className="body-6 muted">{[job.location, job.score == null ? "" : job.score + " match score"].filter(Boolean).join(" · ")}</p>
                  {task.result.issues?.[job.id] && <p className="body-6">{task.result.issues[job.id]}</p>}</div>
                {packages[job.id] && <button className="button button-sm" aria-expanded={preview === packages[job.id]}
                  onClick={() => setPreview(preview === packages[job.id] ? undefined : packages[job.id])}>Review draft package</button>}
              </div>)}
              {verification.length > 0 && !task.intent.verification_only && <details className="body-6"><summary>Jobs needing eligibility verification ({verification.length})</summary>
                <ul className="agent-results">{verification.map((job) => <li key={job.id}>
                  <TextLink href={"/jobs/" + job.id}>{job.title} · {job.company}</TextLink><p>{job.reasons.join(" · ")}</p>
                </li>)}</ul></details>}
              {near.length > 0 && <div className="stack"><h4 className="title-3">Near matches for review</h4>
                <p className="body-6 muted">These need more evidence or a search filter change. HirePilot creates drafts only for exact eligible matches.</p>
                {near.map((job) => <div className="agent-result" key={job.id}><div>
                  <TextLink href={"/jobs/" + job.id}>{job.title} · {job.company}</TextLink>
                  <p className="body-6 muted">{[job.location, ...(job.filter_gaps ?? []), ...job.reasons].filter(Boolean).join(" · ")}</p>
                </div></div>)}
              </div>}
              {rejected.length > 0 && <details className="body-6"><summary>Rejected jobs and mandatory requirements</summary>
                <ul className="agent-results">{rejected.map((job) => <li key={job.id}>
                  <TextLink href={"/jobs/" + job.id}>{job.title} · {job.company}</TextLink><p>{job.reasons.join(" · ")}</p>
                </li>)}</ul></details>}
            </div>}
          </section>}
        {task && preview && <PackagePreview key={preview} taskId={task.id} packageId={preview} />}
      </div>

      <aside className="surface panel stack" aria-label="Task history">
        <div className="agent-actions"><ClockCounterClockwiseIcon size={18} /><h2 className="title-3">Task history</h2></div>
        {history.error && <Notice error={history.error} retry={history.reload} />}
        {history.data?.length === 0 && <p className="body-6 muted">Your first plan will appear here.</p>}
        <ul className="agent-history">
          {history.data?.map((item) => <li key={item.id}><button className="button" disabled={busy}
            aria-current={task?.id === item.id ? "true" : undefined} onClick={() => void open(item.id)}>
            <span className="title-4">{item.goal}</span><span className="body-6 muted">{labels[task?.id === item.id ? task.status : item.status]}</span>
          </button></li>)}
        </ul>
      </aside>
    </div>
  </>;
}
