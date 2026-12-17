"""Real-time coding profile fetchers for LeetCode, Codeforces, and CodeChef."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import datetime
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Any
from urllib.parse import urlparse

import httpx

DATA_DIR = Path(os.getenv("CDC_DATA_DIR") or (Path(__file__).resolve().parent / "data"))
CODING_CACHE_PATH = DATA_DIR / "coding_cache.json"
CC_PROBLEMS_PATH = DATA_DIR / "cc_problem_ratings.json"
CF_CONTESTS_PATH = DATA_DIR / "cf_contests.json"

CACHE_TTL_SECONDS = 900  # 15 minutes
CF_CONTESTS_TTL_SECONDS = 21600  # 6 hours

_cache_lock = threading.Lock()
_cf_rate_lock = threading.Lock()
_cc_rate_lock = threading.Lock()
_cf_last_ts = 0.0
_cc_last_ts = 0.0

_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _cf_get(client: httpx.Client, url: str) -> httpx.Response:
    """Rate-limited Codeforces GET with retry on 429/503."""
    global _cf_last_ts
    for attempt in range(4):
        with _cf_rate_lock:
            wait = 0.45 - (time.monotonic() - _cf_last_ts)
            if wait > 0:
                time.sleep(wait)
            resp = client.get(url)
            _cf_last_ts = time.monotonic()
        if resp.status_code in (429, 503):
            time.sleep(1.5 * (attempt + 1))
            continue
        return resp
    return resp


def _cc_get(client: httpx.Client, url: str, min_interval: float = 0.35) -> httpx.Response:
    """Rate-limited CodeChef GET with brief single retry on 429/503."""
    global _cc_last_ts
    for attempt in range(2):
        with _cc_rate_lock:
            wait = min_interval - (time.monotonic() - _cc_last_ts)
            if wait > 0:
                time.sleep(wait)
            resp = client.get(url)
            _cc_last_ts = time.monotonic()
        if resp.status_code in (429, 503) and attempt == 0:
            time.sleep(1.2)
            continue
        return resp
    return resp


def extract_handle(url_or_handle: str | None, platform: str) -> str | None:
    """Extract clean username/handle from a CDC profile URL or handle string."""
    if not url_or_handle:
        return None
    raw = str(url_or_handle).strip()
    if not raw or raw in ("-", "Not Submitted", "N/A", "NA", "null", "None"):
        return None

    if "://" not in raw:
        return raw.strip("/").split("?")[0].split("/")[-1] or None

    parsed = urlparse(raw)
    parts = [p for p in parsed.path.split("/") if p]
    if not parts:
        return None

    if platform == "leetcode":
        if parts[0] in ("u", "profile") and len(parts) >= 2:
            return parts[1]
        return parts[-1]
    if platform == "codeforces":
        if parts[0] == "profile" and len(parts) >= 2:
            return parts[1]
        return parts[-1]
    if platform == "codechef":
        if parts[0] == "users" and len(parts) >= 2:
            return parts[1]
        return parts[-1]
    return parts[-1]


def _classify_cf_division(contest_name: str) -> str:
    if not contest_name:
        return "Other"
    if "Div. 1 + Div. 2" in contest_name or "Div. 1+2" in contest_name:
        return "Div. 1+2"
    if "Educational" in contest_name:
        return "Educational"
    if "Div. 4" in contest_name:
        return "Div. 4"
    if "Div. 3" in contest_name:
        return "Div. 3"
    if "Div. 2" in contest_name:
        return "Div. 2"
    if "Div. 1" in contest_name:
        return "Div. 1"
    return "Other"


def _get_cf_contest_map(client: httpx.Client) -> dict[int, str]:
    with _cache_lock:
        cached = _read_json(CF_CONTESTS_PATH, {})
    now = time.time()
    if cached and (now - cached.get("updatedAt", 0)) < CF_CONTESTS_TTL_SECONDS:
        return {int(k): v for k, v in cached.get("divisions", {}).items()}

    resp = _cf_get(client, "https://codeforces.com/api/contest.list?gym=false")
    resp.raise_for_status()
    payload = resp.json()
    if payload.get("status") != "OK":
        return {int(k): v for k, v in cached.get("divisions", {}).items()}

    divisions = {
        str(c["id"]): _classify_cf_division(c.get("name", ""))
        for c in payload.get("result", [])
        if "id" in c
    }
    with _cache_lock:
        _write_json(CF_CONTESTS_PATH, {"updatedAt": now, "divisions": divisions})
    return {int(k): v for k, v in divisions.items()}


def _compute_streak(sorted_dates: list[datetime.date]) -> int:
    if not sorted_dates:
        return 0
    best = 1
    cur = 1
    for i in range(1, len(sorted_dates)):
        if (sorted_dates[i] - sorted_dates[i - 1]).days == 1:
            cur += 1
            if cur > best:
                best = cur
        else:
            cur = 1
    return best


def fetch_leetcode(handle: str) -> dict[str, Any]:
    """Fetch solved problem breakdown (Easy/Medium/Hard), active days, and contest rating from LeetCode."""
    query = """
    query($username: String!) {
      matchedUser(username: $username) {
        username
        submissionCalendar
        profile {
          ranking
          reputation
        }
        submitStatsGlobal {
          acSubmissionNum {
            difficulty
            count
          }
        }
        tagProblemCounts {
          advanced { tagName problemsSolved }
          intermediate { tagName problemsSolved }
          fundamental { tagName problemsSolved }
        }
      }
      userContestRanking(username: $username) {
        attendedContestsCount
        rating
        globalRanking
        totalParticipants
        topPercentage
      }
      userContestRankingHistory(username: $username) {
        attended
        rating
      }
    }
    """
    headers = {
        "Content-Type": "application/json",
        "User-Agent": _UA,
        "Referer": "https://leetcode.com",
    }
    with httpx.Client(headers=headers, timeout=15, follow_redirects=True) as client:
        resp = client.post(
            "https://leetcode.com/graphql",
            json={"query": query, "variables": {"username": handle}},
        )
        resp.raise_for_status()
        data = resp.json().get("data") or {}

    user = data.get("matchedUser")
    if not user:
        return {
            "status": "not_found",
            "handle": handle,
            "url": f"https://leetcode.com/u/{handle}/",
            "error": "LeetCode profile not found",
        }

    counts = {"All": 0, "Easy": 0, "Medium": 0, "Hard": 0}
    for row in (user.get("submitStatsGlobal") or {}).get("acSubmissionNum") or []:
        diff = row.get("difficulty")
        if diff in counts:
            counts[diff] = int(row.get("count") or 0)

    tags_raw = user.get("tagProblemCounts") or {}
    all_tags = []
    for lvl in ("fundamental", "intermediate", "advanced"):
        for t in tags_raw.get(lvl) or []:
            all_tags.append({"tag": t["tagName"], "count": int(t["problemsSolved"]), "level": lvl})
    all_tags.sort(key=lambda x: -x["count"])

    active_days = 0
    max_streak = 0
    active_dates_90: list[str] = []
    raw_cal = user.get("submissionCalendar")
    if raw_cal:
        try:
            cal_obj = json.loads(raw_cal) if isinstance(raw_cal, str) else raw_cal
            dates = sorted({
                datetime.datetime.fromtimestamp(int(k), datetime.timezone.utc).date()
                for k, v in (cal_obj or {}).items()
                if int(v or 0) > 0
            })
            active_days = len(dates)
            max_streak = _compute_streak(dates)
            cutoff_90 = datetime.datetime.now(datetime.timezone.utc).date() - datetime.timedelta(days=90)
            active_dates_90 = [d.isoformat() for d in dates if d >= cutoff_90]
        except Exception:
            pass

    contest = data.get("userContestRanking") or {}
    history = data.get("userContestRankingHistory") or []
    attended_ratings = [
        float(h["rating"])
        for h in history
        if isinstance(h, dict) and h.get("attended") and h.get("rating") is not None
    ]
    cur_contest_rating = round(contest["rating"]) if contest.get("rating") is not None else None
    max_contest_rating = round(max(attended_ratings)) if attended_ratings else cur_contest_rating
    return {
        "status": "ok",
        "handle": user.get("username") or handle,
        "url": f"https://leetcode.com/u/{user.get('username') or handle}/",
        "totalSolved": counts["All"],
        "easy": counts["Easy"],
        "medium": counts["Medium"],
        "hard": counts["Hard"],
        "activeDays": active_days,
        "activeDates90": active_dates_90,
        "maxStreak": max_streak,
        "profileRanking": (user.get("profile") or {}).get("ranking"),
        "contestRating": cur_contest_rating,
        "maxContestRating": max_contest_rating,
        "contestsAttended": contest.get("attendedContestsCount") or 0,
        "contestGlobalRanking": contest.get("globalRanking"),
        "topPercentage": round(contest["topPercentage"], 2) if contest.get("topPercentage") is not None else None,
        "topTags": all_tags[:8],
    }


def fetch_codeforces(handle: str) -> dict[str, Any]:
    """Fetch Codeforces contest rating, rank, and solved problems grouped by rating & division."""
    headers = {"User-Agent": _UA}
    with httpx.Client(headers=headers, timeout=20, follow_redirects=True) as client:
        info_resp = _cf_get(client, f"https://codeforces.com/api/user.info?handles={handle}")
        info_data = info_resp.json() if info_resp.headers.get("content-type", "").startswith("application/json") else {}
        if info_resp.status_code != 200 or info_data.get("status") != "OK":
            if info_resp.status_code in (429, 503):
                raise RuntimeError(f"Codeforces rate limited ({info_resp.status_code})")
            return {
                "status": "not_found",
                "handle": handle,
                "url": f"https://codeforces.com/profile/{handle}",
                "error": info_data.get("comment") or "Codeforces profile not found",
            }
        user = info_data["result"][0]

        rating_resp = _cf_get(client, f"https://codeforces.com/api/user.rating?handle={handle}")
        rating_data = rating_resp.json() if rating_resp.status_code == 200 else {}
        contests = rating_data.get("result", []) if rating_data.get("status") == "OK" else []

        status_resp = _cf_get(client, f"https://codeforces.com/api/user.status?handle={handle}&from=1&count=10000")
        if status_resp.status_code != 200:
            raise RuntimeError(f"Codeforces submissions fetch failed ({status_resp.status_code})")
        status_data = status_resp.json()
        if status_data.get("status") != "OK":
            raise RuntimeError(status_data.get("comment") or "Codeforces submissions error")
        subs = status_data.get("result", [])

        contest_divs = _get_cf_contest_map(client)

    solved_problems: dict[tuple[Any, Any], dict[str, Any]] = {}
    all_sub_dates: set[datetime.date] = set()
    for s in subs:
        ts = s.get("creationTimeSeconds")
        if ts is not None:
            all_sub_dates.add(datetime.datetime.fromtimestamp(int(ts), datetime.timezone.utc).date())
        if s.get("verdict") != "OK":
            continue
        prob = s.get("problem") or {}
        cid = prob.get("contestId")
        idx = prob.get("index")
        key = (cid, idx) if cid is not None else (prob.get("name"), idx)
        if key not in solved_problems:
            solved_problems[key] = prob

    sorted_cf_dates = sorted(all_sub_dates)
    today_utc = datetime.datetime.now(datetime.timezone.utc).date()
    cutoff_365 = today_utc - datetime.timedelta(days=365)
    cutoff_90 = today_utc - datetime.timedelta(days=90)
    active_days_total = len(sorted_cf_dates)
    active_days_365 = sum(1 for d in sorted_cf_dates if d >= cutoff_365)
    active_dates_90 = [d.isoformat() for d in sorted_cf_dates if d >= cutoff_90]
    max_streak = _compute_streak(sorted_cf_dates)

    rating_buckets = {
        "Easy (800-1100)": 0,
        "Medium (1200-1500)": 0,
        "Hard (1600-1900)": 0,
        "Very Hard (2000+)": 0,
        "Unrated": 0,
    }
    division_buckets = {
        "Div. 1": 0,
        "Div. 2": 0,
        "Div. 3": 0,
        "Div. 4": 0,
        "Div. 1+2": 0,
        "Educational": 0,
        "Other": 0,
    }
    exact_ratings: dict[str, int] = {}

    for prob in solved_problems.values():
        pr = prob.get("rating")
        if pr is None:
            rating_buckets["Unrated"] += 1
        else:
            pr_int = int(pr)
            exact_ratings[str(pr_int)] = exact_ratings.get(str(pr_int), 0) + 1
            if pr_int <= 1100:
                rating_buckets["Easy (800-1100)"] += 1
            elif pr_int <= 1500:
                rating_buckets["Medium (1200-1500)"] += 1
            elif pr_int <= 1900:
                rating_buckets["Hard (1600-1900)"] += 1
            else:
                rating_buckets["Very Hard (2000+)"] += 1

        cid = prob.get("contestId")
        div = contest_divs.get(int(cid), "Other") if cid is not None else "Other"
        division_buckets[div] = division_buckets.get(div, 0) + 1

    return {
        "status": "ok",
        "handle": user.get("handle") or handle,
        "url": f"https://codeforces.com/profile/{user.get('handle') or handle}",
        "rating": user.get("rating"),
        "maxRating": user.get("maxRating"),
        "rank": user.get("rank") or "unrated",
        "maxRank": user.get("maxRank") or "unrated",
        "contestsAttended": len(contests),
        "totalSolved": len(solved_problems),
        "activeDays": active_days_total,
        "activeDays365": active_days_365,
        "activeDates90": active_dates_90,
        "maxStreak": max_streak,
        "ratingBuckets": rating_buckets,
        "divisionBuckets": division_buckets,
        "exactRatings": dict(sorted(exact_ratings.items(), key=lambda kv: int(kv[0]))),
    }


def fetch_codechef(handle: str) -> dict[str, Any]:
    """Fetch CodeChef rating, stars, total solved, and difficulty rating breakdown."""
    headers = {"User-Agent": _UA}
    with httpx.Client(headers=headers, timeout=12, follow_redirects=True) as client:
        resp = _cc_get(client, f"https://www.codechef.com/users/{handle}")
        if resp.status_code in (429, 503):
            return {
                "status": "error",
                "handle": handle,
                "url": f"https://www.codechef.com/users/{handle}",
                "error": "CodeChef temporarily rate-limited requests; click Refresh in a moment.",
            }
        if resp.status_code == 404 or "Could not find page you requested" in resp.text:
            return {
                "status": "not_found",
                "handle": handle,
                "url": f"https://www.codechef.com/users/{handle}",
                "error": "CodeChef profile not found",
            }
        resp.raise_for_status()
        html = resp.text

    rating = None
    m_cur = re.search(r'class=["\']rating-number["\'][^>]*>\s*(\d+)', html)
    if m_cur:
        rating = int(m_cur.group(1))
    elif "rating-header" not in html and "user-details-container" not in html:
        return {
            "status": "not_found",
            "handle": handle,
            "url": f"https://www.codechef.com/users/{handle}",
            "error": "CodeChef profile unavailable",
        }

    max_rating = None
    m_max = re.search(r'Highest Rating\s*(\d+)', html)
    if m_max:
        max_rating = int(m_max.group(1))

    stars = None
    m_stars = re.search(r'class=["\']rating["\'][^>]*>\s*(\d+\s*&#9733;|\d+★)', html)
    if m_stars:
        stars = m_stars.group(1).replace("&#9733;", "★").replace(" ", "")
    else:
        m_star_cnt = re.search(r'class=["\']rating-star["\'][^>]*>(.*?)</div>', html, re.S)
        if m_star_cnt:
            cnt = m_star_cnt.group(1).count("&#9733;") + m_star_cnt.group(1).count("★")
            if cnt > 0:
                stars = f"{cnt}★"

    global_rank = None
    m_gr = re.search(r'<strong>(\d+)</strong>\s*</a>\s*Global Rank', html, re.S)
    if m_gr:
        global_rank = int(m_gr.group(1))

    country_rank = None
    m_cr = re.search(r'<strong>(\d+)</strong>\s*</a>\s*Country Rank', html, re.S)
    if m_cr:
        country_rank = int(m_cr.group(1))

    total_solved = 0
    m_ts = re.search(r'Total Problems Solved:\s*(\d+)', html)
    if m_ts:
        total_solved = int(m_ts.group(1))

    contests_attended = 0
    m_all_rat = re.search(r'var\s+all_rating\s*=\s*(\[.*?\]);', html, re.S)
    if m_all_rat:
        try:
            contests_attended = len(json.loads(m_all_rat.group(1)))
        except Exception:
            pass

    active_days = 0
    max_streak = 0
    active_dates_90: list[str] = []
    m_heat = re.search(r'var\s+userDailySubmissionsStats\s*=\s*(\[.*?\]);', html, re.S)
    if m_heat:
        try:
            heat_rows = json.loads(m_heat.group(1))
            cc_dates: set[datetime.date] = set()
            for row in heat_rows:
                if int(row.get("value") or 0) > 0 and row.get("date"):
                    parts = [int(p) for p in str(row["date"]).split("-")]
                    if len(parts) == 3:
                        cc_dates.add(datetime.date(parts[0], parts[1], parts[2]))
            sorted_cc = sorted(cc_dates)
            active_days = len(sorted_cc)
            max_streak = _compute_streak(sorted_cc)
            cutoff_90 = datetime.datetime.now(datetime.timezone.utc).date() - datetime.timedelta(days=90)
            active_dates_90 = [d.isoformat() for d in sorted_cc if d >= cutoff_90]
        except Exception:
            pass

    # Politely fetch recent AC submissions (up to 3 pages sequentially under rate lock)
    solved_codes: set[str] = set()
    if total_solved > 0:
        try:
            with httpx.Client(
                headers={"User-Agent": _UA, "X-Requested-With": "XMLHttpRequest"},
                timeout=10,
                follow_redirects=True,
            ) as ajax:
                first_resp = _cc_get(ajax, f"https://www.codechef.com/recent/user?page=0&user_handle={handle}", min_interval=0.35)
                if first_resp.status_code == 200:
                    first_json = first_resp.json()
                    max_page = min(int(first_json.get("max_page", 0) or 0), 2)
                    pages_html = [first_json.get("content", "")]
                    for p_idx in range(1, max_page + 1):
                        r = _cc_get(ajax, f"https://www.codechef.com/recent/user?page={p_idx}&user_handle={handle}", min_interval=0.35)
                        if r.status_code == 200:
                            pages_html.append(r.json().get("content", ""))
                        elif r.status_code in (429, 503):
                            break

                    for content in pages_html:
                        for row in re.findall(r'<tr[^>]*>.*?</tr>', content, re.S):
                            if "title='accepted'" in row or 'title="accepted"' in row or "tick-icon.gif" in row:
                                m_code = re.search(r'/problems/([A-Z0-9_]+)', row)
                                if m_code:
                                    solved_codes.add(m_code.group(1))
        except Exception:
            pass

    with _cache_lock:
        cc_ratings_cache: dict[str, int | None] = _read_json(CC_PROBLEMS_PATH, {})

    missing_codes = [c for c in solved_codes if c not in cc_ratings_cache]
    if missing_codes:
        fetched_pairs: dict[str, int | None] = {}
        with httpx.Client(headers={"User-Agent": _UA}, timeout=8, follow_redirects=True) as pclient:
            for code in missing_codes[:20]:
                try:
                    r = _cc_get(pclient, f"https://www.codechef.com/api/contests/PRACTICE/problems/{code}", min_interval=0.3)
                    if r.status_code == 200:
                        val = r.json().get("difficulty_rating")
                        fetched_pairs[code] = int(val) if val is not None and str(val).strip().isdigit() else None
                    elif r.status_code in (429, 503):
                        break
                except Exception:
                    pass

        if fetched_pairs:
            with _cache_lock:
                cc_ratings_cache = _read_json(CC_PROBLEMS_PATH, {})
                cc_ratings_cache.update(fetched_pairs)
                _write_json(CC_PROBLEMS_PATH, cc_ratings_cache)

    rating_buckets = {
        "Easy (<1200)": 0,
        "Med-Easy (1200-1499)": 0,
        "Medium (1500-1799)": 0,
        "Hard (1800-2099)": 0,
        "Very Hard (2100+)": 0,
        "Unrated": 0,
    }
    for code in solved_codes:
        rat = cc_ratings_cache.get(code)
        if rat is None:
            rating_buckets["Unrated"] += 1
        elif rat < 1200:
            rating_buckets["Easy (<1200)"] += 1
        elif rat < 1500:
            rating_buckets["Med-Easy (1200-1499)"] += 1
        elif rat < 1800:
            rating_buckets["Medium (1500-1799)"] += 1
        elif rat < 2100:
            rating_buckets["Hard (1800-2099)"] += 1
        else:
            rating_buckets["Very Hard (2100+)"] += 1

    return {
        "status": "ok",
        "handle": handle,
        "url": f"https://www.codechef.com/users/{handle}",
        "rating": rating,
        "maxRating": max_rating,
        "stars": stars or "-",
        "globalRank": global_rank,
        "countryRank": country_rank,
        "contestsAttended": contests_attended,
        "totalSolved": total_solved,
        "activeDays": active_days,
        "activeDates90": active_dates_90,
        "maxStreak": max_streak,
        "analyzedSolvedCount": len(solved_codes),
        "ratingBuckets": rating_buckets,
    }


def _fetch_single_platform(platform: str, raw_url: str | None) -> dict[str, Any]:
    handle = extract_handle(raw_url, platform)
    if not handle:
        return {"status": "not_submitted", "handle": None, "url": None}
    try:
        if platform == "leetcode":
            return fetch_leetcode(handle)
        if platform == "codeforces":
            return fetch_codeforces(handle)
        if platform == "codechef":
            return fetch_codechef(handle)
    except Exception as exc:
        return {
            "status": "error",
            "handle": handle,
            "url": raw_url,
            "error": str(exc),
        }
    return {"status": "error", "error": f"Unknown platform {platform}"}


async def get_student_coding_profiles(
    roll_no: str,
    student: dict[str, Any],
    refresh: bool = False,
) -> dict[str, Any]:
    """Fetch (or serve cached) LeetCode, Codeforces, and CodeChef details for a student."""
    now = time.time()
    raw_urls = {
        "leetcode": student.get("assessment4"),
        "codeforces": student.get("assessment5"),
        "codechef": student.get("assessment6"),
    }

    with _cache_lock:
        cache = _read_json(CODING_CACHE_PATH, {})
    entry = cache.get(roll_no) or {}

    results: dict[str, Any] = {}
    to_fetch: list[str] = []
    from_cache_all = True

    for plat, raw_url in raw_urls.items():
        cached_plat = entry.get(plat)
        if (
            not refresh
            and cached_plat
            and cached_plat.get("rawUrl") == raw_url
            and (now - cached_plat.get("updatedEpoch", 0)) < CACHE_TTL_SECONDS
            and (cached_plat.get("data") or {}).get("status") != "error"
            and (
                (cached_plat.get("data") or {}).get("status") != "ok"
                or (
                    "activeDays" in (cached_plat.get("data") or {})
                    and "activeDates90" in (cached_plat.get("data") or {})
                )
            )
        ):
            results[plat] = cached_plat["data"]
        else:
            from_cache_all = False
            to_fetch.append(plat)

    if to_fetch:
        loop = asyncio.get_running_loop()
        with ThreadPoolExecutor(max_workers=len(to_fetch)) as pool:
            futs = {
                plat: loop.run_in_executor(pool, _fetch_single_platform, plat, raw_urls[plat])
                for plat in to_fetch
            }
            fetched = await asyncio.gather(*futs.values())
            for plat, val in zip(futs.keys(), fetched):
                results[plat] = val

        with _cache_lock:
            cache = _read_json(CODING_CACHE_PATH, {})
            stu_entry = cache.get(roll_no) or {}
            for plat in to_fetch:
                if results[plat].get("status") != "error":
                    stu_entry[plat] = {
                        "rawUrl": raw_urls[plat],
                        "updatedEpoch": now,
                        "data": results[plat],
                    }
            cache[roll_no] = stu_entry
            _write_json(CODING_CACHE_PATH, cache)

    return {
        "leetcode": results["leetcode"],
        "codeforces": results["codeforces"],
        "codechef": results["codechef"],
        "fetchedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "fromCache": from_cache_all,
    }
