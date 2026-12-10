from base64 import b64encode
from hashlib import sha256


FIELDS = {
    "name": ("Full name", "text"), "email": ("Email", "email"), "phone": ("Phone", "tel"),
    "education": ("Education", "text"), "graduation": ("Graduation year", "text"),
    "experience": ("Experience", "textarea"), "skills": ("Technical skills", "text"),
    "portfolio": ("Portfolio URL", "url"), "github": ("GitHub URL", "url"),
    "screening": ("Describe a relevant project", "textarea"), "resume": ("Resume PDF", "file"),
    "work_mode": ("Preferred arrangement", "select"), "acknowledge": ("Review my draft before continuing", "checkbox"),
    "current_location": ("Current location", "text"),
}
REQUIRED = {"name", "email", "phone", "education", "graduation", "screening", "resume", "work_mode", "acknowledge"}
SCRIPT = """
const form = document.querySelector('form');
const review = document.querySelector('[data-stage="review"]');
document.querySelector('[data-action="review"]').onclick = () => {
  if (!form.reportValidity()) return;
  const summary = review.querySelector('dl'); summary.replaceChildren();
  for (const field of form.querySelectorAll('[data-field]')) {
    const label = document.createElement('dt'); label.textContent = field.labels[0].childNodes[0].textContent;
    const value = document.createElement('dd');
    value.textContent = field.type === 'file' ? field.files[0]?.name : field.type === 'checkbox' ? (field.checked ? 'Yes' : 'No') : field.value;
    summary.append(label, value);
  }
  form.hidden = true; review.hidden = false;
  document.querySelector('#review-heading').focus();
};
document.querySelector('[data-action="back"]').onclick = () => { review.hidden = true; form.hidden = false; };
form.addEventListener('submit', (event) => event.preventDefault());
"""
STYLE = "body{font:17px system-ui;color:#263042;background:#f5f6f8;margin:32px}main{max-width:720px;margin:auto;background:white;padding:28px;border-radius:12px}label{display:block;margin:12px 0}input:not([type=checkbox]),textarea,select{display:block;width:100%;box-sizing:border-box;padding:8px;margin-top:4px;font:inherit}button{padding:9px 16px;font:inherit}small{color:#40516b}"
MOCK_SUBMIT = """
const submit = document.querySelector('[data-action="submit-local"]');
submit.onclick = async () => {
  submit.disabled = true;
  const notice = document.querySelector('[data-receipt]');
  try {
    const file = form.elements.resume.files[0];
    const sha = await crypto.subtle.digest('SHA-256', await file.arrayBuffer());
    const resume_sha = Array.from(new Uint8Array(sha), e => e.toString(16).padStart(2, '0')).join('');
    const values = Object.fromEntries(Array.from(form.querySelectorAll('[data-field]'))
      .filter(e => e.type !== 'file' && e.type !== 'checkbox' && e.value).map(e => [e.name, e.value]));
    const response = await fetch(location.pathname, {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({values, resume_sha, acknowledged:form.elements.acknowledge.checked})});
    if (!response.ok) throw new Error();
    const result = await response.json();
    notice.textContent = result.reference;
  } catch { notice.textContent = 'The synthetic submission was rejected.'; submit.disabled = false; }
};
"""


def portal_document(*, allow_test_submission=False):
    fields = []
    for key, (label, kind) in FIELDS.items():
        if key == "current_location" and not allow_test_submission:
            continue
        required = key in REQUIRED or key == "current_location"
        attributes = f'id="{key}" data-field="{key}" name="{key}"' + (" required" if required else "")
        if kind == "select":
            element = f'<select {attributes}><option value="">Choose</option><option value="remote">Remote</option><option value="hybrid">Hybrid</option><option value="onsite">On site</option></select>'
        elif kind == "textarea":
            element = f'<textarea {attributes} rows="3"></textarea>'
        else:
            accept = ' accept="application/pdf"' if kind == "file" else ""
            element = f'<input {attributes} type="{kind}"{accept}>'
        fields.append(f'<label for="{key}">{label}{" *" if required else ""}{element}</label>')
    digest = lambda value: b64encode(sha256(value.encode()).digest()).decode()
    script = SCRIPT + (MOCK_SUBMIT if allow_test_submission else "")
    submit = ('<button type="button" data-action="submit-local">Confirm local test submission</button><p role="status" data-receipt></p>'
              if allow_test_submission else "<p>This demonstration portal has no submission action.</p>")
    csp = f"default-src 'none'; script-src 'sha256-{digest(script)}'; style-src 'sha256-{digest(STYLE)}'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'"
    if allow_test_submission:
        csp += "; connect-src 'self'"
    return ("<!doctype html><html lang='en'><meta charset='utf-8'><title>HirePilot local application portal</title>"
            f"<style>{STYLE}</style><main data-hirepilot-portal='v1'><small>Local demonstration · Fictional vacancy</small>"
            "<h1>Software Engineer Internship</h1><p>Example Studio</p><form data-stage='application' autocomplete='off'>"
            + "".join(fields) + "<button type='button' data-action='review'>Review application</button></form>"
            "<section data-stage='review' hidden><h2 id='review-heading' tabindex='-1'>Review application</h2>"
            "<p>The draft is ready for review.</p><dl></dl>" + submit +
            f"<button type='button' data-action='back'>Back to form</button></section></main><script>{script}</script></html>"), csp
