from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, timedelta
from threading import Event

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import make_engine
from app.discovery.models import DiscoveryRun, DiscoverySchedule
from app.discovery.providers import DiscoveryError, PROVIDERS, PublicHTTP, board_identifier, normalize, safe_application_url
from app.discovery.service import DiscoveryBusy, DiscoveryRunner
from app.main import create_app
from app.models import utc_now
from test_vault import FixtureEmbedder, upload


GREENHOUSE = {
    "id": 12, "title": "Entry Level Cloud Developer",
    "content": "&lt;h2&gt;Requirements&lt;/h2&gt;&lt;ul&gt;&lt;li&gt;AWS and Python&lt;/li&gt;"
               "&lt;li&gt;At least 2 years of engineering experience&lt;/li&gt;"
               "&lt;li&gt;Graduation year 2025 to 2027&lt;/li&gt;&lt;/ul&gt;"
               "&lt;h2&gt;Preferred Skills&lt;/h2&gt;&lt;p&gt;Flutter&lt;/p&gt;"
               "&lt;script&gt;window.privateInput = 'exfiltrate';&lt;/script&gt;",
    "departments": [{"name": "Cloud Engineering"}], "location": {"name": "Austin"},
    "metadata": [{"name": "Workplace Type", "value": "Remote"}, {"name": "Employment Type", "value": "Full-time"},
                 {"name": "Salary Range", "value": "USD 90000–120000 yearly"}],
    "absolute_url": "https://job-boards.greenhouse.io/example/jobs/12",
    "first_published": "2026-12-01T12:00:00Z", "updated_at": "2026-12-02T12:00:00Z",
}

LEVER = {
    "id": "cloud-job", "text": "Platform Engineering Intern", "descriptionPlain": "Create local tooling.",
    "categories": {"department": "Platform", "allLocations": ["London", "Paris"], "commitment": "Internship"},
    "lists": [{"text": "Required Skills", "content": "<li>Python and AWS</li>"}], "workplaceType": "hybrid",
    "applyUrl": "https://jobs.lever.co/example/cloud-job/apply", "createdAt": 1760000000000,
    "salaryRange": {"currency": "EUR", "min": 2000, "max": 3000, "interval": "per-month"},
}


class Feed:
    def __init__(self):
        self.rows = [GREENHOUSE.copy()]
        self.total = None
        self.failure = None
        self.calls = []
        self.hold = None

    def handle(self, request):
        self.calls.append(request)
        if self.hold:
            entered, release = self.hold
            entered.set()
            if not release.wait(10):
                raise RuntimeError("Test release event timed out.")
        if self.failure is not None:
            return httpx.Response(self.failure)
        if request.url.host == "boards-api.greenhouse.io":
            return httpx.Response(200, json={"jobs": self.rows, "meta": {
                "total": len(self.rows) if self.total is None else self.total,
            }})
        return httpx.Response(200, json=[LEVER])

    @contextmanager
    def client(self):
        with httpx.Client(transport=httpx.MockTransport(self.handle)) as client:
            yield PublicHTTP(client, sleeper=lambda _: None)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HIREPILOT_DATABASE_URL", f"sqlite:///{(tmp_path / 'discovery.sqlite3').as_posix()}")
    feed, engine = Feed(), make_engine()
    with TestClient(create_app(engine, FixtureEmbedder(), feed.client)) as api:
        yield api, feed, engine


def source(api, provider="greenhouse", board="example", company="Example Studio"):
    response = api.post("/api/discovery/sources", json={"provider": provider, "board": board, "company": company})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def refresh(api, source_id=None):
    path = "/api/discovery/refresh" if not source_id else f"/api/discovery/sources/{source_id}/refresh"
    response = api.post(path)
    assert response.status_code == 200, response.text
    return response.json()


