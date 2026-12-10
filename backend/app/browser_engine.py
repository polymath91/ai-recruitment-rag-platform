import asyncio
from collections import deque
from datetime import datetime, timezone
from io import BytesIO
import os
from pathlib import Path
import shutil
from threading import Lock, Thread
from time import monotonic
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from playwright.async_api import Error as PlaywrightError, async_playwright
from reportlab.pdfgen.canvas import Canvas

from .browser_portal import FIELDS


def chrome_executable():
    env_path = os.environ.get("HIREPILOT_CHROME_PATH", "").strip()
    if env_path:
        path = Path(env_path)
        if path.is_file() and "chrome" in path.name.casefold():
            return str(path)
        raise BrowserIssue("Configured HIREPILOT_CHROME_PATH does not point to Google Chrome.")
    if os.name == "nt":
        candidates = [
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        ]
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
        raise BrowserIssue("Installed Google Chrome was not found. Install Chrome; HirePilot will never fall back to Opera or Edge.")
    found = shutil.which("google-chrome") or shutil.which("chrome")
    return found


def same_ats_page(current_url, scope_url):
    if not current_url or not scope_url:
        return False
    cur = urlsplit(current_url)
    scp = urlsplit(scope_url)
    return (cur.scheme.casefold(), (cur.hostname or "").casefold(), cur.path.rstrip("/")) == (
        scp.scheme.casefold(), (scp.hostname or "").casefold(), scp.path.rstrip("/")
    )


PLATFORMS = {"linkedin": "https://www.linkedin.com/jobs/", "naukri": "https://www.naukri.com/",
             "indeed": "https://in.indeed.com/", "internshala": "https://internshala.com/"}
DEFAULT_PROFILE = Path(__file__).resolve().parents[1] / "data" / "browser-profile"
CHALLENGE = 'input[type="password"]:visible, input[autocomplete="one-time-code"]:visible, iframe[src*="captcha"]:visible, [data-challenge]:visible'
DEMO = {"name": "Taylor Example", "email": "taylor@example.org", "phone": "+1 202 555 0142",
        "education": "Bachelor of Science, Example University", "graduation": "2027",
        "experience": "Software engineering intern at Example Studio.", "skills": "Python, SQL, Git",
        "portfolio": "https://example.org/portfolio", "github": "https://github.com/fictional-example",
        "screening": "Built a fictional Python inventory tracker and tested its SQL reports."}


class BrowserIssue(ValueError):
    pass


def lock_profile(path):
    handle = (path / "hirepilot.lock").open("a+b")
    try:
        if not handle.tell():
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        handle.close()
        raise BrowserIssue("Another HirePilot session owns the dedicated Chrome profile.") from error
    return handle


def demo_resume():
    output = BytesIO()
    pdf = Canvas(output)
    pdf.drawString(48, 752, "Taylor Example - synthetic HirePilot demonstration resume")
    pdf.save()
    return {"name": "hirepilot-demo-resume.pdf", "mimeType": "application/pdf", "buffer": output.getvalue()}


