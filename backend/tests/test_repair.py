
from datetime import date

import httpx

from app.discovery.providers import Ashby, BoardResult, PROVIDERS, PublicHTTP, board_identifier
from test_agent import local, plan, run
from test_resume import PROFILE, add_job


GOAL = "Find the top five eligible entry-level Flutter and Python jobs in Hyderabad or remote and prepare application packages."


def test_empty_agent_run_has_no_matches_and_no_op_events(local):
    api, _, _, _ = local
    task = run(api, plan(api, GOAL))
    assert task["goal"] == GOAL
    assert task["status"] == "no_matches"
    result = task["result"]
    assert (result["source_count"], result["scanned"], result["evaluated"], result["resumes"]) == (0, 0, 0, 0)
    assert result["jobs"] == [] and result["packages"] == {}
    states = {event["tool"]: event["status"] for event in task["events"]}
    for step in ("discover_jobs", "analyze_requirements", "check_eligibility", "rank_jobs", "search_evidence",
                 "draft_resumes", "draft_cover_letters", "prepare_packages"):
        assert states[step] == "no_op"


def test_role_location_graduation_and_fallback_do_not_mix(local):
    api, _, _, _ = local
    year = date.today().year + 1
    profile = PROFILE | {"experience_level": "student", "education": [PROFILE["education"][0] | {"graduation_year": year}]}
    assert api.put("/api/profile", json=profile).status_code == 200
    defaults = {"minimum_years": 0, "minimum_degree": None, "required_skills": ["Python"], "preferred_skills": []}
    junior = add_job(api, **defaults, title="Junior AI Engineer", company="Example Hyderabad", location="Hyderabad",
                     description=f"Class of {year}\nBuild tools in Python.")
    remote = add_job(api, **defaults, title="Junior Flutter Engineer", company="Example Remote", location="India",
                     work_mode="remote", description="Build Flutter tools.")
    internship = add_job(api, **defaults, title="Python Intern", company="Example Internship", location="Hyderabad",
                         description=f"Class of {year}\nApplicants must be currently enrolled.")
    blocked = add_job(api, **defaults, title="Junior Python Engineer", company="Example Graduation", location="Hyderabad",
                      description=f"Graduating in {year - 2}\nBuild backend tools.")
    other_region = add_job(api, **defaults, title="Junior Python Engineer", company="Example Overseas",
                           location="United States", work_mode="remote", description="Build backend tools.")
    task = run(api, plan(api, GOAL))
    result = task["result"]
    assert {row["id"] for row in result["jobs"]} == {junior, remote}
    assert len(result["packages"]) == result["resumes"] == 2
    assert {row["id"] for row in result["rejected"]} == {blocked}
    assert str(year - 2) in result["rejected"][0]["reasons"][0]
    assert result["exclusions"]["Internship instead of entry-level employment"] == 1
    assert result["exclusions"]["Remote region needs confirmation"] == 1
    assert {str(internship), str(other_region)}.isdisjoint(result["packages"])

    for job_id in (junior, remote):
        assert api.post(f"/api/discovery/jobs/{job_id}/action", json={"action": "dismiss"}).is_success
    fallback = run(api, plan(api, GOAL))
    assert fallback["status"] == "no_matches" and not fallback["result"]["packages"]
    assert all(row["eligibility"] == "uncertain" for row in fallback["result"]["near"])
    near = {row["id"]: row["filter_gaps"] for row in fallback["result"]["near"]}
    assert near[internship] == ["Internship instead of entry-level employment"]
    assert near[other_region] == ["Remote region needs confirmation"]


def test_recommended_initializer_is_idempotent_and_preserves_disabled_boards(local):
    api, _, _, _ = local
    url = "/api/discovery/sources/recommended"
    boards = [row for row in api.get("/api/discovery/directory").json() if row["recommended"]]
    assert api.post(url).json() == {"added": len(boards), "recommended": len(boards)}
    records = api.get("/api/discovery/sources").json()
    assert len(records) == len(boards)
    assert api.patch(f"/api/discovery/sources/{records[0]['id']}", json={"enabled": False}).is_success
    assert api.post(url).json()["added"] == 0
    assert next(row for row in api.get("/api/discovery/sources").json() if row["id"] == records[0]["id"])["enabled"] is False


def test_agent_default_refresh_covers_the_recommended_directory(local, monkeypatch):
    api, _, _, _ = local
    boards = api.post("/api/discovery/sources/recommended").raise_for_status().json()["recommended"]
    assert boards > 10
    calls = []

    def fetch(_, board, company):
        calls.append((board, company))
        return BoardResult([])

    for provider in PROVIDERS.values():
        monkeypatch.setattr(provider, "fetch", fetch)
    task = run(api, plan(api, "Find Python internships in India without submitting applications."))
    assert len(calls) == len(task["result"]["sources"]) == boards
    assert any(company == "QAD" for _, company in calls)


def test_job_search_finds_role_title_variants_without_company_description_false_positives(local):
    api, _, _, _ = local
    assert api.put("/api/profile", json=PROFILE).is_success
    data = {"minimum_years": 0, "minimum_degree": None, "location": "Hyderabad", "required_skills": ["Python"]}
    engineering = add_job(api, **data, title="Software Engineer Intern", description="Build product features.")
    support = add_job(api, **data, title="IT Support Intern", description="Troubleshoot workstation issues.")
    add_job(api, **data, title="Business Development Intern", description="AI is in our company name. Sell subscriptions.")
    task = run(api, plan(api, "Find 100 software development or AI or technical support internships in India."))
    assert task["result"]["relevant"] == 2
    assert {row["id"] for row in task["result"]["jobs"]} == {engineering, support}


def test_ashby_public_board_keeps_listed_openings_and_canonical_location():
    def response(request):
        assert request.method == "GET"
        assert str(request.url) == "https://api.ashbyhq.com/posting-api/job-board/Example-Labs"
        assert request.content == b""
        row = {"id": "public", "title": "Python Engineer Intern", "location": "India",
               "employmentType": "Intern", "workplaceType": "Remote", "descriptionPlain": "Build Python tools.",
               "jobUrl": "https://jobs.ashbyhq.com/Example-Labs/public",
               "applyUrl": "https://jobs.ashbyhq.com/Example-Labs/public/application"}
        return httpx.Response(200, json={"jobs": [row, dict(row, id="unlisted", isListed=False)]})

    assert board_identifier("ashby", "https://jobs.ashbyhq.com/Example-Labs") == "Example-Labs"
    with httpx.Client(transport=httpx.MockTransport(response)) as c:
        result = Ashby().fetch(PublicHTTP(c), "Example-Labs", "Example Labs")
    assert result.complete and len(result.jobs) == 1
    row = result.jobs[0]
    assert row.level == "internship" and row.work_mode == "remote" and row.location == "India"
    assert str(row.application_url).endswith("/public/application")
