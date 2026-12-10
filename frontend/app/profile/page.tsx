"use client";

import { PlusIcon, TrashIcon } from "@phosphor-icons/react";
import { type FormEvent, type ReactNode, useRef, useState } from "react";
import { api, degrees, errorMessage, tags, type Education, type Experience, type Profile, type Project } from "../lib";
import { Field, formData, Notice, Options, PageHeader, useData } from "../ui";
import { CandidateLinksEditor } from "../applications/contact-settings";
import Link from "next/link";

const empty: Profile = {
  name: "", email: null, phone: "", summary: "", skills: [], education: [], experience: [], projects: [],
  target_roles: [], preferred_locations: [], remote_preference: "any", experience_level: "unspecified", job_type: "any", freshness_days: 0,
};
type Links = { portfolio: string | null; github: string | null; linkedin?: string | null };
type Preview = { extracted: Partial<Profile>; links: Partial<Links>; unmatched: { section: string; text: string }[];
  saved: Profile | null; saved_links: Links; revision: string };
type Review = { profile: Profile; links: Links; revision: string };
const profileFields = { name: "Full name", email: "Email", phone: "Phone", summary: "Professional summary" } as const;
const linkFields = { portfolio: "Portfolio URL", github: "GitHub URL", linkedin: "LinkedIn URL" } as const;

function mergeRows<T extends object>(saved: T[], found: T[], key: (row: T) => string) {
  const rows = [...saved];
  const conflicts: T[] = [];
  for (const row of found) {
    const normalized = key(row).trim().toLowerCase();
    const existing = rows.filter((entry) => key(entry).trim().toLowerCase() === normalized);
    if (!existing.length && rows.length < 50) rows.push(row);
    else if (existing.length && !existing.some((entry) => Object.entries(row).every(([field, value]) =>
      JSON.stringify(value) === JSON.stringify((entry as Record<string, unknown>)[field])))) conflicts.push(row);
  }
  return { rows, conflicts };
}

