from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

from app.discovery.providers import BoardResult, PROVIDERS
from test_agent import local
from test_resume import PROFILE


def test_daily_search_bootstraps_preserves_source_settings_and_queues_only_eligible(local, monkeypatch):
    api, _, _, _ = local
    refreshed = []

    def fetch(_, board, company):
        refreshed.append((board, company))
        return BoardResult([])

    for provider in PROVIDERS.values():
        monkeypatch.setattr(provider, "fetch", fetch)
    profile = PROFILE | {"target_roles": ["Python Developer"], "preferred_locations": ["India"], "job_type": "internship"}
    assert api.put("/api/profile", json=profile).is_success
    published = (datetime.now(timezone.utc) - timedelta(hours=20)).isoformat()
    template = {"title": "Software Engineer Intern", "description": "Required Skills: Python", "required_skills": ["Python"],
                "location": "Hyderabad", "source": "LinkedIn · reviewed manual import"}
    cases = [("Eligible", {"published_at": published}),
             ("Remote review", {"location": "Remote", "work_mode": "remote"}),
             ("Requirements review", {"experience_requirements": "Previous relevant internship necessary"})]
    for company, changes in cases:
        posting = template | {"company": company, "application_url": "https://example.org/jobs/" + company.lower().replace(" ", "-")} | changes
        assert api.post("/api/discovery/import/manual", json=posting).raise_for_status().json()["new"] == 1
    start = api.post("/api/agent/daily-search").raise_for_status().json()
    results = api.get(f'/api/agent/tasks/{start["id"]}').raise_for_status().json()["result"]
    assert len(refreshed) == len(results["sources"]) > 10
    assert {job["company"] for job in results["jobs"]} == {"Eligible"}
    assert {job["company"] for job in results["needs_verification"]} == {"Requirements review"}
    assert {job["company"] for job in results["near"]} == {"Remote review"}
    eligible = results["jobs"][0]
    assert eligible["published_at"] and eligible["discovered_on"] and eligible["published_at"] != eligible["discovered_on"]
    assert eligible["platform_names"] == ["LinkedIn"] and eligible["origin"] == "reviewed_import"
    assert results["near"][0]["published_at"] is None
    endpoint = f'/api/agent/tasks/{start["id"]}/queue-selected'
    assert api.post(endpoint, json={"job_ids": [results["needs_verification"][0]["id"]]}).status_code == 422
    assert api.post(endpoint, json={"job_ids": [eligible["id"]]}).is_success
    assert api.post(endpoint, json={"job_ids": [eligible["id"]]}).is_success
    job = api.get(f'/api/jobs/{eligible["id"]}').json()
    assert job["application"]["status"] == "preparing" and job["application"]["applied_on"] is None
    assert api.get("/api/agent/daily-search").json()["task"]["id"] == start["id"]
    sources = api.get("/api/discovery/sources").json()
    for source in sources:
        assert api.patch(f'/api/discovery/sources/{source["id"]}', json={"enabled": False}).is_success
    assert api.post("/api/agent/daily-search").is_success
    assert not any(source["enabled"] for source in api.get("/api/discovery/sources").json())


def test_platform_search_links_use_only_role_and_location_with_fixed_hosts(local):
    api, _, _, _ = local
    profile = PROFILE | {"target_roles": ["Python & backend"], "preferred_locations": ["Hyderabad"], "job_type": "internship",
                         "remote_preference": "remote"}
    assert api.put("/api/profile", json=profile).is_success
    links = api.get("/api/browser/platform-searches").raise_for_status().json()
    assert {key: urlsplit(value).hostname for key, value in links.items()} == {
        "linkedin": "www.linkedin.com", "indeed": "in.indeed.com", "naukri": "www.naukri.com", "internshala": "internshala.com",
    }
    assert parse_qs(urlsplit(links["linkedin"]).query)["keywords"] == ["Python & backend internship"]
    assert parse_qs(urlsplit(links["indeed"]).query)["l"] == ["Remote"]
    assert all(profile["name"] not in url and profile["email"] not in url for url in links.values())


