
import logging

import httpx
import pytest

from app.agent.planning import PlanningError, interpret
from app.agent.schemas import PlanRequest
from app.application_center.gmail import GmailService
from app.discovery import lead_search
from app.discovery.providers import PublicHTTP, SmartRecruiters
from test_agent import local, plan, run
from test_resume import PROFILE, add_job, upload


@pytest.mark.parametrize(("goal", "workflow", "count", "prohibited"), [
    ("Find jobs but do not submit applications.", "discover", 5, ["submit_application"]),
    ("Prepare resumes without sending emails.", "prepare", 5, ["send_email"]),
    ("Discover 100 jobs and shortlist relevant opportunities.", "discover", 100, []),
    ("Find Python or Flutter internships in India or remote.", "discover", 5, []),
    ("Show jobs that require eligibility verification.", "discover", 5, []),
    ("Prepare applications for my top eligible opportunities.", "prepare", 5, []),
    ("Find jobs but do not send emails or submit applications.", "discover", 5, ["send_email", "submit_application"]),
])
def test_primary_goal_variants(goal, workflow, count, prohibited):
    intent, provider, _ = interpret(PlanRequest(goal=goal))
    assert (intent.workflow, intent.count, intent.prohibited_actions, provider) == (workflow, count, prohibited, "deterministic")
    if "Flutter" in goal:
        assert (intent.roles, intent.level, intent.locations, intent.remote) == (["Python", "Flutter"], "internship", ["India"], True)
    if "eligibility verification" in goal:
        assert intent.verification_only


@pytest.mark.parametrize("goal", [
    "Find jobs but submit applications.",
    "Find jobs without sending emails, then submit applications.",
    "Send emails but do not submit applications.",
])
def test_unnegated_actions_are_still_blocked(goal):
    with pytest.raises(PlanningError):
        interpret(PlanRequest(goal=goal))


def test_smartrecruiters_reads_public_india_postings_on_fixed_host():
    def response(request):
        assert request.url.host == "api.smartrecruiters.com" and request.method == "GET"
        if request.url.path.endswith("/postings"):
            assert request.url.params["country"] == "in"
            return httpx.Response(200, json={"content": [
                {"name": "Python Intern", "id": "job-a"},
                {"name": "Apprentice - Engineer", "id": "apprentice"},
                {"name": "Python Engineer", "id": "../security"},
                {"name": "Finance Director", "id": "ignored"},
            ]})
        if request.url.path.endswith("/postings/apprentice"):
            return httpx.Response(200, json={"name": "Apprentice - Engineer", "visibility": "PUBLIC",
                "location": {"city": "Mumbai", "country": "in"},
                "applyUrl": "https://jobs.smartrecruiters.com/Fictional/apprentice",
                "jobAd": {"sections": {"qualifications": {"text": "<p>Python</p>"}}}})
        assert request.url.path.endswith("/postings/job-a")
        return httpx.Response(200, json={"name": "Python Intern", "visibility": "PUBLIC",
            "location": {"city": "Hyderabad", "remote": True},
            "applyUrl": "https://jobs.smartrecruiters.com/Fictional/job-a",
            "jobAd": {"sections": {"qualifications": {"text": "<p>Python</p>"}}}})
    with httpx.Client(transport=httpx.MockTransport(response)) as c:
        result = SmartRecruiters().fetch(PublicHTTP(c, sleeper=lambda _: None), "Fictional", "Fictional")
    assert result.limited and not result.complete and result.skipped == 1
    assert len(result.jobs) == 2
    assert result.jobs[0].required_skills == ["Python"]
    assert result.jobs[0].work_mode == "remote"
    assert result.jobs[1].level == "entry" and result.jobs[1].location == "Mumbai, India"


