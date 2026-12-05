"""Real-time CDC Google Apps Script client using a persistent headless Chromium session."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shutil
import time
from typing import Any

from playwright.sync_api import sync_playwright

CDC_URL = (
    "https://script.google.com/a/macros/glbitm.ac.in/s/"
    "AKfycby860NNoT4AIX7_P0w60uz1J3CNTaSz5XcrxsAGsJN2oD13vltlUv-49F_qPbEGY2_0/exec"
)


def resolve_chromium_executable() -> str | None:
    """Resolve Chromium binary from env or system PATH, or None to use Playwright's bundled browser."""
    env_path = os.getenv("CHROMIUM_PATH", "").strip()
    if env_path and Path(env_path).is_file():
        return env_path

    for candidate in (
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/usr/bin/google-chrome",
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
        shutil.which("google-chrome"),
    ):
        if candidate and Path(candidate).is_file():
            return str(candidate)
    return None


class CDCLiveClient:
    """Single-thread-affine Playwright worker that queries getStudentReport(rollNo) on the live CDC app."""

    def __init__(self, executable_path: str | None = None) -> None:
        self._executable_path = executable_path or resolve_chromium_executable()
        # Playwright sync_api is strictly affine to the OS thread that started it.
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cdc-pw")
        self._pw = None
        self._browser = None
        self._page = None
        self._frame = None

    def _launch_browser(self) -> None:
        if self._pw is None:
            self._pw = sync_playwright().start()
        launch_kwargs: dict[str, Any] = {
            "headless": True,
            "args": [
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--disable-dev-shm-usage",
            ],
        }
        if self._executable_path:
            launch_kwargs["executable_path"] = self._executable_path
        self._browser = self._pw.chromium.launch(**launch_kwargs)
        self._page = self._browser.new_page()

    def _ensure_ready(self, force_reload: bool = False) -> None:
        if self._browser is None or not self._browser.is_connected() or self._page is None or self._page.is_closed():
            self._close_browser_only()
            self._launch_browser()
            force_reload = True

        if force_reload or self._frame is None:
            self._page.goto(CDC_URL, wait_until="networkidle", timeout=45000)
            self._frame = None
            for _ in range(30):
                for frame in self._page.frames:
                    try:
                        if frame.locator("button:has-text('View Report')").count() > 0:
                            self._frame = frame
                            break
                    except Exception:
                        pass
                if self._frame is not None:
                    break
                time.sleep(0.3)
            if self._frame is None:
                raise RuntimeError("Could not locate CDC report card iframe")

    def _close_browser_only(self) -> None:
        try:
            if self._browser is not None:
                self._browser.close()
        except Exception:
            pass
        self._browser = None
        self._page = None
        self._frame = None

    def _invoke_rpc(self, roll_no: str) -> dict[str, Any]:
        return self._frame.evaluate(
            """(rollNo) => new Promise((resolve) => {
                let settled = false;
                const timer = setTimeout(() => {
                    if (!settled) {
                        settled = true;
                        resolve({ ok: false, err: 'CDC live lookup timed out' });
                    }
                }, 20000);
                try {
                    google.script.run
                        .withSuccessHandler((res) => {
                            if (!settled) {
                                settled = true;
                                clearTimeout(timer);
                                resolve({ ok: true, res });
                            }
                        })
                        .withFailureHandler((err) => {
                            if (!settled) {
                                settled = true;
                                clearTimeout(timer);
                                resolve({ ok: false, err: String(err) });
                            }
                        })
                        .getStudentReport(rollNo);
                } catch (e) {
                    if (!settled) {
                        settled = true;
                        clearTimeout(timer);
                        resolve({ ok: false, err: String(e) });
                    }
                }
            })""",
            roll_no,
        )

    def _fetch_student_on_worker(self, clean_roll: str) -> dict[str, Any]:
        self._ensure_ready(force_reload=False)
        try:
            out = self._invoke_rpc(clean_roll)
        except Exception:
            self._ensure_ready(force_reload=True)
            out = self._invoke_rpc(clean_roll)

        if not out.get("ok"):
            self._ensure_ready(force_reload=True)
            out = self._invoke_rpc(clean_roll)

        if not out.get("ok"):
            raise RuntimeError(out.get("err") or "Live CDC fetch failed")
        return out["res"]

    def _fetch_batch_on_worker(self, clean_rolls: list[str]) -> list[dict[str, Any]]:
        js = """(rollList) => Promise.all(rollList.map((rollNo) => new Promise((resolve) => {
            let settled = false;
            const timer = setTimeout(() => {
                if (!settled) {
                    settled = true;
                    resolve({ rollNo, ok: false, err: 'CDC live lookup timed out' });
                }
            }, 20000);
            try {
                google.script.run
                    .withSuccessHandler((res) => {
                        if (!settled) {
                            settled = true;
                            clearTimeout(timer);
                            resolve({ rollNo, ok: true, res });
                        }
                    })
                    .withFailureHandler((err) => {
                        if (!settled) {
                            settled = true;
                            clearTimeout(timer);
                            resolve({ rollNo, ok: false, err: String(err) });
                        }
                    })
                    .getStudentReport(rollNo);
            } catch (e) {
                if (!settled) {
                    settled = true;
                    clearTimeout(timer);
                    resolve({ rollNo, ok: false, err: String(e) });
                }
            }
        })))"""

        self._ensure_ready(force_reload=False)
        try:
            return self._frame.evaluate(js, clean_rolls)
        except Exception:
            self._ensure_ready(force_reload=True)
            return self._frame.evaluate(js, clean_rolls)

    def _close_on_worker(self) -> None:
        try:
            self._close_browser_only()
        finally:
            if self._pw is not None:
                try:
                    self._pw.stop()
                except Exception:
                    pass
                self._pw = None

    def fetch_student(self, roll_no: str) -> dict[str, Any]:
        """Fetch live report card data for a roll number from the CDC page."""
        clean_roll = str(roll_no).strip()
        if not clean_roll:
            return {"success": False, "message": "Roll number is required."}
        return self._executor.submit(self._fetch_student_on_worker, clean_roll).result()

    def fetch_students_batch(self, rolls: list[str]) -> list[dict[str, Any]]:
        """Fetch a small batch of roll numbers concurrently inside the active CDC iframe."""
        clean_rolls = [str(r).strip() for r in rolls if str(r).strip()]
        if not clean_rolls:
            return []
        return self._executor.submit(self._fetch_batch_on_worker, clean_rolls).result()

    def close(self) -> None:
        try:
            self._executor.submit(self._close_on_worker).result(timeout=10)
        except Exception:
            pass
        self._executor.shutdown(wait=False)
