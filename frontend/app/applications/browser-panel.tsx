"use client";

import { useEffect, useState } from "react";
import { api, errorMessage } from "../lib";
import { Notice, TextLink, useData } from "../ui";

const platforms = { linkedin: "LinkedIn", naukri: "Naukri", indeed: "Indeed", internshala: "Internshala" } as const;
type Status = {
  connection: "closed" | "open" | "error"; mode: "manual" | "sandbox"; url: string | null; platform: keyof typeof platforms | null;
  action: string | null; error: string | null; frame: string | null; busy: boolean; paused: boolean; visible_text: string;
  fields: { key: string; label: string; kind: string; required: boolean; populated: boolean }[];
  events: { id: string; action: string; status: string; result: string }[];
};

export function BrowserPanel({ settings = false }: { settings?: boolean }) {
  const [status, setStatus] = useState<Status>();
  const [busy, setBusy] = useState(false);
  const [issue, setIssue] = useState("");
  const [highlight, setHighlight] = useState(true);
  const links = useData<Record<keyof typeof platforms, string>>(settings ? "/browser/platform-searches" : null);
  useEffect(() => {
    const controller = new AbortController();
    let timer: number;
    async function refresh() {
      try {
        const next = await api<Status>("/browser", { signal: controller.signal });
        if (!controller.signal.aborted) setStatus(next);
      } catch (error) {
        if (!controller.signal.aborted) setIssue(errorMessage(error));
      } finally {
        if (!controller.signal.aborted) timer = window.setTimeout(refresh, 800);
      }
    }
    void refresh();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, []);

  async function send(action: string, options?: { platform?: string; value?: number; use_preferences?: boolean }, control = false) {
    setBusy(true);
    setIssue("");
    try {
      if (control) setStatus(await api<Status>("/browser/control/" + action, { method: "POST" }));
      else {
        await api("/browser/commands", { method: "POST", body: JSON.stringify({ request_id: crypto.randomUUID(), action, highlight, ...options }) });
        setStatus(await api<Status>("/browser"));
      }
    } catch (error) { setIssue(errorMessage(error)); }
    finally { setBusy(false); }
  }

  const waiting = busy || status?.busy;
  const open = status?.connection === "open";
  const sandbox = status?.mode === "sandbox";
  return <section className="surface panel stack mb-4" id={settings ? "browser-platforms" : undefined} aria-label={settings ? "Browser platform connections" : "Chrome session"}>
    <div className="section-bar"><h2 className="heading-6">{settings ? "Browser platform connections" : "Chrome session"}</h2>
      <span className="badge" role="status">{!status ? "Checking" : open ? "Chrome open" : status.connection === "error" ? "Chrome unavailable" : "Chrome closed"}</span></div>
    <div className="actions">
      <button className="button button-sm" disabled={waiting || open || !status} onClick={() => void send("launch")}>Launch Chrome</button>
      <button className="button button-sm" disabled={waiting || !open} onClick={() => void send("restart")}>Restart Chrome</button>
      <button className="button button-sm" disabled={waiting || !open} onClick={() => void send("close")}>Close Chrome</button>
    </div>
    {(issue || status?.error) && <Notice error={issue || status?.error || undefined} />}
    {settings ? <>
      <p className="body-6 muted">Sign in directly in the dedicated Chrome window. Searches open using your saved role and location. Review and import listings yourself.</p>
      <div className="form-grid">{Object.entries(platforms).map(([key, name]) => <article className="vault-document stack" key={key}>
        <h3 className="title-4">{name}</h3>
        <p className="caption-4 muted">Login unverified · Manual discovery</p>
        <div className="actions"><button className="button button-sm" disabled={waiting || !status} onClick={() => void send("platform", { platform: key })}>Open {name}</button>
          <button className="button button-sm" title={links.data?.[key as keyof typeof platforms]} disabled={waiting || !status || !links.data}
            onClick={() => void send("platform", { platform: key, use_preferences: true })}>Search in Chrome</button></div>
      </article>)}</div>
      <div><TextLink href="/jobs/discover#manual-import">Import a reviewed listing</TextLink></div>
    </> : <>
      <p className="body-6 muted">Run the local demonstration with fictional data or open the blank mock form. External platforms are manual.</p>
      <div className="actions">
        <button className="button primary button-sm" disabled={waiting || status?.paused || !status} onClick={() => void send("demo")}>Run local demonstration</button>
        <button className="button button-sm" disabled={waiting || status?.paused || !status} onClick={() => void send("open_mock")}>Open blank mock form</button>
        <button className="button button-sm" disabled={busy || !open || (!status?.busy && !status?.paused)}
          onClick={() => void send(status?.paused ? "resume" : "pause", undefined, true)}>{status?.paused ? "Resume" : "Pause"}</button>
        <button className="button button-sm" disabled={busy || !open} onClick={() => void send("stop", undefined, true)}>Stop for manual takeover</button>
      </div>
      <label className="studio-check body-6"><input type="checkbox" checked={highlight} onChange={(event) => setHighlight(event.target.checked)} /> Show action pointer and highlight targets</label>
      {status?.action && <p className="body-6" role="status">{status.paused ? "Paused" : "Current action"} · {status.action.replaceAll("_", " ")}</p>}
      {status?.url && <p className="caption-4 muted wrap">{sandbox ? "Current page" : "Platform opened"} · {status.url}</p>}
      {sandbox && <div className="actions">
        <button className="button button-sm" disabled={waiting || status?.paused} onClick={() => void send("inspect")}>Inspect form</button>
        <button className="button button-sm" disabled={waiting || status?.paused} onClick={() => void send("scroll", { value: 560 })}>Scroll down</button>
        <button className="button button-sm" disabled={waiting || status?.paused} onClick={() => void send("scroll", { value: -560 })}>Scroll up</button>
      </div>}
      {status?.frame && <figure className="stack">
        {/* The private preview rotates after each local browser action. */}
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src={"/api/browser/preview/" + status.frame} alt="Latest screenshot of the local Chrome form" className="max-h-96 w-auto self-start" />
        <figcaption className="caption-4 muted">Captured from the dedicated Chrome window</figcaption>
      </figure>}
      {!!status?.fields.length && <details><summary className="title-4">Detected fields ({status.fields.length})</summary>
        <ul className="body-6">{status.fields.map((field) => <li key={field.key}>{field.label} · {field.required ? "Required" : "Optional"} · {field.populated ? "Populated" : "Empty"}</li>)}</ul>
      </details>}
      {!!status?.events.length && <details open><summary className="title-4">Recent browser activity</summary>
        <ul className="body-6">{status.events.slice(0, 12).map((event) => <li key={event.id}>{event.action.replaceAll("_", " ")} · {event.status} · {event.result}</li>)}</ul>
      </details>}
    </>}
  </section>;
}
