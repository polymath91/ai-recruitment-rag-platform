import asyncio
import os
import socket
from threading import Thread
from time import monotonic, sleep, time
from uuid import uuid4

import httpx
import pytest
import uvicorn

from app.browser_engine import BrowserEngine, BrowserIssue, DEMO, lock_profile
from app.db import make_engine
from app.main import create_app
from test_agent import local
from test_resume import PROFILE, add_job, approve, generate
from test_vault import FixtureEmbedder


def test_browser_policy_and_review_mapping_without_external_access(local):
    api, _, _, _ = local
    assert api.get("/api/browser").json()["connection"] == "closed"
    html = api.get("/api/browser/mock")
    assert "form-action 'none'" in html.headers["content-security-policy"]
    assert "type='submit'" not in html.text
    path = "/api/browser/commands"
    for command in ({"action": "open_mock", "url": "https://unexpected.example"}, {"action": "submit"},
                    {"action": "platform", "platform": "unknown"}, {"action": "upload", "field": "resume", "approved_job_id": 1},
                    {"action": "fill", "field": "password", "value": "fake"}):
        assert api.post(path, json={"request_id": str(uuid4()), **command}).status_code == 422
    assert api.post(path, json={"request_id": str(uuid4()), "action": "launch"}, headers={"Origin": "https://outside.example"}).status_code == 403
    job = add_job(api)
    service = f"/api/browser/candidate/{job}"
    assert api.post(service, json={}).json()["values"] == {}
    profile = PROFILE | {"education": PROFILE["education"] + [PROFILE["education"][0] | {"graduation_year": 2025}]}
    assert api.put("/api/profile", json=profile).is_success
    body = api.post(service, json={"question": "Tell me about AWS experience"}).raise_for_status().json()
    assert body["values"]["email"] == PROFILE["email"]
    assert "Multiple" in body["review"]["graduation"] and "graduation" not in body["values"]
    assert body["screening"]["sources"] and body["resume"] is None
    assert api.get(f"/api/jobs/{job}").json()["application"]["applied_on"] is None


def test_profile_lock_and_pause_resume_stop(tmp_path):
    with lock_profile(tmp_path):
        with pytest.raises(BrowserIssue, match="Another HirePilot"):
            lock_profile(tmp_path)
    with lock_profile(tmp_path):
        pass

    async def run():
        worker = BrowserEngine(tmp_path)
        worker.control("pause")
        pending = asyncio.create_task(worker.checkpoint())
        await asyncio.sleep(0.15)
        assert not pending.done()
        worker.control("resume")
        await asyncio.wait_for(pending, 1)
        worker.control("pause")
        worker.control("stop")
        with pytest.raises(BrowserIssue, match="Stopped"):
            await worker.checkpoint()
    asyncio.run(run())


def wait_for(check, *, timeout=35):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if value := check():
            return value
        sleep(0.08)
    raise AssertionError("The browser did not reach the expected state before the deadline.")