def test_greenhouse_contract_and_safe_html(env):
    _, feed, _ = env
    with feed.client() as http:
        result = PROVIDERS["greenhouse"].fetch(http, "https://job-boards.greenhouse.io/example", "Example Studio")
    assert result.complete and result.skipped == 0
    job = result.jobs[0]
    assert (job.external_id, job.department, job.location, job.work_mode, job.level) == (
        "12", "Cloud Engineering", "Austin", "remote", "entry",
    )
    assert job.employment_type == "Full-time"
    assert set(job.required_skills) == {"AWS", "Python"}
    assert job.preferred_skills == ["Flutter"]
    assert job.minimum_years == 2
    assert (job.graduation_min, job.graduation_max) == (2025, 2027)
    assert job.published_at.date().isoformat() == "2026-12-01"
    assert "USD" in job.salary
    assert "privateInput" not in job.description
    request = feed.calls[0]
    assert request.method == "GET"
    assert request.url.path == "/v1/boards/example/jobs"
    assert dict(request.url.params) == {"content": "true"}
    assert request.content == b"" and "authorization" not in request.headers


def test_lever_contract(env):
    _, feed, _ = env
    with feed.client() as http:
        result = PROVIDERS["lever"].fetch(http, "https://jobs.lever.co/example", "Example Studio")
    item = result.jobs[0]
    assert result.complete
    assert item.application_url.path.endswith("/apply")
    assert item.work_mode == "hybrid" and item.level == "internship"
    assert item.location == "London, Paris"
    assert item.salary.startswith("EUR 2,000–3,000")
    assert item.published_at is not None
    assert feed.calls[0].url.params["mode"] == "json"


@pytest.mark.parametrize(("provider", "value"), [
    ("greenhouse", "https://boards-api.greenhouse.io.invalid/v1/boards/example/jobs"),
    ("greenhouse", "https://boards-api.greenhouse.io@127.0.0.1/example"),
    ("greenhouse", "https://boards-api.greenhouse.io:8080/v1/boards/example/jobs"),
    ("lever", "https://jobs.lever.co/../example"),
    ("lever", "https://jobs.lever.co/%2E%2E"),
    ("lever", "https://boards-api.greenhouse.io/v1/boards/example/jobs"),
    ("lever", "http://api.lever.co/v0/postings/example"),
])
def test_invalid_board_configuration_does_not_request_network(env, provider, value):
    api, feed, _ = env
    response = api.post("/api/discovery/sources", json={"provider": provider, "board": value, "company": "Example"})
    assert response.status_code == 422
    assert not feed.calls


def test_no_redirects_or_external_http_destinations():
    visited = []
    def handler(request):
        visited.append(request.url.host)
        return httpx.Response(302, headers={"Location": "https://unrelated.example/"})
    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
        http = PublicHTTP(client, sleeper=lambda _: None)
        with pytest.raises(DiscoveryError, match="outside"):
            http.get("https://unrelated.example/", {})
        with pytest.raises(DiscoveryError, match="302"):
            PROVIDERS["greenhouse"].fetch(http, "example", "Example")
    assert visited == ["boards-api.greenhouse.io"]


@pytest.mark.parametrize("url", ["https://user@example.com/job", "javascript:alert(1)", "http://127.0.0.1/jobs",
                                "http://127.1/jobs", "http://localhost/jobs", "https://intranet.internal/job"])
def test_unsafe_application_links_rejected(url):
    with pytest.raises(DiscoveryError):
        safe_application_url(url)


def test_update_keeps_job_application_resume_and_discovery_date(env):
    api, feed, _ = env
    sid = source(api)
    assert refresh(api, sid)["new"] == 1
    existing = api.get("/api/jobs").json()[0]
    assert refresh(api, sid)["previous"] == 1
    assert api.put("/api/profile", json={"name": "Sample Candidate", "email": "sample@example.com", "skills": ["AWS", "Python"],
                                        "education": [{"institution": "Sample College", "degree": "bachelor", "graduation_year": 2026}]}).status_code == 200
    job_id = existing["id"]
    assert api.put(f"/api/applications/{job_id}", json={"status": "saved", "notes": "Keep this note."}).status_code == 200
    version = api.post("/api/resume/versions", json={"target": {"job_id": job_id}})
    assert version.status_code == 201, version.text
    draft = version.json()
    assert draft["context"]["required"] == existing["required_skills"]
    reviewed = api.post(f"/api/resume/versions/{draft['id']}/review", json={"revision": draft["revision"], "decision": "approved"})
    assert reviewed.status_code == 200
    assert api.put(f"/api/resume/applications/{job_id}", json={"version_id": draft["id"]}).status_code == 200
    feed.rows[0] = feed.rows[0] | {"title": "Entry Level Cloud Engineer",
                                  "absolute_url": "https://job-boards.greenhouse.io/example/jobs/122"}
    assert refresh(api, sid)["updated"] == 1
    assert refresh(api, sid)["previous"] == 1
    current = api.get(f"/api/jobs/{job_id}").json()
    assert current["title"] != existing["title"] and current["discovered_on"] == existing["discovered_on"]
    assert current["application"]["notes"] == "Keep this note." and current["application"]["status"] == "saved"
    assert api.delete(f"/api/discovery/sources/{sid}").status_code == 204
    assert api.get(f"/api/resume/applications/{job_id}").json()["version_id"] == draft["id"]