function ResumeUpload({ onReview }: { onReview: (value: Review) => void }) {
  const [preview, setPreview] = useState<Preview>();
  const [busy, setBusy] = useState(false);
  const [issue, setIssue] = useState("");
  const [replace, setReplace] = useState<string[]>([]);

  async function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const file = new FormData(event.currentTarget).get("resume");
    if (!(file instanceof File) || !file.size) return;
    setBusy(true); setIssue(""); setPreview(undefined); setReplace([]);
    try {
      if (file.size > 8 * 1024 * 1024) throw new Error("Resume files may be up to 8 MiB.");
      setPreview(await api<Preview>("/profile/resume-preview", { method: "POST", body: file,
        headers: { "Content-Type": "application/octet-stream", "X-Document-Name": encodeURIComponent(file.name) } }));
    } catch (error) { setIssue(errorMessage(error)); }
    finally { setBusy(false); }
  }

  const saved = preview?.saved ?? empty;
  const extracted = preview?.extracted;
  const education = mergeRows(saved.education, extracted?.education ?? [], (entry) => `${entry.institution}|${entry.degree}`);
  const experience = mergeRows(saved.experience, extracted?.experience ?? [], (entry) => `${entry.organization}|${entry.title}`);
  const projects = mergeRows(saved.projects, extracted?.projects ?? [], (entry) => entry.name);
  const conflicts = preview && [...Object.entries(profileFields).map(([key, label]) => {
    const field = key as keyof typeof profileFields;
    return { key, label, current: saved[field], suggestion: preview.extracted[field] };
  }), ...Object.entries(linkFields).map(([key, label]) => {
    const field = key as keyof Links;
    return { key, label, current: preview.saved_links[field], suggestion: preview.links[field] };
  })].filter(({ current, suggestion }) => current && suggestion && current !== suggestion);

  function review() {
    if (!preview) return;
    const seen = new Set(saved.skills.map((skill) => skill.toLowerCase()));
    const profile = { ...saved, education: education.rows, experience: experience.rows, projects: projects.rows,
      skills: [...saved.skills, ...(preview.extracted.skills ?? []).filter((skill) => !seen.has(skill.toLowerCase()))].slice(0, 60) };
    for (const field of Object.keys(profileFields) as (keyof typeof profileFields)[]) {
      const value = preview.extracted[field];
      if (value && (!saved[field] || replace.includes(field))) profile[field] = value;
    }
    const links = { ...preview.saved_links };
    for (const field of Object.keys(linkFields) as (keyof Links)[]) {
      if (preview.links[field] && (!links[field] || replace.includes(field))) links[field] = preview.links[field];
    }
    onReview({ profile, links, revision: preview.revision });
  }

  return <section className="surface panel stack" aria-label="Resume onboarding">
    <h2 className="heading-6">Fill profile from a resume</h2>
    <p className="body-6 muted">Upload a PDF or DOCX with selectable text. Review extracted details before saving them locally.</p>
    <form className="stack" onSubmit={upload}>
      <Field label="Resume file"><input type="file" name="resume" accept=".pdf,.docx" required disabled={busy} /></Field>
      <div><button className="button primary button-sm" disabled={busy}>{busy ? "Reading resume…" : "Preview resume details"}</button></div>
    </form>
    {issue && <Notice error={issue} />}
    {preview && <>
      {!!conflicts?.length && <div className="stack"><h3 className="title-4">Choose which existing values to replace</h3>
        {conflicts.map(({ key, label, current, suggestion }) => <label className="studio-check body-6" key={key}>
          <input type="checkbox" checked={replace.includes(key)} onChange={(event) => setReplace((values) =>
            event.target.checked ? [...values, key] : values.filter((item) => item !== key))} />
          <span>{label} · Keep “{current}” by default. Use “{suggestion}”.</span>
        </label>)}
      </div>}
      {[...education.conflicts, ...experience.conflicts, ...projects.conflicts].length > 0 && <details>
        <summary className="title-4">Existing entries with different resume details</summary>
        <p className="body-6 muted">Your saved entries are kept. Use these details to edit individual entries during review.</p>
        <ul className="body-6">{[...education.conflicts, ...experience.conflicts, ...projects.conflicts].map((row, index) =>
          <li key={index}>{Object.values(row).flat().filter(Boolean).join(" · ")}</li>)}</ul>
      </details>}
      {preview.unmatched.length > 0 && <details><summary className="title-4">Resume lines to review manually</summary>
        <ul className="body-6">{preview.unmatched.map(({ section, text }, i) => <li key={i}>{section} · {text}</li>)}</ul></details>}
      <div><button className="button button-sm" onClick={review}>Review populated profile</button></div>
    </>}
  </section>;
}
const newEducation: Education = { institution: "", field: "", degree: "bachelor", graduation_year: null };
const newExperience: Experience = { title: "", organization: "", kind: "employment", start_date: "", end_date: null, description: "" };
const newProject: Project = { name: "", description: "", skills: [] };

function Repeat<T>({ name, addLabel, entries, blank, render }: {
  name: string; addLabel: string; entries: T[]; blank: T; render: (entry: T) => ReactNode;
}) {
  const [items, setItems] = useState(() => entries.map((entry, id) => ({ entry, id })));
  const next = useRef(entries.length);
  return <section className="surface panel form-section">
    <div className="section-bar"><h2 className="heading-6">{name}</h2>
      <button type="button" className="button button-sm" onClick={() => {
        const id = next.current++;
        setItems((current) => [...current, { id, entry: blank }]);
      }}><PlusIcon size={17} /> {addLabel}</button></div>
    {items.map(({ entry, id }, index) => <fieldset key={id} className="repeat-fields">
      <legend className="caption-4 muted">{name} {index + 1}</legend>
      <div className="form-grid">{render(entry)}</div>
      <button type="button" className="button button-sm danger" onClick={() => setItems((current) => current.filter((item) => item.id !== id))}>
        <TrashIcon size={16} /> Remove entry</button>
    </fieldset>)}
  </section>;
}

