from datetime import date, timedelta
from io import BytesIO
from xml.sax.saxutils import escape

import pytest
from reportlab.pdfgen.canvas import Canvas
from sqlalchemy.orm import Session

from app import repository
from test_agent import local
from test_resume import PROFILE, add_job
from test_vault import docx_bytes


RESUME = ["Avery Example", "avery@example.com | +91 98765 43210", "Portfolio https://avery.example.org",
          "https://github.com/avery-example", "Technical Skills", "Python, SQL", "Education",
          "Example University", "Bachelor of Computer Science", "Expected 2027", "Projects",
          "Inventory Tool: Built a Python and SQL tool.", "Experience",
          "Software Intern | Example Studio | 2024-01-02 to 2024-05-03 | Maintained tests.",
          "Another role | Another Studio | May 2025 to June 2025"]


def upload_resume(api, kind, lines=RESUME):
    if kind == "pdf":
        output = BytesIO()
        pdf = Canvas(output)
        text = pdf.beginText(40, 760)
        for line in lines:
            text.textLine(line)
        pdf.drawText(text)
        pdf.save()
        payload = output.getvalue()
    else:
        prefix = '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
        body = "".join(f"<w:p><w:r><w:t>{escape(line)}</w:t></w:r></w:p>" for line in lines)
        payload = docx_bytes(prefix + body + "</w:body></w:document>")
    return api.post("/api/profile/resume-preview", headers={"X-Document-Name": f"resume.{kind}",
                    "Content-Type": "application/octet-stream"}, content=payload)


@pytest.mark.parametrize("kind", ["pdf", "docx"])
def test_preview_and_save_do_not_modify_vault_or_invent_dates(local, kind):
    api, _, _, _ = local
    preview = upload_resume(api, kind).raise_for_status().json()
    found = preview["extracted"]
    assert found["name"] == "Avery Example" and found["email"] == "avery@example.com"
    assert found["phone"] == "+91 98765 43210" and found["skills"] == ["Python", "SQL"]
    assert found["education"][0]["graduation_year"] == 2027
    assert found["experience"][0]["start_date"] == "2024-01-02" and len(found["experience"]) == 1
    assert found["projects"][0]["name"] == "Inventory Tool"
    assert any("May 2025" in item["text"] for item in preview["unmatched"])
    assert api.get("/api/profile").json() is None and api.get("/api/vault/documents").json() == []
    payload = {"profile": found, "links": preview["links"], "revision": preview["revision"]}
    assert api.put("/api/profile/resume-review", json=payload).is_success
    assert api.get("/api/profile").json()["name"] == found["name"]
    assert api.get("/api/application-center/profile-links").json()["github"] == "https://github.com/avery-example"
    assert api.get("/api/vault/documents").json() == []
    assert api.put("/api/profile/resume-review", json=payload).status_code == 409


def test_review_preserves_existing_profile_and_blocks_stale_overwrites(local):
    api, _, engine, _ = local
    profile = PROFILE | {"job_type": "internship", "freshness_days": 7}
    saved = api.put("/api/profile", json=profile).raise_for_status().json()
    with Session(engine) as session:
        ids = [entry.id for entry in repository.get_profile(session).projects]
    preview = upload_resume(api, "docx").raise_for_status().json()
    assert preview["saved"] == saved and preview["extracted"]["name"] != saved["name"]
    updated = saved | {"phone": "+91 98765 43210"}
    assert api.put("/api/profile/resume-review", json={"profile": updated, "links": {}, "revision": preview["revision"]}).is_success
    with Session(engine) as session:
        assert [entry.id for entry in repository.get_profile(session).projects] == ids
    assert api.put("/api/profile", json=PROFILE).raise_for_status().json()["freshness_days"] == 7
    assert upload_resume(api, "pdf", [""]).status_code == 422
    assert api.post("/api/profile/resume-preview", headers={"X-Document-Name": "bad.docx", "Content-Type": "application/octet-stream"}, content=b"invalid").status_code == 422


def test_job_preferences_and_home_counts_use_saved_state(local):
    api, _, _, _ = local
    today = date.today().isoformat()
    profile = PROFILE | {"job_type": "internship", "freshness_days": 7, "target_roles": ["Python"],
                         "preferred_locations": ["India"], "remote_preference": "any"}
    assert api.put("/api/profile", json=profile).is_success
    suitable = add_job(api, title="Python Intern", location="Pune", discovered_on=today)
    add_job(api, title="Python Intern", company="Older Company", location="Pune", discovered_on=(date.today()-timedelta(days=8)).isoformat())
    add_job(api, title="Python Engineer", location="Pune", discovered_on=today)
    jobs = api.get("/api/jobs", params={"use_preferences": True}).raise_for_status().json()
    assert [job["id"] for job in jobs] == [suitable]
    assert api.put(f"/api/applications/{suitable}", json={"status": "ready_to_apply", "notes": "Ready"}).is_success
    home = api.get("/api/dashboard").raise_for_status().json()
    assert (home["total_jobs"], home["prepared_applications"], home["confirmed_submissions"]) == (3, 1, 0)
    assert all(event["kind"] != "job_added" for event in home["recent_application_activity"])
