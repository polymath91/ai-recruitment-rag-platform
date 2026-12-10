
from datetime import date

import httpx

from app.discovery.providers import board_identifier, normalize
from app.discovery.relevance import enrollment_check
from app.resume import providers
from test_resume import PROFILE, add_job, api, approve, generate
from test_vault import upload


def test_vault_review_survives_reprocessing_and_revokes_submission_eligibility(api):
    job = add_job(api)
    upload_response = upload(api, "../Fictional.txt", b"Projects:\nBuilt a Flutter utility for case studies.", "project")
    assert upload_response.status_code == 201
    document = upload_response.json()
    assert document["name"] == "Fictional.txt"
    doc_path = "/api/vault/documents/" + str(document["id"])
    evidence = api.get(doc_path).json()["evidence"][0]
    review_url = f'{doc_path}/evidence/{evidence["id"]}'
    assert api.put(review_url, json={"decision": "approved"}).status_code == 200
    draft = generate(api, {"job_id": job}, evidence_ids=[evidence["id"]])
    assert approve(api, draft).status_code == 200
    resume_path = "/api/resume/versions/" + str(draft["id"])
    assert api.put(f"/api/resume/applications/{job}", json={"version_id": draft["id"]}).status_code == 200
    package_path = f"/api/application-center/{job}"
    assert api.post(package_path + "/generate", json={}).status_code == 200
    assert api.post(doc_path + "/reprocess").status_code == 200
    assert api.get(doc_path).json()["evidence"][0]["review"] == "approved"
    assert api.get(resume_path + "/export/pdf").status_code == 200

    assert api.put(review_url, json={"decision": "rejected"}).status_code == 200
    assert api.post(doc_path + "/reprocess").status_code == 200
    current = api.get(doc_path).json()["evidence"][0]
    assert (current["id"], current["review"]) == (evidence["id"], "rejected")
    assert api.post("/api/vault/search", json={"query": "Flutter"}).json() == []
    assert api.get(resume_path + "/export/pdf").status_code == 409
    assert api.post(package_path + "/generate", json={}).status_code == 409
    assert api.post("/api/resume/evidence/approve", json={"evidence_ids": [evidence["id"]]}).status_code == 409
    assert api.get(doc_path + "/source").content == b"Projects:\nBuilt a Flutter utility for case studies."
    assert api.put(review_url, json={"decision": "approved"}).status_code == 200
    assert api.get(resume_path + "/export/pdf").status_code == 200
    corrected = {"text": "Built a Flutter prototype for documented training."}
    duplicate = {"text": "Projects:\nBuilt a Flutter utility for case studies."}
    assert api.post(review_url + "/correction", json=duplicate).status_code == 409
    assert api.get(doc_path).json()["evidence"][0]["review"] == "approved"
    response = api.post(review_url + "/correction", json=corrected)
    assert response.status_code == 201, response.text
    assert api.get(doc_path).json()["evidence"][0]["review"] == "rejected"
    replacement = api.get(f"/api/vault/documents/{response.json()['id']}").json()["evidence"][0]
    assert (replacement["value"], replacement["review"]) == (corrected["text"], "unreviewed")


def test_profile_edit_invalidates_stale_resume_contact(api):
    draft = generate(api)
    assert approve(api, draft).status_code == 200
    assert api.put("/api/profile", json=PROFILE | {"email": "changed@example.com"}).status_code == 200
    path = "/api/resume/versions/" + str(draft["id"])
    assert api.get(path + "/export/docx").status_code == 409
    assert "riley@example.com" in api.get(path).json()["quality"]["unreviewed"]


def test_internship_commitment_months_and_case_preservation():
    assert board_identifier("lever", "https://jobs.lever.co/Wayground/") == "Wayground"
    assert board_identifier("lever", "Wayground") == "Wayground"
    assert board_identifier("greenhouse", "REDWOODSoftware") == "redwoodsoftware"
    job = normalize({"title": "Junior AI Engineer", "company": "Fictional Studio", "description":
                     "Seeking an engineer with 6 months – 2 years of relevant experience.",
                     "employment_type": "Internship"})
    assert job.level == "internship" and job.minimum_years == .5
    full_time = normalize({"title": "Director Engineering", "company": "Fictional Studio",
                           "description": "Manage a small team.", "employment_type": "Full Time"})
    assert full_time.level == "senior"


def test_enrollment_requires_current_candidate_profile(api):
    from types import SimpleNamespace

    description = "Applicants must be currently enrolled in a degree program."
    assert enrollment_check(description, None)["status"] == "unverified"
    graduate = SimpleNamespace(experience_level="entry", education=[SimpleNamespace(graduation_year=date.today().year - 2)])
    student = SimpleNamespace(experience_level="student", education=[SimpleNamespace(graduation_year=date.today().year + 1)])
    assert enrollment_check(description, graduate)["status"] == "not_met"
    assert enrollment_check(description, student)["status"] == "met"
    assert enrollment_check("Full-time graduate role. Current enrollment is optional.", graduate) is None
    assert api.get("/api/onboarding").json()["profile"] is True


def test_health_model_selection_and_connection_failures(api, monkeypatch):
    monkeypatch.setenv("HIREPILOT_OLLAMA_MODEL", "fictional:small")
    monkeypatch.setenv("HIREPILOT_OPENAI_ENDPOINT", "https://model.example/v1")
    monkeypatch.setenv("HIREPILOT_OPENAI_MODEL", "provider-synthetic")
    requests = []
    failure = False

    def handle(request):
        requests.append((request.method, request.url.host, request.url.path, request.content))
        if failure:
            raise httpx.ReadTimeout("simulated")
        if request.url.host == "127.0.0.1":
            return httpx.Response(200, json={"models": [{"name": "fictional:small"}, {"name": "other:latest"},
                                                      {"name": "extern:cloud"}, {"name": "alias", "remote_model": "x"}]})
        return httpx.Response(200, json={"data": [{"id": "provider-synthetic"}]})

    client = httpx.Client
    monkeypatch.setattr(providers.httpx, "Client", lambda **opts: client(transport=httpx.MockTransport(handle), **opts))
    url = "/api/resume/providers/check"
    remote = {"provider": "openai_compatible"}
    assert api.post(url, json=remote).status_code == 403
    assert requests == []
    assert api.post(url, json=remote | {"authorize_external": True}).json()["status"] == "ready"
    assert requests[-1] == ("GET", "model.example", "/v1/models", b"")
    response = api.post(url, json={"provider": "ollama"}).json()
    assert response["status"] == "ready" and response["models"] == ["fictional:small", "other:latest"]
    assert api.put("/api/resume/providers/ollama/model", json={"model": "other:latest"}).status_code == 200
    assert api.get("/api/resume/providers").json()["ollama"]["model"] == "other:latest"
    assert api.put("/api/resume/providers/ollama/model", json={"model": "extern:cloud"}).status_code == 422
    failure = True
    assert api.post(url, json={"provider": "ollama"}).json()["status"] == "unreachable"


def test_local_mutations_require_same_site_browser(api):
    response = api.put("/api/profile", headers={"origin": "https://external.example"}, json=PROFILE)
    assert response.status_code == 403
    assert api.put("/api/profile", headers={"origin": "http://localhost:3000"}, json=PROFILE).status_code == 200
    response = api.post("/api/resume/providers/check", headers={"sec-fetch-site": "cross-site"}, json={"provider": "ollama"})
    assert response.status_code == 403
