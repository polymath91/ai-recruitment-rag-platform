import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
import os
import socket
from threading import Event, Thread

import httpx
import pytest
from sqlalchemy.orm import Session
import uvicorn

from app.application_center.models import ApplicationQueueItem
from app.application_center.queue import recover_queue
from app.browser_engine import BrowserEngine
from app.db import make_engine
from app.main import create_app
from app.resume import tailoring
from test_agent import local
from test_browser_engine import wait_for
from test_resume import PROFILE, add_job
from test_vault import FixtureEmbedder


def prepare(api):
    assert api.put("/api/profile", json=PROFILE).is_success
    job = add_job(api, title="Cloud Engineering Intern", company="Fictional Company", required_skills=["AWS"],
                  description="Required Skills: AWS\nProjects: Build a cloud catalog.\nWhat have you built with AWS?",
                  minimum_years=0, application_url="https://careers.example.org/cloud")
    path = f"/api/application-queue/{job}"
    assert api.post("/api/application-queue", json={"job_ids": [job, job]}).raise_for_status().json()["job_ids"] == [job]
    assert api.post("/api/application-queue", json={"job_ids": [job]}).is_success
    assert len(api.get("/api/application-queue").json()) == 1
    draft = api.post(path + "/prepare").raise_for_status().json()
    assert draft["eligibility"] == "met" and draft["resume"]["status"] == "draft"
    assert draft["answer"] and draft["sources"] and draft["cover"]
    assert all(key in draft["missing"] for key in ("current_location", "salary", "availability", "authorization", "declarations"))
    assert api.post(path + "/approve-resume", json={"revision": draft["revision"], "confirmed": True, "resume_revision": 99}).status_code == 409
    approved = api.post(path + "/approve-resume", json={"revision": draft["revision"], "confirmed": True,
                        "resume_revision": draft["resume"]["revision"]}).raise_for_status().json()
    assert approved["stage"] == "ready_to_apply" and approved["resume"]["status"] == "approved"
    return job, path, approved


def test_manual_review_is_bound_to_saved_package_and_records_one_confirmed_application(local):
    api, _, _, _ = local
    job, path, ready = prepare(api)
    assert api.post(path + "/open/mock", json={"revision": ready["revision"], "confirmed": True}).status_code == 404
    args = {"revision": ready["revision"], "confirmed": True, "package_token": ready["package_token"]}
    acknowledged = api.post(path + "/approve-manual", json=args).raise_for_status().json()
    assert api.get(f"/api/jobs/{job}").json()["application"]["applied_on"] is None
    employer_question = {"revision": acknowledged["revision"], "values": acknowledged["values"], "draft_answer": True}
    assert api.put(path + "/review", json=employer_question | {"question": "What is your salary expectation?"}).status_code == 422
    redrafted = api.put(path + "/review", json=employer_question | {"question": "How did you use AWS?"}).raise_for_status().json()
    assert "AWS" in redrafted["answer"] and redrafted["sources"] and not redrafted["manual_approved"]
    edits = {"revision": redrafted["revision"], "values": redrafted["values"] | {"current_location": "Fictional City"},
             "question": acknowledged["question"], "answer": "I built a catalog using AWS."}
    current = api.put(path + "/review", json=edits).raise_for_status().json()
    assert not current["manual_approved"] and not current["sources"]
    assert api.post(path + "/record-manual", json={"revision": current["revision"], "confirmed": True}).status_code == 409
    current = api.post(path + "/approve-manual", json={"revision": current["revision"], "confirmed": True,
                      "package_token": current["package_token"]}).raise_for_status().json()
    action = {"revision": current["revision"], "confirmed": False, "reference": "FICTIONAL-REF"}
    assert api.post(path + "/record-manual", json=action).status_code == 422
    first = api.post(path + "/record-manual", json=action | {"confirmed": True}).raise_for_status().json()
    again = api.post(path + "/record-manual", json=action | {"confirmed": True}).raise_for_status().json()
    assert first["submission"] == again["submission"]
    assert first["submission"]["reference"] == "FICTIONAL-REF" and first["stage"] == "submitted"
    assert len(api.get(f"/api/application-center/{job}").json()["attempts"]) == 1


