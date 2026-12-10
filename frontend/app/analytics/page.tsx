"use client";

import Link from "next/link";
import { Notice, PageHeader, useData } from "../ui";

type Series = { label: string; count: number }[];
type Analytics = {
  total: number; counts: { responses: number; interviews: number; rejections: number; followups_due: number };
  response_rate: number | null; interview_rate: number | null; rejection_rate: number | null;
  average_response_days: number | null; timed_responses: number;
  by_role: Series; by_company: Series; by_source: Series; over_time: Series;
};

function Distribution({ title, items }: { title: string; items: Series }) {
  const peak = Math.max(1, ...items.map((item) => item.count));
  return <section className="surface panel stack">
    <h2 className="heading-6">{title}</h2>
    {items.length ? <ul className="stack">{items.map((item) => <li key={item.label}>
      <div className="section-bar"><span className="title-4 wrap">{item.label}</span><span className="caption-4 muted">{item.count}</span></div>
      <progress className="application-progress" value={item.count} max={peak}
        aria-label={item.label + ", " + item.count + " submissions"} />
    </li>)}</ul> : <p className="body-6 muted">No submitted applications in this group.</p>}
  </section>;
}

const percent = (value: number | null) => value === null ? "—" : value + "%";

export default function AnalyticsPage() {
  const { data, error, reload } = useData<Analytics>("/application-center/analytics");
  const metrics = data ? [
    { title: "Total applications", value: data.total, description: "Distinct tracker records with a submitted date." },
    { title: "Response rate", value: percent(data.response_rate), description: data.counts.responses + " with a matched reply or a recorded response stage." },
    { title: "Interview conversion rate", value: percent(data.interview_rate), description: data.counts.interviews + " reached an interview or have a reviewed interview reply." },
    { title: "Rejection rate", value: percent(data.rejection_rate), description: data.counts.rejections + " recorded a rejection or reviewed rejection reply." },
    { title: "Follow ups due", value: data.counts.followups_due, description: "Submitted, active applications due today or earlier." },
    { title: "Average response time", value: data.average_response_days === null ? "—" : data.average_response_days + " days",
      description: "First response after submission. Available once two responses can be timed." },
  ] : [];
  return <>
    <PageHeader title="Application analytics" description="See outcomes from your own application records."
      action={<Link className="button button-sm" href="/applications">Application Center</Link>} />
    {!data ? <Notice error={error} retry={reload} /> : <div className="stack">
      <section className="application-queues" aria-label="Application metrics">{metrics.map((metric) =>
        <article className="surface metric" key={metric.title}>
          <p className="heading-4">{metric.value}</p><h2 className="title-4">{metric.title}</h2>
          <p className="caption-5 muted">{metric.description}</p>
        </article>)}</section>
      <p className="body-6 muted">Rates divide distinct applications with the recorded outcome by all submitted applications. A single application can count toward several outcomes.</p>
      <div className="detail-grid"><Distribution title="Applications over time" items={data.over_time} />
        <Distribution title="Applications by source" items={data.by_source} /></div>
      <div className="detail-grid"><Distribution title="Applications by role" items={data.by_role} />
        <Distribution title="Applications by company" items={data.by_company} /></div>
    </div>}
  </>;
}
