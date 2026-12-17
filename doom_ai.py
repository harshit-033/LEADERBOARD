"""DOOM-DOOM AI Assistant & On-Demand CDC Improvement Report Generator powered by Gemini."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
_ENV_PATH = Path(__file__).resolve().parent / ".env"

CDC_GUIDE_CONTEXT = r"""
You are DOOM-DOOM, the official AI Performance Mentor for the CDC (Career Development Centre) Batch 2028 Student Portal (GLBITM).

OFFICIAL CDC CODING SCORE CALCULATION GUIDE (CDC_Student_Scoring_Guide_Final_15_25_60):
1. Platform Eligibility (Mandatory Gate per Platform):
   - A platform is counted ONLY when BOTH conditions are met: `totalSolved >= 15` AND `contestsAttended >= 2`.
   - If either condition is missing, that platform scores `0` (`S_CF`, `S_CC`, or `S_LC` = 0). Its weight is NOT transferred to another platform.
2. Problem Score (Difficulty-based: Easy 15% / Medium 25% / Hard 60%):
   - `Problem Score = 100 * (0.15 * E + 0.25 * M + 0.60 * H)`
   - `E = min(Easy solved / Easy target, 1)`, `M = min(Medium solved / Medium target, 1)`, `H = min(Hard solved / Hard target, 1)`.
   - Targets:
     * Codeforces: Easy = 250, Medium = 150, Hard = 50
     * LeetCode: Easy = 350, Medium = 200, Hard = 85
   - CodeChef exception (no difficulty split): `CodeChef Problem Score = 100 * 0.65 * min(Total solved / 250, 1)` (max 65).
3. Contest Score (Rating-based):
   - `Effective Rating = 0.60 * Current Rating + 0.40 * Maximum Rating`
   - `Contest Score = clamp(100 * (Effective Rating - Lower) / (Upper - Lower), 0, 100)`
   - Rating limits:
     * Codeforces: Lower = 800, Upper = 1900
     * CodeChef: Lower = 1000, Upper = 2000
     * LeetCode: Lower = 1500, Upper = 2150
4. Platform Score:
   - `Platform Score = 0.60 * Contest Score + 0.40 * Problem Score` -> produces `S_CF`, `S_CC`, and `S_LC` (0 if ineligible).
5. Primary Score (80% / 10% / 10% Weighting):
   - `Primary = 0.80 * max(S_CF, S_CC) + 0.10 * min(S_CF, S_CC) + 0.10 * S_LC`
   - CRITICAL RULE: LeetCode NEVER receives the 80% weight, even if `S_LC` is higher than `S_CF` and `S_CC`! The higher of Codeforces vs CodeChef receives 80% weight.
6. Confidence & Consistency:
   - `Platform Confidence = 100 * [0.60 * min(Contests / 5, 1) + 0.40 * min(Total solved / 100, 1)]` (on eligible platforms with a contest rating).
   - `Consistency = 100 * min(Distinct active dates in last 90 days / 45, 1)`.
7. Performance Gate, Bonus & Final Coding Score (CP Score):
   - `Gate = clamp(Primary / 100, 0, 1)`
   - `Bonus = 0.05 * Confidence + 0.05 * Consistency`
   - `Final Score = clamp(0.90 * Primary + Gate * Bonus, 0, 100)` (if `Primary = 0`, `Final = 0`).