def test_batch_requires_selection_from_eligible_search_and_creates_reviewable_local_draft(local):
    api, _, _, _ = local
    assert api.put("/api/profile", json=PROFILE).is_success
    role = add_job(api, title="Junior Python Engineer", description="Build Python data tools.", required_skills=["Python"],
                   minimum_years=0, minimum_degree=None, location="Hyderabad")
    blocked = add_job(api, title="Junior Flutter Engineer", description="Build Flutter tools.", required_skills=["Rust"],
                      minimum_years=12, minimum_degree=None, location="Bengaluru")
    goal = "Discover 100 junior Python or Flutter jobs in India or remote but do not submit applications."
    search = run(api, plan(api, goal))
    assert search["goal"] == goal
    assert [item["id"] for item in search["result"]["jobs"]] == [role]
    assert blocked in {item["id"] for item in search["result"]["rejected"]}
    path = f'/api/agent/tasks/{search["id"]}/prepare-selected'
    assert api.post(path, json={"job_ids": [role, blocked]}).status_code == 422
    assert api.get("/api/resume/versions").json() == []
    batch = api.post(path, json={"job_ids": [role, role]}).raise_for_status().json()
    assert batch["status"] == "planned" and batch["intent"]["job_ids"] == [role]
    result = run(api, batch)
    assert result["result"]["resumes"] == 1 and len(result["result"]["packages"]) == 1
    package_id = result["result"]["packages"][str(role)]
    artifact = api.get(f'/api/agent/tasks/{batch["id"]}/packages/{package_id}').raise_for_status().json()
    assert artifact["resume"]["contact"]
    assert api.get(f'/api/resume/versions/{artifact["resume_id"]}').json()["status"] == "draft"
    assert api.get(f"/api/jobs/{role}").json()["application"]["applied_on"] is None


@pytest.mark.parametrize(("provider", "host", "method", "field", "wrapper"), [
    ("brave", "api.search.brave.com", "GET", "url", lambda rows: {"web": {"results": rows}}),
    ("jooble", "in.jooble.org", "POST", "link", lambda rows: {"jobs": rows}),
    ("adzuna", "api.adzuna.com", "GET", "redirect_url", lambda rows: {"results": rows}),
])
def test_optional_leads_require_opt_in_and_use_fixed_provider_hosts(local, monkeypatch, caplog, provider, host,
                                                                  method, field, wrapper):
    api, _, _, _ = local
    env = lead_search.PROVIDERS[provider][1]
    for key in env:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HIREPILOT_ADZUNA_COUNTRY", "gb")
    payload = {"provider": provider, "query": "Flutter internship", "location": "Hyderabad"}
    path = "/api/discovery/lead-search"
    assert api.post(path, json=payload).status_code == 422
    payload["authorize_external"] = True
    assert api.post(path, json=payload).status_code == 502
    for key in env:
        monkeypatch.setenv(key, "fixture-secret")
    assert next(item for item in api.get(path).json()["providers"] if item["provider"] == provider)["configured"]

    calls = []
    def response(request):
        calls.append(request)
        assert request.url.host == host and request.method == method
        if provider == "brave":
            assert request.headers["X-Subscription-Token"] == "fixture-secret"
        elif provider == "jooble":
            assert request.url.path == "/api/fixture-secret"
        else:
            assert request.url.params["app_key"] == "fixture-secret"
        official = {"title": "Flutter Intern", field: "https://jobs.lever.co/fictional/posting", "description": "Snippet only"}
        return httpx.Response(200, json=wrapper([official, official,
            {"title": "Invalid", field: "https://127.0.0.1/private"}]))

    client = httpx.Client
    def mocked_client(**kwargs):
        assert kwargs["follow_redirects"] is False
        return client(transport=httpx.MockTransport(response), **kwargs)

    monkeypatch.setattr(lead_search.httpx, "Client", mocked_client)
    with caplog.at_level(logging.INFO, logger="httpx"):
        leads = api.post(path, json=payload).raise_for_status().json()["leads"]
    assert len(calls) == len(leads) == 1
    assert leads[0]["official_board"] and leads[0]["snippet"] == "Snippet only" and leads[0]["found_at"]
    assert "fixture-secret" not in caplog.text