function ProfileEditor({ initial, onDelete, onSaved, review, onCancel }: {
  initial: Profile | null; onDelete: () => void; onSaved: () => void; review?: Review; onCancel: () => void;
}) {
  const profile = review?.profile ?? initial ?? empty;
  const [exists, setExists] = useState(Boolean(initial));
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState("");
  const [notice, setNotice] = useState("");

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const value = formData(event.currentTarget);
    const data = new FormData(event.currentTarget);
    const list = (name: string) => data.getAll(name).map((item) => String(item).trim());
    const payload: Profile = {
      name: value("name"), email: value("email") || null, phone: value("phone"), summary: value("summary"),
      skills: tags(value("skills")), target_roles: tags(value("target_roles")),
      preferred_locations: tags(value("preferred_locations")), remote_preference: value("remote_preference"),
      experience_level: value("experience_level"),
      job_type: value("job_type"), freshness_days: Number(value("freshness_days")),
      education: list("institution").map((institution, i) => ({
        institution, field: list("field")[i], degree: list("degree")[i],
        graduation_year: Number(list("graduation_year")[i]) || null,
      })),
      experience: list("role_title").map((title, i) => ({
        title, organization: list("organization")[i], kind: list("kind")[i],
        start_date: list("start_date")[i], end_date: list("end_date")[i] || null, description: list("role_description")[i],
      })),
      projects: list("project_name").map((name, i) => ({
        name, description: list("project_description")[i], skills: tags(list("project_skills")[i]),
      })),
    };
    setBusy(true);
    setFailure("");
    setNotice("");
    try {
      const reviewed = { profile: payload, links: { portfolio: value("portfolio") || null, github: value("github") || null, linkedin: value("linkedin") || null }, revision: review?.revision };
      await api<Profile>(review ? "/profile/resume-review" : "/profile", { method: "PUT", body: JSON.stringify(review ? reviewed : payload) });
      setExists(true);
      setNotice("Profile saved.");
      onSaved();
    } catch (error) {
      setFailure(errorMessage(error));
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    if (!window.confirm("Delete your candidate profile and its matching evidence?")) return;
    setBusy(true);
    setFailure("");
    try {
      await api("/profile", { method: "DELETE" });
      onDelete();
    } catch (error) {
      setFailure(errorMessage(error));
      setBusy(false);
    }
  }

  return <form onSubmit={save} className="stack">
    <section className="surface panel form-section"><h2 className="heading-6">Personal information</h2><div className="form-grid">
      <Field label="Full name"><input name="name" defaultValue={profile.name} required maxLength={160} autoComplete="name" /></Field>
      <Field label="Email"><input name="email" type="email" defaultValue={profile.email ?? ""} maxLength={254} autoComplete="email" /></Field>
      <Field label="Phone"><input name="phone" type="tel" defaultValue={profile.phone} maxLength={60} autoComplete="tel" /></Field>
      {review && <><Field label="Portfolio URL"><input name="portfolio" type="url" defaultValue={review.links.portfolio ?? ""} /></Field>
        <Field label="GitHub URL"><input name="github" type="url" defaultValue={review.links.github ?? ""} /></Field>
        <Field label="LinkedIn URL"><input name="linkedin" type="url" defaultValue={review.links.linkedin ?? ""} /></Field></>}
      <Field label="Professional summary" wide><textarea name="summary" defaultValue={profile.summary} rows={4} maxLength={12000} /></Field>
    </div></section>
    <section className="surface panel form-section"><h2 className="heading-6">Job preferences</h2><div className="form-grid">
      <Field label="Technical skills (comma separated)" wide><input name="skills" defaultValue={profile.skills.join(", ")} /></Field>
      <Field label="Target job roles (comma separated)"><input name="target_roles" defaultValue={profile.target_roles.join(", ")} /></Field>
      <Field label="Preferred locations (comma separated)"><input name="preferred_locations" defaultValue={profile.preferred_locations.join(", ")} /></Field>
      <Field label="Job type"><select name="job_type" defaultValue={profile.job_type}><Options values={{ any: "Any type", internship: "Internship", full_time: "Full-time" }} /></select></Field>
      <Field label="Experience level"><select name="experience_level" defaultValue={profile.experience_level}>
        <Options values={{ unspecified: "Unspecified", student: "Student", entry: "Entry level", mid: "Mid level", senior: "Senior" }} />
      </select></Field>
      <Field label="Work arrangement"><select name="remote_preference" defaultValue={profile.remote_preference}>
        <Options values={{ any: "Any arrangement", remote: "Remote", hybrid: "Hybrid", onsite: "On site" }} />
      </select></Field>
      <Field label="Job freshness"><select name="freshness_days" defaultValue={profile.freshness_days}><option value="0">Any time</option>
        {[7, 14, 30].map((days) => <option key={days} value={days}>Last {days} days</option>)}</select></Field>
    </div><p className="body-6 muted">Enter your expected or completed graduation year in <a className="text-link" href="#profile-education">Education</a>.</p></section>
    <div id="profile-education" />
    <Repeat name="Education" addLabel="Add education" entries={profile.education} blank={newEducation} render={(item) => <>
      <Field label="Institution"><input name="institution" defaultValue={item.institution} required maxLength={200} /></Field>
      <Field label="Field of study"><input name="field" defaultValue={item.field} maxLength={160} /></Field>
      <Field label="Degree"><select name="degree" defaultValue={item.degree}><Options values={degrees} /></select></Field>
      <Field label="Graduation year"><input name="graduation_year" type="number" min="1900" max="2100" defaultValue={item.graduation_year ?? ""} /></Field>
    </>} />
    <Repeat name="Projects" addLabel="Add project" entries={profile.projects} blank={newProject} render={(item) => <>
      <Field label="Project name"><input name="project_name" defaultValue={item.name} required maxLength={160} /></Field>
      <Field label="Project skills (comma separated)"><input name="project_skills" defaultValue={item.skills.join(", ")} /></Field>
      <Field label="Project description" wide><textarea name="project_description" defaultValue={item.description} maxLength={12000} /></Field>
    </>} />
    <Repeat name="Experience" addLabel="Add experience" entries={profile.experience} blank={newExperience} render={(item) => <>
      <Field label="Role title"><input name="role_title" defaultValue={item.title} required maxLength={160} /></Field>
      <Field label="Organization"><input name="organization" defaultValue={item.organization} required maxLength={200} /></Field>
      <Field label="Experience type"><select name="kind" defaultValue={item.kind}><Options values={{ employment: "Employment", internship: "Internship" }} /></select></Field>
      <Field label="Start date"><input name="start_date" type="date" defaultValue={item.start_date} required /></Field>
      <Field label="End date (optional for current roles)"><input name="end_date" type="date" defaultValue={item.end_date ?? ""} /></Field>
      <Field label="Role description" wide><textarea name="role_description" defaultValue={item.description} maxLength={12000} /></Field>
    </>} />
    {failure && <Notice error={failure} />}
    {notice && <p role="status" className="body-6 success">{notice}</p>}
    <div className="actions"><button className="button primary button-sm" disabled={busy}>{busy ? "Working…" : review ? "Save reviewed profile" : "Save profile"}</button>
      {review ? <button className="button button-sm" type="button" disabled={busy} onClick={onCancel}>Cancel resume review</button>
        : exists && <button className="button button-sm danger" type="button" disabled={busy} onClick={remove}>Delete profile</button>}</div>
  </form>;
}