def test_daily_search_applies_saved_roles_locations_and_preferred_ai_skills(local, monkeypatch):
    api, _, _, _ = local
    for provider in PROVIDERS.values():
        monkeypatch.setattr(provider, "fetch", lambda *_: BoardResult([]))
    profile = PROFILE | {
        "skills": ["Python", "RAG", "LLM", "Generative AI", "Agentic AI"],
        "projects": [{"name": "AI Agent Tool", "description": "Built RAG agents.", "skills": ["Python", "RAG", "LLM"]}],
        "target_roles": ["Generative AI", "Applied AI"],
        "preferred_locations": ["Bengaluru"],
        "remote_preference": "any",
        "job_type": "internship",
    }
    assert api.put("/api/profile", json=profile).is_success
    published = (datetime.now(timezone.utc) - timedelta(hours=10)).isoformat()
    bengaluru = {
        "title": "AI Engineer Intern",
        "company": "Bengaluru AI Labs",
        "location": "Bangalore, India",
        "published_at": published,
        "application_url": "https://example.org/jobs/bengaluru-ai",
        "description": (
            "What you'll do:\nBuild Agentic AI workflows with Retrieval-Augmented Generation.\n"
            "Requirements:\nPython\nExperience with PyTorch or TensorFlow\n"
            "Preferred:\nGenAI, Large Language Models (LLMs), LangGraph\n"
            "About us:\nWe help teams excel and go faster."
        ),
    }
    pune_other = {
        "title": "AI Engineer Intern",
        "company": "Pune AI Labs",
        "location": "Pune, India",
        "published_at": published,
        "application_url": "https://example.org/jobs/pune-ai",
        "description": "Required Skills: Python\nPreferred:\nGenAI, RAG",
    }
    for posting in (bengaluru, pune_other):
        assert api.post("/api/discovery/import/manual", json=posting).raise_for_status().json()["new"] == 1

    start = api.post("/api/agent/daily-search").raise_for_status().json()
    task = api.get(f'/api/agent/tasks/{start["id"]}').raise_for_status().json()
    assert task["intent"]["roles"] == ["Generative AI", "Applied AI"]
    assert task["intent"]["locations"] == ["Bengaluru"]
    result = task["result"]
    assert [job["company"] for job in result["jobs"]] == ["Bengaluru AI Labs"]
    assert [job["company"] for job in result["near"]] == ["Pune AI Labs"]

    saved_job = api.get(f'/api/jobs/{result["jobs"][0]["id"]}').raise_for_status().json()
    assert saved_job["required_skills"] == ["Python"]
    assert {"PyTorch", "TensorFlow", "GenAI", "LangGraph", "Agentic AI", "Retrieval-Augmented Generation"} <= set(saved_job["preferred_skills"])
    assert any(s in saved_job["preferred_skills"] for s in ("LLMs", "Large Language Models", "LLM"))
    assert "Excel" not in saved_job["preferred_skills"] and "Go" not in saved_job["preferred_skills"]
    # PyTorch/TensorFlow/LangGraph are preferred-only and must not become mandatory eligibility requirements.
    assert [item["requirement"] for item in saved_job["match"]["eligibility"]] == ["Required skill: Python"]
    assert saved_job["match"]["breakdown"]["location"]["points"] == 10
    assert {"Python", "Agentic AI", "Retrieval-Augmented Generation", "GenAI"} <= set(result["jobs"][0]["matched_skills"])
    assert result["jobs"][0]["assessed_weight"] == 70
    assert result["jobs"][0]["score"] > 40


def test_daily_search_preserves_remote_only_preference_and_ranks_saved_city_above_remote(local, monkeypatch):
    api, _, _, _ = local
    for provider in PROVIDERS.values():
        monkeypatch.setattr(provider, "fetch", lambda *_: BoardResult([]))
    published = (datetime.now(timezone.utc) - timedelta(hours=10)).isoformat()
    pune = {
        "title": "Python Developer Intern", "company": "Pune Co", "location": "Pune, India",
        "published_at": published, "application_url": "https://example.org/jobs/pune-co",
        "description": "Required Skills: Python",
    }
    remote_in = {
        "title": "Python Developer Intern", "company": "Remote India Co", "location": "Remote, India",
        "work_mode": "remote", "published_at": published,
        "application_url": "https://example.org/jobs/remote-in", "description": "Required Skills: Python",
    }
    remote_us = {
        "title": "Python Developer Intern", "company": "Remote US Co", "location": "Remote",
        "work_mode": "remote", "published_at": published,
        "application_url": "https://example.org/jobs/remote-us", "description": "Required Skills: Python",
    }
    for posting in (pune, remote_in, remote_us):
        assert api.post("/api/discovery/import/manual", json=posting).raise_for_status().json()["new"] == 1

    # Saved city ("Pune") must rank above remote-in-India, without defaulting to Hyderabad.
    assert api.put("/api/profile", json=PROFILE | {
        "target_roles": ["Python Development"], "preferred_locations": ["Pune"],
        "remote_preference": "any", "job_type": "internship",
    }).is_success
    first = api.post("/api/agent/daily-search").raise_for_status().json()
    task1 = api.get(f'/api/agent/tasks/{first["id"]}').raise_for_status().json()
    assert task1["intent"]["locations"] == ["Pune"]
    assert [job["company"] for job in task1["result"]["jobs"]] == ["Pune Co", "Remote India Co"]

    # Explicit ["Remote"] preferred_locations must stay remote-only without falling back to Hyderabad/India.
    assert api.put("/api/profile", json=PROFILE | {
        "target_roles": ["Python Development"], "preferred_locations": ["Remote"],
        "remote_preference": "remote", "job_type": "internship",
    }).is_success
    second = api.post("/api/agent/daily-search").raise_for_status().json()
    task2 = api.get(f'/api/agent/tasks/{second["id"]}').raise_for_status().json()
    assert task2["intent"]["locations"] == [] and task2["intent"]["remote"] is True
    assert {job["company"] for job in task2["result"]["jobs"]} == {"Remote India Co", "Remote US Co"}


def test_skill_extraction_avoids_go_false_positives_and_captures_graduates_and_good_to_have():
    from app.discovery.providers import extract_requirements

    parsed = extract_requirements(
        "Core Skills & Eligibility:\n"
        "Currently pursuing B.Tech (2026 or 2027 graduates).\n"
        "Proficiency in at least one scripting language (e.g., Python, Go, PowerShell).\n"
        "Must be willing to Go beyond expectations.\n"
        "What We're Looking For:\n"
        "Hands-on experience with LLMs or similar technologies.\n"
        "Good to Have:\n"
        "RAG, React.js, Agentic Workflows\n"
        "Benefits of Joining:\n"
        "Docker and Kubernetes labs.\n"
    )
    assert parsed["required_skills"] == []
    assert {"Python", "Go", "PowerShell", "LLMs", "RAG", "React.js", "Agentic Workflows"} <= set(parsed["preferred_skills"])
    assert "Docker" not in parsed["preferred_skills"]
    assert (parsed["graduation_min"], parsed["graduation_max"]) == (2026, 2027)