BATCH 2028 OBSERVED RANK & ATTENDANCE RULES:
- `Coding Rank` across all 867 ranked students is sorted strictly by `CP Score` descending (Rank #1 ≈ 63.98%, Rank #100 ≈ 34.38%, Rank #501 ≈ 7.43%, Rank #868 ≈ 0.09%).
- `Odd Sem (TT-Att.)` thresholds for `Current Status`:
  * >= 80.0%: `AttendancePro`
  * 60.0% – 79.99%: `Satisfactory`
  * 40.0% – 59.99%: `WARNING-Improve immediately` / `Warning`
  * 10.0% – 39.99%: `Training on Hold` / `ToH`
  * < 10.0%: `Debarred`

Guidelines for DOOM-DOOM:
- Always ground explanations and calculations in the exact student data and `cdcGuideBreakdown` provided in JSON. Never invent numbers not present in the context.
- STRICT FORMATTING RULE (NO LaTeX): Never output `$`, `$$`, `\text{...}`, `\textbf{...}`, `\frac`, `\times`, `\cdot`, `\ge`, `\le`, `\max`, `\min`, `\to`, or `_{...}` LaTeX syntax anywhere in your response. The portal renders plain Markdown without a LaTeX engine, so LaTeX appears as broken raw text.
- Write all formulas in clean plain text or inline backticks using standard Unicode operators (`×`, `≥`, `≤`, `→`, `≈`), e.g. ``Platform Score = 0.60 × Contest Score + 0.40 × Problem Score`` or ``Primary = 0.80 × max(S_CF, S_CC) + 0.10 × min(S_CF, S_CC) + 0.10 × S_LC``.
- Always spell platform names accurately (`Codeforces`, `CodeChef`, `LeetCode`).
- Explicitly point out where the student loses points under the CDC guide (e.g., platform ineligibility `< 15` solved or `< 2` contests, LeetCode capped at `10%` weight vs Codeforces/CodeChef at `80%` weight, Hard problems carrying `60%` of Problem Score vs Easy `15%`, Contest Score carrying `60%` of Platform Score, or low 90-day Consistency `< 45` days).
- Give concrete, numeric targets: exact contests/problems needed to unlock eligibility, which platform to prioritize for the `80%` weight, exact difficulty/rating brackets to solve, and exact attendance gap if below `80%`.
""".strip()


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def _calc_contest_score(cur_rat: float | None, max_rat: float | None, lo: float, hi: float) -> tuple[float | None, float]:
    if cur_rat is None and max_rat is None:
        return None, 0.0
    cur = float(cur_rat if cur_rat is not None else max_rat)
    mx = float(max_rat if max_rat is not None else cur)
    eff = 0.60 * cur + 0.40 * mx
    score = _clamp(100.0 * (eff - lo) / (hi - lo), 0.0, 100.0)
    return round(eff, 2), round(score, 2)


def compute_cdc_score_breakdown(coding: dict[str, Any] | None) -> dict[str, Any] | None:
    """Compute platform eligibility, scores, Primary, Confidence, Consistency, and Estimated Final Score."""
    if not coding:
        return None

    lc = coding.get("leetcode") or {}
    cf = coding.get("codeforces") or {}
    cc = coding.get("codechef") or {}

    def _elig(p: dict[str, Any]) -> dict[str, Any]:
        if p.get("status") != "ok":
            return {"eligible": False, "reason": p.get("status") or "unavailable", "solved": 0, "contests": 0}
        solved = int(p.get("totalSolved") or 0)
        contests = int(p.get("contestsAttended") or 0)
        missing = []
        if solved < 15:
            missing.append(f"need {15 - solved} more solved (min 15)")
        if contests < 2:
            missing.append(f"need {2 - contests} more contests (min 2)")
        return {
            "eligible": solved >= 15 and contests >= 2,
            "solved": solved,
            "contests": contests,
            "missing": missing,
        }

    # Codeforces (using rating buckets: Easy <=1100, Medium 1200-1500, Hard 1600+)
    cf_el = _elig(cf)
    cf_buckets = cf.get("ratingBuckets") or {}
    cf_easy = int(cf_buckets.get("Easy (800-1100)") or 0)
    cf_med = int(cf_buckets.get("Medium (1200-1500)") or 0)
    cf_hard = int(cf_buckets.get("Hard (1600-1900)") or 0) + int(cf_buckets.get("Very Hard (2000+)") or 0)
    cf_prob = 100.0 * (0.15 * min(cf_easy / 250.0, 1.0) + 0.25 * min(cf_med / 150.0, 1.0) + 0.60 * min(cf_hard / 50.0, 1.0))
    cf_eff, cf_con = _calc_contest_score(cf.get("rating"), cf.get("maxRating"), 800.0, 1900.0)
    cf_raw = 0.60 * cf_con + 0.40 * cf_prob
    s_cf = round(cf_raw, 2) if cf_el["eligible"] else 0.0

    # CodeChef
    cc_el = _elig(cc)
    cc_solved = int(cc.get("totalSolved") or 0) if cc.get("status") == "ok" else 0
    cc_prob = 100.0 * 0.65 * min(cc_solved / 250.0, 1.0)
    cc_eff, cc_con = _calc_contest_score(cc.get("rating"), cc.get("maxRating"), 1000.0, 2000.0)
    cc_raw = 0.60 * cc_con + 0.40 * cc_prob
    s_cc = round(cc_raw, 2) if cc_el["eligible"] else 0.0

    # LeetCode
    lc_el = _elig(lc)
    lc_easy = int(lc.get("easy") or 0) if lc.get("status") == "ok" else 0
    lc_med = int(lc.get("medium") or 0) if lc.get("status") == "ok" else 0
    lc_hard = int(lc.get("hard") or 0) if lc.get("status") == "ok" else 0
    lc_prob = 100.0 * (0.15 * min(lc_easy / 350.0, 1.0) + 0.25 * min(lc_med / 200.0, 1.0) + 0.60 * min(lc_hard / 85.0, 1.0))
    lc_max_rat = lc.get("maxContestRating") if lc.get("maxContestRating") is not None else lc.get("contestRating")
    lc_eff, lc_con = _calc_contest_score(lc.get("contestRating"), lc_max_rat, 1500.0, 2150.0)
    lc_raw = 0.60 * lc_con + 0.40 * lc_prob
    s_lc = round(lc_raw, 2) if lc_el["eligible"] else 0.0

    primary = 0.80 * max(s_cf, s_cc) + 0.10 * min(s_cf, s_cc) + 0.10 * s_lc

    # Confidence across eligible platforms with rating
    conf_vals = []
    for p, el in ((cf, cf_el), (cc, cc_el), (lc, lc_el)):
        has_rat = (p.get("rating") if p is not lc else p.get("contestRating")) is not None
        if el["eligible"] and has_rat:
            c_val = 100.0 * (0.60 * min(el["contests"] / 5.0, 1.0) + 0.40 * min(el["solved"] / 100.0, 1.0))
            conf_vals.append(c_val)
    confidence = sum(conf_vals) / len(conf_vals) if conf_vals else 0.0

    # Consistency across union of 90-day active dates
    dates_90: set[str] = set()
    for p in (lc, cf, cc):
        if p.get("status") == "ok":
            for d in p.get("activeDates90") or []:
                dates_90.add(d)
    consistency = 100.0 * min(len(dates_90) / 45.0, 1.0)

    gate = _clamp(primary / 100.0, 0.0, 1.0)
    bonus = 0.05 * confidence + 0.05 * consistency
    final_est = 0.0 if primary == 0 else min(primary, _clamp(0.90 * primary + gate * bonus, 0.0, 100.0))
    final_rounded = round(final_est, 2)

    cf_dominant = s_cf >= s_cc
    cf_weight = "0%" if not cf_el["eligible"] else ("80% (Primary)" if cf_dominant else "10%")
    cc_weight = "0%" if not cc_el["eligible"] else ("80% (Primary)" if not cf_dominant else "10%")
    lc_weight = "0%" if not lc_el["eligible"] else "10% (Cap)"

    return {
        "platforms": {
            "codeforces": {
                **cf_el,
                "problemScore": round(cf_prob, 2),
                "effectiveRating": cf_eff,
                "contestScore": cf_con,
                "potentialScoreIfEligible": round(cf_raw, 2),
                "weightLabel": cf_weight,
                "S_CF": s_cf,
            },
            "codechef": {
                **cc_el,
                "problemScore": round(cc_prob, 2),
                "effectiveRating": cc_eff,
                "contestScore": cc_con,
                "potentialScoreIfEligible": round(cc_raw, 2),
                "weightLabel": cc_weight,
                "S_CC": s_cc,
            },
            "leetcode": {
                **lc_el,
                "problemScore": round(lc_prob, 2),
                "effectiveRating": lc_eff,
                "contestScore": lc_con,
                "potentialScoreIfEligible": round(lc_raw, 2),
                "weightLabel": lc_weight,
                "S_LC": s_lc,
            },
        },
        "dominant80PercentPlatform": "Codeforces" if cf_dominant else "CodeChef",
        "primaryScore": round(primary, 2),
        "confidence": round(confidence, 2),
        "distinctActiveDays90": len(dates_90),
        "consistency": round(consistency, 2),
        "gate": round(gate, 4),
        "bonus": round(bonus, 2),
        "estimatedGuideFinalScore": final_rounded,
        "doomCpScoreNum": final_rounded,
        "doomCpScore": f"{final_rounded:.2f}%",
    }


def _read_dotenv_var(name: str) -> str:
    if not _ENV_PATH.exists():
        return ""
    try:
        for line in _ENV_PATH.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            if k.strip() == name:
                return v.strip().strip('"').strip("'")
    except Exception:
        pass
    return ""


def _get_api_key() -> str:
    key = (os.getenv("GEMINI_API_KEY") or _read_dotenv_var("GEMINI_API_KEY")).strip()
    if not key:
        raise RuntimeError(
            "GEMINI_API_KEY is not configured. Set GEMINI_API_KEY in environment variables or cdc_portal/.env."
        )
    return key


def _get_model() -> str:
    return (os.getenv("GEMINI_MODEL") or _read_dotenv_var("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL).strip()


def _compact_student_payload(student: dict[str, Any], coding: dict[str, Any] | None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "rollNo": student.get("rollNo"),
        "name": student.get("name"),
        "branch": student.get("branch"),
        "codingRank": student.get("codingRank"),
        "rankedTotal": student.get("rankedTotal"),
        "branchRank": student.get("branchRank"),
        "branchRankedTotal": student.get("branchRankedTotal"),
        "percentile": student.get("percentile"),
        "officialCdcCpScore": student.get("cpScore"),
        "commScore": student.get("commScore"),
        "assessmentsAvg": student.get("assessmentsAvg"),
        "assessments": [a.get("raw") for a in (student.get("assessments") or [])],
        "oddAttendance": student.get("oddAttendance"),
        "evenAttendance": student.get("evenAttendance"),
        "status": student.get("status"),
        "cycles": [student.get("cycle1"), student.get("cycle2"), student.get("cycle3")],
    }
    if coding:
        lc = coding.get("leetcode") or {}
        cf = coding.get("codeforces") or {}
        cc = coding.get("codechef") or {}
        payload["codingProfiles"] = {
            "leetcode": {
                "status": lc.get("status"),
                "handle": lc.get("handle"),
                "contestRating": lc.get("contestRating"),
                "contestsAttended": lc.get("contestsAttended"),
                "totalSolved": lc.get("totalSolved"),
                "easy": lc.get("easy"),
                "medium": lc.get("medium"),
                "hard": lc.get("hard"),
                "activeDays1Y": lc.get("activeDays"),
                "activeDays90": len(lc.get("activeDates90") or []),
                "maxStreak1Y": lc.get("maxStreak"),
                "topTags": lc.get("topTags"),
            },
            "codeforces": {
                "status": cf.get("status"),
                "handle": cf.get("handle"),
                "rating": cf.get("rating"),
                "maxRating": cf.get("maxRating"),
                "rank": cf.get("rank"),
                "contestsAttended": cf.get("contestsAttended"),
                "totalSolved": cf.get("totalSolved"),
                "activeDays": cf.get("activeDays"),
                "activeDays1Y": cf.get("activeDays365"),
                "activeDays90": len(cf.get("activeDates90") or []),
                "maxStreak": cf.get("maxStreak"),
                "ratingBuckets": cf.get("ratingBuckets"),
                "divisionBuckets": cf.get("divisionBuckets"),
            },
            "codechef": {
                "status": cc.get("status"),
                "handle": cc.get("handle"),
                "rating": cc.get("rating"),
                "maxRating": cc.get("maxRating"),
                "stars": cc.get("stars"),
                "contestsAttended": cc.get("contestsAttended"),
                "totalSolved": cc.get("totalSolved"),
                "activeDays": cc.get("activeDays"),
                "activeDays90": len(cc.get("activeDates90") or []),
                "maxStreak": cc.get("maxStreak"),
                "ratingBuckets": cc.get("ratingBuckets"),
            },
        }
        payload["cdcGuideBreakdown"] = compute_cdc_score_breakdown(coding)
    return payload


async def _call_gemini(
    system_prompt: str,
    contents: list[dict[str, Any]],
    temperature: float = 0.4,
    max_output_tokens: int = 2400,
) -> dict[str, Any]:
    api_key = _get_api_key()
    primary_model = _get_model()
    candidates_models = [primary_model]
    for fb in ("gemini-3.5-flash-lite", "gemini-flash-lite-latest"):
        if fb not in candidates_models:
            candidates_models.append(fb)

    body = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": contents,
        "generationConfig": {
            "temperature": temperature,
            "maxOutputTokens": max_output_tokens,
        },
    }

    last_err = "Unknown Gemini error"
    async with httpx.AsyncClient(timeout=45) as client:
        for model in candidates_models:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            resp = await client.post(
                url,
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": api_key,
                },
                json=body,
            )
            data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
            if resp.status_code == 200:
                candidates = data.get("candidates") or []
                if not candidates:
                    raise RuntimeError("DOOM-DOOM received an empty response from Gemini.")
                parts = (candidates[0].get("content") or {}).get("parts") or []
                text = "\n".join(p.get("text", "") for p in parts if p.get("text")).strip()
                if not text:
                    raise RuntimeError("DOOM-DOOM could not parse text from Gemini response.")
                return {"text": text, "model": model}

            err = data.get("error") or {}
            msg = err.get("message") or f"Gemini API returned HTTP {resp.status_code}"
            reason = ""
            for det in err.get("details") or []:
                if det.get("reason"):
                    reason = f" ({det['reason']})"
                    break
            last_err = f"DOOM-DOOM Gemini API error [{resp.status_code}{reason}]: {msg}"
            if resp.status_code not in (404, 429, 503):
                break

    raise RuntimeError(last_err)


async def run_doom_chat(
    message: str,
    history: list[dict[str, str]],
    context_type: str,
    students_context: list[tuple[dict[str, Any], dict[str, Any] | None]],
    batch_summary: dict[str, Any],
    contests_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Answer student questions, upcoming contest queries & improvement doubts using DOOM-DOOM."""
    compact_students = [_compact_student_payload(s, c) for s, c in students_context]
    student_section = (
        f"Relevant Student Context JSON (the user specifically asked about these students):\n{json.dumps(compact_students, ensure_ascii=False)}\n\n"
        if compact_students
        else "Relevant Student Context JSON: [] (NONE — the user did NOT ask about any specific student profile. Do NOT bring up or analyze any individual student profile, even if mentioned in earlier chat turns.)\n\n"
    )
    contests_section = (
        f"Live Upcoming Contests JSON:\n{json.dumps(contests_context, ensure_ascii=False)}\n\n"
        if contests_context
        else ""
    )
    system_prompt = (
        f"{CDC_GUIDE_CONTEXT}\n\n"
        f"Current UI Tab: {context_type}\n"
        f"Batch Summary JSON:\n{json.dumps(batch_summary, ensure_ascii=False)}\n\n"
        f"{contests_section}"
        f"{student_section}"
        "Response & Relevance Rules:\n"
        "- Directly answer the user's exact question logically first.\n"
        "- If asked about upcoming contests, list the exact contests from `Live Upcoming Contests JSON` grouped by Today / This Week / Upcoming Weeks with platform, IST start time, duration, and direct link.\n"
        "- Only analyze a student's personal CDC scorecard or coding stats when `Relevant Student Context JSON` is non-empty AND the question asks about that student.\n"
        "- Reply in clean plain Markdown without any LaTeX (`$` / `$$` / `\\text` / `\\times`). Use Unicode symbols (`×`, `≥`, `≤`, `→`)."
    )

    contents: list[dict[str, Any]] = []
    for turn in history[-10:]:
        role = "model" if turn.get("role") == "model" else "user"
        txt = (turn.get("text") or "").strip()
        if txt:
            contents.append({"role": role, "parts": [{"text": txt}]})
    contents.append({"role": "user", "parts": [{"text": message}]})

    res = await _call_gemini(system_prompt, contents, temperature=0.35, max_output_tokens=1600)
    return {"reply": res["text"], "model": res["model"]}


async def generate_doom_report(
    mode: str,
    students_context: list[tuple[dict[str, Any], dict[str, Any] | None]],
    batch_summary: dict[str, Any],
) -> dict[str, Any]:
    """Generate an on-demand DOOM-DOOM CDC & Coding Profile Improvement Report."""
    compact_students = [_compact_student_payload(s, c) for s, c in students_context]
    system_prompt = (
        f"{CDC_GUIDE_CONTEXT}\n\n"
        f"Batch Summary JSON:\n{json.dumps(batch_summary, ensure_ascii=False)}"
    )

    if mode == "compare":
        prompt = (
            "Generate a detailed **DOOM-DOOM Side-by-Side CDC Score & Improvement Report** based strictly on the CDC Scoring Guide (`cdcGuideBreakdown`) for these students:\n"
            f"{json.dumps(compact_students, ensure_ascii=False)}\n\n"
            "Structure the report in clean Markdown with:\n"
            "1. **CDC Score Breakdown Comparison** (`S_CF`, `S_CC`, `S_LC`, Eligibility status, Primary Score, Confidence, Consistency `90d/45`, Official `CP Score`, Coding Rank, and Attendance status).\n"
            "2. **Why Scores Differ** (highlight who is winning on the 80% Codeforces/CodeChef slot, Hard-problem 60% weight, Contest Rating 60% weight, or losing points to `<15` solved / `<2` contests ineligibility).\n"
            "3. **Per-Student Priority Action Plan** (for EACH student: top 3 parameters to work on most, target points gain under the CDC guide, and exact LeetCode difficulty/topics, Codeforces rating range + Div focus, CodeChef solved/rating targets, and 90-day active days target)."
        )
    else:
        prompt = (
            "Generate a comprehensive **DOOM-DOOM Personal CDC Score & Improvement Report** based strictly on the CDC Scoring Guide (`cdcGuideBreakdown`) for this student:\n"
            f"{json.dumps(compact_students[0], ensure_ascii=False)}\n\n"
            "Structure the report in clean Markdown with:\n"
            "1. **CDC Score Guide Breakdown** (show Eligibility on CF/CC/LC, Problem Score `15/25/60`, Contest Score, `S_CF`, `S_CC`, `S_LC`, Primary Score `80%/10%/10%`, Confidence, 90-day Consistency `/45`, Official `CP Score`, Coding Rank, and Attendance status).\n"
            "2. **Top Parameters to Improve Most (Ranked #1, #2, #3 by Point Impact)** — explain exact point gains available (e.g., unlocking an ineligible platform, raising the 80%-weight Codeforces/CodeChef rating, targeting Hard/Medium problems for the 60%/25% weights, or reaching 80% AttendancePro).\n"
            "3. **Platform & Question Focus Plan**:\n"
            "   - **Codeforces** (80% candidate): target rating bracket (`800–1100`, `1200–1500`, `1600+`), Div. 2/3/4 contests, and Hard (`50` target) / Medium (`150` target) focus.\n"
            "   - **CodeChef** (80% candidate): total solved (`250` target), contest rating (`1000–2000`), and Starters consistency.\n"
            "   - **LeetCode** (10% weight, placement prep): Easy (`350`) / Medium (`200`) / Hard (`85`) ratios, contest rating (`1500–2150`), and weak DSA topics.\n"
            "   - **Consistency**: exact days needed to hit `45/45` distinct active days in 90 days.\n"
            "4. **30-Day Execution Roadmap** (weekly targets)."
        )

    contents = [{"role": "user", "parts": [{"text": prompt}]}]
    res = await _call_gemini(system_prompt, contents, temperature=0.35, max_output_tokens=2400)
    return {"report": res["text"], "model": res["model"]}
