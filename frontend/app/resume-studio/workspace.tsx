"use client";

import { ArrowClockwiseIcon, CheckCircleIcon, DownloadSimpleIcon, FileTextIcon } from "@phosphor-icons/react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { type FormEvent, type ReactNode, Suspense, useEffect, useState } from "react";
import { api, errorMessage, type Job } from "../lib";
import { Notice, Field, Options, PageHeader, useData, Empty } from "../ui";
import { type VaultDetail, type VaultDocument } from "../knowledge-vault/vault";
import { type Analysis, type Citation, type Method, type Providers, type Quality, type Section, type Summary,
  type Template, type Version, locationText, methods, sections, sectionLabels, templates } from "./studio";

type TextFields = Record<Section, string>;
const methodOptions = { deterministic: methods.deterministic, ollama: methods.ollama, openai_compatible: methods.openai_compatible };
const rows = (value: string) => value.split("\n").map((line) => line.trim()).filter(Boolean);

function SectionList({ title, items, empty = "None identified." }: { title: string; items: string[]; empty?: string }) {
  return <div className="studio-list"><h3 className="title-4">{title}</h3>
    {items.length ? <ul className="body-6">{items.map((item, index) => <li key={item + index}>{item}</li>)}</ul>
      : <p className="body-6 muted">{empty}</p>}</div>;
}

function CitationView({ citation }: { citation: Citation }) {
  return <div className="studio-citation caption-4">
    <p>{citation.document_id ? <Link className="job-link" href={"/knowledge-vault/" + citation.document_id}>{citation.source}</Link> : citation.source}
      {" · "}{citation.evidence_id}{locationText(citation) && " · " + locationText(citation)}</p>
    <p>{citation.excerpt}</p>
    <p className="muted">SHA-256 <span className="wrap">{citation.document_hash}</span></p>
    <span className={"badge " + (citation.approved ? "positive" : "")}>{citation.approved ? "Candidate approved" : "Extracted · needs review"}</span>
  </div>;
}

function QualityReport({ quality }: { quality: Quality }) {
  return <details className="studio-detail" open><summary className="title-3">Resume quality report</summary>
    <div className="studio-report">
      <SectionList title="Required skills supported" items={quality.required_supported} />
      <SectionList title="Preferred skills supported" items={quality.preferred_supported} />
      <SectionList title="Missing required skills" items={quality.missing} />
      <SectionList title="Unsupported statements" items={quality.unsupported} />
      <SectionList title="Evidence awaiting review" items={quality.unreviewed} />
      <SectionList title="Relevant projects covered" items={quality.project_coverage} />
      <SectionList title={"Keyword coverage · " + quality.keyword_hits.length + " of " + quality.keywords_total}
        items={quality.keyword_hits} empty="No job terms appear in approved statements." />
      <SectionList title="Mandatory eligibility concerns" items={quality.eligibility} />
      <SectionList title="Formatting and readability" items={quality.formatting} />
      {quality.checks && <div className="studio-list"><h3 className="title-4">Automated PDF &amp; DOCX checks</h3>
        <ul className="body-6">
          <li>Page count: {quality.checks.page_count} {quality.checks.page_count === 1 ? "page" : "pages"}</li>
          <li>Text overflow: {quality.checks.text_overflow ? "Review flagged" : "Passed"}</li>
          <li>Section spacing: {quality.checks.section_spacing_ok ? "Passed" : "Review flagged"}</li>
          <li>Duplicate content: {quality.checks.duplicate_content.length ? quality.checks.duplicate_content.join("; ") : "None detected"}</li>
          <li>Project consistency: {quality.checks.project_consistency.length ? quality.checks.project_consistency.join("; ") : "Passed"}</li>
          <li>Missing contact info: {quality.checks.missing_contact.length ? quality.checks.missing_contact.join(", ") : "None"}</li>
          <li>PDF text extraction: {quality.checks.pdf_text_ok ? "Passed" : "Failed"}</li>
          <li>PDF &amp; DOCX consistency: {quality.checks.pdf_docx_consistent ? "Identical text" : "Mismatch"}</li>
        </ul>
      </div>}
    </div>
  </details>;
}

function OriginalText({ id }: { id: string }) {
  const { data, error, reload } = useData<VaultDetail>("/vault/documents/" + encodeURIComponent(id));
  return data ? <pre className="vault-excerpt vault-full-text body-6" tabIndex={0}>{data.extracted_text || "No extracted text for this source."}</pre>
    : <Notice error={error} retry={reload} />;
}