export default function ProfilePage() {
  const { data, error, reload } = useData<Profile | null>("/profile");
  const [deleted, setDeleted] = useState(false);
  const [linkRevision, setLinkRevision] = useState(0);
  const [review, setReview] = useState<Review>();
  const [savedReview, setSavedReview] = useState(false);
  return <>
    <PageHeader title="My Profile" description="Review your resume details and set your job preferences." />
    {deleted && <p role="status" className="body-6 success mb-4">Profile deleted.</p>}
    {savedReview && <p role="status" className="body-6 success mb-4">Reviewed profile saved.</p>}
    {data === undefined ? <Notice error={error} retry={reload} />
      : <div className="stack">
        <ResumeUpload onReview={(value) => { setSavedReview(false); setReview(value); }} />
        {review && <p className="body-6" role="status">Review the populated fields. Your saved profile changes only when you save.</p>}
        <ProfileEditor key={review?.revision ?? "saved"} initial={data} review={review} onCancel={() => setReview(undefined)}
          onSaved={() => { setDeleted(false); setLinkRevision((value) => value + 1); if (review) { setSavedReview(true); setReview(undefined); reload(); } }}
          onDelete={() => { setDeleted(true); reload(); setLinkRevision((value) => value + 1); }} />
        {!review && <CandidateLinksEditor key={linkRevision} />}
        <Link href="/knowledge-vault" className="text-link">Manage supporting documents</Link>
      </div>}
  </>;
}