def test_queue_order_removal_and_preparation_cancellation(local, monkeypatch):
    api, _, engine, _ = local
    assert api.put("/api/profile", json=PROFILE).is_success
    jobs = [add_job(api, title=role, required_skills=["AWS"], minimum_years=0)
            for role in ["Cloud Developer Intern", "Cloud Support Intern"]]
    path = "/api/application-queue"
    assert api.post(path, json={"job_ids": jobs}).is_success
    assert api.post(f"{path}/{jobs[1]}/move", json={"direction": "up"}).raise_for_status().json()["job_ids"] == jobs[::-1]
    assert [row["id"] for row in api.get(path).json()] == jobs[::-1]

    entered, release = Event(), Event()
    original = tailoring.suggest_evidence

    def gated(*args, **kwargs):
        entered.set()
        assert release.wait(8)
        return original(*args, **kwargs)

    monkeypatch.setattr(tailoring, "suggest_evidence", gated)
    selected = f"{path}/{jobs[1]}"
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(api.post, selected + "/prepare")
        try:
            assert entered.wait(5)
            assert api.post(f"{path}/{jobs[0]}/prepare").status_code == 409
            assert api.delete(selected).status_code == 409
            assert api.post(selected + "/stop").raise_for_status().json()["stage"] == "failed"
        finally:
            release.set()
        assert pending.result(8).status_code == 409
    cancelled = api.get(selected).raise_for_status().json()
    assert cancelled["resume"] is None and cancelled["timeline"][-1]["action"] == "Preparation cancelled"
    assert api.post(selected + "/prepare").raise_for_status().json()["resume"]["status"] == "draft"

    with Session(engine) as db:
        item = db.get(ApplicationQueueItem, jobs[1])
        item.stage, item.attachment = "browser_active", b"fictional"
        item.review = {**item.review, "mock": {"approved": True}}
        db.commit()
    recover_queue(engine)
    recovered = api.get(selected).raise_for_status().json()
    assert recovered["stage"] == "failed" and not recovered["mock_review"] and recovered["submission"] is None
    assert api.delete(selected).status_code == 204
    assert api.get(f"/api/jobs/{jobs[1]}").is_success
    assert [row["id"] for row in api.get(path).json()] == jobs[:1]


@contextmanager
def application_ui(backend_url):
    frontend_url = os.getenv("HIREPILOT_TEST_FRONTEND_URL")
    if not frontend_url:
        yield None
        return
    from playwright.sync_api import sync_playwright

    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.on("dialog", lambda dialog: dialog.accept())
        # Use the built frontend while routing every API call to the isolated fixture backend.
        page.route(frontend_url + "/api/**",
                   lambda route: route.fulfill(response=route.fetch(url=route.request.url.replace(frontend_url, backend_url, 1))))
        page.goto(frontend_url + "/applications")
        try:
            yield page
        finally:
            page.unroute_all(behavior="ignoreErrors")
            browser.close()


