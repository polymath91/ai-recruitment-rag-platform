import asyncio
import http.server
import threading

import pytest
from app.ats_adapters import LeverAdapter, adapter_for_url
from app.browser_engine import BrowserEngine, BrowserIssue, chrome_executable
from app.resume.exporting import make_pdf


def test_adapter_registry_matches_supported_ats_hosts():
    lever = adapter_for_url("https://jobs.lever.co/hevodata/993a3ed3-3014-432f-b0f4-28d300d58d9a/apply")
    assert isinstance(lever, LeverAdapter)
    assert lever.support_tier == "full"
    assert adapter_for_url("https://boards.greenhouse.io/acme/jobs/123").key == "greenhouse"
    assert adapter_for_url("https://jobs.ashbyhq.com/acme/123").key == "ashby"
    assert adapter_for_url("https://apply.workable.com/acme/j/123/").key == "workable"
    assert adapter_for_url("https://careers.unknown-example.invalid/apply") is None


def test_lever_plan_maps_verified_fields_and_flags_unknowns():
    adapter = LeverAdapter()
    controls = [
        {"selector": '[data-hp-idx="0"]', "tag": "input", "type": "file", "name": "resume", "label": "Resume/CV", "required": True, "visible": True},
        {"selector": '[data-hp-idx="1"]', "tag": "input", "type": "text", "name": "name", "label": "Full name", "required": True, "visible": True},
        {"selector": '[data-hp-idx="2"]', "tag": "input", "type": "email", "name": "email", "label": "Email", "required": True, "visible": True},
        {"selector": '[data-hp-idx="3"]', "tag": "input", "type": "text", "name": "phone", "label": "Phone", "required": True, "visible": True},
        {"selector": '[data-hp-idx="4"]', "tag": "input", "type": "text", "name": "location", "label": "Current location", "required": False, "visible": True},
        {"selector": '[data-hp-idx="5"]', "tag": "input", "type": "text", "name": "org", "label": "Current company", "required": True, "visible": True},
        {"selector": '[data-hp-idx="6"]', "tag": "input", "type": "text", "name": "urls[LinkedIn]", "label": "LinkedIn URL", "required": False, "visible": True},
        {"selector": '[data-hp-idx="7"]', "tag": "input", "type": "text", "name": "cards[x][field0]", "label": "Current CTC", "required": True, "visible": True},
        {"selector": '[data-hp-idx="8"]', "tag": "textarea", "type": "textarea", "name": "cards[x][field1]", "label": "Expected CTC", "required": True, "visible": True},
        {"selector": '[data-hp-idx="9"]', "tag": "textarea", "type": "textarea", "name": "cards[x][field2]", "label": "Notice Period", "required": True, "visible": True},
    ]
    candidate = {
        "name": "Aarav Rao",
        "email": "aarav@example.org",
        "phone": "9000012345",
        "current_company": "InCircle",
        "github": "https://github.com/example-aarav",
        "portfolio": "https://example.org",
    }
    plan = adapter.build_plan(controls, candidate, review_values={}, question_answer={})

    action_keys = [a["key"] for a in plan["actions"]]
    assert action_keys[0] == "resume"
    assert set(action_keys) == {"resume", "name", "email", "phone", "current_company"}

    flagged_labels = {item["label"] for item in plan["flagged"]}
    assert flagged_labels == {"Current location", "LinkedIn URL", "Current CTC", "Expected CTC", "Notice Period"}

    # Supplying explicit user review values unlocks location without affecting salary/notice protections
    plan_with_loc = adapter.build_plan(controls, candidate, review_values={"current_location": "Hyderabad, India"}, question_answer={})
    assert "current_location" in {a["key"] for a in plan_with_loc["actions"]}
    assert {"Current CTC", "Expected CTC", "Notice Period"} <= {item["label"] for item in plan_with_loc["flagged"]}


def test_chrome_executable_rejects_non_chrome_override(monkeypatch, tmp_path):
    fake_opera = tmp_path / "opera.exe"
    fake_opera.write_text("stub", encoding="utf-8")
    monkeypatch.setenv("HIREPILOT_CHROME_PATH", str(fake_opera))
    with pytest.raises(BrowserIssue):
        chrome_executable()


from test_agent import local  # noqa: F401
from test_resume import PROFILE, add_job


