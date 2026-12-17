"""FastAPI server for the CDC Student Ranking, Coding Analytics & Comparison Portal."""

from __future__ import annotations

import asyncio
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import re
import shutil
import threading
import time
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from cdc_live import CDCLiveClient, resolve_chromium_executable
from coding_profiles import get_student_coding_profiles
from contests import get_upcoming_contests
from doom_ai import compute_cdc_score_breakdown, generate_doom_report, run_doom_chat

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.getenv("CDC_DATA_DIR") or (BASE_DIR / "data"))
SEED_DIR = BASE_DIR / "data_seed"
STATIC_DIR = BASE_DIR / "static"
CDC_CACHE_PATH = DATA_DIR / "cdc_cache.json"

LIVE_RATE_LIMIT_PER_MIN = int(os.getenv("LIVE_RATE_LIMIT_PER_MIN", "15"))
logger = logging.getLogger(__name__)

_cdc_lock = threading.Lock()
_cdc_store: dict[str, dict[str, Any]] = {}
_live_client = CDCLiveClient()

_rate_lock = threading.Lock()
_rate_buckets: dict[str, deque[float]] = {}
_roll_locks: dict[str, asyncio.Lock] = {}

SYNC_COOLDOWN_SECONDS = int(os.getenv("CDC_SYNC_COOLDOWN_SECONDS", "300"))
_sync_lock = threading.Lock()
_sync_task: asyncio.Task[None] | None = None
_sync_priority_queue: deque[str] = deque()
_sync_state: dict[str, Any] = {
    "running": False,
    "processed": 0,
    "total": 0,
    "updated": 0,
    "failed": 0,
    "lastStartedAt": None,
    "lastCompletedAt": None,
    "lastCompletedEpoch": 0.0,
    "error": None,
}


