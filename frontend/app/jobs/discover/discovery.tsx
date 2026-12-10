"use client";

import { type FormEvent, useState } from "react";
import Link from "next/link";
import { ArrowClockwiseIcon, CloudArrowDownIcon, PlusIcon, TrashIcon } from "@phosphor-icons/react";
import { api, errorMessage } from "../../lib";
import { Field, formData, Notice, PageHeader, useData } from "../../ui";
import { GmailAlerts, LeadSearch, platforms, type Lead, type Platform } from "./lead-search";

export const providers = { greenhouse: "Greenhouse", lever: "Lever", ashby: "Ashby", smartrecruiters: "SmartRecruiters",
  manual: "Manual", csv: "CSV", json: "JSON" } as const;
export const levels = { internship: "Internship", entry: "Entry level", mid: "Mid level", senior: "Senior" } as const;

type Board = { company: string; provider: "greenhouse" | "lever" | "ashby" | "smartrecruiters"; board: string };
type DirectoryBoard = Board & { coverage: string; recommended: boolean };
type Source = Board & { id: number; enabled: boolean; last_success: string | null; last_error: string | null };
type Schedule = { enabled: boolean; interval_minutes: number; next_run: string | null };
export type DiscoveryReport = {
  id: number | null; trigger: string; finished_at: string | null;
  new: number; updated: number; previous: number; unavailable: number; errors: string[];
  sources: { id: number; company: string; status: string; error: string | null; new: number; updated: number; previous: number; unavailable: number }[];
};
export type Overview = { total_jobs: number; new_jobs: number; last_discovery: string | null; activity: DiscoveryReport[] };

