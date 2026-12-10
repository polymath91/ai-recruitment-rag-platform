"use client";

import { useState } from "react";
import { api, errorMessage } from "../lib";
import { Notice, PageHeader, useData } from "../ui";
import { methods, type Method, type Providers } from "../resume-studio/studio";
import { GmailSettings } from "../applications/contact-settings";
import { DiscoverySettings } from "./discovery-settings";
import { BrowserPanel } from "../applications/browser-panel";

export default function Settings() {
  const { data, error, reload } = useData<Providers>("/resume/providers");
  type NetworkProvider = Exclude<Method, "deterministic">;
  type Health = { status: string; message: string; models: string[] };
  const [checks, setChecks] = useState<Partial<Record<NetworkProvider, Health>>>({});
  const [busy, setBusy] = useState(false);
  const [allowExternal, setAllowExternal] = useState(false);
  const [selected, setSelected] = useState("");
  const [issue, setIssue] = useState("");
  const [notice, setNotice] = useState("");

  async function check(provider: NetworkProvider) {
    setBusy(true);
    setIssue("");
    try {
      const health = await api<Health>("/resume/providers/check", { method: "POST",
        body: JSON.stringify({ provider, authorize_external: allowExternal }) });
      setChecks((current) => ({ ...current, [provider]: health }));
      if (provider === "ollama") setSelected(health.models.includes(data?.ollama.model ?? "")
        ? data!.ollama.model! : (health.models[0] ?? ""));
    } catch (failure) { setIssue(errorMessage(failure)); } finally { setBusy(false); }
  }

  async function chooseModel() {
    setBusy(true);
    setIssue("");
    try {
      await api("/resume/providers/ollama/model", { method: "PUT", body: JSON.stringify({ model: selected }) });
      setNotice(selected + " selected for the running backend.");
      reload();
    } catch (failure) { setIssue(errorMessage(failure)); } finally { setBusy(false); }
  }

  return <>
    <PageHeader title="Settings" description="Configure local job discovery, Resume Studio and Gmail." />
    <BrowserPanel settings />
    <DiscoverySettings />
    <section className="surface panel stack">
      <h2 className="heading-6">Resume generation providers</h2>
      {data ? <ul className="stack">
        {Object.entries(data).map(([name, status]) => <li key={name} className="section-bar">
          <span className="title-4">{methods[name as Method]}{status.model && " · " + status.model}</span>
          <span className={"badge " + (status.available ? "positive" : "")}>{status.available ? "Configured" : "Needs configuration"}</span>
        </li>)}
      </ul> : <Notice error={error} retry={reload} />}
      <p className="body-6 muted">Choose a provider in Resume Studio. Deterministic tailoring works without a model or API credential.</p>
      {issue && <Notice error={issue} />}
      {notice && <p className="body-6 success" role="status">{notice}</p>}
      <div className="stack"><div><h3 className="title-4">Local Ollama</h3><p className="body-6">Start Ollama, test the connection, and select an installed model. To keep that choice after a restart, set <code>HIREPILOT_OLLAMA_MODEL</code> before starting HirePilot.</p></div>
        <div><button className="button button-sm" disabled={busy} onClick={() => void check("ollama")}>Test Ollama connection</button></div>
        {checks.ollama && <p className="body-6" role="status">{checks.ollama.message}</p>}
        {!!checks.ollama?.models.length && <div className="flex flex-wrap gap-2">
          <select aria-label="Installed Ollama model" value={selected} onChange={(event) => setSelected(event.target.value)}>
            {checks.ollama.models.map((model) => <option key={model}>{model}</option>)}
          </select>
          <button className="button button-sm" disabled={busy || !selected} onClick={() => void chooseModel()}>Use local model</button>
        </div>}
      </div>
      <div><h3 className="title-4">OpenAI compatible API</h3><p className="body-6">Set <code>HIREPILOT_OPENAI_ENDPOINT</code> to the API base URL ending in <code>/v1</code>.
        Set <code>HIREPILOT_OPENAI_MODEL</code> and supply <code>HIREPILOT_OPENAI_API_KEY</code> through your local environment when required.</p></div>
      {data?.openai_compatible.available && <div className="stack">
        {data.openai_compatible.external && <label className="studio-check body-6"><input type="checkbox" checked={allowExternal}
          onChange={(event) => setAllowExternal(event.target.checked)} /> Allow a model list request to the configured endpoint</label>}
        <div><button className="button button-sm" disabled={busy || (data.openai_compatible.external && !allowExternal)}
          onClick={() => void check("openai_compatible")}>Test OpenAI compatible connection</button></div>
        {checks.openai_compatible && <p className="body-6" role="status">{checks.openai_compatible.message}</p>}
      </div>}
      <p className="body-6 muted">Restart the backend after changing environment variables. External requests require confirmation in Resume Studio for each run.</p>
    </section>
    <GmailSettings />
  </>;
}