function Paper({ fields, template }: { fields: TextFields; template: Template }) {
  const order = template === "compact"
    ? (["summary", "skills", "projects", "experience", "education", "certifications", "achievements"] as const)
    : sections.filter((name) => name !== "contact");
  return <article className={"resume-paper resume-" + template} aria-label="A4 resume preview">
    {rows(fields.contact).map((line, index) => index === 0
      ? <h2 key={index}>{line}</h2> : <p key={index} className="resume-contact">{line}</p>)}
    {order.map((section) => {
      const lines = rows(fields[section]);
      return !!lines.length && <section key={section}><h3>{sectionLabels[section]}</h3>
        {section === "skills" ? <p>{lines.join(", ")}</p> : lines.map((line, index) => <p key={index}>{line}</p>)}</section>;
    })}
  </article>;
}

function Studio({ applicationJob }: { applicationJob?: string }) {
  const params = useSearchParams();
  const jobs = useData<Job[]>(applicationJob ? null : "/jobs");
  const versions = useData<Summary[]>("/resume/versions");
  const providers = useData<Providers>(applicationJob ? null : "/resume/providers");
  const documents = useData<VaultDocument[]>("/vault/documents");
  const [targetMode, setTargetMode] = useState<"saved" | "pasted">("saved");
  const [jobId, setJobId] = useState(applicationJob ?? params.get("job") ?? "");
  const [role, setRole] = useState("");
  const [company, setCompany] = useState("");
  const [description, setDescription] = useState("");
  const [analysis, setAnalysis] = useState<Analysis>();
  const [selected, setSelected] = useState<number[]>([]);
  const [template, setTemplate] = useState<Template>("classic");
  const [onePage, setOnePage] = useState(false);
  const [method, setMethod] = useState<Method>("deterministic");
  const [consent, setConsent] = useState(false);
  const [version, setVersion] = useState<Version>();
  const [fields, setFields] = useState<TextFields>();
  const [title, setTitle] = useState("");
  const [regenerate, setRegenerate] = useState<Section>("summary");
  const [original, setOriginal] = useState("");
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState("");
  const [issue, setIssue] = useState("");
  const [notice, setNotice] = useState("");
  const requestedVersion = applicationJob ? null : params.get("version");

  const target = targetMode === "saved" ? { job_id: Number(jobId) || null } : { role, company, description };
  const external = providers.data?.[method].external ?? false;
  const options = { provider: method, authorize_external: consent, evidence_ids: selected };
  const currentTarget = analysis?.target ?? version?.context;
  const hasTarget = targetMode === "saved"
    ? Boolean(applicationJob || jobs.data?.some((job) => String(job.id) === jobId))
    : Boolean(role.trim() && company.trim() && description.trim());

  function load(draft: Version) {
    setVersion(draft);
    setFields(Object.fromEntries(sections.map((section) => [section, draft.content[section].map((claim) => claim.text).join("\n")])) as TextFields);
    setTitle(draft.title);
    setTemplate(draft.template);
    setOnePage(draft.one_page);
    setDirty(false);
  }

  useEffect(() => {
    if (!requestedVersion || !/^\d+$/.test(requestedVersion)) return;
    const controller = new AbortController();
    api<Version>("/resume/versions/" + requestedVersion, { signal: controller.signal }).then((draft) => {
      if (!controller.signal.aborted) {
        load(draft);
        setJobId(draft.job_id ? String(draft.job_id) : "");
      }
    }, (error) => {
      if (!controller.signal.aborted) setIssue(errorMessage(error));
    });
    return () => controller.abort();
  }, [requestedVersion]);

  async function perform(label: string, action: () => Promise<void>) {
    setBusy(label);
    setIssue("");
    setNotice("");
    try { await action(); } catch (error) { setIssue(errorMessage(error)); } finally { setBusy(""); }
  }

  async function analyze(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    await perform("Analyzing…", async () => {
      const result = await api<Analysis>("/resume/analyze", { method: "POST", body: JSON.stringify(target) });
      setAnalysis(result);
      setSelected(result.evidence.slice(0, 10).map((item) => item.id));
    });
  }

  function clearAnalysis() { setAnalysis(undefined); setSelected([]); }

  async function generate() {
    if (dirty && !window.confirm("Generate a new saved draft and discard unsaved edits to this draft?")) return;
    await perform("Generating…", async () => {
      load(await api<Version>("/resume/versions", { method: "POST", body: JSON.stringify({ ...options, target, template, one_page: onePage }) }));
      versions.reload();
      setNotice("Draft created. Review its sources and claims before approval.");
    });
    setConsent(false);
  }

  async function reviewEvidence() {
    await perform("Approving evidence…", async () => {
      await api("/resume/evidence/approve", { method: "POST", body: JSON.stringify({ evidence_ids: selected }) });
      setAnalysis((current) => current && ({ ...current, evidence: current.evidence.map((item) => selected.includes(item.id)
        ? { ...item, citation: { ...item.citation, approved: true } } : item) }));
      if (version) setVersion(await api<Version>("/resume/versions/" + version.id));
      setNotice("Selected source evidence approved.");
    });
  }

  async function changeVersion(id: string) {
    if (!id || (dirty && !window.confirm("Open this version and discard unsaved edits?"))) return;
    await perform("Opening…", async () => {
      const draft = await api<Version>("/resume/versions/" + id);
      load(draft);
      setAnalysis(undefined);
      setSelected(Array.from(new Set(Object.values(draft.content).flatMap((claims) => claims.flatMap((claim) =>
        claim.citations.filter((citation) => citation.evidence_id.startsWith("vault:")).map((citation) => Number(citation.evidence_id.split(":")[1])))))));
      setTargetMode(draft.job_id ? "saved" : "pasted");
      setJobId(draft.job_id ? String(draft.job_id) : "");
      setRole(draft.role);
      setCompany(draft.company);
      setDescription("");
    });
  }

  async function commit(action: "save" | "approve" | "reject" | "duplicate" | "delete" | "regenerate") {
    if (!version || !fields) return;
    const base = "/resume/versions/" + version.id;
    if (action === "delete" && !window.confirm("Delete this version and its local exports?")) return;
    await perform("Updating resume…", async () => {
      if (action === "delete") {
        await api(base, { method: "DELETE" });
        setVersion(undefined);
        setFields(undefined);
        setDirty(false);
      } else if (action === "save") {
        load(await api<Version>(base, { method: "PUT", body: JSON.stringify({
          title, template, one_page: onePage, revision: version.revision,
          sections: Object.fromEntries(sections.map((section) => [section, rows(fields[section])])),
        }) }));
      } else if (action === "regenerate") {
        load(await api<Version>(base + "/regenerate", { method: "POST", body: JSON.stringify({ ...options, sections: [regenerate] }) }));
      } else if (action === "duplicate") {
        load(await api<Version>(base + "/duplicate", { method: "POST" }));
      } else {
        load(await api<Version>(base + "/review", { method: "POST", body: JSON.stringify({
          decision: action === "approve" ? "approved" : "rejected", revision: version.revision,
        }) }));
      }
      versions.reload();
      setNotice({ save: "Version saved.", approve: "Resume approved for export.", reject: "Draft rejected.",
        duplicate: "Version duplicated.", delete: "Version deleted.", regenerate: "Selected section regenerated." }[action]);
    });
    if (action === "regenerate") setConsent(false);
  }

  const jobOptions = jobs.data?.map((job) => <option key={job.id} value={job.id}>{job.title} · {job.company}</option>);
  const control = (action: Parameters<typeof commit>[0], label: ReactNode, disabled = false, style = "") =>
    <button type="button" className={"button button-sm " + style} disabled={Boolean(busy) || disabled} onClick={() => commit(action)}>{label}</button>;

  return <>
    {!applicationJob && <PageHeader title="Resume Studio" description="Tailor a resume to a job, review every claim against its source, and approve a version for export." />}
    {!!busy && <p className="body-6 muted mb-3" role="status">{busy}</p>}
    {issue && <div className="mb-4"><Notice error={issue} /></div>}
    {notice && <p className="body-6 success mb-4" role="status">{notice}</p>}
    <div className="studio-grid">
      <div className="stack">
        <section className="surface panel stack">
          <h2 className="heading-6">Job and evidence</h2>
          <form className="stack" onSubmit={analyze}>
            {!applicationJob && <><Field label="Job source"><select value={targetMode} onChange={(event) => {
              setTargetMode(event.target.value as "saved" | "pasted"); clearAnalysis();
            }}><option value="saved">Saved job</option><option value="pasted">Paste a job description</option></select></Field>
            {targetMode === "saved" ? <Field label="Select job"><select value={jobId} required onChange={(event) => {
              setJobId(event.target.value); clearAnalysis();
            }}><option value="">Choose a job</option>{jobOptions}</select></Field> : <>
              <Field label="Role"><input value={role} required maxLength={160} onChange={(event) => { setRole(event.target.value); clearAnalysis(); }} /></Field>
              <Field label="Company"><input value={company} required maxLength={200} onChange={(event) => { setCompany(event.target.value); clearAnalysis(); }} /></Field>
              <Field label="Job description"><textarea value={description} rows={6} required maxLength={20000}
                onChange={(event) => { setDescription(event.target.value); clearAnalysis(); }} /></Field>
            </>}
            {jobs.error && targetMode === "saved" && <Notice error={jobs.error} retry={jobs.reload} />}</>}
            <div><button className="button button-sm" disabled={!!busy || !hasTarget}>Analyze job</button></div>
          </form>
          {currentTarget && <>
            <p className="title-3 wrap">{currentTarget.role} · {currentTarget.company}</p>
            <SectionList title="Mandatory technical skills" items={currentTarget.required} />
            <SectionList title="Preferred skills" items={currentTarget.preferred} />
            <SectionList title="Matched profile skills" items={currentTarget.matched} />
            <SectionList title="Missing profile skills" items={currentTarget.missing} />
            <details className="studio-detail"><summary className="title-4">Responsibilities and qualifications</summary>
              <SectionList title="Responsibilities" items={currentTarget.responsibilities} />
              <SectionList title="Experience requirements" items={currentTarget.experience} />
              <SectionList title="Education requirements" items={currentTarget.education} />
              <SectionList title="Project requirements" items={currentTarget.projects} />
              <SectionList title="Job keywords" items={currentTarget.keywords} />
            </details>
          </>}
          {analysis && <div className="stack">
            <h3 className="title-3">Select supporting evidence</h3>
            {analysis.retrieval_issue && <p className="body-6 muted">{analysis.retrieval_issue}</p>}
            {!analysis.evidence.length && <p className="body-6 muted">No tagged Vault passages matched this job. Candidate profile facts can still be used.</p>}
            {analysis.evidence.map((item) => <div className="studio-evidence" key={item.id}>
              <label className="studio-check body-6">
                <input type="checkbox" checked={selected.includes(item.id)}
                  onChange={(event) => setSelected(event.target.checked ? [...selected, item.id] : selected.filter((id) => id !== item.id))} />
                <span>{item.text}</span>
              </label>
              <details><summary className="caption-4 muted">View evidence source</summary><CitationView citation={item.citation} /></details>
            </div>)}
            {!!analysis.evidence.length && <div><button className="button button-sm" type="button" disabled={!!busy || !selected.length}
              onClick={reviewEvidence}>Approve selected evidence</button></div>}
          </div>}
          <Link className="text-link button-sm" href="/profile">Update candidate profile and contact details</Link>
        </section>
        <section className="surface panel stack">
          <h2 className="heading-6">Tailoring settings</h2>
          <Field label="Resume template"><select value={template} onChange={(event) => { setTemplate(event.target.value as Template); if (version) setDirty(true); }}><Options values={templates} /></select></Field>
          <label className="studio-check body-6"><input type="checkbox" checked={onePage} onChange={(event) => {
            setOnePage(event.target.checked); if (version) setDirty(true);
          }} /> Prefer a one page layout</label>
          {!applicationJob && <><Field label="Generation method"><select value={method} onChange={(event) => { setMethod(event.target.value as Method); setConsent(false); }}>
            {Object.entries(methodOptions).map(([key, label]) => <option key={key} value={key}
              disabled={key !== "deterministic" && !providers.data?.[key as Method].available}>{label}</option>)}
          </select></Field>
          <Link className="text-link button-sm" href="/settings">Provider configuration</Link></>}
          {external && <label className="studio-check body-6"><input type="checkbox" checked={consent}
            onChange={(event) => setConsent(event.target.checked)} /> Send relevant profile entries and selected evidence statements to the configured external provider for this run.</label>}
          <div><button className="button primary button-sm" disabled={!analysis || !!busy || (external && !consent)} onClick={generate}>Generate tailored resume</button></div>
        </section>
      </div>
      <section className="surface panel stack" aria-label="Resume editor and preview">
        <div className="section-bar"><h2 className="heading-6">Resume preview</h2>
          {version && <span className={"badge " + (version.status === "approved" ? "positive" : "")}>{version.status}</span>}</div>
        <Field label="Saved resume versions"><select value={version?.id ?? ""} disabled={!!busy}
          onChange={(event) => changeVersion(event.target.value)}>
          <option value="">Choose a saved version</option>{versions.data?.filter((item) => !applicationJob || String(item.job_id) === applicationJob)
            .map((item) => <option key={item.id} value={item.id}>{item.title} · {item.status}</option>)}
        </select></Field>
        {versions.error && <Notice error={versions.error} retry={versions.reload} />}
        {version && fields ? <>
          <p className="caption-4 muted">Generation method · {methods[version.method]}{dirty && " · Unsaved changes"}</p>
          <Field label="Compare with original resume"><select value={original} onChange={(event) => setOriginal(event.target.value)}>
            <option value="">Preview only</option>
            {documents.data?.filter((document) => document.document_type === "resume").map((document) =>
              <option key={document.id} value={document.id}>{document.name}</option>)}
          </select></Field>
          <div className={original ? "studio-comparison" : "stack"}>
            {original && <section><h3 className="title-4">Original extracted text</h3><OriginalText id={original} /></section>}
            {!dirty ? <section className="stack"><h3 className="title-4">Generated A4 PDF preview</h3>
              <iframe src={"/api/resume/versions/" + version.id + "/preview?rev=" + version.revision} className="application-pdf" title="Generated resume PDF preview" />
              <details className="studio-detail"><summary className="caption-4 muted">Structured text preview</summary><Paper fields={fields} template={template} /></details>
            </section> : <Paper fields={fields} template={template} />}
          </div>
          <Field label="Resume title"><input required maxLength={240} value={title} onChange={(event) => { setTitle(event.target.value); setDirty(true); }} /></Field>
          <div className="stack" aria-label="Editable resume sections">
            {sections.map((section) => <details className="studio-detail" key={section}>
              <summary className="title-4">{sectionLabels[section]} · {rows(fields[section]).length}</summary>
              <Field label={"Edit " + sectionLabels[section]}>
                <textarea rows={4} value={fields[section]} onChange={(event) => { setFields({ ...fields, [section]: event.target.value }); setDirty(true); }} />
              </Field>
              {rows(fields[section]).map((line, index) => {
                const stored = version.content[section].find((claim) => claim.text === line);
                return stored?.citations.length ? <details key={index}><summary className="caption-4 muted wrap">Evidence for {line}</summary>
                  {stored.citations.map((citation) => <CitationView citation={citation} key={citation.evidence_id} />)}</details>
                  : <p key={index} className="caption-4 muted wrap">Needs supporting evidence · {line}</p>;
              })}
            </details>)}
          </div>
          <details className="studio-detail"><summary className="title-3">Why this version changed</summary>
            <ul className="body-6">{version.explanation.map((item) => <li key={item}>{item}</li>)}</ul></details>
          {dirty && <p className="caption-4 muted">Save changes to refresh the quality report and approval state.</p>}
          <QualityReport quality={version.quality} />
          <div className="actions">
            {control("save", "Save resume version", !dirty || !title.trim(), "primary")}
            {control("approve", <><CheckCircleIcon size={16} /> Approve for export</>, dirty || version.status === "approved")}
            {control("reject", "Reject draft", dirty || version.status === "rejected")}
            {control("duplicate", "Duplicate version", dirty)}
            {control("delete", "Delete version", false, "danger")}
          </div>
          <div className="studio-regenerate">
            <Field label="Section to regenerate"><select value={regenerate} onChange={(event) => setRegenerate(event.target.value as Section)}><Options values={sectionLabels} /></select></Field>
            {control("regenerate", <><ArrowClockwiseIcon size={16} /> Regenerate section</>, dirty || (external && !consent))}
          </div>
          {version.status === "approved" && !dirty && <div className="actions">
            {(["pdf", "docx"] as const).map((format) => <a key={format} className="button button-sm" download
              href={"/api/resume/versions/" + version.id + "/export/" + format}><DownloadSimpleIcon size={17} /> Download {format.toUpperCase()}</a>)}
            {version.job_id && <Link className="text-link button-sm" href={"/applications/" + version.job_id}>Attach in application tracker</Link>}
          </div>}
        </> : <Empty icon={<FileTextIcon size={22} />} title="No resume open" text="Analyze a job and generate a draft, or open a previous version." />}
      </section>
    </div>
  </>;
}

export default function ResumeStudio({ applicationJob }: { applicationJob?: string }) {
  return <Suspense fallback={<Notice />}><Studio applicationJob={applicationJob} /></Suspense>;
}
