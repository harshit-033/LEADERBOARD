"""Real-time CDC Google Apps Script client using direct HTTP RPC with Chromium fallback."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import logging
import os
from pathlib import Path
import shutil
import time
from typing import Any

import httpx
from playwright.sync_api import sync_playwright

logger = logging.getLogger(__name__)

CDC_URL = (
    "https://script.google.com/a/macros/glbitm.ac.in/s/"
    "AKfycby860NNoT4AIX7_P0w60uz1J3CNTaSz5XcrxsAGsJN2oD13vltlUv-49F_qPbEGY2_0/exec"
)
CDC_CALLBACK_URL = (
    "https://script.google.com/macros/s/"
    "AKfycby860NNoT4AIX7_P0w60uz1J3CNTaSz5XcrxsAGsJN2oD13vltlUv-49F_qPbEGY2_0/callback"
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


def _parse_apps_script_callback(raw_text: str) -> dict[str, Any]:
    """Decode a Google Apps Script `callback` op.exec JSON payload."""
    body = raw_text.lstrip()
    if body.startswith(")]}'"):
        parts = body.split("\n", 1)
        body = parts[1] if len(parts) > 1 else ""
    outer = json.loads(body)
    if not isinstance(outer, list):
        raise RuntimeError(f"Unexpected Apps Script envelope: {raw_text[:160]}")
    for item in outer:
        if isinstance(item, list) and len(item) >= 2 and item[0] == "op.exec":
            inner = item[1]
            if isinstance(inner, list) and len(inner) >= 2 and isinstance(inner[1], str):
                return json.loads(inner[1])
    raise RuntimeError(f"Missing op.exec payload in Apps Script response: {raw_text[:160]}")


class CDCLiveClient:
    """Queries getStudentReport(rollNo) on the live CDC app via direct HTTP RPC with Chromium fallback."""

    def __init__(self, executable_path: str | None = None) -> None:
        self._executable_path = executable_path or resolve_chromium_executable()
        # Direct HTTP client avoids spinning up 300MB Chromium processes on Railway containers.
        self._http = httpx.Client(
            follow_redirects=True,
            timeout=httpx.Timeout(20.0, connect=8.0),
            limits=httpx.Limits(max_connections=16, max_keepalive_connections=10),
            headers={"X-Same-Domain": "1"},
        )
        self._batch_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="cdc-rpc")
        # Playwright sync_api is strictly affine to the OS thread that started it.
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cdc-pw")
        self._pw = None
        self._browser = None
        self._page = None
        self._frame = None

    def _direct_rpc_request(self, roll_no: str) -> dict[str, Any]:
        payload = {
            "request": json.dumps(
                ["getStudentReport", json.dumps([roll_no]), None, [0], None, None, 1, 0]
            )
        }
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                resp = self._http.post(
                    CDC_CALLBACK_URL,
                    params={"nocache_id": "6"},
                    data=payload,
                )
                resp.raise_for_status()
                return _parse_apps_script_callback(resp.text)
            except Exception as exc:
                last_exc = exc
                if attempt == 0:
                    time.sleep(0.25)
        raise RuntimeError(f"Direct CDC RPC failed: {last_exc}") from last_exc

    def _launch_browser(self) -> None:
        if self._pw is None:
            self._pw = sync_playwright().start()
        launch_kwargs: dict[str, Any] = {
            "headless": True,
            "args": [
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--disable-dev-shm-usage",
                "--disable-gpu",
                "--disable-software-rasterizer",
                "--disable-extensions",
                "--disable-background-networking",
                "--no-first-run",
                "--mute-audio",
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
            try:
                self._page.goto(CDC_URL, wait_until="networkidle", timeout=45000)
            except Exception:
                # If the tab crashed in-place (is_closed() can stay False), fully recycle the browser.
                self._close_browser_only()
                self._launch_browser()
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
            self._close_browser_only()
            self._ensure_ready(force_reload=True)
            out = self._invoke_rpc(clean_roll)

        if not out.get("ok"):
            self._close_browser_only()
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
            self._close_browser_only()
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
        """Fetch live report card data for a roll number via direct HTTP RPC with Chromium fallback."""
        clean_roll = str(roll_no).strip()
        if not clean_roll:
            return {"success": False, "message": "Roll number is required."}
        try:
            return self._direct_rpc_request(clean_roll)
        except Exception as exc:
            logger.warning("Direct CDC RPC failed for %s (%s); trying Chromium fallback", clean_roll, exc)
            return self._executor.submit(self._fetch_student_on_worker, clean_roll).result()

    def _fetch_batch_item_direct(self, clean_roll: str) -> dict[str, Any]:
        try:
            res = self._direct_rpc_request(clean_roll)
            return {"rollNo": clean_roll, "ok": True, "res": res}
        except Exception as exc:
            return {"rollNo": clean_roll, "ok": False, "err": str(exc)}

    def fetch_students_batch(self, rolls: list[str]) -> list[dict[str, Any]]:
        """Fetch a small batch of roll numbers concurrently via direct HTTP RPC with Chromium fallback."""
        clean_rolls = [str(r).strip() for r in rolls if str(r).strip()]
        if not clean_rolls:
            return []
        results = list(self._batch_pool.map(self._fetch_batch_item_direct, clean_rolls))
        if results and all(not item.get("ok") for item in results):
            logger.warning("Direct CDC batch RPC failed for all %d items; falling back to Chromium", len(clean_rolls))
            return self._executor.submit(self._fetch_batch_on_worker, clean_rolls).result()
        return results

    def close(self) -> None:
        try:
            self._http.close()
        except Exception:
            pass
        self._batch_pool.shutdown(wait=False)
        try:
            self._executor.submit(self._close_on_worker).result(timeout=10)
        except Exception:
            pass
        self._executor.shutdown(wait=False)