def test_open_apply_requires_approved_resume_and_supported_host(local):
    api, _, _, _ = local
    assert api.put("/api/profile", json=PROFILE).is_success
    job_id = add_job(
        api,
        title="SDE Intern",
        company="UnknownCo",
        required_skills=["Python"],
        description="Required Skills: Python",
        minimum_years=0,
        application_url="https://careers.unknown-example.invalid/apply",
    )
    assert api.post("/api/application-queue", json={"job_ids": [job_id]}).is_success
    draft = api.post(f"/api/application-queue/{job_id}/prepare").raise_for_status().json()
    assert draft["ats_supported"] is False

    # Unapproved resume -> 409
    r1 = api.post(f"/api/application-queue/{job_id}/open/apply",
                  json={"revision": draft["revision"], "confirmed": True})
    assert r1.status_code == 409

    # Approve resume -> unsupported host cleanly instructs manual Chrome fallback (422)
    approved = api.post(
        f"/api/application-queue/{job_id}/approve-resume",
        json={"revision": draft["revision"], "confirmed": True, "resume_revision": draft["resume"]["revision"]},
    ).raise_for_status().json()
    r2 = api.post(f"/api/application-queue/{job_id}/open/apply",
                  json={"revision": approved["revision"], "confirmed": True})
    assert r2.status_code == 422

    # Lever job detects ats_supported=True
    lever_job = add_job(
        api,
        title="Associate SDE Intern",
        company="LeverExample",
        required_skills=["Python"],
        description="Required Skills: Python",
        minimum_years=0,
        application_url="https://jobs.lever.co/exampleco/993a3ed3-3014-432f-b0f4-28d300d58d9a/apply",
    )
    api.post("/api/application-queue", json={"job_ids": [lever_job]})
    lever_q = api.get(f"/api/application-queue/{lever_job}").raise_for_status().json()
    assert lever_q["ats_supported"] is True
    assert lever_q["ats_platform"] == "Lever"


def test_lever_ats_fill_against_local_lever_fixture(tmp_path):
    submitted = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            return

        def do_GET(self):
            html = """<!doctype html><html><head><title>Lever Fixture</title></head><body>
            <form id="application-form" action="/submit" method="post">
              <ul>
                <li class="application-question resume"><label>Resume/CV ✱
                  <div class="application-field"><input type="file" id="resume-upload-input" name="resume"></div></label></li>
                <li class="application-question"><label>Full name ✱
                  <div class="application-field"><input type="text" name="name" required></div></label></li>
                <li class="application-question"><label>Email ✱
                  <div class="application-field"><input type="email" name="email" required></div></label></li>
                <li class="application-question"><label>Phone ✱
                  <div class="application-field"><input type="text" name="phone" required></div></label></li>
                <li class="application-question"><label>Current company ✱
                  <div class="application-field"><input type="text" name="org" required></div></label></li>
                <li class="application-question"><label>LinkedIn URL
                  <div class="application-field"><input type="text" name="urls[LinkedIn]"></div></label></li>
                <li class="application-question custom-question"><div>Current CTC ✱</div>
                  <div class="application-field required-field"><input type="text" name="cards[1][field0]" required></div></li>
              </ul>
              <button type="button" id="btn-submit" onclick="fetch('/submit',{method:'POST'})">SUBMIT APPLICATION</button>
            </form>
            <script>
              // Simulate Lever resume parser asynchronously writing a blank/partial override cleanly resolved by post-fill check
              document.getElementById('resume-upload-input').addEventListener('change', () => {
                setTimeout(() => { document.querySelector('input[name="phone"]').value = 'stale-overwrite'; }, 100);
              });
            </script>
            </body></html>"""
            body = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            submitted.append(self.path)
            self.send_response(200)
            self.end_headers()

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    pdf_bytes = make_pdf({"summary": [{"text": "Fictional candidate summary."}],
                          "skills": [{"text": "Languages: Python"}],
                          "experience": [], "education": []}, "classic", True)
    engine = BrowserEngine(profile_dir=tmp_path / "chrome-profile")
    adapter = LeverAdapter()

    async def exercise():
        try:
            url = f"http://127.0.0.1:{port}/apply"
            result = await engine.apply_ats_job(
                url,
                adapter,
                {
                    "candidate": {
                        "name": "Nihar Example",
                        "email": "nihar@example.org",
                        "phone": "9999900000",
                        "current_company": "Example Org",
                    },
                    "review_values": {},
                    "question_answer": {},
                },
                {"name": "Nihar_Hevo_Resume.pdf", "mimeType": "application/pdf", "buffer": pdf_bytes},
                highlight=False,
            )
            snap = engine.snapshot()
            frame_preview = engine.frame_bytes(snap["frame"])
            # Re-verify phone recovered from simulated async parser overwrite
            phone_val = await engine.page.locator('input[name="phone"]').input_value()
            ctc_val = await engine.page.locator('input[name="cards[1][field0]"]').input_value()
            return result, snap, frame_preview, phone_val, ctc_val
        finally:
            await engine.close()
            if engine.playwright:
                await engine.playwright.stop()

    try:
        result, snap, frame_preview, phone_val, ctc_val = asyncio.run(exercise())
        assert "before submission" in snap["step"].lower()
        assert "before submission" in result.lower()
        assert snap["mode"] == "ats"
        assert snap["resume_status"]["uploaded"] is True
        assert snap["resume_status"]["filename"] == "Nihar_Hevo_Resume.pdf"
        assert snap["frame"] is not None
        assert frame_preview is not None and frame_preview[:2] == b"\xff\xd8"  # Valid JPEG screenshot
        assert phone_val == "9999900000"
        assert ctc_val == ""  # Never fabricated
        assert {"LinkedIn URL", "Current CTC"} <= {m["label"] for m in snap["missing"]}
        assert submitted == []  # Never clicked submit
    finally:
        server.shutdown()
        server.server_close()