@pytest.mark.skipif(os.getenv("HIREPILOT_TEST_VISIBLE_CHROME") != "1", reason="Requires installed Chrome and an interactive desktop.")
def test_visible_chrome_http_workflow(tmp_path, monkeypatch):
    monkeypatch.setenv("HIREPILOT_DATABASE_URL", f"sqlite:///{(tmp_path / 'chrome.sqlite3').as_posix()}")
    app = create_app(make_engine(), FixtureEmbedder(), browser_profile=tmp_path / "chrome-profile")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            wait_for(lambda: server.started)
            with httpx.Client(base_url=f"http://127.0.0.1:{port}/api/browser", trust_env=False) as client:
                def state():
                    return client.get(f"http://127.0.0.1:{port}/api/browser").raise_for_status().json()

                def command(action, **values):
                    return client.post("/commands", json={"request_id": str(uuid4()), "action": action, **values}).raise_for_status().json()

                def done():
                    status = state()
                    return status if not status["busy"] else None

                engine = app.state.browser
                assert command("launch")["started"]
                assert wait_for(done)["connection"] == "open"
                context = engine.context
                replay = {"request_id": str(uuid4()), "action": "launch"}
                assert client.post("/commands", json=replay).json()["started"] is True
                assert not client.post("/commands", json=replay).json()["started"]
                assert wait_for(done)["connection"] == "open" and engine.context is context
                # A second owner cannot start another Chrome against the same persistent directory.
                with pytest.raises(BrowserIssue, match="Another HirePilot"):
                    lock_profile(engine.profile_dir)
                fixture_url = f"http://127.0.0.1:{port}"
                cookie = {"name": "synthetic_session", "value": "fixture", "url": fixture_url,
                          "expires": int(time()) + 600}
                asyncio.run_coroutine_threadsafe(context.add_cookies([cookie]), engine.loop).result(5)
                assert command("restart")["started"]
                assert wait_for(done)["connection"] == "open" and engine.context is not context
                cookies = asyncio.run_coroutine_threadsafe(engine.context.cookies(fixture_url), engine.loop).result(5)
                assert any(item["name"] == "synthetic_session" for item in cookies)
                assert command("fill", field="name", value="Must stay out")["started"]
                assert "mock portal" in wait_for(done)["error"]

                assert command("demo", highlight=True)["started"]
                wait_for(lambda: state()["action"] == "Full name" or bool(state()["fields"]))
                assert client.post("/control/pause").raise_for_status().json()["paused"]
                assert client.post("/control/resume").is_success
                result = wait_for(done)
                assert result["error"] is None and "No submission" in result["events"][0]["result"], result
                assert result["url"].endswith("/api/browser/mock") and "Review application" in result["visible_text"]
                assert all(field["populated"] for field in result["fields"] if field["required"])
                assert len(result["fields"]) == 13
                jpg = client.get("/preview/" + result["frame"]).raise_for_status()
                assert jpg.content.startswith(b"\xff\xd8") and len(jpg.content) > 1000
                values = asyncio.run_coroutine_threadsafe(engine.page.locator("[data-field]").evaluate_all(
                    "controls => Object.fromEntries(controls.map(e => [e.dataset.field,e.type==='file'?e.files[0]?.name:e.value]))"), engine.loop).result(5)
                assert all(values[key] == value for key, value in DEMO.items())
                assert values["resume"] == "hirepilot-demo-resume.pdf"
                assert command("back")["started"] and wait_for(done)["error"] is None
                assert command("scroll", value=500)["started"] and wait_for(done)["error"] is None
                assert command("fill", field="resume", value="fake")["started"]
                assert "field type" in wait_for(done)["error"]

                with httpx.Client(base_url=fixture_url, trust_env=False) as workplace:
                    assert workplace.put("/api/profile", json=PROFILE).is_success
                    job = add_job(workplace)
                    resume = generate(workplace, {"job_id": job})
                    upload = {"action": "upload", "field": "resume", "approved_job_id": job, "confirm_private_upload": True}
                    assert client.post("/commands", json={"request_id": str(uuid4()), **upload}).status_code == 409
                    assert approve(workplace, resume).is_success
                    assert workplace.put(f"/api/resume/applications/{job}", json={"version_id": resume["id"]}).is_success
                    assert command("upload", field="resume", approved_job_id=job, confirm_private_upload=True)["started"]
                    assert wait_for(done)["error"] is None
                    filename = asyncio.run_coroutine_threadsafe(engine.page.locator('[data-field="resume"]').evaluate(
                        "e => e.files[0].name"), engine.loop).result(5)
                    assert filename == "approved-resume.pdf"
                    assert workplace.get(f"/api/jobs/{job}").json()["application"]["applied_on"] is None

                asyncio.run_coroutine_threadsafe(engine.page.evaluate("""() => {
                    const challenge = document.createElement('input'); challenge.autocomplete = 'one-time-code';
                    document.querySelector('main').prepend(challenge);
                }"""), engine.loop).result(5)
                assert command("fill", field="name", value="Blocked by challenge")["started"]
                assert "challenge" in wait_for(done)["error"] and state()["frame"] is None
                assert command("open_mock")["started"] and wait_for(done)["error"] is None
                asyncio.run_coroutine_threadsafe(engine.page.goto(fixture_url + "/api/browser/mock?unexpected=1"), engine.loop).result(5)
                assert state()["mode"] == "manual" and state()["frame"] is None
                assert command("fill", field="name", value="Blocked by navigation")["started"]
                assert "mock portal" in wait_for(done)["error"]

                assert command("demo", highlight=True)["started"]
                wait_for(lambda: state()["action"] == "Full name")
                assert client.post("/control/stop").is_success
                assert wait_for(done)["events"][0]["status"] == "stopped"
                assert command("close")["started"] and wait_for(done)["connection"] == "closed"
        finally:
            server.should_exit = True
            thread.join(23)