def _get_client_ip(request: Request) -> str:
    xff = request.headers.get("x-forwarded-for", "").strip()
    if xff:
        return xff.split(",")[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def _enforce_live_rate_limit(request: Request, weight: int = 1) -> None:
    if LIVE_RATE_LIMIT_PER_MIN <= 0:
        return
    ip = _get_client_ip(request)
    now = time.monotonic()
    cutoff = now - 60.0
    with _rate_lock:
        dq = _rate_buckets.setdefault(ip, deque())
        while dq and dq[0] < cutoff:
            dq.popleft()
        if len(dq) + weight > LIVE_RATE_LIMIT_PER_MIN:
            raise HTTPException(
                status_code=429,
                detail="Too many live refresh requests from your IP. Please wait a minute and try again.",
                headers={"Retry-After": "60"},
            )
        for _ in range(weight):
            dq.append(now)


def _parse_int(val: Any) -> int | None:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s == "-":
        return None
    try:
        return int(s)
    except ValueError:
        try:
            f = float(s)
            return int(f) if f.is_integer() else None
        except ValueError:
            return None


def _parse_float(val: Any) -> float | None:
    if val is None:
        return None
    s = str(val).strip().rstrip("%").strip()
    if not s or s in ("-", "ABSENT", "A"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _split_assessments(raw: Any) -> list[str]:
    if not raw:
        return ["-", "-", "-"]
    parts = [p.strip() for p in str(raw).split("|")]
    while len(parts) < 3:
        parts.append("-")
    return parts[:3]


def _format_pct_display(raw: Any) -> str:
    if raw is None:
        return "-"
    s = str(raw).strip()
    if not s or s == "-":
        return "-"
    if s.upper() == "ABSENT":
        return "ABSENT"
    if s.endswith("%"):
        return s
    try:
        float(s)
        return f"{s}%"
    except ValueError:
        return s


def _seed_data_if_needed() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    seed_cdc = SEED_DIR / "cdc_cache.json"
    if not CDC_CACHE_PATH.exists() and seed_cdc.exists():
        shutil.copy2(seed_cdc, CDC_CACHE_PATH)


def _load_cdc_store() -> None:
    global _cdc_store
    _seed_data_if_needed()
    if CDC_CACHE_PATH.exists():
        _cdc_store = json.loads(CDC_CACHE_PATH.read_text(encoding="utf-8"))
    else:
        _cdc_store = {}


def _save_cdc_store() -> None:
    CDC_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CDC_CACHE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(_cdc_store, ensure_ascii=False), encoding="utf-8")
    tmp.replace(CDC_CACHE_PATH)


def _assign_metric_ranks(
    records: list[dict[str, Any]],
    num_key: str,
    out_rank_key: str,
    descending: bool = True,
) -> int:
    """Assign 1-based standard competition ranks for a numeric student field; returns ranked count."""
    eligible = [r for r in records if r.get(num_key) is not None]
    eligible.sort(
        key=lambda r: (
            -float(r[num_key]) if descending else float(r[num_key]),
            r["codingRankNum"] if r["codingRankNum"] is not None else 10**9,
            r["rollNo"],
        )
    )
    prev_val: float | None = None
    prev_rank = 0
    for idx, r in enumerate(eligible, start=1):
        val = float(r[num_key])
        if prev_val is not None and val == prev_val:
            rank = prev_rank
        else:
            rank = idx
            prev_val = val
            prev_rank = rank
        r[out_rank_key] = rank

    for r in records:
        if r.get(num_key) is None:
            r[out_rank_key] = None
    return len(eligible)


def _build_enriched_roster() -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, Any]]:
    with _cdc_lock:
        snapshot = list(_cdc_store.values())

    records: list[dict[str, Any]] = []
    for entry in snapshot:
        roll = entry["rollNo"]
        st = entry.get("student") or {}
        rank_int = _parse_int(st.get("collegeCodingRank"))
        avg_num = _parse_float(st.get("assessment3"))
        cp_num = _parse_float(st.get("cpScore"))
        comm_num = _parse_float(st.get("communicationScore"))
        odd_num = _parse_float(st.get("oddAttendance"))
        even_num = _parse_float(st.get("evenAttendance"))

        a123 = _split_assessments(st.get("assessment1"))
        a456 = _split_assessments(st.get("assessment2"))
        assessments = []
        for idx, val in enumerate(a123 + a456, start=1):
            assessments.append({
                "label": f"A{idx}",
                "raw": val,
                "score": _parse_float(val),
            })

        records.append({
            "rollNo": roll,
            "name": (st.get("name") or "-").strip(),
            "branch": (st.get("branch") or "-").strip(),
            "email": (st.get("email") or "-").strip(),
            "cycle1": (st.get("cycle1") or "-").strip(),
            "cycle2": (st.get("cycle2") or "-").strip(),
            "cycle3": (st.get("cycle3") or "-").strip(),
            "assessment1": (st.get("assessment1") or "-").strip(),
            "assessment2": (st.get("assessment2") or "-").strip(),
            "assessments": assessments,
            "assessmentsAvg": (st.get("assessment3") or "-").strip(),
            "assessmentsAvgNum": avg_num,
            "leetcodeUrl": (st.get("assessment4") or "-").strip(),
            "codeforcesUrl": (st.get("assessment5") or "-").strip(),
            "codechefUrl": (st.get("assessment6") or "-").strip(),
            "oddAttendance": _format_pct_display(st.get("oddAttendance")),
            "oddAttendanceNum": odd_num,
            "evenAttendance": _format_pct_display(st.get("evenAttendance")),
            "evenAttendanceNum": even_num,
            "cpScore": _format_pct_display(st.get("cpScore")),
            "cpScoreNum": cp_num,
            "commScore": _format_pct_display(st.get("communicationScore")),
            "commScoreNum": comm_num,
            "codingRank": str(rank_int) if rank_int is not None else "-",
            "codingRankNum": rank_int,
            "status": (st.get("status") or "-").strip(),
            "seating": entry.get("seating") or {},
            "fetchedAt": entry.get("fetchedAt"),
        })

    records.sort(
        key=lambda r: (
            0 if r["codingRankNum"] is not None else 1,
            r["codingRankNum"] if r["codingRankNum"] is not None else 10**9,
            -(r["assessmentsAvgNum"] if r["assessmentsAvgNum"] is not None else -1.0),
            r["rollNo"],
        )
    )

    ranked_total = sum(1 for r in records if r["codingRankNum"] is not None)
    branch_counters: dict[str, int] = {}
    branch_totals: dict[str, int] = {}
    for r in records:
        if r["codingRankNum"] is not None:
            br = r["branch"]
            branch_totals[br] = branch_totals.get(br, 0) + 1

    for pos, r in enumerate(records, start=1):
        r["position"] = pos
        if r["codingRankNum"] is not None:
            br = r["branch"]
            branch_counters[br] = branch_counters.get(br, 0) + 1
            r["branchRank"] = branch_counters[br]
            r["branchRankedTotal"] = branch_totals[br]
            r["rankedTotal"] = ranked_total
            r["percentile"] = round(((ranked_total - r["codingRankNum"] + 1) / ranked_total) * 100, 1)
        else:
            r["branchRank"] = None
            r["branchRankedTotal"] = branch_totals.get(r["branch"], 0)
            r["rankedTotal"] = ranked_total
            r["percentile"] = None

    avg_ranked_total = _assign_metric_ranks(records, "assessmentsAvgNum", "assessmentsAvgRank", descending=True)
    cp_ranked_total = _assign_metric_ranks(records, "cpScoreNum", "cpScoreRank", descending=True)
    comm_ranked_total = _assign_metric_ranks(records, "commScoreNum", "commScoreRank", descending=True)
    att_ranked_total = _assign_metric_ranks(records, "oddAttendanceNum", "oddAttendanceRank", descending=True)

    parameter_totals = {
        "codingRank": ranked_total,
        "assessmentsAvg": avg_ranked_total,
        "cpScore": cp_ranked_total,
        "commScore": comm_ranked_total,
        "oddAttendance": att_ranked_total,
    }
    for r in records:
        r["parameterRanks"] = {
            "codingRank": {"rank": r["codingRankNum"], "total": ranked_total},
            "assessmentsAvg": {"rank": r["assessmentsAvgRank"], "total": avg_ranked_total},
            "cpScore": {"rank": r["cpScoreRank"], "total": cp_ranked_total},
            "commScore": {"rank": r["commScoreRank"], "total": comm_ranked_total},
            "oddAttendance": {"rank": r["oddAttendanceRank"], "total": att_ranked_total},
        }

    by_roll = {r["rollNo"]: r for r in records}
    meta = {
        "totalStudents": len(records),
        "rankedStudents": ranked_total,
        "unrankedStudents": len(records) - ranked_total,
        "parameterTotals": parameter_totals,
    }
    return records, by_roll, meta