class BrowserEngine:
    def __init__(self, profile_dir=DEFAULT_PROFILE):
        self.profile_dir = Path(profile_dir)
        self.lock = Lock()
        self.loop = None
        self.thread = None
        self.operation = None
        self.context = self.playwright = self.profile_lock = self.page = None
        self.scope = None
        self.platform_pages = {}
        self.stopped = self.paused = self.busy = self.takeover = self.at_boundary = False
        self.preview_pending = self.focus_pending = False
        self.preview_at = 0
        self.manual_page = None
        self.events = deque(maxlen=40)
        self.requests = deque(maxlen=200)
        self.frames = deque(maxlen=3)
        self.state = {"connection": "closed", "mode": "manual", "url": None, "platform": None,
                      "action": None, "error": None, "fields": [], "filled": [], "missing": [],
                      "resume_status": None, "step": None, "review_status": None,
                      "visible_text": "", "frame": None, "title": None, "job_id": None,
                      "last_success": None, "intervention": None}

    def snapshot(self):
        with self.lock:
            return {**self.state, "busy": self.busy, "paused": self.paused, "takeover": self.takeover,
                    "manual_ready": self.takeover and (self.at_boundary or not self.busy), "events": list(self.events)}

    def update(self, **values):
        with self.lock:
            self.state.update(values)

    def event(self, action, status, result):
        with self.lock:
            entry = dict(id=uuid4().hex, action=action, status=status, result=result,
                         job_id=self.state["job_id"], at=datetime.now(timezone.utc).isoformat())
            self.events.appendleft(entry)
            if status == "verified":
                self.state["last_success"] = entry

    def frame_bytes(self, frame):
        with self.lock:
            return next((image for key, image in self.frames if key == frame), None)

    def control(self, action):
        with self.lock:
            if action == "resume":
                if self.takeover and self.busy and not self.at_boundary:
                    raise BrowserIssue("Wait for the current action to yield before resuming.")
                self.paused = self.takeover = False
            elif action in {"pause", "takeover"}:
                self.paused = True
                self.takeover = self.takeover or action == "takeover"
            else:
                self.stopped = True
                self.paused = self.takeover = False
        self.event(action, "requested", {"pause": "Pause requested at the next action boundary.",
                    "resume": "Resume requested. A paused form is checked before execution continues.",
                    "takeover": "Manual control requested. Wait for Chrome to yield.",
                    "stop": "Stop requested at the next action boundary."}[action])

    def start(self, action, operation, *, request_id=None, lifecycle=False, job_id=None):
        with self.lock:
            if request_id and request_id in self.requests:
                return False
            if self.busy:
                raise BrowserIssue("A browser operation is already running.")
            if self.paused and not lifecycle:
                raise BrowserIssue("Resume the browser before starting a new action.")
            if self.loop is None:
                self.loop = asyncio.ProactorEventLoop() if os.name == "nt" else asyncio.new_event_loop()
                self.thread = Thread(target=self.loop.run_forever, daemon=True, name="hirepilot-chrome")
                self.thread.start()
            if request_id:
                self.requests.append(request_id)
            self.stopped, self.busy = False, True
            if lifecycle:
                self.paused = self.takeover = False
            if job_id != self.state["job_id"]:
                self.frames.clear()
                self.state.update(frame=None, url=None, title=None, fields=[], filled=[], missing=[],
                                  resume_status=None, step=None, review_status=None, visible_text="")
            self.state.update(action=action, error=None, job_id=job_id, last_success=None, intervention=None)
            self.operation = asyncio.run_coroutine_threadsafe(self.run(action, operation), self.loop)
            return True

    async def run(self, action, operation):
        self.event(action, "running", "Started.")
        try:
            result = await operation()
            self.event(action, "verified", result)
        except BrowserIssue as error:
            self.update(error=str(error))
            self.event(action, "stopped" if self.stopped else "failed", str(error))
        except Exception:
            message = "Chrome could not complete this action. Check the dedicated window, then retry."
            self.update(error=message)
            self.event(action, "failed", message)
        finally:
            with self.lock:
                self.busy = self.at_boundary = False
                self.state["action"] = None

    async def checkpoint(self):
        if self.paused and not self.stopped:
            page, scope = self.page, self.scope
            mode = self.state.get("mode")
            is_sandbox = mode == "sandbox"
            is_ats = mode == "ats"
            before = await self.form_snapshot(page) if is_sandbox and scope and page and page.url == scope else None
            with self.lock:
                self.at_boundary = True
            self.event("Paused", "verified", "Automation yielded. You can interact directly with Chrome.")
            try:
                while self.paused and not self.stopped:
                    await asyncio.sleep(0.1)
            finally:
                with self.lock:
                    self.at_boundary = False
            if not self.stopped and is_sandbox and before is not None:
                if self.scope != scope or page.is_closed() or page.url != scope or await self.form_snapshot(page) != before:
                    raise BrowserIssue("The page or form changed during manual control. Review it and restart the application.")
                await self.check_form(page)
                self.event("Resume", "verified", "Revalidated the page and unchanged form before continuing.")
            elif not self.stopped and is_ats and scope:
                if self.scope != scope or not page or page.is_closed() or not same_ats_page(page.url, scope):
                    raise BrowserIssue("Chrome left the active application page during manual control. Reopen it to inspect.")
                await self.capture_ats(page)
                self.event("Resume", "verified", "Revalidated the active ATS application page before continuing.")
        if self.stopped:
            raise BrowserIssue("Stopped before the next automated action.")

    @staticmethod
    async def form_snapshot(page):
        return await page.locator("main [data-field]").evaluate_all(
            """async fields => Promise.all(fields.map(async e => [e.dataset.field, e.type === 'checkbox' ? e.checked :
                e.type === 'file' ? (e.files[0] ? Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',
                await e.files[0].arrayBuffer()))) : null) : e.value]))""")

    def request_preview(self, *, focus=False):
        with self.lock:
            if self.loop is None or self.state["connection"] != "open":
                return False
            if focus:
                if self.focus_pending:
                    return True
                self.focus_pending = True
            else:
                if self.preview_pending or monotonic() - self.preview_at < 0.55:
                    return False
                self.preview_pending = True
                self.preview_at = monotonic()
        asyncio.run_coroutine_threadsafe(self.refresh_preview(focus), self.loop)
        return True

    async def refresh_preview(self, focus):
        try:
            page = self.page if self.scope else self.manual_page or self.page
            if focus and (not page or page.is_closed()) and self.context and self.context.pages:
                page = self.context.pages[-1]
            if page and not page.is_closed():
                if focus:
                    await page.bring_to_front()
                    return
                if self.scope and self.state.get("mode") == "ats" and same_ats_page(page.url, self.scope):
                    await self.capture_ats(page)
                elif self.scope and page.url == self.scope:
                    await self.capture(page)
                else:
                    # Manual pages may contain login or OTP prompts. Keep metadata only.
                    url = urlsplit(page.url)
                    if url.scheme in {"http", "https"} and url.hostname:
                        sign_in = set(url.path.casefold().split("/")) & {"login", "sign-in", "signin", "checkpoint", "captcha", "challenge", "otp"}
                        self.update(url=urlunsplit((url.scheme, url.hostname, "/" if sign_in else url.path, "", "")),
                                    title=(await asyncio.wait_for(page.title(), 1))[:200],
                                    intervention="Chrome appears to be on a sign-in or verification page. Continue manually." if sign_in else None)
        except (BrowserIssue, PlaywrightError, TimeoutError, ValueError):
            pass
        finally:
            with self.lock:
                if focus:
                    self.focus_pending = False
                else:
                    self.preview_pending = False

    async def launch(self):
        if self.context is not None:
            return "The dedicated Chrome session is already open."
        try:
            self.profile_dir.mkdir(parents=True, exist_ok=True)
            self.profile_lock = lock_profile(self.profile_dir)
            executable = chrome_executable()
            self.playwright = self.playwright or await asyncio.wait_for(async_playwright().start(), 15)
            launch_kwargs = dict(
                headless=False, timeout=15000,
                args=["--no-first-run", "--no-default-browser-check"], downloads_path=self.profile_dir / "downloads",
            )
            if executable:
                launch_kwargs["executable_path"] = executable
            else:
                launch_kwargs["channel"] = "chrome"
            self.context = await self.playwright.chromium.launch_persistent_context(self.profile_dir, **launch_kwargs)
        except Exception as error:
            if self.profile_lock:
                self.profile_lock.close()
                self.profile_lock = None
            self.update(connection="error")
            if isinstance(error, BrowserIssue):
                raise
            raise BrowserIssue("Could not open installed Google Chrome with the dedicated profile. Install Chrome and close any conflicting HirePilot window.") from None
        self.context.set_default_timeout(4500)
        self.context.on("close", self.disconnected)
        self.update(connection="open", mode="manual")
        self.event("Chrome launched", "verified", "The dedicated visible Chrome session is connected.")
        return "Visible Chrome is open with the dedicated HirePilot profile."

    def disconnected(self, *_):
        self.context = self.page = self.scope = self.manual_page = None
        self.platform_pages.clear()
        if self.profile_lock:
            self.profile_lock.close()
            self.profile_lock = None
        with self.lock:
            self.frames.clear()
            if self.busy:
                self.stopped = True
            self.paused = self.takeover = False
            self.state.update(connection="closed", mode="manual", url=None, title=None, platform=None, frame=None,
                              fields=[], filled=[], missing=[], resume_status=None, step=None, review_status=None,
                              visible_text="", intervention=None)
        self.event("Chrome disconnected", "observed", "The dedicated session closed.")

    async def close(self):
        if self.context:
            await asyncio.wait_for(self.context.close(), 12)
        self.disconnected()
        return "The dedicated Chrome session is closed."

    async def restart(self):
        await self.close()
        return await self.launch()

    async def shutdown(self):
        if self.loop is None:
            return
        self.control("stop")
        if self.operation is not None and not self.operation.done():
            try:
                await asyncio.wait_for(asyncio.wrap_future(self.operation), 32)
            except TimeoutError:
                pass

        async def cleanup():
            await self.close()
            if self.playwright:
                await self.playwright.stop()

        try:
            await asyncio.wait_for(asyncio.wrap_future(asyncio.run_coroutine_threadsafe(cleanup(), self.loop)), 16)
        except (TimeoutError, PlaywrightError):
            pass
        finally:
            self.loop.call_soon_threadsafe(self.loop.stop)
            await asyncio.to_thread(self.thread.join, 2)
            if not self.thread.is_alive():
                self.loop.close()

    async def open_platform(self, platform, *, search_url=None):
        await self.launch()
        page = self.platform_pages.get(platform)
        target = search_url or PLATFORMS[platform]
        if page is None or page.is_closed():
            page = await self.context.new_page()
            try:
                await page.goto(target, wait_until="commit", timeout=12000)
            except PlaywrightError:
                await page.close()
                raise BrowserIssue("Chrome could not open the platform. Check connectivity and retry.") from None
            self.platform_pages[platform] = page
        elif search_url:
            await page.goto(target, wait_until="commit", timeout=12000)
        await page.bring_to_front()
        self.scope = None
        self.manual_page = page
        with self.lock:
            self.frames.clear()
            self.state.update(mode="manual", url=None, title=None, platform=platform, fields=[], visible_text="", frame=None)
        await self.refresh_preview(False)
        return "Opened the platform for manual use. Login status remains unverified."

    async def open_mock(self, url):
        await self.launch()
        await self.checkpoint()
        if not self.page or self.page.is_closed():
            self.page = await self.context.new_page()
            self.page.on("framenavigated", self.navigation_changed)
        self.scope = url
        with self.lock:
            self.frames.clear()
            self.state.update(mode="sandbox", platform=None, url=None, title=None, fields=[], visible_text="", frame=None)
        await self.page.goto(url, wait_until="domcontentloaded", timeout=12000)
        await self.page.bring_to_front()
        await self.inspect()
        self.event("Application page loaded", "verified", "Chrome loaded the verified local form.")
        self.event("Form fields identified", "verified", f"Detected {len(self.snapshot()['fields'])} form controls.")
        return "Opened and verified the local application form."

    async def open_manual_job(self, target):
        await self.launch()
        await self.checkpoint()
        self.leave_sandbox()
        page = await self.context.new_page()
        self.manual_page = page
        try:
            await page.goto(target, wait_until="domcontentloaded", timeout=12000)
            await page.bring_to_front()
        except PlaywrightError:
            await page.close()
            raise BrowserIssue("Chrome could not open the application page.") from None
        self.update(platform=None)
        await self.refresh_preview(False)
        self.event("Application page loaded", "verified", "Chrome opened the official page for manual use.")
        return "Opened the application page for manual review."

    async def fill_application(self, url, values, attachment):
        await self.open_mock(url)
        for field, value in values.items():
            if field not in FIELDS or not value:
                continue
            self.update(action=FIELDS[field][0])
            kind = "select" if field == "work_mode" else "fill"
            await self.action(kind, field, value, highlight=True, capture=False)
            self.event(FIELDS[field][0], "verified", "Value verified in Chrome.")
        self.event("Candidate details entered", "verified", "Chrome verified the mapped values.")
        await self.action("check", "acknowledge", True, capture=False)
        await self.action("upload", "resume", upload=attachment, highlight=True, capture=False)
        self.event("Resume attached", "verified", "Chrome verified the approved PDF filename and size.")
        result = await self.action("review")
        self.event("Awaiting review", "verified", result)
        return result

    async def submit_mock_application(self, url, expected, values, resume_sha):
        page = await self.verified_page()
        if self.scope != url or not await page.locator('[data-stage="review"]').is_visible():
            raise BrowserIssue("The approved local review page is no longer active.")
        actual = dict(await self.form_snapshot(page))
        if (not actual.get("acknowledge") or bytes(actual.get("resume") or ()).hex() != resume_sha
                or {key: value for key, value in actual.items() if value and key not in {"acknowledge", "resume"}} != values):
            raise BrowserIssue("The reviewed form or PDF changed. Reopen and review it before approving.")
        await self.verified_page()
        button = page.get_by_role("button", name="Confirm local test submission", exact=True)
        async with page.expect_response(lambda response: response.url == url and response.request.method == "POST", timeout=8000) as reply:
            await button.click()
        response = await reply.value
        if not response.ok:
            raise BrowserIssue("The local portal rejected the submission. Check the review and approval.")
        receipt = (await response.json()).get("reference")
        if receipt != expected or not receipt:
            raise BrowserIssue("The portal response did not contain the expected confirmation reference.")
        await page.get_by_text(receipt, exact=True).wait_for(timeout=4500)
        await self.inspect()
        self.event("Submission confirmed", "verified", "Chrome displayed the verified local receipt.")
        return "Verified local receipt " + receipt

    def navigation_changed(self, frame):
        if self.page and frame == self.page.main_frame and self.scope:
            if self.state.get("mode") == "ats":
                if not same_ats_page(frame.url, self.scope):
                    self.leave_sandbox()
                    self.event("Navigation", "stopped", "Chrome navigated away from the application form. Review before continuing.")
            elif frame.url != self.scope:
                self.leave_sandbox()
                self.event("Navigation", "stopped", "The browser left the local form. Review and reopen it before restarting automation.")

    def leave_sandbox(self):
        self.scope = None
        with self.lock:
            self.frames.clear()
            self.state.update(mode="manual", url=None, title=None, frame=None, fields=[], filled=[], missing=[],
                              resume_status=None, step=None, review_status=None, visible_text="")

    async def verified_page(self):
        await self.checkpoint()
        page = self.page
        if not self.scope or not page or page.is_closed() or page.url != self.scope:
            if self.scope:
                self.leave_sandbox()
            raise BrowserIssue("Automation is limited to the verified local mock portal. Open it before running an action.")
        await self.check_form(page)
        return page

    async def check_form(self, page):
        blocked = page.locator(CHALLENGE)
        if await blocked.count() or not await page.locator('main[data-hirepilot-portal="v1"]').is_visible():
            self.leave_sandbox()
            raise BrowserIssue("A login challenge or an unexpected form was detected. Continue manually in Chrome.")

    async def capture(self, page):
        if page.url != self.scope:
            return
        # Observe no sensitive challenge frames even during manual takeover.
        if await page.locator(CHALLENGE).count():
            with self.lock:
                self.frames.clear()
                self.state.update(frame=None, visible_text="", fields=[],
                                  intervention="A verification challenge is visible. Use the dedicated Chrome window.")
            return
        title = (await page.title())[:200]
        screenshot = await page.screenshot(type="jpeg", quality=55, timeout=2500)
        with self.lock:
            if page.url != self.scope:
                return
            if self.frames and self.frames[-1][1] == screenshot:
                return
            frame = uuid4().hex
            self.frames.append((frame, screenshot))
            self.state.update(url=self.scope, frame=frame, title=title)

    async def inspect(self):
        page = await self.verified_page()
        fields = await page.locator("form[data-stage=application] [data-field]").evaluate_all(
            "nodes => nodes.map(e => ({key:e.dataset.field,label:e.labels?.[0]?.childNodes[0]?.textContent?.trim() ?? e.name,"
            "kind:e.tagName==='INPUT'?e.type:e.tagName.toLowerCase(),required:e.required,populated:e.type==='checkbox'?"
            "e.checked:e.type==='file'?!!e.files.length:!!e.value}))")
        text = await page.locator("main").inner_text(timeout=4500)
        await self.capture(page)
        self.update(fields=fields, visible_text=text[:1600])
        return f"Inspected the page and detected {len(fields)} form fields."

    async def action(self, kind, field=None, value=None, *, highlight=False, upload=None, capture=True):
        page = await self.verified_page()
        if kind in {"inspect", "screenshot"}:
            return await self.inspect()
        if kind == "scroll":
            await page.mouse.wheel(0, value)
            await page.evaluate("() => new Promise(requestAnimationFrame)")
            return await self.inspect()
        if kind in {"review", "back"}:
            locator = page.locator(f'button[type="button"][data-action="{kind}"]')
        else:
            if field not in FIELDS:
                raise BrowserIssue("This field is outside the approved form mapping.")
            locator = page.locator(f'form[data-stage=application] [data-field="{field}"]')
            if await locator.count() != 1:
                raise BrowserIssue("The expected form field was not found uniquely.")
            actual = await locator.evaluate("e => e.tagName==='INPUT' ? e.type : e.tagName.toLowerCase()")
            if actual != FIELDS[field][1] or kind not in {
                "select": {"select"}, "checkbox": {"check"}, "file": {"upload"},
            }.get(actual, {"fill"}):
                raise BrowserIssue("The requested action does not match the verified field type.")
        if await locator.count() != 1 or not await locator.is_visible() or not await locator.is_enabled():
            raise BrowserIssue("The expected control is unavailable on the current stage.")
        if highlight:
            await locator.scroll_into_view_if_needed()
            await locator.evaluate("e => {e.style.outline='3px solid #1861ca'; setTimeout(()=>e.style.removeProperty('outline'),900)}")
            box = await locator.bounding_box()
            if box and kind != "upload":
                x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
                await page.mouse.move(x, y, steps=8)
                await page.evaluate("""([x,y]) => {
                    let mark = document.getElementById('hirepilot-pointer');
                    if (!mark) {
                        mark = document.createElement('span'); mark.id = 'hirepilot-pointer';
                        mark.setAttribute('aria-hidden', 'true');
                        Object.assign(mark.style, {position:'fixed', width:'14px', height:'14px', borderRadius:'50%',
                            background:'#1861ca', border:'2px solid white', pointerEvents:'none', zIndex:'4000', top:'0', left:'0',
                            transition:'transform 160ms ease'}); document.body.append(mark);
                    }
                    mark.style.transform = `translate(${x-7}px, ${y-7}px)`;
                }""", [x, y])
        await self.verified_page()
        if kind == "fill":
            await locator.fill(value)
            valid = await locator.input_value() == value
        elif kind == "select":
            await locator.select_option(value=value)
            valid = await locator.input_value() == value
        elif kind == "check":
            await locator.set_checked(value)
            valid = await locator.is_checked() == value
        elif kind == "upload":
            payload = upload or demo_resume()
            await locator.set_input_files(payload)
            valid = await locator.evaluate("e => Array.from(e.files, f => [f.name,f.size])") == [[payload["name"], len(payload["buffer"])]]
        else:
            await locator.click()
            stage = "review" if kind == "review" else "application"
            valid = await page.locator(f'[data-stage="{stage}"]').is_visible()
        if not valid:
            raise BrowserIssue("The browser could not verify the requested result. Check the visible form.")
        if capture:
            await self.inspect()
        return "Review stage verified. No submission occurred." if kind == "review" else "Verified in Chrome."

    async def demo(self, url, highlight=False):
        result = await self.open_mock(url)
        self.event("Open local portal", "verified", result)
        self.event("Identify required fields", "verified", f"Found {sum(field['required'] for field in self.snapshot()['fields'])} required controls.")
        steps = [("fill", field, value) for field, value in DEMO.items()] + [
            ("select", "work_mode", "remote"), ("check", "acknowledge", True), ("upload", "resume", None),
        ]
        for kind, field, value in steps:
            self.update(action=FIELDS[field][0])
            message = await self.action(kind, field, value, highlight=highlight)
            self.event(FIELDS[field][0], "verified", message)
            if highlight:
                await asyncio.sleep(0.18)
        page = await self.verified_page()
        if not await page.locator("form[data-stage=application]").evaluate("form => form.checkValidity()"):
            raise BrowserIssue("The local form still has invalid or missing values.")
        return await self.action("review", highlight=highlight)

    async def capture_ats(self, page):
        if not self.scope or not same_ats_page(page.url, self.scope):
            return
        if await page.locator('input[type="password"]:visible, input[autocomplete="one-time-code"]:visible').count():
            with self.lock:
                self.frames.clear()
                self.state.update(frame=None, intervention="Sign-in required. Complete verification directly in Chrome.")
            return
        title = (await page.title())[:200]
        screenshot = await page.screenshot(type="jpeg", quality=55, timeout=3000)
        with self.lock:
            if not self.scope or not same_ats_page(page.url, self.scope):
                return
            if self.frames and self.frames[-1][1] == screenshot:
                return
            frame = uuid4().hex
            self.frames.append((frame, screenshot))
            self.state.update(url=page.url, frame=frame, title=title)

    async def apply_ats_job(self, url, adapter, candidate_data, attachment, *, highlight=True):
        await self.launch()
        await self.checkpoint()
        if not self.page or self.page.is_closed():
            self.page = await self.context.new_page()
            self.page.on("framenavigated", self.navigation_changed)
        page = self.page
        self.scope = None
        with self.lock:
            self.frames.clear()
            self.state.update(
                mode="ats", platform=adapter.display_name, url=url, title=None,
                fields=[], filled=[], missing=[], resume_status=None,
                step="Opening official application page", review_status="preparing",
                visible_text="", frame=None, intervention=None,
            )
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=25000)
            await page.bring_to_front()
        except PlaywrightError:
            raise BrowserIssue("Chrome could not load the official application page. Check your connection and retry.") from None

        try:
            await page.locator(adapter.form_wait_selector()).first.wait_for(timeout=8000)
        except (PlaywrightError, TimeoutError):
            pass
        await asyncio.sleep(0.9)

        if not same_ats_page(page.url, url):
            sign_in = set(urlsplit(page.url).path.casefold().split("/")) & {"login", "sign-in", "signin", "sso", "auth"}
            if sign_in:
                raise BrowserIssue("Chrome was redirected to a login page. Sign in manually in Chrome before retrying.")
            raise BrowserIssue("Chrome redirected away from the expected application form URL.")

        blocker = await page.evaluate(adapter.detect_blockers_js())
        if blocker and blocker.get("blocked"):
            raise BrowserIssue(blocker.get("reason") or "A verification or sign-in check is blocking automation.")

        self.scope = url
        self.update(url=page.url, title=(await page.title())[:200], step=f"Inspecting {adapter.display_name} application form")
        self.event("Application page loaded", "verified", f"Chrome loaded {adapter.display_name} in a persistent session.")

        detected = await page.evaluate(adapter.detect_fields_js())
        controls = detected.get("controls") or []
        if not controls:
            raise BrowserIssue(f"No interactive application form fields were detected on {adapter.display_name}. Continue manually in Chrome.")

        plan = adapter.build_plan(
            controls,
            candidate_data.get("candidate", {}),
            candidate_data.get("review_values", {}),
            candidate_data.get("question_answer", {}),
        )
        fields = [dict(item) for item in plan["fields"]]
        by_selector = {item["selector"]: item for item in fields if item.get("selector")}
        flagged = [dict(item) for item in plan["flagged"]]
        filled = []
        resume_status = {"uploaded": False, "filename": attachment["name"], "size": len(attachment["buffer"]), "label": "Resume/CV"}

        self.update(
            fields=fields,
            filled=filled,
            missing=flagged,
            resume_status=resume_status,
            step=f"Detected {len(fields)} form fields ({len(plan['actions'])} auto-fillable, {len(flagged)} flagged)",
        )
        self.event("Form fields identified", "verified", f"Detected {len(fields)} fields on {adapter.display_name}.")
        await self.capture_ats(page)

        executed_fills = []
        for action in plan["actions"]:
            await self.checkpoint()
            selector = action.get("selector")
            locator = page.locator(selector)
            if await locator.count() != 1:
                flagged.append({"name": action.get("name", ""), "label": action["label"], "required": False,
                                "reason": "Form control was not uniquely matched during fill. Review in Chrome."})
                if selector in by_selector:
                    by_selector[selector]["status"] = "flagged"
                continue

            if action["kind"] == "upload":
                self.update(action=action["label"], step="Uploading approved tailored resume PDF")
                await locator.set_input_files(attachment)
                await asyncio.sleep(1.5)
                attached = await locator.evaluate("e => Array.from(e.files || [], f => [f.name, f.size])")
                if [attachment["name"], len(attachment["buffer"])] not in attached:
                    raise BrowserIssue("Chrome could not attach the approved tailored resume PDF.")
                resume_status = {"uploaded": True, "filename": attachment["name"], "size": len(attachment["buffer"]), "label": action["label"]}
                if selector in by_selector:
                    by_selector[selector]["status"] = "uploaded"
                    by_selector[selector]["value_preview"] = attachment["name"]
                filled.append({"key": "resume", "label": action["label"], "value": attachment["name"], "source": "approved_resume_pdf"})
                self.update(fields=list(fields), filled=list(filled), resume_status=resume_status)
                self.event("Resume attached", "verified", f"Attached {attachment['name']} ({len(attachment['buffer'])} bytes).")
                continue

            if not await locator.is_visible() or not await locator.is_enabled():
                flagged.append({"name": action.get("name", ""), "label": action["label"], "required": False,
                                "reason": "Form field is currently hidden or disabled. Verify in Chrome."})
                if selector in by_selector:
                    by_selector[selector]["status"] = "flagged"
                continue

            self.update(action=action["label"], step=f"Entering {action['label']}")
            if highlight:
                await locator.scroll_into_view_if_needed()
                await locator.evaluate("e => {e.style.outline='3px solid #1861ca'; setTimeout(()=>e.style.removeProperty('outline'),900)}")
            await locator.fill(action["value"])
            if highlight:
                await asyncio.sleep(0.12)
            actual = await locator.input_value()
            if not actual.strip():
                raise BrowserIssue(f"Chrome could not verify entered value for {action['label']}.")
            executed_fills.append((selector, action))
            if selector in by_selector:
                by_selector[selector]["status"] = "filled"
                by_selector[selector]["value_preview"] = actual[:80] + ("..." if len(actual) > 80 else "")
            filled.append({"key": action["key"], "label": action["label"], "value": actual, "source": action["source"]})
            self.update(fields=list(fields), filled=list(filled))
            self.event(action["label"], "verified", f"Verified {action['label']} in Chrome.")

        # Post-fill verification (guards against async resume-parser overwrites)
        await asyncio.sleep(0.3)
        for selector, action in executed_fills:
            locator = page.locator(selector)
            if await locator.count() == 1 and await locator.input_value() != action["value"]:
                await locator.fill(action["value"])

        await self.capture_ats(page)
        review_status = "flagged_for_review" if flagged else "ready_for_manual_submit"
        step = "Stopped at final review before submission"
        intervention = (
            f"Prepared {len(filled)} item(s) and stopped before submission. Complete {len(flagged)} flagged field(s) in Chrome before you submit."
            if flagged else
            f"Prepared {len(filled)} item(s) and attached {attachment['name']}. Review Chrome carefully and submit manually."
        )
        self.update(
            action=None,
            fields=list(fields),
            filled=list(filled),
            missing=list(flagged),
            resume_status=resume_status,
            step=step,
            review_status=review_status,
            intervention=intervention,
        )
        self.event("Awaiting review", "verified", intervention)
        return intervention