@pytest.mark.skipif(os.getenv("HIREPILOT_TEST_VISIBLE_CHROME") != "1", reason="Requires installed Chrome and an interactive desktop.")
def test_visible_chrome_approved_mock_submission(tmp_path, monkeypatch):
    monkeypatch.setenv("HIREPILOT_DATABASE_URL", f"sqlite:///{(tmp_path / 'mock-only.sqlite3').as_posix()}")
    db_engine = make_engine()
    app = create_app(db_engine, FixtureEmbedder(), browser_profile=tmp_path / "fixture-profile", enable_mock_submission=True)
    native_action = BrowserEngine.action

    async def pause_window(browser, kind, field=None, *args, **kwargs):
        if kind == "fill" and field == "name":
            await asyncio.sleep(1.2)
        return await native_action(browser, kind, field, *args, **kwargs)

    monkeypatch.setattr(BrowserEngine, "action", pause_window)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
        worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            wait_for(lambda: server.started)
            base_url = f"http://127.0.0.1:{port}"
            with httpx.Client(base_url=base_url, trust_env=False, timeout=25) as api, application_ui(base_url) as ui:
                job, path, ready = prepare(api)
                assert api.post(path + "/open/mock", json={"revision": ready["revision"], "confirmed": True}).status_code == 422
                ready = api.get(path).json()
                audited = api.put(path + "/review", json={"revision": ready["revision"],
                    "values": ready["values"] | {"current_location": "Example City", "work_mode": "remote"},
                    "question": ready["question"], "answer": ready["answer"]}).raise_for_status().json()
                engine = app.state.browser

                def live():
                    return api.get("/api/browser?live=true").raise_for_status().json()

                def start(review):
                    args = {"revision": review["revision"], "confirmed": True}
                    assert api.post(path + "/open/mock", json=args).status_code == 202
                    assert api.post(path + "/open/mock", json=args).status_code == 409
                    return wait_for(lambda: state if (state := live())["action"] == "Full name" else None)

                def take_control():
                    assert api.post("/api/browser/control/takeover").raise_for_status().json()["paused"]
                    return wait_for(lambda: state if (state := live())["manual_ready"] else None)

                def settled():
                    chrome = api.get("/api/browser").raise_for_status().json()
                    item = api.get(path).raise_for_status().json()
                    return (item, chrome) if item["stage"] != "browser_active" and not chrome["busy"] else None

                start(audited)
                take_control()
                asyncio.run_coroutine_threadsafe(engine.page.locator('[data-field="name"]').fill("Manual change"), engine.loop).result(5)
                assert api.post("/api/browser/control/resume").is_success
                changed, _ = wait_for(settled)
                assert changed["stage"] == "failed" and "changed during manual control" in changed["error"]

                start(changed)
                take_control()
                asyncio.run_coroutine_threadsafe(engine.context.close(), engine.loop).result(8)
                disconnected, chrome = wait_for(settled)
                assert disconnected["stage"] == "failed" and chrome["connection"] == "closed"

                start(disconnected)
                assert api.post("/api/browser/control/pause").is_success
                assert api.post("/api/browser/control/stop").is_success
                stopped, _ = wait_for(settled)
                assert stopped["stage"] == "failed" and "Stopped" in stopped["error"]

                if ui:
                    from playwright.sync_api import expect

                    controls = ui.get_by_role("region", name="Live browser control")
                    controls.get_by_role("button", name="Retry selected application").click(timeout=8000)
                    expect(controls.get_by_text("Current action · Full name", exact=True)).to_be_visible(timeout=8000)
                    controls.get_by_role("button", name="Take manual control").click(timeout=5000)
                    expect(controls.get_by_text("Manual control is ready.", exact=False)).to_be_visible(timeout=8000)
                    preview = controls.get_by_role("img", name="Live screenshot from the dedicated Chrome window")
                    expect(preview).to_be_visible()
                    assert preview.evaluate("img => img.complete && img.naturalWidth > 0")
                    initial = live()
                    controls.get_by_role("button", name="Resume", exact=True).click()
                    expect(controls.get_by_text("Manual control is ready.", exact=False)).not_to_be_visible()
                else:
                    initial = start(stopped)
                    take_control()
                    assert api.post("/api/browser/control/resume").is_success

                review, chrome = wait_for(settled)
                assert review["stage"] == "awaiting_approval", (review["error"], chrome["events"])
                assert "Example City" in chrome["visible_text"] and "approved-resume.pdf" in chrome["visible_text"]
                assert all(field["populated"] for field in chrome["fields"] if field["required"])
                jpg = api.get("/api/browser/preview/" + chrome["frame"]).raise_for_status().content
                assert jpg.startswith(b"\xff\xd8") and len(jpg) > 1000
                assert chrome["frame"] != initial["frame"] and chrome["title"] and chrome["job_id"] == job
                events = {entry["action"] for entry in review["timeline"]}
                assert {"Resume prepared", "Form fields identified", "Resume attached", "Awaiting review", "Resume"} <= events
                with Session(db_engine) as session:
                    queued = session.get(ApplicationQueueItem, job)
                    approved_pdf = sha256(queued.attachment).hexdigest()
                    assert approved_pdf == queued.review["mock"]["resume_sha"]
                receipt_data = {"values": {k: v for k, v in review["values"].items() if k not in {"salary", "availability", "authorization", "declarations"}},
                                "resume_sha": approved_pdf, "acknowledged": True}
                receipt_data["values"]["screening"] = review["answer"]
                assert api.post(chrome["url"], json=receipt_data).status_code == 409
                assert api.post(path + "/approve-test", json={"revision": "stale", "confirmed": True}).status_code == 409
                assert api.get(f"/api/jobs/{job}").json()["application"]["applied_on"] is None
                if ui:
                    ui.get_by_role("button", name="Approve local test submission").click(timeout=10000)
                    expect(ui.get_by_role("region", name="Integrated application review").get_by_text("Submitted", exact=True)).to_be_visible(timeout=10000)
                else:
                    assert api.post(path + "/approve-test", json={"revision": review["revision"], "confirmed": True}).status_code == 202
                final, chrome = wait_for(settled)
                assert final["stage"] == "submitted" and final["submission"]["method"] == "local mock portal", (final["error"], chrome["events"])
                reference = final["submission"]["reference"]
                assert reference.startswith("HP-TEST-") and reference in chrome["visible_text"] and reference in final["browser_result"]
                assert api.get(f"/api/jobs/{job}").json()["application"]["applied_on"]
                dashboard = api.get("/api/dashboard").raise_for_status().json()
                assert dashboard["confirmed_submissions"] == 1 and dashboard["awaiting_review"] == 0
                assert any(event["job_id"] == job and event["status"] == "applied" for event in dashboard["recent_application_activity"])
                assert api.post(chrome["url"], json=receipt_data).json() == {"reference": reference}
                assert api.post(chrome["url"], json=receipt_data | {"resume_sha": "0" * 64}).status_code == 409
                if ui:
                    expect(ui.get_by_role("region", name="Integrated application review")
                           .get_by_text("Verified local receipt " + reference, exact=True)).to_be_visible(timeout=10000)
                    ui.set_viewport_size({"width": 390, "height": 850})
                    expect(controls.get_by_role("img", name="Live screenshot from the dedicated Chrome window")).to_be_visible()
                    assert not controls.evaluate("element => element.scrollWidth > element.clientWidth + 1")
                    expect(ui.get_by_role("region", name="Application tracker").get_by_text("Applied", exact=True).last).to_be_visible()
        finally:
            server.should_exit = True
            worker.join(23)