@asynccontextmanager
async def lifespan(_: FastAPI):
    _load_cdc_store()
    yield
    if _sync_task and not _sync_task.done():
        _sync_task.cancel()
    _live_client.close()


app = FastAPI(title="CDC Student Portal", lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=1000)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class CompareRequest(BaseModel):
    rolls: list[str] = Field(..., min_length=2, max_length=4)
    refresh: bool = False


class DoomChatTurn(BaseModel):
    role: str
    text: str


class DoomChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=2000)
    history: list[DoomChatTurn] = Field(default_factory=list)
    contextType: str = "leaderboard"
    rolls: list[str] = Field(default_factory=list)


class DoomReportRequest(BaseModel):
    mode: str = Field(..., pattern="^(profile|compare)$")
    rolls: list[str] = Field(..., min_length=1, max_length=4)


class SyncStartRequest(BaseModel):
    force: bool = False
    priorityRolls: list[str] = Field(default_factory=list, max_length=100)


@app.get("/")
async def serve_index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {
        "ok": True,
        "cachedStudents": len(_cdc_store),
        "dataDir": str(DATA_DIR),
        "chromium": resolve_chromium_executable() or "playwright-bundled",
    }


@app.get("/api/overview")
async def overview() -> dict[str, Any]:
    records, _, meta = _build_enriched_roster()
    branches: dict[str, dict[str, Any]] = {}
    statuses: dict[str, int] = {}

    avg_scores = [r["assessmentsAvgNum"] for r in records if r["assessmentsAvgNum"] is not None]
    cp_scores = [r["cpScoreNum"] for r in records if r["cpScoreNum"] is not None]

    for r in records:
        st = r["status"]
        statuses[st] = statuses.get(st, 0) + 1
        br = r["branch"]
        b = branches.setdefault(
            br,
            {
                "branch": br,
                "total": 0,
                "ranked": 0,
                "bestRank": None,
                "avgScores": [],
                "cpScores": [],
                "attScores": [],
            },
        )
        b["total"] += 1
        if r["codingRankNum"] is not None:
            b["ranked"] += 1
            if b["bestRank"] is None or r["codingRankNum"] < b["bestRank"]:
                b["bestRank"] = r["codingRankNum"]
        if r["assessmentsAvgNum"] is not None:
            b["avgScores"].append(r["assessmentsAvgNum"])
        if r["cpScoreNum"] is not None:
            b["cpScores"].append(r["cpScoreNum"])
        if r["oddAttendanceNum"] is not None:
            b["attScores"].append(r["oddAttendanceNum"])

    branch_summary = []
    for b in branches.values():
        branch_summary.append({
            "branch": b["branch"],
            "total": b["total"],
            "ranked": b["ranked"],
            "bestRank": b["bestRank"],
            "avgAssessment": round(sum(b["avgScores"]) / len(b["avgScores"]), 2) if b["avgScores"] else None,
            "avgCpScore": round(sum(b["cpScores"]) / len(b["cpScores"]), 2) if b["cpScores"] else None,
            "avgAttendance": round(sum(b["attScores"]) / len(b["attScores"]), 2) if b["attScores"] else None,
        })
    branch_summary.sort(key=lambda x: (-x["ranked"], x["bestRank"] or 10**9))

    status_summary = [
        {"status": k, "count": v}
        for k, v in sorted(statuses.items(), key=lambda kv: -kv[1])
    ]

    return {
        **meta,
        "overallAvgAssessment": round(sum(avg_scores) / len(avg_scores), 2) if avg_scores else None,
        "overallAvgCpScore": round(sum(cp_scores) / len(cp_scores), 2) if cp_scores else None,
        "branches": branch_summary,
        "statuses": status_summary,
        "topStudents": records[:5],
    }


_RANK_FIELD_MAP = {
    "codingRank": ("codingRankNum", "codingRank"),
    "assessmentsAvg": ("assessmentsAvgRank", "assessmentsAvg"),
    "cpScore": ("cpScoreRank", "cpScore"),
    "commScore": ("commScoreRank", "commScore"),
    "oddAttendance": ("oddAttendanceRank", "oddAttendance"),
}