@pytest.mark.parametrize(("sender", "platform"), [
    ("Jobs <alerts@e.linkedin.com>", "linkedin"), ("alerts@naukri.com", "naukri"),
    ("Internshala <alerts@internshala.com>", "internshala"), ("alerts@internshala.com.example.org", None),
])
def test_gmail_job_alerts_require_explicit_read_and_preview_only_labeled_mail(local, monkeypatch, sender, platform):
    api, _, _, _ = local
    path = "/api/discovery/gmail-alerts"
    assert api.post(path, json={"authorize_read": False}).status_code == 422
    monkeypatch.delenv("HIREPILOT_GMAIL_CLIENT_ID", raising=False)
    assert api.post(path, json={"authorize_read": True}).status_code == 502
    methods = []

    def access(self, permission):
        assert permission == "read"
        return "fixture-token", "fixture@example.test"

    def response(request):
        assert request.url.host == "gmail.googleapis.com" and request.method == "GET"
        assert request.headers["Authorization"] == "Bearer fixture-token"
        methods.append(request.url.path)
        if request.url.path.endswith("/messages"):
            assert request.url.params["q"] == "label:HirePilot-Job-Alerts newer_than:30d -in:spam -in:trash"
            assert request.url.params["maxResults"] == "8"
            return httpx.Response(200, json={"messages": [{"id": "valid"}, {"id": "../other"}], "nextPageToken": "unused"})
        assert request.url.path.endswith("/messages/valid")
        assert request.url.params["format"] == "metadata"
        assert request.url.params.get_list("metadataHeaders") == ["Subject", "From"]
        return httpx.Response(200, json={"id": "valid", "snippet": "One vacancy", "payload": {
            "headers": [{"name": "Subject", "value": "Fictional job alert"}, {"name": "From", "value": sender}],
            "body": "Private content"}})

    monkeypatch.setattr(GmailService, "access", access)
    service = api.app.state.gmail
    monkeypatch.setattr(service, "client_factory", lambda: httpx.Client(transport=httpx.MockTransport(response)))
    assert api.post(path, json={"authorize_read": True}).raise_for_status().json() == {
        "alerts": [{"id": "valid", "snippet": "One vacancy", "subject": "Fictional job alert",
                    **({"platform": platform} if platform else {})}], "limited": True,
    }
    assert len(methods) == 2


def test_platform_import_uses_existing_job_identity_and_filters(local):
    api, _, _, _ = local
    path = "/api/discovery/import/manual"
    details = {"title": "Python Internship", "company": "Fictional Employer", "description": "Build Python tools."}
    for platform, url in (("linkedin", "https://www.linkedin.com/jobs/view/12345"),
                          ("naukri", "https://www.naukri.com/job-listings-python-fictional-12345"),
                          ("internshala", "https://internshala.com/internship/detail/python-fictional12345")):
        body = {**details, "application_url": url}
        assert api.post(path, json=body).raise_for_status().json()["new"] == 1
        assert api.post(path, json=body).raise_for_status().json()["new"] == 0
        rows = api.get("/api/jobs", params={"source": "manual", "platform": platform}).raise_for_status().json()
        assert len(rows) == 1 and rows[0]["platforms"] == [platform]
    body = {**details, "application_url": "https://careers.example.org/jobs/python", "source": "Internshala · Gmail alert"}
    assert api.post(path, json=body).raise_for_status().json()["new"] == 1
    assert api.post(path, json={**body, "source": "LinkedIn · Gmail alert"}).raise_for_status().json()["new"] == 0
    for platform in ("linkedin", "internshala"):
        rows = api.get("/api/jobs", params={"platform": platform}).raise_for_status().json()
        assert any(set(row["platforms"]) == {"linkedin", "internshala"} for row in rows)


def test_screening_answers_use_only_current_approved_evidence(local):
    api, _, _, _ = local
    job = add_job(api)
    path = f"/api/application-center/{job}/screening-answer"
    document = upload(api, "Project.md", b"Projects\nDeployed an AWS service named Example Cloud.", "project").json()
    question = {"question": "What have you built with AWS?"}
    evidence = api.post("/api/resume/analyze", json={"job_id": job}).raise_for_status().json()["evidence"]
    hit = next(item for item in evidence if item["citation"]["document_id"] == document["id"])
    assert api.post(path, json=question).raise_for_status().json()["answer"] is None
    assert api.post("/api/resume/evidence/approve", json={"evidence_ids": [hit["id"]]}).is_success
    draft = api.post(path, json=question).raise_for_status().json()
    assert draft["answer"] == "Deployed an AWS service named Example Cloud."
    assert draft["sources"][0]["document_id"] == document["id"]
    for text in ("Do you have a work permit?", "How many years of AWS experience do you have?", "Describe your Kubernetes work."):
        assert api.post(path, json={"question": text}).raise_for_status().json()["answer"] is None
    assert api.post(path, json={"question": "?"}).status_code == 422
    assert api.delete(f"/api/vault/documents/{document['id']}").is_success
    assert api.post(path, json=question).raise_for_status().json()["answer"] is None
    assert api.get(f"/api/jobs/{job}").json()["application"]["applied_on"] is None
