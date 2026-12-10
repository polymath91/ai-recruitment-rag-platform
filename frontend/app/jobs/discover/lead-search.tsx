
"use client";

import { type FormEvent, useState } from "react";
import { api, errorMessage } from "../../lib";
import { Field, Notice, useData } from "../../ui";

export type Lead = { title: string; company: string; url: string; provider: string; found_at: string;
  snippet: string; official_board: boolean };
type Config = { provider: string; name: string; env: string[]; setup: string; configured: boolean; coverage: string };
export type SearchOptions = { providers: Config[]; suggestions: { query: string; location: string }[] };
type GmailStatus = { grants: { read?: object } };
export const platforms = { linkedin: "LinkedIn", naukri: "Naukri", indeed: "Indeed", internshala: "Internshala" };
export type Platform = keyof typeof platforms;
type AlertResult = { alerts: { id: string; subject: string; snippet: string; platform?: Platform }[]; limited: boolean };

export function GmailAlerts({ onImport }: { onImport: (alert: AlertResult["alerts"][number]) => void }) {
  const { data, error, reload } = useData<GmailStatus>("/application-center/gmail");
  const [busy, setBusy] = useState(false);
  const [issue, setIssue] = useState("");
  const [result, setResult] = useState<AlertResult>();

  async function read() {
    setBusy(true);
    setIssue("");
    setResult(undefined);
    try {
      setResult(await api<AlertResult>("/discovery/gmail-alerts", { method: "POST",
        body: JSON.stringify({ authorize_read: true }) }));
    } catch (failure) { setIssue(errorMessage(failure)); }
    finally { setBusy(false); }
  }

  return <section className="surface panel stack" id="gmail-job-alerts" aria-label="Gmail job alerts">
    <h2 className="heading-6">Gmail job alerts</h2>
    <p className="body-6 muted">Label LinkedIn, Naukri and Internshala emails <strong>HirePilot-Job-Alerts</strong> in Gmail. Preview up to eight from the last 30 days, then copy the reviewed posting and official URL into the import form.</p>
    {!data ? <Notice error={error} retry={reload} /> : data.grants.read
      ? <div><button className="button button-sm" disabled={busy} onClick={read}>{busy ? "Reading…" : "Read labeled job alerts"}</button></div>
      : <p className="body-6">Gmail reading is disconnected. <a className="text-link" href="/settings#gmail-connection">Manage Gmail in Settings</a></p>}
    {issue && <Notice error={issue} />}
    {result && <div className="stack">
      <p className="body-6" role="status">{result.alerts.length ? `${result.alerts.length} labeled alerts${result.limited ? " in this preview" : ""}.` : "No recent alerts found with that label."}</p>
      {result.alerts.map((alert) => <article key={alert.id} className="vault-document stack">
        <h3 className="title-4">{alert.subject || "Untitled alert"}</h3>
        {alert.platform && <p className="caption-4 muted">{platforms[alert.platform]} · sender domain</p>}
        <p className="body-6 muted">{alert.snippet}</p>
        <div className="actions">
          <a className="button button-sm" href="https://mail.google.com/mail/#label/HirePilot-Job-Alerts" target="_blank" rel="noopener noreferrer">Open labeled alerts in Gmail</a>
          <button className="button button-sm" onClick={() => onImport(alert)}>Enter full posting for import</button>
        </div>
      </article>)}
    </div>}
  </section>;
}

export function LeadSearch({ onPick }: { onPick: (lead: Lead) => void }) {
  const { data, error, reload } = useData<SearchOptions>("/discovery/lead-search");
  const [provider, setProvider] = useState("brave");
  const [query, setQuery] = useState("");
  const [location, setLocation] = useState("");
  const [consent, setConsent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [issue, setIssue] = useState("");
  const [leads, setLeads] = useState<Lead[]>();
  const config = data?.providers.find((item) => item.provider === provider);

  async function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setIssue("");
    setLeads(undefined);
    setBusy(true);
    try {
      const result = await api<{ leads: Lead[] }>("/discovery/lead-search", { method: "POST",
        body: JSON.stringify({ provider, query, location, authorize_external: consent }) });
      setLeads(result.leads);
    } catch (failure) { setIssue(errorMessage(failure)); }
    finally { setBusy(false); }
  }

  return <section className="surface panel stack" id="optional-job-search" aria-label="Optional job lead search">
    <h2 className="heading-6">Search additional sources</h2>
    <p className="body-6 muted">These providers return leads. Verify the employer, current listing and full requirements before importing.</p>
    {!data ? <Notice error={error} retry={reload} /> : <form className="stack" onSubmit={search}>
      <Field label="Search provider"><select value={provider} disabled={busy} onChange={(event) => {
        setProvider(event.target.value); setConsent(false); setLeads(undefined); setIssue("");
      }}>
        {data.providers.map((item) => <option key={item.provider} value={item.provider}>
          {item.name} · {item.coverage}
        </option>)}
      </select></Field>
      {config && <p className="body-6">
        <span className={"badge " + (config.configured ? "accent" : "")}>{leads ? "Connected" : config.configured ? "Configured · connection untested" : "Needs credentials"}</span>
        {" "}Set {config.env.map((key) => <code key={key}>{key}{" "}</code>)}in the backend environment.
        {" "}<a className="text-link" href="/settings#job-discovery">Provider setup in Settings</a>
      </p>}
      {data.suggestions.length > 0 && <Field label="Suggested search"><select defaultValue=""
        onChange={(event) => {
          const selected = data.suggestions[Number(event.target.value)];
          if (event.target.value && selected) { setQuery(selected.query); setLocation(selected.location); setConsent(false); }
        }}>
        <option value="">Choose a suggestion</option>
        {data.suggestions.map((item, index) => <option key={index} value={index}>{item.query} · {item.location}</option>)}
      </select></Field>}
      <Field label="Search terms"><input required minLength={3} maxLength={180} value={query}
        onChange={(event) => { setQuery(event.target.value); setConsent(false); }} /></Field>
      <Field label="Search location"><input maxLength={100} value={location}
        onChange={(event) => { setLocation(event.target.value); setConsent(false); }} /></Field>
      <label className="studio-check body-6"><input type="checkbox" checked={consent} disabled={!config?.configured}
        onChange={(event) => setConsent(event.target.checked)} /> Share these search terms and location with this provider and use my API quota.</label>
      <div><button className="button button-sm" disabled={!consent || !config?.configured || busy}>
        {busy ? "Searching…" : "Search for leads"}
      </button></div>
    </form>}
    {issue && <Notice error={issue} />}
    {leads && <div className="stack"><p className="body-6" role="status">Connection verified · {leads.length} leads returned.</p>
      {leads.map((lead) => <article key={lead.url} className="vault-document stack">
        <h3 className="title-4">{lead.title}</h3>
        <p className="body-6 muted">{lead.company} {lead.official_board ? "· Employer board link" : "· Listing link"} · Availability unverified</p>
        {lead.snippet && <p className="body-6">{lead.snippet}</p>}
        <div className="actions">
          <a className="button button-sm" href={lead.url} target="_blank" rel="noopener noreferrer">Open listing</a>
          <button className="button button-sm" onClick={() => onPick(lead)}>Enter full posting for import</button>
          {lead.provider === "adzuna" && <a className="button button-sm min-w-[116px] min-h-[23px]"
            href="https://www.adzuna.co.uk/" target="_blank" rel="noopener noreferrer">Adzuna</a>}
        </div>
      </article>)}
    </div>}
  </section>;
}
