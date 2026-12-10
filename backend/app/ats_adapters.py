from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from .discovery.providers import DiscoveryError, safe_application_url


SENSITIVE_OR_UNKNOWN_TERMS = (
    "ctc", "salary", "compensation", "pay", "stipend", "expectation",
    "notice", "availability", "available", "start date", "join",
    "visa", "sponsor", "authorized", "authorization", "work permit", "citizen",
    "relocat", "work from office", "onsite", "on-site", "comfortable", "commute",
    "gender", "race", "ethnicity", "veteran", "disability", "pronoun", "hispanic",
    "declare", "declaration", "consent", "privacy", "acknowledge", "terms",
)


def _clean(text: str | None) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("✱", " ").replace("*", " ")).strip()


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]{3,}", text.lower()) if t not in {"the", "and", "for", "with", "you", "your", "are", "this", "that", "have", "from"}}


@dataclass(frozen=True)
class ATSAdapter:
    key: str
    display_name: str
    hosts: tuple[str, ...]
    support_tier: str = "beta"

    def matches(self, url: str) -> bool:
        try:
            checked = safe_application_url(url)
        except DiscoveryError:
            return False
        host = (urlparse(checked).hostname or "").lower()
        return any(host == item or host.endswith("." + item) for item in self.hosts)

    def form_wait_selector(self) -> str:
        return "form input, form textarea, form select"

    def submit_button_selectors(self) -> tuple[str, ...]:
        return ('button[type="submit"]', 'input[type="submit"]')

    def detect_blockers_js(self) -> str:
        return """() => {
            const text = (document.body?.innerText || '').toLowerCase();
            const hasPassword = Array.from(document.querySelectorAll('input[type="password"]')).some(el => {
                const r = el.getBoundingClientRect();
                return r.width > 0 && r.height > 0;
            });
            if (hasPassword) return {blocked: true, reason: 'Sign in in Chrome to continue this application.'};
            const visibleCaptcha = Array.from(document.querySelectorAll(
                'iframe[src*="hcaptcha"], iframe[src*="recaptcha"], iframe[src*="turnstile"], .cf-turnstile'
            )).some(el => {
                const src = (el.getAttribute('src') || '').toLowerCase();
                if (src.includes('invisible')) return false;
                const r = el.getBoundingClientRect();
                const style = getComputedStyle(el);
                if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
                if (r.width <= 0 || r.height <= 0) return false;
                const parent = el.parentElement;
                if (parent && parent.id === 'h-captcha' && parent.getBoundingClientRect().height <= 0) return false;
                // Ignore invisible full-viewport challenge overlay containers unless visibly active on top
                return r.width >= 40 && r.height >= 40 && r.width < 900;
            });
            if (visibleCaptcha) return {blocked: true, reason: 'Complete the visible verification check in Chrome before continuing.'};
            if (text.includes('access denied') || text.includes('verify you are human') || text.includes('attention required')) {
                return {blocked: true, reason: 'The site is showing a verification or access check. Review Chrome and continue manually.'};
            }
            return {blocked: false, reason: null};
        }"""

    def detect_fields_js(self) -> str:
        return """() => {
            const controls = [];
            const seen = new Set();
            const els = document.querySelectorAll('form input, form textarea, form select');
            let idx = 0;
            for (const el of els) {
                const type = (el.getAttribute('type') || el.tagName.toLowerCase()).toLowerCase();
                if (type === 'hidden' || type === 'submit' || type === 'button' || type === 'reset') continue;
                const qRoot = el.closest('li.application-question, li, .application-question, .field, .form-field, [data-field-id]');
                let labelText = '';
                if (el.id) {
                    const forLbl = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
                    if (forLbl) labelText = forLbl.innerText || '';
                }
                if (!labelText && qRoot) {
                    const candidate = qRoot.querySelector('.application-label, label, .label, legend, p, span');
                    if (candidate && !candidate.contains(el)) labelText = candidate.innerText || '';
                }
                if (!labelText) {
                    const wrap = el.closest('label');
                    if (wrap) {
                        const clone = wrap.cloneNode(true);
                        clone.querySelectorAll('input, textarea, select, button, .application-field, .resume-upload-working, .resume-upload-failure, .resume-upload-success, .location-results, [role="status"]').forEach(n => n.remove());
                        labelText = clone.innerText || '';
                    }
                }
                if (!labelText && qRoot) {
                    const clone = qRoot.cloneNode(true);
                    clone.querySelectorAll('input, textarea, select, button, .application-field, .visible-resume-upload, .application-additional, .resume-upload-working, .resume-upload-failure, .resume-upload-success, .location-results, [role="status"]').forEach(n => n.remove());
                    labelText = clone.innerText || '';
                }
                const cleanLabel = labelText.replace(/[✱*]/g, ' ').replace(/\\s+/g, ' ').trim();
                const name = el.getAttribute('name') || '';
                const dedupKey = (type === 'radio' ? 'radio:' + name : 'ctrl:' + idx);
                if (type === 'radio' && seen.has(dedupKey)) continue;
                seen.add(dedupKey);
                el.setAttribute('data-hp-idx', String(idx));
                const r = el.getBoundingClientRect();
                controls.push({
                    idx,
                    selector: '[data-hp-idx="' + idx + '"]',
                    tag: el.tagName.toLowerCase(),
                    type,
                    name,
                    id: el.id || '',
                    label: cleanLabel.slice(0, 220),
                    placeholder: el.getAttribute('placeholder') || '',
                    aria_label: el.getAttribute('aria-label') || '',
                    required: !!(el.required || el.hasAttribute('required') || el.getAttribute('aria-required') === 'true'
                        || (qRoot && qRoot.querySelector('.required, .required-field'))
                        || (qRoot && (qRoot.innerText || '').includes('✱'))),
                    visible: type === 'file' ? true : (r.width > 0 && r.height > 0),
                    accept: el.getAttribute('accept') || '',
                    value: type === 'file' ? Array.from(el.files || []).map(f => f.name).join(', ') : (el.value || ''),
                    options: el.tagName === 'SELECT' ? Array.from(el.options).map(o => ({value: o.value, text: o.text.trim()})) : [],
                });
                idx += 1;
            }
            const submitTexts = Array.from(document.querySelectorAll('form button, form input[type="submit"], #btn-submit')).map(
                b => ({id: b.id || '', text: (b.innerText || b.value || '').trim()})
            );
            return {url: location.href, title: document.title, controls, submitTexts};
        }"""

    def classify_field(
        self,
        control: dict[str, Any],
        candidate: dict[str, str],
        review_values: dict[str, str],
        question_answer: dict[str, str],
    ) -> dict[str, Any]:
        name = (control.get("name") or "").strip()
        name_l = name.lower()
        label = _clean(control.get("label") or control.get("aria_label") or control.get("placeholder") or name)
        label_l = label.lower()
        ctrl_type = (control.get("type") or "").lower()
        required = bool(control.get("required"))

        # Explicit user overrides stored directly under exact field key or label match
        explicit_value = None
        for key_candidate in (name, label):
            if key_candidate and review_values.get(key_candidate):
                explicit_value = review_values[key_candidate].strip()
                break

        if ctrl_type == "file" or name_l == "resume" or "resume" in label_l or "curriculum vitae" in label_l:
            return {
                "kind": "upload",
                "key": "resume",
                "label": label or "Resume/CV",
                "required": True if "resume" in name_l or required else required,
                "source": "approved_resume_pdf",
                "value": None,
                "flag_reason": None,
            }

        # Sensitive or employer-specific prompts must never be guessed unless user answered explicitly
        if any(term in label_l for term in SENSITIVE_OR_UNKNOWN_TERMS):
            if explicit_value:
                return {"kind": "fill", "key": name or label, "label": label, "required": required,
                        "source": "user_review_values", "value": explicit_value, "flag_reason": None}
            return {"kind": "flag", "key": name or label, "label": label, "required": required,
                    "source": None, "value": None,
                    "flag_reason": "Unknown or employer-specific requirement. Answer and verify directly in Chrome."}

        if name_l in {"name", "full_name", "fullname"} or label_l in {"full name", "name"}:
            val = explicit_value or candidate.get("name")
            if val:
                return {"kind": "fill", "key": "name", "label": label or "Full name", "required": required,
                        "source": "verified_profile", "value": val, "flag_reason": None}
            return {"kind": "flag", "key": "name", "label": label or "Full name", "required": required,
                    "source": None, "value": None, "flag_reason": "Full name is missing from candidate profile."}

        if name_l == "email" or ctrl_type == "email" or "email" in label_l:
            val = explicit_value or candidate.get("email")
            if val:
                return {"kind": "fill", "key": "email", "label": label or "Email", "required": required,
                        "source": "verified_profile", "value": val, "flag_reason": None}
            return {"kind": "flag", "key": "email", "label": label or "Email", "required": required,
                    "source": None, "value": None, "flag_reason": "Email is missing from candidate profile."}

        if name_l == "phone" or ctrl_type == "tel" or "phone" in label_l or "mobile" in label_l:
            val = explicit_value or candidate.get("phone")
            if val:
                return {"kind": "fill", "key": "phone", "label": label or "Phone", "required": required,
                        "source": "verified_profile", "value": val, "flag_reason": None}
            return {"kind": "flag", "key": "phone", "label": label or "Phone", "required": required,
                    "source": None, "value": None, "flag_reason": "Phone number is missing from candidate profile."}

        if name_l in {"location", "current_location"} or "current location" in label_l or label_l == "location":
            val = review_values.get("current_location") or explicit_value
            if val:
                return {"kind": "fill", "key": "current_location", "label": label or "Current location", "required": required,
                        "source": "user_review_values", "value": val, "flag_reason": None}
            return {"kind": "flag", "key": "current_location", "label": label or "Current location", "required": required,
                    "source": None, "value": None,
                    "flag_reason": "Current city/address is not automatically inferred from preferred locations."}

        if name_l in {"org", "company", "current_company"} or "current company" in label_l or "current organization" in label_l:
            val = explicit_value or candidate.get("current_company")
            if val:
                return {"kind": "fill", "key": "current_company", "label": label or "Current company", "required": required,
                        "source": "verified_experience", "value": val, "flag_reason": None}
            return {"kind": "flag", "key": "current_company", "label": label or "Current company", "required": required,
                    "source": None, "value": None, "flag_reason": "No current employer is set; verify what to enter here."}

        if "linkedin" in name_l or "linkedin" in label_l:
            val = explicit_value or candidate.get("linkedin")
            if val:
                return {"kind": "fill", "key": "linkedin", "label": label or "LinkedIn URL", "required": required,
                        "source": "verified_links", "value": val, "flag_reason": None}
            return {"kind": "flag", "key": "linkedin", "label": label or "LinkedIn URL", "required": required,
                    "source": None, "value": None, "flag_reason": "LinkedIn URL is not recorded in Candidate Links."}

        if "github" in name_l or "github" in label_l:
            val = explicit_value or candidate.get("github")
            if val:
                return {"kind": "fill", "key": "github", "label": label or "GitHub URL", "required": required,
                        "source": "verified_links", "value": val, "flag_reason": None}
            return {"kind": "flag", "key": "github", "label": label or "GitHub URL", "required": required,
                    "source": None, "value": None, "flag_reason": "GitHub URL is not recorded in Candidate Links."}

        if "portfolio" in name_l or "portfolio" in label_l or "website" in label_l or name_l == "urls[other]":
            val = explicit_value or candidate.get("portfolio")
            if val:
                return {"kind": "fill", "key": "portfolio", "label": label or "Portfolio URL", "required": required,
                        "source": "verified_links", "value": val, "flag_reason": None}
            return {"kind": "flag", "key": "portfolio", "label": label or "Portfolio URL", "required": required,
                    "source": None, "value": None, "flag_reason": "Portfolio URL is not recorded in Candidate Links."}

        if "graduation" in label_l or "grad year" in label_l:
            val = explicit_value or candidate.get("graduation")
            if val:
                return {"kind": "fill", "key": "graduation", "label": label, "required": required,
                        "source": "verified_education", "value": val, "flag_reason": None}

        if any(term in label_l for term in ("university", "college", "school", "institution")):
            val = explicit_value or candidate.get("institution")
            if val:
                return {"kind": "fill", "key": "institution", "label": label, "required": required,
                        "source": "verified_education", "value": val, "flag_reason": None}

        # Check approved package screening answer only on tight match
        q_text = _clean(question_answer.get("question"))
        a_text = (question_answer.get("answer") or "").strip()
        if q_text and a_text and explicit_value is None:
            q_tokens = _tokens(q_text)
            l_tokens = _tokens(label)
            if q_tokens and l_tokens and (len(q_tokens & l_tokens) / max(len(l_tokens), 1)) >= 0.6:
                return {"kind": "fill", "key": name or label, "label": label, "required": required,
                        "source": "reviewed_screening_answer", "value": a_text, "flag_reason": None}

        if explicit_value:
            return {"kind": "fill", "key": name or label, "label": label, "required": required,
                    "source": "user_review_values", "value": explicit_value, "flag_reason": None}

        return {
            "kind": "flag",
            "key": name or label,
            "label": label or name or "Additional question",
            "required": required,
            "source": None,
            "value": None,
            "flag_reason": "No verified answer matches this form question. Review and answer manually.",
        }

    def build_plan(
        self,
        controls: list[dict[str, Any]],
        candidate: dict[str, str],
        review_values: dict[str, str] | None = None,
        question_answer: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        review_values = review_values or {}
        question_answer = question_answer or {}
        actions: list[dict[str, Any]] = []
        fields: list[dict[str, Any]] = []
        flagged: list[dict[str, Any]] = []

        for control in controls:
            if not control.get("visible", True) and control.get("type") != "file":
                continue
            decision = self.classify_field(control, candidate, review_values, question_answer)
            entry = {
                "selector": control.get("selector"),
                "name": control.get("name") or "",
                "label": decision["label"],
                "type": control.get("type") or control.get("tag") or "text",
                "required": bool(control.get("required") or decision["required"]),
                "status": "pending" if decision["kind"] in {"upload", "fill"} else "flagged",
                "source": decision["source"],
                "value_preview": (decision["value"][:80] + "..." if decision["value"] and len(decision["value"]) > 80 else decision["value"]),
                "reason": decision["flag_reason"],
            }
            fields.append(entry)
            if decision["kind"] in {"upload", "fill"}:
                actions.append({
                    "kind": decision["kind"],
                    "selector": control.get("selector"),
                    "key": decision["key"],
                    "name": control.get("name") or "",
                    "label": decision["label"],
                    "source": decision["source"],
                    "value": decision["value"],
                })
            else:
                flagged.append({
                    "name": control.get("name") or "",
                    "label": decision["label"],
                    "required": bool(control.get("required") or decision["required"]),
                    "reason": decision["flag_reason"],
                })

        # Ensure resume upload executes first so ATS resume-parsers settle before we verify/fill contact fields.
        actions.sort(key=lambda item: 0 if item["kind"] == "upload" else 1)
        return {"platform": self.display_name, "adapter": self.key, "support_tier": self.support_tier,
                "fields": fields, "actions": actions, "flagged": flagged}


class LeverAdapter(ATSAdapter):
    def __init__(self) -> None:
        super().__init__(key="lever", display_name="Lever", hosts=("jobs.lever.co",), support_tier="full")

    def form_wait_selector(self) -> str:
        return "form#application-form, form[action*='apply'], #resume-upload-input"

    def submit_button_selectors(self) -> tuple[str, ...]:
        return ("#btn-submit", "button[type='submit']")


class GreenhouseAdapter(ATSAdapter):
    def __init__(self) -> None:
        super().__init__(key="greenhouse", display_name="Greenhouse",
                         hosts=("boards.greenhouse.io", "job-boards.greenhouse.io"), support_tier="beta")


class AshbyAdapter(ATSAdapter):
    def __init__(self) -> None:
        super().__init__(key="ashby", display_name="Ashby", hosts=("jobs.ashbyhq.com",), support_tier="beta")


class WorkableAdapter(ATSAdapter):
    def __init__(self) -> None:
        super().__init__(key="workable", display_name="Workable", hosts=("apply.workable.com",), support_tier="beta")


ADAPTERS: tuple[ATSAdapter, ...] = (
    LeverAdapter(),
    GreenhouseAdapter(),
    AshbyAdapter(),
    WorkableAdapter(),
)


def adapter_for_url(url: str) -> ATSAdapter | None:
    try:
        safe_application_url(url)
    except DiscoveryError:
        return None
    for adapter in ADAPTERS:
        if adapter.matches(url):
            return adapter
    return None
