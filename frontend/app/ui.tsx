"use client";

import { ArrowClockwiseIcon, ArrowRightIcon } from "@phosphor-icons/react";
import Link from "next/link";
import { type ReactNode, useEffect, useState } from "react";
import { api, errorMessage, type Status, statuses } from "./lib";

export function useData<T>(path: string | null) {
  const [result, setResult] = useState<{ key: string; data?: T; error?: string }>();
  const [attempt, setAttempt] = useState(0);
  const key = path + "#" + attempt;
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    api<T>(path, { signal: controller.signal }).then(
      (data) => { if (!controller.signal.aborted) setResult({ key, data }); },
      (error) => { if (!controller.signal.aborted) setResult({ key, error: errorMessage(error) }); },
    );
    return () => controller.abort();
  }, [path, key]);
  return { data: result?.key === key ? result.data : undefined, error: result?.key === key ? result.error : undefined,
    reload: () => setAttempt((value) => value + 1) };
}

export function PageHeader({ title, description, action }: { title: string; description: string; action?: ReactNode }) {
  return <header className="page-header"><div><h1 className="heading-4">{title}</h1><p className="body-6 muted">{description}</p></div>{action}</header>;
}

export function Notice({ error, retry }: { error?: string; retry?: () => void }) {
  return error
    ? <div className="alert body-6" role="alert">{error}{retry && <button className="button button-sm" onClick={retry}><ArrowClockwiseIcon size={16} /> Retry</button>}</div>
    : <p className="surface loading body-6 muted" role="status">Loading workspace…</p>;
}

export function Empty({ icon, title, text, action }: { icon: ReactNode; title: string; text: string; action?: ReactNode }) {
  return <div className="empty"><span className="icon-tile">{icon}</span><h3 className="title-3">{title}</h3><p className="body-6 muted">{text}</p>{action}</div>;
}

export function Field({ label, children, wide }: { label: string; children: ReactNode; wide?: boolean }) {
  return <label className={wide ? "field wide" : "field"}><span className="title-4">{label}</span>{children}</label>;
}

export function Options({ values }: { values: Record<string, string> }) {
  return Object.entries(values).map(([value, label]) => <option key={value} value={value}>{label}</option>);
}

export function StatusBadge({ status }: { status: Status }) {
  return <span className={"badge " + (["offer", "interview", "applied"].includes(status) ? "positive" : status === "saved" ? "accent" : "")}>{statuses[status]}</span>;
}

export function TextLink({ href, children }: { href: string; children: ReactNode }) {
  return <Link className="text-link button-sm" href={href}>{children}<ArrowRightIcon size={15} /></Link>;
}

export function formData(form: HTMLFormElement) {
  const data = new FormData(form);
  return (name: string) => String(data.get(name) ?? "").trim();
}