export function discoveryTime(value: string) {
  return new Date(value).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

export function reportText(report: DiscoveryReport) {
  return report.id === null ? "No enabled job sources. Add or enable a board to refresh."
    : report.new + " new · " + report.updated + " updated · " + report.previous + " unchanged · " + report.unavailable + " potentially unavailable";
}

type Progress = { done: number; total: number; company: string; found: number };

export async function runDiscovery<T>(id?: number, connectionTest = false, progress?: (value: Progress) => void) {
  const query = new URLSearchParams();
  if (id) query.set("source_id", String(id));
  if (connectionTest) query.set("connection_test", "true");
  const { task_id } = await api<{ task_id: string }>("/discovery/tasks" + (query.size ? "?" + query : ""), { method: "POST" });
  for (let attempt = 0; attempt < 600; attempt++) {
    const task = await api<{ status: "running"; progress?: Progress } | { status: "failed"; error: string } | { status: "completed"; result: T }>(
      "/discovery/tasks/" + task_id,
    );
    if (task.status === "completed") return task.result;
    if (task.status === "failed") throw new Error(task.error);
    if (task.progress) progress?.(task.progress);
    await new Promise((resolve) => setTimeout(resolve, 1000));
  }
  throw new Error("Discovery is still running. Check the Job Sources page for its results.");
}

export function DiscoveryFeedback({ report }: { report: DiscoveryReport }) {
  return <section className="surface panel stack" aria-label="Discovery results">
    <h2 className="heading-6">Discovery results</h2>
    <p className="body-6" role="status">{reportText(report)}</p>
    {!!report.errors.length && <div className="body-6" role="alert">
      <p className="title-4">{report.sources.some((source) => source.status === "success") || report.new + report.updated + report.previous
        ? "Completed with some issues" : "Discovery could not complete"}</p>
      <ul className="studio-report-list">{report.errors.map((item, index) => <li className="wrap" key={index}>{item}</li>)}</ul>
    </div>}
  </section>;
}

function ImportPanel({ onImport, busy, lead, gmail }: { onImport: (target: string, data: unknown) => Promise<void>;
  busy: boolean; lead?: Lead; gmail?: { id: string; platform?: Platform } }) {
  const [mode, setMode] = useState("manual");
  const [content, setContent] = useState("");
  const [fileIssue, setFileIssue] = useState("");
  const [reading, setReading] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const value = formData(event.currentTarget);
    if (mode === "manual") {
      const platform = value("platform") as Platform;
      const provider = platforms[platform] ?? (gmail ? "Gmail job alert" : lead && ({ brave: "Brave Search", jooble: "Jooble", adzuna: "Adzuna" }[lead.provider] ?? "Search"));
      const publication = value("published_at");
      await onImport("/import/manual", { title: value("title"), company: value("company"),
        application_url: value("url") || null, description: value("description"), location: value("location"),
        ...(publication ? { published_at: new Date(publication).toISOString() } : {}),
        ...(provider ? { source: provider + (gmail && platform ? " · Gmail alert" : " · reviewed manual import") } : {}) });
    } else {
      await onImport("/import/bulk", { format: mode, content });
    }
  }

  return <section className="surface panel stack" id="manual-import">
    <h2 className="heading-6">Import jobs</h2>
    <p className="body-6 muted">Paste a job URL and full description from LinkedIn, Naukri, Internshala, Indeed or an employer site. CSV and JSON exports also work.</p>
    {lead && <p className="body-6 muted">Lead discovered {discoveryTime(lead.found_at)}. Enter the employer’s official link and full description before saving.</p>}
    {gmail && <p className="body-6 muted">Import from Gmail alert. Enter the employer’s official link and full description before saving.</p>}
    <Field label="Import format"><select value={mode} onChange={(event) => { setMode(event.target.value); setContent(""); setFileIssue(""); }}>
      <option value="manual">Job URL and description</option><option value="csv">CSV</option><option value="json">JSON</option>
    </select></Field>
    <form onSubmit={submit} className="stack" key={mode}>
      {mode === "manual" ? <div className="form-grid">
        <Field label="Job title"><input name="title" maxLength={160} defaultValue={lead?.title} required /></Field>
        <Field label="Company"><input name="company" maxLength={200} defaultValue={lead?.company} required /></Field>
        <Field label="Official application URL"><input name="url" maxLength={2083} type="url"
          defaultValue={lead?.official_board ? lead.url : undefined} required={!!(lead || gmail)} /></Field>
        <Field label="Platform"><select name="platform" defaultValue={gmail?.platform ?? ""}>
          <option value="">Detect from the application URL</option>
          {Object.entries(platforms).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
        </select></Field>
        <Field label="Location"><input name="location" maxLength={160} /></Field>
        <Field label="Publication date and time (if listed)"><input name="published_at" type="datetime-local" /></Field>
        <Field label="Job description" wide><textarea name="description" maxLength={40000} rows={6} required /></Field>
      </div> : <>
        <p className="body-6 muted">Include title, company and description. Use application_url, location, work_mode, required_skills and preferred_skills for additional fields.</p>
        <Field label="Choose import file"><input type="file" accept={mode === "csv" ? ".csv,text/csv" : ".json,application/json"}
          disabled={reading} onChange={async (event) => {
            const file = event.currentTarget.files?.[0];
            setFileIssue("");
            if (!file) return;
            if (file.size > 1_000_000) { setFileIssue("Choose a file up to 1 MB."); return; }
            setReading(true);
            try { setContent(await file.text()); } catch { setFileIssue("The file could not be read."); }
            finally { setReading(false); }
          }} /></Field>
        {fileIssue && <Notice error={fileIssue} />}
        <Field label={mode === "csv" ? "CSV records" : "JSON records"}><textarea value={content} rows={8}
          maxLength={1000000} onChange={(event) => setContent(event.target.value)} required /></Field>
      </>}
      <div><button className="button primary button-sm" disabled={busy || reading}><CloudArrowDownIcon size={17} /> Import jobs</button></div>
    </form>
  </section>;
}

export default function DiscoveryPage() {
  const sources = useData<Source[]>("/discovery/sources");
  const directory = useData<DirectoryBoard[]>("/discovery/directory");
  const schedule = useData<Schedule>("/discovery/schedule");
  const [report, setReport] = useState<DiscoveryReport>();
  const [busy, setBusy] = useState("");
  const [issue, setIssue] = useState("");
  const [note, setNote] = useState("");
  const [lead, setLead] = useState<Lead>();
  const [gmail, setGmail] = useState<{ id: string; platform?: Platform }>();

  async function run(label: string, action: () => Promise<void>) {
    setBusy(label);
    setIssue("");
    setNote("");
    setReport(undefined);
    try { await action(); } catch (error) { setIssue(errorMessage(error)); } finally { setBusy(""); }
  }
  const json = (method: string, data: unknown) => ({ method, body: JSON.stringify(data) });

  async function add(board: Board) {
    await run("Adding source…", async () => {
      const { company, provider, board: identifier } = board;
      await api("/discovery/sources", json("POST", { company, provider, board: identifier }));
      sources.reload();
      setNote(board.company + " added. Refresh to fetch vacancies.");
    });
  }

  async function addRecommended() {
    await run("Adding recommended boards…", async () => {
      const result = await api<{ added: number }>("/discovery/sources/recommended", { method: "POST" });
      sources.reload();
      setNote(result.added ? result.added + " recommended boards added. Refresh sources or run an agent plan."
        : "Recommended boards already added. Existing disabled boards stay disabled.");
    });
  }

  async function refresh(id?: number) {
    await run("Refreshing job sources…", async () => {
      setReport(await runDiscovery<DiscoveryReport>(id, false, ({ done, total, company, found }) => {
        setBusy(`Refreshing ${company} · ${done} of ${total} sources complete · ${found} jobs seen`);
      }));
      sources.reload();
    });
  }

  return <>
    <Link className="back-link button-sm" href="/jobs">← Back to Jobs</Link>
    <PageHeader title="Discover Jobs" description="Connect public company job boards or import a set of listings."
      action={<button className="button primary button-sm" disabled={!!busy || !sources.data?.some((source) => source.enabled)}
        onClick={() => refresh()}><ArrowClockwiseIcon size={18} /> Refresh Sources</button>} />
    <div className="stack">
      {busy && <p className="body-6 muted" role="status">{busy}</p>}
      {issue && <Notice error={issue} />}
      {note && <p className="body-6 success" role="status">{note}</p>}
      {report && <DiscoveryFeedback report={report} />}
      <div className="detail-grid">
        <section className="surface panel stack">
          <div className="section-bar"><h2 className="heading-6">Job Sources</h2>
            {sources.data && <span className="caption-4 muted">{sources.data.filter((source) => source.enabled).length} enabled</span>}</div>
          <form className="stack" onSubmit={(event) => {
            event.preventDefault();
            const value = formData(event.currentTarget);
            add({ provider: value("provider") as Board["provider"], board: value("board"), company: value("company") });
          }}>
            <div className="form-grid">
              <Field label="Provider"><select name="provider"><option value="greenhouse">Greenhouse</option><option value="lever">Lever</option><option value="ashby">Ashby</option><option value="smartrecruiters">SmartRecruiters</option></select></Field>
              <Field label="Company name"><input name="company" maxLength={200} required /></Field>
              <Field label="Board identifier or URL" wide><input name="board" maxLength={512} required /></Field>
            </div>
            <div><button className="button button-sm" disabled={!!busy}><PlusIcon size={16} /> Add source</button></div>
          </form>
          {!sources.data ? <Notice error={sources.error} retry={sources.reload} /> : !sources.data.length
            ? <p className="body-6 muted">Add a company board or choose a verified starter board.</p>
            : <ul className="vault-documents">{sources.data.map((source) => <li className="vault-document" key={source.id}>
              <div className="section-bar"><p className="title-3 wrap">{source.company}</p>
                <span className={"badge " + (source.enabled ? "positive" : "")}>{source.enabled ? "Enabled" : "Disabled"}</span></div>
              <p className="caption-4 muted wrap">{providers[source.provider]} · {source.board}</p>
              <p className="caption-4 muted">{source.last_success ? "Last successful refresh " + discoveryTime(source.last_success) : "Awaiting a successful refresh"}</p>
              {source.last_error && <p className="caption-4 danger wrap">{source.last_error}</p>}
              <div className="actions">
                <button className="button button-sm" disabled={!!busy} onClick={() => run("Testing connection…", async () => {
                  const result = await runDiscovery<{ jobs: number; skipped: number; complete: boolean }>(source.id, true);
                  setNote(source.company + " responded with " + result.jobs + " readable vacancies" + (result.complete ? "." : " in a partial response."));
                })}>Test connection</button>
                <button className="button button-sm" disabled={!!busy} onClick={() => refresh(source.id)}>Fetch jobs</button>
                <button className="button button-sm" disabled={!!busy} onClick={() => run("Updating source…", async () => {
                  await api("/discovery/sources/" + source.id, json("PATCH", { enabled: !source.enabled }));
                  sources.reload();
                })}>{source.enabled ? "Disable" : "Enable"}</button>
                <button className="button button-sm danger" disabled={!!busy} onClick={() => {
                  if (window.confirm("Remove this source from future refreshes? Existing jobs and application history will be kept.")) {
                    run("Removing source…", async () => {
                      await api("/discovery/sources/" + source.id, { method: "DELETE" });
                      sources.reload();
                    });
                  }
                }}><TrashIcon size={16} /> Remove</button>
              </div>
            </li>)}</ul>}
        </section>
        <div className="stack">
          <section className="surface panel stack">
            <h2 className="heading-6">Verified starter boards</h2>
            <p className="body-6 muted">These feeds cover individual employers. Openings change, and remote listings can restrict where you work.</p>
            <div><button className="button primary button-sm" disabled={!!busy} onClick={() => void addRecommended()}>
              Add recommended boards
            </button></div>
            {!directory.data ? <Notice error={directory.error} retry={directory.reload} /> : <ul className="vault-documents">{directory.data.map((item) =>
              <li className="vault-document" key={item.provider + item.board}>
                <div className="section-bar"><div><p className="title-4">{item.company}</p>
                  <p className="caption-4 muted">{providers[item.provider]} · {item.coverage}</p></div>
                  <button className="button button-sm" disabled={!!busy || sources.data?.some((source) =>
                    source.provider === item.provider && source.board === item.board)}
                    onClick={() => add(item)}>Add {item.company}</button>
                </div>
              </li>)}</ul>}
          </section>
          <section className="surface panel stack">
            <h2 className="heading-6">Scheduled discovery</h2>
            <p className="body-6 muted">Refresh enabled boards while HirePilot is running.</p>
            {!schedule.data ? <Notice error={schedule.error} retry={schedule.reload} /> : <form className="stack"
              onSubmit={(event) => {
                event.preventDefault();
                const value = formData(event.currentTarget);
                run("Saving schedule…", async () => {
                  await api("/discovery/schedule", json("PUT", { enabled: value("enabled") === "on", interval_minutes: Number(value("interval")) }));
                  schedule.reload();
                  setNote("Discovery schedule saved.");
                });
              }}>
              <label className="studio-check body-6"><input name="enabled" type="checkbox" defaultChecked={schedule.data.enabled} /> Enable automatic refresh</label>
              <Field label="Refresh interval in minutes"><input name="interval" defaultValue={schedule.data.interval_minutes}
                type="number" min={15} max={1440} required /></Field>
              {schedule.data.next_run && <p className="caption-4 muted">Next run {discoveryTime(schedule.data.next_run)}</p>}
              <div><button className="button button-sm" disabled={!!busy}>Save schedule</button></div>
            </form>}
          </section>
        </div>
      </div>
      <LeadSearch onPick={(value) => {
        setGmail(undefined);
        setLead(value);
        requestAnimationFrame(() => document.getElementById("manual-import")?.scrollIntoView({ block: "start" }));
      }} />
      <GmailAlerts onImport={(alert) => {
        setLead(undefined);
        setGmail({ id: alert.id, platform: alert.platform });
        requestAnimationFrame(() => document.getElementById("manual-import")?.scrollIntoView({ block: "start" }));
      }} />
      <ImportPanel key={gmail?.id ?? lead?.url ?? "manual"} lead={lead} gmail={gmail} busy={!!busy} onImport={async (path, payload) => {
        await run("Importing jobs…", async () => { setReport(await api<DiscoveryReport>("/discovery" + path, json("POST", payload))); });
      }} />
    </div>
  </>;
}