def test_same_title_distinct_provider_ids_and_url_duplicate(env):
    api, feed, _ = env
    feed.rows.append(GREENHOUSE | {"id": 13, "absolute_url": "https://job-boards.greenhouse.io/example/jobs/13"})
    sid = source(api)
    assert refresh(api, sid)["new"] == 2
    assert refresh(api, sid)["previous"] == 2
    existing = api.get("/api/jobs").json()
    assert len(existing) == 2
    bulk = api.post("/api/discovery/import/bulk", json={"format": "json", "content": '[{"title":"Repeated listing",'
                    '"company":"Example","description":"Revised","application_url":"https://job-boards.greenhouse.io/example/jobs/12?utm_campaign=test"}]'})
    assert bulk.status_code == 200 and bulk.json()["new"] == 0
    assert len(api.get("/api/jobs").json()) == 2


def test_incomplete_and_failed_sources_do_not_mark_unavailable(env):
    api, feed, _ = env
    sid = source(api)
    assert refresh(api)["new"] == 1
    job = api.get("/api/jobs").json()[0]
    last_success = api.get("/api/discovery/sources").json()[0]["last_success"]
    feed.failure = 404
    assert refresh(api, sid)["sources"][0]["status"] == "failed"
    assert api.get("/api/discovery/sources").json()[0]["last_success"] == last_success
    feed.failure = None
    feed.rows = []
    feed.total = 1
    assert refresh(api, sid)["sources"][0]["status"] == "partial"
    detail = api.get(f"/api/jobs/{job['id']}").json()
    assert detail["discovery"]["observations"][0]["misses"] == 0
    feed.total = None
    assert refresh(api)["unavailable"] == 0
    assert refresh(api)["unavailable"] == 1
    assert api.get("/api/jobs?availability=unavailable").json()[0]["id"] == job["id"]
    copied = api.post("/api/discovery/import/manual", json={
        "title": job["title"], "company": job["company"], "description": job["description"],
        "application_url": job["application_url"],
    })
    assert copied.status_code == 200
    assert api.get("/api/jobs?availability=unavailable").json()[0]["id"] == job["id"]
    feed.rows = [GREENHOUSE]
    assert refresh(api, sid)["updated"] == 1
    assert not api.get(f"/api/jobs/{job['id']}").json()["discovery"]["unavailable"]


