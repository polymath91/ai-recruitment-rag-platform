"use client";

import { BriefcaseIcon, ClockCounterClockwiseIcon, FileTextIcon, PaperPlaneTiltIcon, TargetIcon } from "@phosphor-icons/react";
import Link from "next/link";
import { useEffect, useState } from "react";
import { api, type DashboardData, formatDate, statuses } from "./lib";
import { Empty, Notice, PageHeader, TextLink, useData } from "./ui";

const metrics = [
  { key: "total_jobs", label: "Discovered jobs", icon: BriefcaseIcon, color: "blue" },
  { key: "eligible_matches", label: "Eligible matches in latest search", icon: TargetIcon, color: "green" },
  { key: "prepared_applications", label: "Prepared applications", icon: FileTextIcon, color: "amber" },
  { key: "awaiting_review", label: "Awaiting review", icon: ClockCounterClockwiseIcon, color: "amber" },
  { key: "confirmed_submissions", label: "Confirmed submissions", icon: PaperPlaneTiltIcon, color: "blue" },
] as const;

export default function Home() {
  const dashboard = useData<DashboardData>("/dashboard");
  const [recent, setRecent] = useState<DashboardData>();
  const { error, reload } = dashboard;
  const data = recent ?? dashboard.data;
  useEffect(() => {
    const controller = new AbortController();
    let timer: number;
    async function refresh() {
      try {
        if (!document.hidden) setRecent(await api<DashboardData>("/dashboard", { signal: controller.signal }));
      } catch { /* Keep the last verified dashboard. */ }
      finally { if (!controller.signal.aborted) timer = window.setTimeout(refresh, 5000); }
    }
    timer = window.setTimeout(refresh, 5000);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, []);
  const sources = useData<{ enabled: boolean }[]>("/discovery/sources");
  const setup = useData<{ profile: boolean }>("/onboarding");
  const enabled = sources.data?.filter((source) => source.enabled).length ?? 0;

  return <>
    <PageHeader title="Home" description="Find jobs and keep track of the applications you prepare."
      action={<Link className="button primary button-sm" href="/jobs?start=1">Start Job Search</Link>} />
    {setup.data && !setup.data.profile && <section className="surface panel stack mb-4">
      <h2 className="heading-6">Start with your resume</h2>
      <p className="body-6 muted">Upload a resume to prefill your profile and set your job preferences.</p>
      <div><TextLink href="/profile">Set up My Profile</TextLink></div>
    </section>}
    {data ? <section className="metric-grid" aria-label="Job search metrics">
      {metrics.map(({ key, label, icon: Icon, color }) => <article className="surface metric" key={key}>
        <span className={"icon-tile " + color}><Icon size={20} /></span>
        <p className="heading-4 metric-value">{data[key]}</p><p className="caption-4 muted">{label}</p>
      </article>)}
    </section> : <Notice error={error} retry={reload} />}
    <div className="dashboard-grid">
      <section className="surface panel" aria-label="Recent application activity">
        <div className="panel-heading"><h2 className="heading-6">Recent application activity</h2><ClockCounterClockwiseIcon size={22} className="muted" /></div>
        {data && (data.recent_application_activity.length ? <ul className="activity">
          {data.recent_application_activity.map((entry) => <li key={entry.id}>
            <span className="icon-tile blue"><BriefcaseIcon size={17} /></span>
            <div><Link className="title-4 job-link" href={"/applications/" + entry.job_id}>{entry.title} <span className="muted">· {entry.company}</span></Link>
              <p className="caption-5 muted">{entry.kind === "details_updated" ? "Application details updated" : statuses[entry.status] ?? "Application updated"}</p></div>
            <time dateTime={entry.created_at} className="caption-5 muted">{formatDate(entry.created_at)}</time>
          </li>)}
        </ul> : <Empty icon={<ClockCounterClockwiseIcon size={22} />} title="No recent activity" text="Application updates will appear here." />)}
      </section>
      <section className="surface panel stack" aria-label="Job source configuration">
        <h2 className="heading-6">Current agent activity</h2>
        {data?.agent_activity ? <p className="body-6"><TextLink href="/applications#live-control">
          {data.agent_activity.title} · {data.agent_activity.company}</TextLink> · {data.agent_activity.action?.replaceAll("_", " ")}</p>
          : <p className="body-6 muted">No application is running.</p>}
        <h2 className="heading-6">Job sources</h2>
        {sources.data ? <p className="body-6 muted">{enabled ? enabled + " of " + sources.data.length + " public boards enabled." : "No public boards enabled. Add recommended boards or import a listing."}</p>
          : <Notice error={sources.error} retry={sources.reload} />}
        <div className="actions"><TextLink href="/jobs/discover">Manage sources</TextLink>
          <TextLink href="/settings#job-discovery">Platform settings</TextLink></div>
      </section>
    </div>
  </>;
}
