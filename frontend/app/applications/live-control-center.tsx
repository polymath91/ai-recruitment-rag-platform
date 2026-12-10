"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api, errorMessage } from "../lib";
import { Notice, TextLink } from "../ui";
import { IntegratedApplication, type ATSFieldStatus, type ATSFilledField, type ATSMissingField, type ATSResumeStatus, type QueueRow, stages } from "./integrated-application";

type ActionEvent = { id: string; job_id: number | null; action: string; status: string; result: string; at: string };
type QueueEntry = QueueRow & {
  platform: string; ats_supported?: boolean; ats_platform?: string | null;
  eligibility: string; resume_status: string | null; missing: Record<string, string>;
  question_unanswered: boolean; intervention: string | null; timeline: ActionEvent[];
};
type Chrome = {
  connection: "closed" | "open" | "error"; mode: "manual" | "sandbox" | "ats"; job_id: number | null;
  url: string | null; title: string | null; frame: string | null; action: string | null; error: string | null;
  busy: boolean; paused: boolean; takeover: boolean; manual_ready: boolean;
  intervention: string | null; step?: string | null; review_status?: string | null;
  resume_status?: ATSResumeStatus | null; fields?: ATSFieldStatus[]; filled?: ATSFilledField[]; missing?: ATSMissingField[];
  last_success: ActionEvent | null; events: ActionEvent[];
};
const queuePath = "/application-queue";

