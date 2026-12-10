"use client";

import { type SearchOptions } from "../jobs/discover/lead-search";
import { Notice, TextLink, useData } from "../ui";

const setup: Record<string, { instruction: string; terms: string }> = {
  brave: {
    instruction: "Create a Search API account, choose the Search plan, set prepay to $0, leave auto-reload off, and create an API key. The plan includes $5 in monthly credits and requires a card check.",
    terms: "https://api-dashboard.search.brave.com/documentation/resources/help-feedback",
  },
  jooble: {
    instruction: "Register on the India REST API page. Enter the requested site and contact details accurately. Use the India key sent by email. The free plan allows 100 requests per day per country key.",
    terms: "https://help.jooble.org/en/support/solutions/articles/60001448238",
  },
  adzuna: {
    instruction: "Register for the Job Search API and copy the application ID and key. The evaluation tier requires no payment details. Set HIREPILOT_ADZUNA_COUNTRY to gb, us, au, ca, de, fr or nl. The HirePilot connector has no India coverage.",
    terms: "https://developer.adzuna.com/docs/terms_of_service",
  },
};

export function DiscoverySettings() {
  const { data, error, reload } = useData<SearchOptions>("/discovery/lead-search");

  return <section className="surface panel stack" id="job-discovery" aria-label="Job discovery providers">
    <h2 className="heading-6">Job discovery providers</h2>
    <p className="body-6">Employer boards work without credentials. Add boards, refresh them and check their health in <TextLink href="/jobs/discover">Discover Jobs</TextLink>.</p>
    <p className="body-6 muted">Set credentials in the PowerShell session that starts the backend, then restart HirePilot. Settings displays credential status and keeps secret values out of the browser.</p>
    {!data ? <Notice error={error} retry={reload} /> : <ul className="stack">
      {data.providers.map((provider) => <li key={provider.provider} className="vault-document stack">
        <div className="section-bar"><h3 className="title-4">{provider.name} · {provider.coverage}</h3>
          <span className={"badge " + (provider.configured ? "accent" : "")}>{provider.configured ? "Configured · connection untested" : "Needs credentials"}</span>
        </div>
        <p className="body-6">{setup[provider.provider]?.instruction}</p>
        <p className="body-6">Backend variables {provider.env.map((key) => <code key={key}>{key}{" "}</code>)}</p>
        <div className="actions"><a className="text-link body-6" href={provider.setup} target="_blank" rel="noopener noreferrer">Register for {provider.name}</a>
          <a className="text-link body-6" href={setup[provider.provider]?.terms} target="_blank" rel="noopener noreferrer">Check plan and limits</a></div>
      </li>)}
    </ul>}
    <div className="actions"><TextLink href="/jobs/discover#optional-job-search">Test with a job lead search</TextLink>
      <TextLink href="#gmail-connection">Set up Gmail job alerts</TextLink></div>
  </section>;
}