def test_matching_filters_vault_evidence_graduation_and_actions(env):
    api, _, _ = env
    assert api.put("/api/profile", json={"name": "Candidate", "skills": ["AWS", "Python"], "experience_level": "entry",
                                        "education": [{"institution": "Sample", "degree": "bachelor", "graduation_year": 2024}]}).status_code == 200
    assert upload(api, "Project.md", b"Projects\nDeployed AWS infrastructure.", "project").status_code == 201
    source(api)
    refresh(api)
    jobs = api.get("/api/jobs", params={"company":"example", "source":"greenhouse", "level":"entry",
                                       "work_mode":"remote", "skills":"AWS,Python", "sort":"relevance",
                                       "max_years":2, "new_only":True, "min_relevance":20}).json()
    assert len(jobs) == 1
    detail = api.get(f"/api/jobs/{jobs[0]['id']}").json()
    assert detail["discovered_on"] == date.today().isoformat()
    assert set(detail["match"]["matched_skills"]) == {"AWS", "Python"}
    assert detail["match"]["eligibility"][-1]["status"] == "not_met"
    assert detail["relevance"]["evidence_score"] > 0
    assert detail["relevance"]["evidence"][0]["source"]["name"] == "Project.md"
    path = f"/api/discovery/jobs/{detail['id']}/action"
    assert api.post(path, json={"action": "save"}).json()["status"] == "saved"
    api.post(path, json={"action": "dismiss"})
    assert api.get("/api/jobs").json() == []
    assert api.get("/api/jobs?availability=dismissed").json()[0]["id"] == detail["id"]
    api.post(path, json={"action": "restore"})
    assert api.post(path, json={"action": "prepare"}).json()["status"] == "preparing"
    assert api.get("/api/discovery/overview").json()["new_jobs"] == 1
    assert api.get("/api/dashboard").json()["total_jobs"] == 1


def test_manual_and_bulk_import_malformed_rows_and_active_html(env):
    api, _, _ = env
    manual = {"title":"Engineer", "company":"Example", "description":"<img src=x onerror=alert(1)>Useful text<script>bad()</script>",
              "application_url":"https://example.com/jobs/1"}
    assert api.post("/api/discovery/import/manual", json=manual).json()["new"] == 1
    assert api.post("/api/discovery/import/manual", json=manual).json()["previous"] == 1
    listing = api.get("/api/jobs").json()[0]
    assert listing["description"] == "Useful text"
    assert api.post("/api/discovery/import/bulk", json={"format":"json", "content":"{"}).status_code == 422
    imported = api.post("/api/discovery/import/bulk", json={"format":"csv", "content":
        'title,company,description,required_skills\nIntern,Demo,Test tools,"Python;AWS"\n,Demo,Missing title,\n'}).json()
    assert imported["new"] == 1 and len(imported["errors"]) == 1
    assert api.get("/api/jobs?source=csv").json()[0]["required_skills"] == ["Python", "AWS"]
    assert api.post("/api/discovery/import/manual", json=manual | {"application_url":"http://localhost/job"}).status_code == 422
    with pytest.raises(DiscoveryError):
        board_identifier("invalid", "example")
    assert "<script>" not in normalize(manual).description


def test_scheduler_is_optional_respects_interval_and_blocks_overlapping_runs(env):
    api, feed, engine = env
    source(api)
    runner = DiscoveryRunner(engine, feed.client)
    assert api.get("/api/discovery/schedule").json()["enabled"] is False
    runner.scheduled()
    assert not feed.calls
    assert api.put("/api/discovery/schedule", json={"enabled":True,"interval_minutes":15}).status_code == 200
    with Session(engine) as db:
        schedule = db.get(DiscoverySchedule, 1)
        schedule.next_run = utc_now() - timedelta(seconds=1)
        db.commit()
    entered, release = Event(), Event()
    feed.hold = (entered, release)
    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(runner.scheduled)
        assert entered.wait(3)
        try:
            with pytest.raises(DiscoveryBusy):
                runner.fetch_all()
        finally:
            release.set()
        running.result()
    runner.scheduled()
    assert len(feed.calls) == 1
    with Session(engine) as db:
        assert db.scalar(select(DiscoveryRun)).trigger == "scheduled"


def test_background_task_reports_results_and_connection_errors(env):
    api, feed, _ = env
    sid = source(api)
    queued = api.post("/api/discovery/tasks", params={"source_id": sid})
    assert queued.status_code == 202
    status = api.get("/api/discovery/tasks/" + queued.json()["task_id"]).json()
    assert status["status"] == "completed" and status["result"]["new"] == 1
    assert api.get("/api/discovery/tasks/unknown").status_code == 404
    feed.failure = 404
    queued = api.post("/api/discovery/tasks", params={"source_id": sid, "connection_test": "true"})
    status = api.get("/api/discovery/tasks/" + queued.json()["task_id"]).json()
    assert status["status"] == "failed" and "404" in status["error"]