export function LiveControlCenter({ onUpdate }: { onUpdate: () => void }) {
  const [rows, setRows] = useState<QueueEntry[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [selectedId, setSelected] = useState<number>();
  const [chrome, setChrome] = useState<Chrome>();
  const [offline, setOffline] = useState(false);
  const [issue, setIssue] = useState("");
  const [command, setCommand] = useState("");
  const [dirty, setDirty] = useState(false);
  const [notice, setNotice] = useState("");
  const [updated, setUpdated] = useState(0);
  const previousSubmissions = useRef<string | null>(null);
  const refresh = useCallback(async (signal?: AbortSignal) => {
    const next = await api<QueueEntry[]>(queuePath, { signal });
    if (!signal?.aborted) { setRows(next); setLoaded(true); }
  }, []);

  useEffect(() => {
    const stop = new AbortController();
    let timer: number;
    async function tick() {
      try {
        if (!document.hidden) await refresh(stop.signal);
      } catch (error) {
        if (!stop.signal.aborted) setIssue(errorMessage(error));
      } finally {
        if (!stop.signal.aborted) timer = window.setTimeout(tick, 2000);
      }
    }
    void tick();
    return () => { stop.abort(); window.clearTimeout(timer); };
  }, [refresh]);

  const submissions = rows.filter((row) => row.stage === "submitted").map((row) => row.id).sort().join(",");
  useEffect(() => {
    if (!loaded) return;
    if (previousSubmissions.current !== null && previousSubmissions.current !== submissions) onUpdate();
    previousSubmissions.current = submissions;
  }, [loaded, onUpdate, submissions]);

  useEffect(() => {
    const stop = new AbortController();
    let timer: number;
    async function tick() {
      let interval = 1600;
      try {
        if (!document.hidden) {
          const next = await api<Chrome>("/browser?live=true", { signal: AbortSignal.any([stop.signal, AbortSignal.timeout(3000)]) });
          if (stop.signal.aborted) return;
          setChrome(next); setOffline(false);
          if (next.connection === "open" || next.busy) interval = 550;
        }
      } catch {
        if (!stop.signal.aborted) setOffline(true);
      } finally {
        if (!stop.signal.aborted) timer = window.setTimeout(tick, interval);
      }
    }
    void tick();
    return () => { stop.abort(); window.clearTimeout(timer); };
  }, []);

  const running = rows.find((row) => ["browser_active", "preparing_resume"].includes(row.stage));
  const active = rows.find((row) => row.id === chrome?.job_id);
  const selected = rows.find((row) => row.id === selectedId) ?? running ?? rows.find((row) => row.stage !== "submitted") ?? rows[0];
  const demonstration = chrome?.mode === "sandbox" && chrome.job_id === null;
  const eventJob = demonstration ? undefined : active ?? selected;
  const liveEvents = chrome?.events.filter((entry) => entry.job_id === (eventJob?.id ?? null)) ?? [];
  const events = [...new Map([...(eventJob?.timeline ?? []), ...liveEvents]
    .map((entry) => [entry.id, entry])).values()].sort((a, b) => Date.parse(b.at) - Date.parse(a.at)).slice(0, 24);
  const open = !offline && chrome?.connection === "open";

  async function act(name: string) {
    setCommand(name); setIssue(""); setNotice("");
    try {
      if (name === "start" && selected) {
        const path = queuePath + "/" + selected.id;
        const review = await api<{ revision: string; mock_enabled: boolean; ats_supported?: boolean; resume: { status: string } | null }>(path);
        if (!review.resume || ["rejected", "skipped"].includes(review.resume.status) || selected.stage === "skipped") {
          await api(path + "/prepare", { method: "POST" });
          setNotice("Review the mapped information and approve the tailored resume before opening Chrome.");
        } else if (review.resume.status !== "approved") {
          setNotice("Approve the tailored resume and review missing information before opening Chrome.");
        } else {
          const mode = review.mock_enabled ? "mock" : review.ats_supported ? "apply" : "manual";
          await api(path + "/open/" + mode, { method: "POST", body: JSON.stringify({ revision: review.revision, confirmed: true }) });
        }
        setUpdated((value) => value + 1);
      } else if (name === "apply" && selected) {
        const path = queuePath + "/" + selected.id;
        const review = await api<{ revision: string; ats_supported?: boolean; resume: { status: string } | null }>(path);
        if (!review.resume || review.resume.status !== "approved") {
          setNotice("Approve the tailored resume before clicking Apply with HirePilot.");
        } else if (!review.ats_supported) {
          setNotice("This employer portal uses manual review. Opening official page in Chrome.");
          await api(path + "/open/manual", { method: "POST", body: JSON.stringify({ revision: review.revision, confirmed: true }) });
        } else {
          await api(path + "/open/apply", { method: "POST", body: JSON.stringify({ revision: review.revision, confirmed: true }) });
        }
        setUpdated((value) => value + 1);
      } else if (name === "skip" && selected) {
        const path = queuePath + "/" + selected.id;
        const review = await api<{ revision: string }>(path);
        await api(path + "/reject", { method: "POST", body: JSON.stringify({ revision: review.revision, confirmed: true }) });
        setDirty(false);
      } else if (name === "stop" && running?.stage === "preparing_resume") {
        await api(queuePath + "/" + running.id + "/stop", { method: "POST" });
      } else if (name === "launch") {
        await api("/browser/commands", { method: "POST", body: JSON.stringify({ request_id: crypto.randomUUID(), action: "launch" }) });
      } else if (name === "demo") {
        await api("/browser/commands", { method: "POST", body: JSON.stringify({ request_id: crypto.randomUUID(), action: "demo", highlight: true }) });
      } else {
        setChrome(await api<Chrome>("/browser/control/" + name, { method: "POST" }));
      }
      await refresh();
    } catch (error) { setIssue(errorMessage(error)); }
    finally { setCommand((value) => value === name ? "" : value); }
  }

  async function arrange(row: QueueEntry, operation: "up" | "down" | "remove") {
    setIssue("");
    try {
      const path = queuePath + "/" + row.id;
      await (operation === "remove" ? api(path, { method: "DELETE" }) :
        api(path + "/move", { method: "POST", body: JSON.stringify({ direction: operation }) }));
      if (operation === "remove" && selected?.id === row.id) {
        setSelected(undefined); setDirty(false);
      }
      await refresh();
    } catch (error) { setIssue(errorMessage(error)); }
  }

  const mutable = rows.filter((row) => row.stage !== "submitted");
  return <>
    <section className="surface panel stack mb-4" id="live-control" aria-label="Live browser control">
      <div className="section-bar"><h2 className="heading-6">Live browser control</h2>
        <span className="badge" role="status">{offline ? "Backend disconnected" : !chrome ? "Checking Chrome"
          : open ? "Chrome connected" : chrome.connection === "error" ? "Chrome unavailable" : "Chrome closed"}</span></div>
      {issue && <Notice error={issue} />}
      {chrome?.error && !offline && <Notice error={chrome.error} />}
      {notice && <p className="body-6" role="status">{notice}</p>}
      {selected && <p className="body-6">Selected · {selected.title} · {selected.company}</p>}
      {active && <p className="body-6">Chrome session · {active.title} · {active.company}</p>}
      <div className="actions">
        <button className="button primary button-sm" disabled={!!command || !!running || !!chrome?.busy || !!chrome?.paused || dirty || offline
          || !selected || selected.stage === "submitted"} onClick={() => void act("start")}>
          {selected?.stage === "failed" ? "Retry selected application" : "Start selected application"}</button>
        {selected?.ats_supported && selected.resume_status === "approved" && selected.stage !== "submitted" && <button
          className="button primary button-sm" disabled={!!command || !!running || !!chrome?.busy || !!chrome?.paused || dirty || offline}
          onClick={() => void act("apply")}>Apply with HirePilot</button>}
        <button className="button button-sm" disabled={offline || !open || !chrome?.busy || chrome.paused} onClick={() => void act("pause")}>Pause</button>
        <button className="button button-sm" disabled={offline || !open || !chrome?.paused || (chrome.takeover && !chrome.manual_ready)}
          onClick={() => void act("resume")}>Resume</button>
        <button className="button button-sm" disabled={offline || (!chrome?.busy && !chrome?.paused && running?.stage !== "preparing_resume")}
          onClick={() => void act("stop")}>Stop</button>
        <button className="button button-sm" disabled={offline || !selected || selected.stage === "submitted" || dirty}
          onClick={() => { if (window.confirm("Skip this application and keep its history?")) void act("skip"); }}>Skip selected job</button>
        <button className="button button-sm" disabled={offline || (!open && !!chrome?.busy)} onClick={() => void act(open ? "focus" : "launch")}>Open Chrome window</button>
        <button className="button button-sm" disabled={!open || chrome?.takeover || (command === "start" && !chrome?.busy)}
          onClick={() => void act("takeover")}>Take manual control</button>
      </div>
      {dirty && <p className="body-6 muted">Save your review edits before starting Chrome.</p>}
      {chrome?.paused && !offline && <p className="body-6" role="status">{chrome.takeover
        ? chrome.manual_ready ? "Manual control is ready. Switch to the dedicated Chrome window." : "Waiting for the current action to yield before manual control."
        : "Automation is pausing at the next safe action boundary."}</p>}
      {selected?.intervention && <p className="body-6" role="status">{selected.intervention}</p>}
      {!offline && chrome?.intervention && <p className="body-6" role="status">{chrome.intervention}</p>}
      {!offline && chrome?.step && <p className="body-6">Execution step · {chrome.step}</p>}
      {!offline && chrome?.action && <p className="body-6">Current action · {chrome.action.replaceAll("_", " ")}</p>}
      {!offline && chrome?.last_success && <p className="body-6">Last verified · {chrome.last_success.action} · {chrome.last_success.result}</p>}
      {!offline && open && chrome?.url && <div className="caption-4 muted wrap">{chrome.title && <p>{chrome.title}</p>}<p>{chrome.url}</p></div>}
      {!offline && chrome?.frame && (chrome.mode === "sandbox" || chrome.mode === "ats") ? <figure className="stack">
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src={"/api/browser/preview/" + chrome.frame} alt="Live screenshot from the dedicated Chrome window" className="max-h-96 max-w-full w-auto self-start" />
      </figure> : <p className="body-6 muted">{open && chrome?.url
        ? "Use the dedicated Chrome window to view external pages and complete sign-in or challenges."
        : "A verified application form will appear here when Chrome opens it."}</p>}
      {!offline && chrome?.mode === "ats" && <div className="stack">
        {chrome.review_status && <p className="body-6"><strong>Final review status:</strong>{" "}
          {chrome.review_status === "flagged_for_review" ? "Stopped before submission — flagged items need review in Chrome"
            : chrome.review_status === "ready_for_manual_submit" ? "Stopped before submission — ready for manual submit in Chrome"
            : chrome.review_status}</p>}
        {chrome.resume_status && <p className="body-6"><strong>Resume upload:</strong>{" "}
          {chrome.resume_status.uploaded ? `Attached ${chrome.resume_status.filename} (${chrome.resume_status.size} bytes)` : "Pending"}</p>}
        {!!chrome.filled?.length && <details open><summary className="title-4">Successfully filled fields ({chrome.filled.length})</summary>
          <ul className="body-6">{chrome.filled.map((entry) => <li key={entry.key + ":" + entry.label}>{entry.label} · {entry.value}</li>)}</ul>
        </details>}
        {!!chrome.missing?.length && <details open><summary className="title-4">Missing / flagged information ({chrome.missing.length})</summary>
          <ul className="body-6">{chrome.missing.map((entry, idx) => <li key={idx}>{entry.label}{entry.required ? " (required)" : ""} · {entry.reason}</li>)}</ul>
        </details>}
        {!!chrome.fields?.length && <details><summary className="title-4">Detected form fields ({chrome.fields.length})</summary>
          <ul className="body-6">{chrome.fields.map((entry, idx) => <li key={idx}>{entry.label} ({entry.type}{entry.required ? ", required" : ""}) · {entry.status}</li>)}</ul>
        </details>}
      </div>}
      <details><summary className="caption-4">Practice with a local form</summary>
        <button type="button" className="button button-sm" disabled={!!command || !!running || !!chrome?.busy || !!chrome?.paused || offline}
          onClick={() => void act("demo")}>Run local browser demo</button></details>
      {!!events.length && <details open><summary className="title-4">Action timeline{eventJob ? " · " + eventJob.company : ""}</summary>
        <ol className="stack body-6">{events.map((entry) => <li key={entry.id}>
          <time className="caption-4 muted" dateTime={entry.at}>{new Date(entry.at).toLocaleTimeString()}</time>{" · "}
          <strong>{entry.action.replaceAll("_", " ")}</strong> · {entry.result}
        </li>)}</ol>
      </details>}
    </section>
    <section className="surface panel stack mb-4" aria-label="Application preparation queue">
      <h2 className="heading-6">Application queue</h2>
      {!loaded && !issue && <Notice />}
      {loaded && !rows.length && <p className="body-6 muted">Select eligible roles in Find Jobs to add them here.</p>}
      {rows.length > 0 && <ul className="stack">{rows.map((row) => <li className="vault-document stack" key={row.id}>
        <div className="section-bar">
          <div>
            <label className="studio-check title-4"><input type="radio" name="live-queue" checked={selected?.id === row.id}
              onChange={() => {
                if (dirty && !window.confirm("Discard unsaved review edits?")) return;
                setSelected(row.id); setDirty(false); setNotice("");
              }} />{row.title} · {row.company}</label>
            <p className="caption-4 muted">{row.platform} · {row.eligibility === "met" ? "Eligibility recorded" : row.eligibility}
              {" · "}{row.resume_status ? "Resume " + row.resume_status : "Resume pending"}</p>
          </div>
          <span className="badge">{stages[row.stage]}</span>
        </div>
        {row.error && <p className="body-6" role="status">{row.error}</p>}
        {row.stage !== "submitted" && (row.question_unanswered || Object.keys(row.missing).length > 0) && <details>
          <summary className="caption-4">Information to review</summary>
          <ul className="body-6">{Object.entries(row.missing).map(([field, message]) =>
            <li key={field}>{field.replaceAll("_", " ")} · {message}</li>)}
            {row.question_unanswered && <li>Screening answer needs your input.</li>}</ul>
        </details>}
        <div className="actions">
          <TextLink href={`/applications/${row.id}/package#integrated-application`}>Open package</TextLink>
          {row.stage !== "submitted" && <>
            <button className="button button-sm" disabled={row === mutable[0] || !!running || dirty} onClick={() => void arrange(row, "up")}>Move up</button>
            <button className="button button-sm" disabled={row === mutable.at(-1) || !!running || dirty} onClick={() => void arrange(row, "down")}>Move down</button>
            <button className="button button-sm" disabled={row === running || dirty} onClick={() => void arrange(row, "remove")}>Remove from queue</button>
          </>}
        </div>
      </li>)}</ul>}
    </section>
    {selected && <div className="mb-4"><IntegratedApplication key={selected.id + ":" + selected.stage + ":" + updated} job={String(selected.id)}
      embedded onDirty={setDirty} onUpdate={() => { void refresh().catch((error) => setIssue(errorMessage(error))); onUpdate(); }} /></div>}
  </>;
}
