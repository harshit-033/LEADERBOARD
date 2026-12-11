"""Live upcoming coding contests aggregator for Codeforces, CodeChef, and LeetCode."""

from __future__ import annotations

import asyncio
from datetime import datetime
import time
from typing import Any

import httpx

CONTESTS_CACHE_TTL_SECONDS = 600

_contests_lock = asyncio.Lock()
_contests_cache: dict[str, Any] = {
    "fetchedAt": None,
    "fetchedEpoch": 0.0,
    "byPlatform": {},
    "platformStatus": {},
}

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; CDC-Student-Portal/1.0)",
    "Accept": "application/json",
}


async def _fetch_codeforces_contests(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    resp = await client.get("https://codeforces.com/api/contest.list", params={"gym": "false"})
    resp.raise_for_status()
    data = resp.json()
    if data.get("status") != "OK":
        raise RuntimeError(data.get("comment") or "Codeforces API returned non-OK status")

    now = int(time.time())
    items: list[dict[str, Any]] = []
    for c in data.get("result") or []:
        if c.get("phase") != "BEFORE":
            continue
        start_sec = int(c.get("startTimeSeconds") or 0)
        dur_sec = int(c.get("durationSeconds") or 0)
        if start_sec <= now - 60:
            continue
        cid = c.get("id")
        items.append({
            "id": f"cf-{cid}",
            "platform": "codeforces",
            "platformLabel": "Codeforces",
            "name": str(c.get("name") or f"Codeforces Contest {cid}").strip(),
            "contestType": str(c.get("type") or "CF").strip(),
            "url": f"https://codeforces.com/contests/{cid}",
            "startEpoch": start_sec,
            "durationSeconds": dur_sec,
            "endEpoch": start_sec + dur_sec,
        })
    return items


async def _fetch_codechef_contests(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    resp = await client.get("https://www.codechef.com/api/list/contests/all")
    resp.raise_for_status()
    data = resp.json()
    if data.get("status") not in (None, "success"):
        raise RuntimeError(data.get("message") or "CodeChef API returned error status")

    now = int(time.time())
    items: list[dict[str, Any]] = []
    for c in data.get("future_contests") or []:
        iso_start = c.get("contest_start_date_iso")
        iso_end = c.get("contest_end_date_iso")
        if not iso_start:
            continue
        start_epoch = int(datetime.fromisoformat(str(iso_start)).timestamp())
        dur_mins = c.get("contest_duration")
        if dur_mins is not None and str(dur_mins).strip().isdigit():
            dur_sec = int(str(dur_mins).strip()) * 60
        elif iso_end:
            end_epoch = int(datetime.fromisoformat(str(iso_end)).timestamp())
            dur_sec = max(0, end_epoch - start_epoch)
        else:
            dur_sec = 0
        if start_epoch <= now - 60:
            continue
        code = str(c.get("contest_code") or "").strip()
        items.append({
            "id": f"cc-{code}",
            "platform": "codechef",
            "platformLabel": "CodeChef",
            "name": str(c.get("contest_name") or code).strip(),
            "contestType": code,
            "url": f"https://www.codechef.com/{code}" if code else "https://www.codechef.com/contests",
            "startEpoch": start_epoch,
            "durationSeconds": dur_sec,
            "endEpoch": start_epoch + dur_sec,
        })
    return items


async def _fetch_leetcode_contests(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    resp = await client.post(
        "https://leetcode.com/graphql",
        json={"query": "{ upcomingContests { title titleSlug startTime duration } }"},
        headers={
            **_HEADERS,
            "Content-Type": "application/json",
            "Referer": "https://leetcode.com/contest/",
            "Origin": "https://leetcode.com",
        },
    )
    resp.raise_for_status()
    payload = resp.json()
    contests = (payload.get("data") or {}).get("upcomingContests")
    if contests is None:
        raise RuntimeError("LeetCode upcomingContests missing in GraphQL response")

    now = int(time.time())
    items: list[dict[str, Any]] = []
    for c in contests:
        start_sec = int(c.get("startTime") or 0)
        dur_sec = int(c.get("duration") or 0)
        if start_sec <= now - 60:
            continue
        slug = str(c.get("titleSlug") or "").strip()
        items.append({
            "id": f"lc-{slug or start_sec}",
            "platform": "leetcode",
            "platformLabel": "LeetCode",
            "name": str(c.get("title") or slug).strip(),
            "contestType": "Biweekly" if "biweekly" in slug.lower() else "Weekly",
            "url": f"https://leetcode.com/contest/{slug}/" if slug else "https://leetcode.com/contest/",
            "startEpoch": start_sec,
            "durationSeconds": dur_sec,
            "endEpoch": start_sec + dur_sec,
        })
    return items


async def get_upcoming_contests(refresh: bool = False) -> dict[str, Any]:
    """Return cached or freshly fetched upcoming contests across LC, CC, and CF."""
    async with _contests_lock:
        now_mono = time.monotonic()
        if (
            not refresh
            and _contests_cache["byPlatform"]
            and (now_mono - float(_contests_cache["fetchedEpoch"])) < CONTESTS_CACHE_TTL_SECONDS
        ):
            combined = _merge_and_sort_contests(_contests_cache["byPlatform"])
            return {
                "contests": combined,
                "count": len(combined),
                "platformStatus": dict(_contests_cache["platformStatus"]),
                "fetchedAt": _contests_cache["fetchedAt"],
                "cached": True,
            }

        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True, headers=_HEADERS) as client:
            results = await asyncio.gather(
                _fetch_leetcode_contests(client),
                _fetch_codechef_contests(client),
                _fetch_codeforces_contests(client),
                return_exceptions=True,
            )

        platforms = ("leetcode", "codechef", "codeforces")
        by_platform: dict[str, list[dict[str, Any]]] = dict(_contests_cache["byPlatform"])
        status_map: dict[str, str] = {}

        for plat, res in zip(platforms, results):
            if isinstance(res, Exception):
                status_map[plat] = f"error: {res}"
            else:
                by_platform[plat] = res
                status_map[plat] = "ok"

        now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        _contests_cache["byPlatform"] = by_platform
        _contests_cache["platformStatus"] = status_map
        _contests_cache["fetchedAt"] = now_iso
        _contests_cache["fetchedEpoch"] = time.monotonic()

        combined = _merge_and_sort_contests(by_platform)
        return {
            "contests": combined,
            "count": len(combined),
            "platformStatus": status_map,
            "fetchedAt": now_iso,
            "cached": False,
        }


def _merge_and_sort_contests(by_platform: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    now = int(time.time())
    merged: list[dict[str, Any]] = []
    for plist in by_platform.values():
        for item in plist:
            if int(item.get("startEpoch") or 0) > now - 60:
                merged.append(item)
    merged.sort(key=lambda c: (int(c["startEpoch"]), c["platformLabel"], c["name"]))
    return merged