@app.get("/api/students")
async def list_students(
    q: str = Query("", max_length=100),
    branch: str = Query("ALL"),
    status: str = Query("ALL"),
    ranked_only: bool = Query(False),
    sort_by: str = Query("codingRank"),
    order: str = Query("asc"),
    page: int = Query(1, ge=1),
    limit: int = Query(50, ge=1, le=200),
) -> dict[str, Any]:
    records, _, meta = _build_enriched_roster()
    q_clean = q.strip().lower()
    active_rank_field, active_rank_by = _RANK_FIELD_MAP.get(sort_by, ("codingRankNum", "codingRank"))

    filtered = []
    for r in records:
        if branch != "ALL" and r["branch"] != branch:
            continue
        if status != "ALL" and r["status"] != status:
            continue
        if ranked_only and r.get(active_rank_field) is None:
            continue
        if q_clean:
            if q_clean not in r["rollNo"].lower() and q_clean not in r["name"].lower():
                continue
        filtered.append(r)

    reverse = order.lower() == "desc"

    def _sort_key(r: dict[str, Any]) -> tuple[Any, ...]:
        if sort_by == "name":
            return (0, r["name"].lower(), r["rollNo"])
        if sort_by == "rollNo":
            return (0, r["rollNo"])
        if sort_by == "assessmentsAvg":
            v = r["assessmentsAvgNum"]
            if v is None:
                return (1, 0, r["rollNo"])
            return (0, -v if reverse else v, r["codingRankNum"] if r["codingRankNum"] is not None else 10**9, r["rollNo"])
        if sort_by == "cpScore":
            v = r["cpScoreNum"]
            if v is None:
                return (1, 0, r["rollNo"])
            return (0, -v if reverse else v, r["codingRankNum"] if r["codingRankNum"] is not None else 10**9, r["rollNo"])
        if sort_by == "commScore":
            v = r["commScoreNum"]
            if v is None:
                return (1, 0, r["rollNo"])
            return (0, -v if reverse else v, r["codingRankNum"] if r["codingRankNum"] is not None else 10**9, r["rollNo"])
        if sort_by == "oddAttendance":
            v = r["oddAttendanceNum"]
            if v is None:
                return (1, 0, r["rollNo"])
            return (0, -v if reverse else v, r["codingRankNum"] if r["codingRankNum"] is not None else 10**9, r["rollNo"])
        v = r["codingRankNum"]
        if v is None:
            return (1, 10**9, r["rollNo"])
        return (0, -v if reverse else v, r["rollNo"])

    if sort_by in ("name", "rollNo"):
        filtered.sort(key=_sort_key, reverse=reverse)
    else:
        filtered.sort(key=_sort_key)

    total = len(filtered)
    start = (page - 1) * limit
    items = filtered[start:start + limit]
    for item in items:
        rank_val = item.get(active_rank_field)
        item["activeRankNum"] = rank_val
        item["activeRank"] = str(rank_val) if rank_val is not None else "-"
        item["activeRankBy"] = active_rank_by

    return {
        "total": total,
        "page": page,
        "limit": limit,
        "totalPages": max(1, (total + limit - 1) // limit),
        "rankBy": active_rank_by,
        "meta": meta,
        "items": items,
    }


@app.get("/api/contests")
async def upcoming_contests(refresh: bool = Query(False)) -> dict[str, Any]:
    return await get_upcoming_contests(refresh=refresh)


async def _refresh_student_live(roll_no: str) -> dict[str, Any]:
    lock = _roll_locks.setdefault(roll_no, asyncio.Lock())
    async with lock:
        res = await asyncio.to_thread(_live_client.fetch_student, roll_no)
        if not res or not res.get("success") or not res.get("student"):
            msg = (res or {}).get("message") or f"No report card found for Roll No. {roll_no}"
            raise HTTPException(status_code=404, detail=msg)

        now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with _cdc_lock:
            existing = _cdc_store.get(roll_no, {})
            _cdc_store[roll_no] = {
                "rollNo": roll_no,
                "student": res["student"],
                "seating": existing.get("seating", {}),
                "fetchedAt": now_iso,
            }
            _save_cdc_store()
        return _cdc_store[roll_no]


@app.get("/api/student/{roll_no}")
async def get_student(
    request: Request,
    roll_no: str,
    live: bool = Query(False),
) -> dict[str, Any]:
    clean_roll = roll_no.strip()
    if not clean_roll:
        raise HTTPException(status_code=400, detail="Roll number is required")

    live_refreshed = False
    live_error: str | None = None
    if live or clean_roll not in _cdc_store:
        _enforce_live_rate_limit(request, weight=1)
        try:
            await _refresh_student_live(clean_roll)
            live_refreshed = True
        except HTTPException:
            raise
        except Exception as exc:
            logger.warning("Live CDC refresh failed for %s: %s", clean_roll, exc)
            live_error = str(exc)
            if clean_roll not in _cdc_store:
                raise HTTPException(
                    status_code=502,
                    detail=f"Live CDC fetch failed for {clean_roll}: {live_error}",
                ) from exc

    _, by_roll, _ = _build_enriched_roster()
    student = by_roll.get(clean_roll)
    if not student:
        raise HTTPException(status_code=404, detail=f"Student {clean_roll} not found")

    return {
        "student": student,
        "liveRefreshed": live_refreshed,
        **({"liveError": live_error} if live_error else {}),
    }


@app.get("/api/student/{roll_no}/coding")
async def get_student_coding(
    request: Request,
    roll_no: str,
    refresh: bool = Query(False),
) -> dict[str, Any]:
    clean_roll = roll_no.strip()
    if refresh:
        _enforce_live_rate_limit(request, weight=1)
    with _cdc_lock:
        entry = _cdc_store.get(clean_roll)
    if not entry:
        _enforce_live_rate_limit(request, weight=1)
        await _refresh_student_live(clean_roll)
        with _cdc_lock:
            entry = _cdc_store.get(clean_roll)

    coding = await get_student_coding_profiles(clean_roll, entry["student"], refresh=refresh)
    score_breakdown = compute_cdc_score_breakdown(coding)
    return {
        "rollNo": clean_roll,
        "coding": coding,
        "scoreBreakdown": score_breakdown,
    }


@app.post("/api/compare")
async def compare_students(request: Request, req: CompareRequest) -> dict[str, Any]:
    unique_rolls: list[str] = []
    for r in req.rolls:
        cr = r.strip()
        if cr and cr not in unique_rolls:
            unique_rolls.append(cr)

    if len(unique_rolls) < 2 or len(unique_rolls) > 4:
        raise HTTPException(status_code=400, detail="Please select between 2 and 4 distinct students to compare.")

    if req.refresh:
        _enforce_live_rate_limit(request, weight=len(unique_rolls))
        results = await asyncio.gather(
            *[_refresh_student_live(r) for r in unique_rolls],
            return_exceptions=True,
        )
        for roll, res in zip(unique_rolls, results):
            if isinstance(res, HTTPException):
                raise res
            if isinstance(res, Exception):
                logger.warning("Live CDC compare refresh failed for %s: %s", roll, res)
                if roll not in _cdc_store:
                    raise HTTPException(status_code=502, detail=f"Live CDC fetch failed for {roll}: {res}") from res
    else:
        missing = [r for r in unique_rolls if r not in _cdc_store]
        if missing:
            _enforce_live_rate_limit(request, weight=len(missing))
            await asyncio.gather(*[_refresh_student_live(r) for r in missing])

    _, by_roll, _ = _build_enriched_roster()
    selected = [by_roll[r] for r in unique_rolls if r in by_roll]
    if len(selected) != len(unique_rolls):
        raise HTTPException(status_code=404, detail="One or more roll numbers could not be found.")

    coding_list = await asyncio.gather(*[
        get_student_coding_profiles(r, _cdc_store[r]["student"], refresh=req.refresh)
        for r in unique_rolls
    ])

    items = []
    for stu, coding in zip(selected, coding_list):
        items.append({
            "student": stu,
            "coding": coding,
            "scoreBreakdown": compute_cdc_score_breakdown(coding),
        })

    return {"count": len(items), "items": items}


def _snapshot_sync_state() -> dict[str, Any]:
    with _sync_lock:
        return {k: v for k, v in _sync_state.items() if k != "lastCompletedEpoch"}


async def _run_background_cdc_sync(initial_priority: list[str]) -> None:
    try:
        with _cdc_lock:
            all_rolls = list(_cdc_store.keys())

        ordered: list[str] = []
        seen: set[str] = set()
        for r in initial_priority:
            cr = str(r).strip()
            if cr and cr in _cdc_store and cr not in seen:
                ordered.append(cr)
                seen.add(cr)
        for r in all_rolls:
            if r not in seen:
                ordered.append(r)
                seen.add(r)

        with _sync_lock:
            _sync_state["total"] = len(ordered)

        pending = deque(ordered)
        processed_set: set[str] = set()
        chunk_size = 10
        unsaved = 0

        while pending or _sync_priority_queue:
            batch: list[str] = []
            with _sync_lock:
                while _sync_priority_queue and len(batch) < chunk_size:
                    pr = _sync_priority_queue.popleft()
                    if pr not in processed_set and pr in _cdc_store:
                        batch.append(pr)
                        processed_set.add(pr)
            while pending and len(batch) < chunk_size:
                nxt = pending.popleft()
                if nxt not in processed_set:
                    batch.append(nxt)
                    processed_set.add(nxt)

            if not batch:
                continue

            results = await asyncio.to_thread(_live_client.fetch_students_batch, batch)
            now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            ok_in_chunk = 0
            fail_in_chunk = 0
            with _cdc_lock:
                for item in results:
                    rno = item.get("rollNo")
                    res = item.get("res") or {}
                    if item.get("ok") and res.get("success") and res.get("student") and rno:
                        existing = _cdc_store.get(rno, {})
                        _cdc_store[rno] = {
                            "rollNo": rno,
                            "student": res["student"],
                            "seating": existing.get("seating", {}),
                            "fetchedAt": now_iso,
                        }
                        ok_in_chunk += 1
                    else:
                        fail_in_chunk += 1
                unsaved += ok_in_chunk
                if unsaved >= 40:
                    _save_cdc_store()
                    unsaved = 0

            with _sync_lock:
                _sync_state["processed"] += len(batch)
                _sync_state["updated"] += ok_in_chunk
                _sync_state["failed"] += fail_in_chunk

            await asyncio.sleep(0.05)

        if unsaved > 0:
            with _cdc_lock:
                _save_cdc_store()

        with _sync_lock:
            _sync_state["running"] = False
            _sync_state["lastCompletedAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            _sync_state["lastCompletedEpoch"] = time.monotonic()
            _sync_state["error"] = None
    except Exception as exc:
        with _sync_lock:
            _sync_state["running"] = False
            _sync_state["error"] = str(exc)


@app.get("/api/sync/status")
async def sync_status() -> dict[str, Any]:
    return _snapshot_sync_state()


@app.post("/api/sync/start")
async def sync_start(req: SyncStartRequest | None = None) -> dict[str, Any]:
    global _sync_task
    force = req.force if req else False
    priority = [r.strip() for r in (req.priorityRolls if req else []) if r.strip()]
    now_mono = time.monotonic()

    with _sync_lock:
        if _sync_state["running"]:
            for r in reversed(priority):
                if r not in _sync_priority_queue:
                    _sync_priority_queue.appendleft(r)
            return {
                "started": False,
                "alreadyRunning": True,
                **{k: v for k, v in _sync_state.items() if k != "lastCompletedEpoch"},
            }

        since_last = now_mono - float(_sync_state.get("lastCompletedEpoch") or 0.0)
        if not force and _sync_state.get("lastCompletedAt") and since_last < SYNC_COOLDOWN_SECONDS:
            return {"started": False, "cooldown": True, **{k: v for k, v in _sync_state.items() if k != "lastCompletedEpoch"}}

        _sync_priority_queue.clear()
        _sync_state["running"] = True
        _sync_state["processed"] = 0
        _sync_state["total"] = len(_cdc_store)
        _sync_state["updated"] = 0
        _sync_state["failed"] = 0
        _sync_state["lastStartedAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        _sync_state["error"] = None

    _sync_task = asyncio.create_task(_run_background_cdc_sync(priority))
    return {"started": True, **_snapshot_sync_state()}


_STOPWORDS = {
    "give", "me", "the", "details", "detail", "of", "from", "for", "about", "student",
    "students", "compare", "comparison", "rank", "ranking", "score", "scores", "improve",
    "improvement", "what", "how", "with", "and", "in", "is", "are", "cdc", "branch",
    "please", "show", "tell", "check", "report", "which", "parameters", "parameter",
    "need", "work", "most", "should", "focus", "on", "platform", "platforms", "guide",
    "based", "batch", "info", "information", "all", "his", "her", "their", "my", "can",
    "you", "get", "fetch", "find", "coding", "profile", "profiles", "status", "data",
    "upcoming", "upcomming", "contest", "contests", "schedule", "schedules", "today",
    "week", "weeks", "tomorrow", "tonight", "next", "leetcode", "codechef", "codeforces",
    "starters", "weekly", "biweekly", "div", "round", "weight", "weights", "weightage",
    "weitage", "points", "point", "list", "rules", "rule", "formula", "attendance",
    "threshold", "thresholds", "difficulty", "difficulties", "question", "questions",
    "rating", "ratings", "explain", "calculate", "calculated", "overview", "summary",
}

_UI_STUDENT_REF_RE = re.compile(
    r"\b("
    r"i|me|my|mine|myself|"
    r"this\s+student|this\s+profile|current\s+view|current\s+student|opened\s+student|"
    r"these\s+students|above\s+student|selected\s+student|"
    r"he|him|his|she|her|hers|they|their|them"
    r")\b",
    re.IGNORECASE,
)

_IST = timezone(timedelta(hours=5, minutes=30))


def _message_targets_ui_student(query_text: str, context_type: str) -> bool:
    """Return True only when the user is actually referring to the viewed/compared student(s)."""
    clean = (query_text or "").strip()
    if not clean:
        return False
    if _UI_STUDENT_REF_RE.search(clean):
        return True
    low = clean.lower()
    if context_type == "profile" and any(
        phrase in low
        for phrase in ("weakness", "strength", "roadmap", "action plan", "review profile", "analyse", "analyze")
    ):
        return True
    if context_type == "compare" and any(
        word in low for word in ("compare", "comparison", "better", "winner", "difference", "vs")
    ):
        return True
    return False


def _message_asks_explicit_student(query_text: str) -> bool:
    """Return True when the user likely names/queries a specific student, roll no., or rank."""
    q = (query_text or "").strip()
    if not q:
        return False
    if re.search(r"\b\d{6,15}\b", q) or re.search(r"(?:#|rank\s*#?)\s*\d{1,4}\b", q.lower()):
        return True
    tokens = [
        t for t in re.findall(r"[a-z0-9-]+", q.lower())
        if len(t) >= 3 and t not in _STOPWORDS and not t.isdigit()
    ]
    return bool(tokens)


def _format_contests_for_doom(raw_contests: dict[str, Any]) -> dict[str, Any]:
    now_ist = datetime.now(_IST)
    now_epoch = int(time.time())
    end_today_epoch = int(
        now_ist.replace(hour=23, minute=59, second=59, microsecond=999999).timestamp()
    )
    end_week_epoch = int(
        (now_ist + timedelta(days=7)).replace(hour=23, minute=59, second=59, microsecond=999999).timestamp()
    )

    items = []
    for c in raw_contests.get("contests") or []:
        start_ep = int(c.get("startEpoch") or 0)
        end_ep = int(c.get("endEpoch") or start_ep)
        if end_ep <= now_epoch:
            continue
        if start_ep <= end_today_epoch:
            bucket = "Today"
        elif start_ep <= end_week_epoch:
            bucket = "This Week"
        else:
            bucket = "Upcoming Weeks"
        start_ist = datetime.fromtimestamp(start_ep, tz=_IST).strftime("%a, %d %b %Y %I:%M %p IST")
        dur_mins = round(int(c.get("durationSeconds") or 0) / 60)
        dur_str = f"{dur_mins // 60}h {dur_mins % 60:02d}m" if dur_mins >= 60 else f"{dur_mins}m"
        items.append({
            "platform": c.get("platformLabel"),
            "name": c.get("name"),
            "type": c.get("contestType"),
            "bucket": bucket,
            "startTimeIST": start_ist,
            "duration": dur_str,
            "url": c.get("url"),
        })

    return {
        "currentTimeIST": now_ist.strftime("%a, %d %b %Y %I:%M %p IST"),
        "platformStatus": raw_contests.get("platformStatus") or {},
        "totalUpcoming": len(items),
        "contests": items,
    }

_BRANCH_ALIASES = {
    "csh": "CSH",
    "cseh": "CSH",
    "cs-h": "CSH",
    "cse": "CSE",
    "cs": "CSE",
    "csai": "CSAI",
    "cs-ai": "CSAI",
    "csaiml": "CSAIML",
    "cs-aiml": "CSAIML",
    "aiml": "CSAIML",
    "csds": "CSDS",
    "cs-ds": "CSDS",
    "ds": "CSDS",
    "it": "IT",
    "ece": "ECE",
}


async def _resolve_doom_context(
    rolls: list[str],
    query_text: str = "",
    history: list[dict[str, str]] | None = None,
    context_type: str = "leaderboard",
    include_explicit_rolls: bool = False,
) -> tuple[list[tuple[dict[str, Any], dict[str, Any] | None]], dict[str, Any]]:
    records, by_roll, meta = _build_enriched_roster()

    target_rolls: list[str] = []
    use_ui_rolls = include_explicit_rolls or _message_targets_ui_student(query_text, context_type)
    if use_ui_rolls:
        for r in rolls:
            cr = str(r).strip()
            if cr and cr in by_roll and cr not in target_rolls:
                target_rolls.append(cr)

    explicit_source = ""
    if query_text:
        if _message_asks_explicit_student(query_text):
            explicit_source = query_text
        elif use_ui_rolls and history and not target_rolls:
            recent_user = " ".join(t.get("text", "") for t in history[-4:] if t.get("role") == "user")
            explicit_source = f"{query_text} {recent_user}".strip()

    if explicit_source:
        for m in re.findall(r"\b\d{10,15}\b", explicit_source):
            if m in by_roll and m not in target_rolls:
                target_rolls.append(m)

        # Match explicit rank references like "#69" or "rank 69"
        for rk_str in re.findall(r"(?:#|rank\s*#?)\s*(\d{1,4})\b", explicit_source.lower()):
            rk_num = int(rk_str)
            for r in records:
                if r["codingRankNum"] == rk_num and r["rollNo"] not in target_rolls:
                    target_rolls.append(r["rollNo"])
                    break

        # Score students by full name, partial/first-name token match, and branch hint
        q_lower = explicit_source.lower()
        raw_tokens = re.findall(r"[a-z0-9-]+", q_lower)
        mentioned_branches = {_BRANCH_ALIASES[t] for t in raw_tokens if t in _BRANCH_ALIASES}
        name_tokens = [
            t for t in raw_tokens
            if len(t) >= 3 and t not in _STOPWORDS and t not in _BRANCH_ALIASES and not t.isdigit()
        ]

        if len(target_rolls) < 4 and (name_tokens or len(q_lower) >= 5):
            scored: list[tuple[int, int, str]] = []
            for r in records:
                if r["rollNo"] in target_rolls:
                    continue
                nm = (r.get("name") or "").strip().lower()
                if not nm or nm == "-":
                    continue
                nm_words = nm.split()
                score = 0
                if len(nm) >= 5 and nm in q_lower:
                    score += 100
                for tok in name_tokens:
                    if tok in nm_words:
                        score += 30
                    elif any(w.startswith(tok) for w in nm_words):
                        score += 15
                if score > 0 and r.get("branch") in mentioned_branches:
                    score += 25
                if score > 0:
                    rank_tie = r["codingRankNum"] if r["codingRankNum"] is not None else 10**9
                    scored.append((-score, rank_tie, r["rollNo"]))

            scored.sort()
            if scored:
                best_neg_score = scored[0][0]
                max_fuzzy = 2
                added_fuzzy = 0
                for neg_s, _, rno in scored:
                    if neg_s > best_neg_score + 10:
                        break
                    if rno not in target_rolls:
                        target_rolls.append(rno)
                        added_fuzzy += 1
                    if len(target_rolls) >= 4 or added_fuzzy >= max_fuzzy:
                        break

    target_rolls = target_rolls[:4]
    coding_results = await asyncio.gather(*[
        get_student_coding_profiles(r, _cdc_store[r]["student"], refresh=False)
        for r in target_rolls
        if r in _cdc_store
    ])
    students_ctx = [
        (by_roll[r], coding)
        for r, coding in zip(target_rolls, coding_results)
    ]

    avg_scores = [r["assessmentsAvgNum"] for r in records if r["assessmentsAvgNum"] is not None]
    cp_scores = [r["cpScoreNum"] for r in records if r["cpScoreNum"] is not None]
    branch_top: dict[str, list[dict[str, Any]]] = {}
    for r in records:
        br = r["branch"]
        lst = branch_top.setdefault(br, [])
        if len(lst) < 3:
            lst.append({
                "rollNo": r["rollNo"],
                "name": r["name"],
                "codingRank": r["codingRank"],
                "cpScore": r["cpScore"],
            })
    batch_summary = {
        **meta,
        "overallAvgAssessment": round(sum(avg_scores) / len(avg_scores), 2) if avg_scores else None,
        "overallAvgCpScore": round(sum(cp_scores) / len(cp_scores), 2) if cp_scores else None,
        "branchTop3": branch_top,
        "top5": [
            {
                "rollNo": r["rollNo"],
                "name": r["name"],
                "branch": r["branch"],
                "codingRank": r["codingRank"],
                "cpScore": r["cpScore"],
                "assessmentsAvg": r["assessmentsAvg"],
            }
            for r in records[:5]
        ],
    }
    return students_ctx, batch_summary


@app.post("/api/doom/chat")
@app.post("/api/edith/chat")
async def doom_chat(request: Request, req: DoomChatRequest) -> dict[str, Any]:
    _enforce_live_rate_limit(request, weight=1)
    history = [{"role": t.role, "text": t.text} for t in req.history]
    (students_ctx, batch_summary), contests_raw = await asyncio.gather(
        _resolve_doom_context(
            req.rolls,
            req.message,
            history=history,
            context_type=req.contextType,
            include_explicit_rolls=False,
        ),
        get_upcoming_contests(refresh=False),
    )
    contests_ctx = _format_contests_for_doom(contests_raw)
    try:
        return await run_doom_chat(
            message=req.message,
            history=history,
            context_type=req.contextType,
            students_context=students_ctx,
            batch_summary=batch_summary,
            contests_context=contests_ctx,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/doom/report")
@app.post("/api/edith/report")
async def doom_report(request: Request, req: DoomReportRequest) -> dict[str, Any]:
    _enforce_live_rate_limit(request, weight=1)
    unique_rolls = [r.strip() for r in req.rolls if r.strip()]
    if req.mode == "compare" and len(unique_rolls) < 2:
        raise HTTPException(status_code=400, detail="Select at least 2 students to generate a comparison report.")
    if req.mode == "profile" and len(unique_rolls) != 1:
        raise HTTPException(status_code=400, detail="Select 1 student to generate a profile report.")

    students_ctx, batch_summary = await _resolve_doom_context(
        unique_rolls,
        include_explicit_rolls=True,
    )
    if len(students_ctx) != len(unique_rolls):
        raise HTTPException(status_code=404, detail="One or more selected students were not found.")

    try:
        res = await generate_doom_report(
            mode=req.mode,
            students_context=students_ctx,
            batch_summary=batch_summary,
        )
        return {
            **res,
            "mode": req.mode,
            "rolls": unique_rolls,
            "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
