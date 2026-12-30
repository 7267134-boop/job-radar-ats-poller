#!/usr/bin/env python3
"""
Job Radar v16.5.2 — Hardened Parallel Staging Discovery & Telemetry Poller
--------------------------------------------------------------------------
Stages clean, atomic, deduplicated 0-2 YOE junior/student tech jobs + honest
OS/browser/ASN telemetry into Cloudflare Worker `POST /api/poller/stage-inbox`
so Gemini curates, formats bilingual Hebrew+English cards, and promotes approved
rows into `Gemini_Jobs_Live_Feed`.

v16.5.2 Audit Remediation Upgrades:
  - Honest Telemetry (`classify_telemetry_status`): NEVER masks `http_status=0`
    (`ERR:NO_RESPONSE`), `http_status>=400` (`ERR:HTTP_<code>` / `BLOCKED_<code>`),
    or active-board `200 & raw=0` (`EMPTY_200_SUSPECT`) as `status=OK`.
  - Microsoft Israel migrated from retired `gcsservices.careers.microsoft.com`
    (expired TLS cert) to official Eightfold public search API
    `https://apply.careers.microsoft.com/api/pcsx/search`.
  - Israeli VCs switched from sitemap-only (which hardcoded "Israel") to Getro
    API v2 (`getro_vc_api`) returning real employer names & real locations.
  - Drushim `__NEXT_DATA__` parser fixed to delegate to `poll_drushim.parse_drushim_html`
    + added structured Drushim HTTP, Ethosia Sitemap & Matrix Software RSS into
    `apis_and_feeds` so `job_radar_poller.yml` hourly cron can be disabled safely.
  - Fixed `PW:Sahbak` (404 `/jobs` -> `/`), `PW:Elbit` (`/search-results/`),
    `PW:NessTech` (`/careers/` link selector), and LinkedIn Guest jitter/backoff
    (12-18s + early abort on 429).
  - Hardened pre-Inbox filters & dedup: LinkedIn + Amazon numeric ID dedup,
    Workday Talent Pool/Evergreen blocker, strict `"3 years"` (without `+`) +
    `"experienced engineer"`/`"leading tasks"` blocker, expired seasonal cohort
    filter (`Summer 2026`), expanded Non-Tech (`FPA`/`Finance`/`Procurement`/`HR`/`Legal`),
    and HTML `<br/>` + numeric job-ID title scrubbing.

Strictly enforces FORBIDDEN_HOSTS (never scrapes misrotech, alljobs, goozali, indeed, glassdoor).
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import html
import json
import os
import platform
import random
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urljoin, urlparse

import aiohttp
from bs4 import BeautifulSoup

from poll_ats_v2 import (
    FORBIDDEN_HOSTS,
    HARD_NON_TECH_RE,
    HARD_SENIOR_TITLE_RE,
    JUNIOR_TITLE_RE,
    SOFT_SENIOR_TITLE_RE,
    STUDENT_INTERN_EXEMPT_RE,
    TECH_TITLE_RE,
    normalize_company_name,
)
from poll_drushim import DRUSHIM_CATEGORIES, build_drushim_url, parse_drushim_html
from poll_il_boards import parse_rss_feed, parse_xml_sitemap

try:
    from playwright.async_api import async_playwright
except ImportError:
    async_playwright = None


DEFAULT_STAGE_URL = "https://job-radar-api.7267134.workers.dev/api/poller/stage-inbox"

IL_LOC_RE = re.compile(
    r"(?i)\b(israel|tel\s+aviv|herzliya|haifa|jerusalem|ra'?anana|petah\s+tikva|ramat\s+gan|beer\s+sheva|rehovot|yokneam|netanya|holon|modiin|hod\s+hasharon|kfar\s+saba|lod|caesarea|migdal\s+haemek|ashdod|kiryat|tirat\s+carmel|isr|il)\b|ישראל|תל\s+אביב|הרצליה|חיפה|ירושלים|רעננה|פתח\s+תקווה|רמת\s+גן|באר\s+שבע|רחובות|יקנעם|נתניה|לוד|מרכז|צפון|דרום|שרון|שפלה|אשדוד|קריית"
)
EMEA_GLOBAL_RE = re.compile(r"(?i)\b(israel|emea|europe|worldwide|global|anywhere|international)\b|ישראל")
US_ONLY_RE = re.compile(
    r"(?i)\b(us\s+only|usa\s+only|united\s+states(?:\s+only)?|americas?\s+only|north\s+america\s+only|latin\s+america|latam|brazil|argentina|mexico|colombia|apac|asia[- ]pacific|australia\s+only|india\s+only|remote,?\s*amer|palo\s+alto|mountain\s+view|menlo\s+park|sunnyvale|santa\s+clara|san\s+jose|new\s+york|san\s+francisco|seattle|austin|boston|chicago|california|texas|florida|canada\s+only|united\s+kingdom|london)\b"
)
# Blocks "3 years", "3+ years", "4 yrs", "10 years" while exempting "0-3 years", "1-3 years", and B.Sc./study years
SAFE_YOE_RANGE_RE = re.compile(r"(?i)\b[0-2]\s*[-–]\s*3\s*(?:years?|yrs?|שנות)")
OVER_2_YOE_RE = re.compile(
    r"(?i)(?:(?<!\d)(?:[3-9]|[1-9]\d)\s*\+?\s*(?:years?|yrs?)\b(?!\s*(?:of\s+)?(?:b\.?sc|ba|degree|stud|academic|university|college|תואר|לימוד))|לפחות\s+[3-9]\s+שנות|מינימום\s+[3-9]\s+שנות|(?<!\d)[3-9]\+?\s+שנות\s+ניסיון)"
)
SENIOR_PHRASE_RE = re.compile(
    r"(?i)\b(experienced\s+(?:software\s+|data\s+|devops\s+|qa\s+|security\s+|systems?\s+)?engineer|leading\s+tasks|proven\s+track\s+record\s+of\s+leading|architecting\s+large[- ]scale|software\s+engineer\s+ii\b|data\s+engineer\s+ii\b)"
)
TALENT_POOL_RE = re.compile(
    r"(?i)(advertise\s+potential\s+job\s+opportunities|may\s+not\s+be\s+open\s+today|future\s+opportunities|talent\s+(?:pool|community|network)|evergreen\s+(?:req|requisition|pipeline)|general\s+application|speculative\s+application|expression\s+of\s+interest|מאגר\s+מועמדים)"
)
EXTRA_NON_TECH_RE = re.compile(
    r"(?i)\b(fp&?a|finance|financial\s+planning|bookkeeper|payroll|office\s+operations|administrative\s+support|admin|legal(?:\s+operations)?|employee\s+experience|general\s+counsel|sales\s+development|customer\s+experience|hr(?:\s+coordinator|\s+bp|\s+intern)?|human\s+resources|procurement|accountant|marketing\s+intern|social\s+media|content\s+writer|fire\s+(?:safety|protection)|sprinkler)\b|אדמיניסטרציה|פיננסית|תפ[\"״]י|תעשיה\s+וניהול|הנהלת\s+חשבונות|משאבי\s+אנוש|שיווק|מכירות|רכש|כיבוי\s+אש|גילוי\s+אש|ספרינקלר|בודק(?:ת|\/ת)?\s+בטיחות|בטיחות\s+אש|מענק\s+(?:הצטרפות|התמדה|עד\s+[\d,]+\s*₪)"
)
JOB_SEEKER_RE = re.compile(r"(?i)\b(hi\s+everyone,?\s+my\s+name\s+is|my\s+name\s+is\b.*?\b(?:looking|seeking|graduate|student)|looking\s+for\s+my\s+next|open\s+to\s+work|seeking\s+a\s+new\s+role)\b|מחפש(?:ת)?\s+עבודה")
SEASON_COHORT_RE = re.compile(r"(?i)\b(winter|spring|summer|fall|autumn)\s+(20\d{2})\b")
SEASON_END_MONTH = {"winter": 3, "spring": 6, "summer": 8, "fall": 11, "autumn": 11}
LINKEDIN_ID_RE = re.compile(r"(?:linkedin\.com/jobs/view/[^/?#]*?|-)(\d{8,12})(?:[/?#]|$)", re.I)
AMAZON_ID_RE = re.compile(r"amazon\.jobs(?:/[a-z]{2}(?:-[a-z]{2})?)?/jobs/(\d{5,12})(?:[/?#]|$)", re.I)

EXTRA_WORKDAY_IL = [
    {"company": "Altera", "host": "altera.wd1.myworkdayjobs.com", "site": "Altera", "search": "Israel"},
    {"company": "Cadence", "host": "cadence.wd1.myworkdayjobs.com", "site": "External_Careers", "search": "Israel"},
    {"company": "Motorola Solutions", "host": "motorolasolutions.wd5.myworkdayjobs.com", "site": "Careers", "search": "Israel"},
]

ALLOWED_IL_PLAYWRIGHT = [
    ("PW:Drushim_Software", "https://www.drushim.co.il/jobs/cat6/?experience=1-2", "drushim"),
    ("PW:Drushim_Cyber", "https://www.drushim.co.il/jobs/cat30/?experience=1-2", "drushim"),
    ("PW:Drushim_QA_IT", "https://www.drushim.co.il/jobs/cat24/?experience=1-2", "drushim"),
    ("PW:SQLink_QA_NoExp", "https://www.sqlink.com/career/qa-automation/qa-no-experience/", "sqlink"),
    ("PW:SQLink_Cyber", "https://www.sqlink.com/career/cyber-security/", "sqlink"),
    ("PW:GotFriends", "https://www.gotfriends.co.il/jobslobby/software/", "gotfriends"),
    ("PW:Matrix", "https://www.matrix.co.il/jobs/", "matrix"),
    ("PW:NessTech", "https://www.ness-tech.co.il/careers/", "ness"),
    ("PW:Elbit", "https://elbitsystemscareer.com/", "elbit"),
    ("PW:Sahbak", "https://www.sahbak.co.il/", "sahbak"),
]

# 12 targeted LinkedIn Guest queries (geoId=101620260 = Israel, f_E=1 Internship, f_E=2 Entry-Level, f_TPR=r86400 = 24h)
# Sharded 4 queries per runner lane so each runner makes only 4 polite 12-18s requests (zero flood!)
LINKEDIN_SHARDS: Dict[int, List[Tuple[str, str]]] = {
    0: [
        ("LI_S0:IL_Junior_SWE", "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=Junior+Software+Engineer&geoId=101620260&f_E=1,2&f_TPR=r86400&start=0"),
        ("LI_S0:IL_Student_SWE", "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=Software+Student+OR+Intern&geoId=101620260&f_E=1,2&f_TPR=r86400&start=0"),
        ("LI_S0:IL_Fullstack_Backend_Jr", "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=Junior+Fullstack+OR+Backend+OR+Python&geoId=101620260&f_E=1,2&f_TPR=r86400&start=0"),
        ("LI_S0:IL_Hebrew_Dev_Student", "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=%D7%A1%D7%98%D7%95%D7%93%D7%A0%D7%98+%D7%AA%D7%95%D7%9B%D7%A0%D7%94+OR+%D7%9E%D7%A4%D7%AA%D7%97+%D7%92%27%D7%95%D7%A0%D7%99%D7%95%D7%A8&geoId=101620260&f_TPR=r86400&start=0"),
    ],
    1: [
        ("LI_S1:IL_Cyber_SOC_Jr", "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=Junior+SOC+OR+Cyber+Security+Analyst&geoId=101620260&f_E=1,2&f_TPR=r86400&start=0"),
        ("LI_S1:IL_QA_Automation_Jr", "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=Junior+QA+OR+Automation+Engineer&geoId=101620260&f_E=1,2&f_TPR=r86400&start=0"),
        ("LI_S1:IL_DevOps_Cloud_Jr", "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=Junior+DevOps+OR+Cloud+OR+SRE&geoId=101620260&f_E=1,2&f_TPR=r86400&start=0"),
        ("LI_S1:IL_IT_Helpdesk_NOC", "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=Help+Desk+OR+NOC+OR+IT+Support&geoId=101620260&f_E=1,2&f_TPR=r86400&start=0"),
    ],
    2: [
        ("LI_S2:IL_Data_AI_Student", "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=Junior+Data+OR+AI+OR+ML+Student&geoId=101620260&f_E=1,2&f_TPR=r86400&start=0"),
        ("LI_S2:IL_Chip_HW_Embedded", "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=Verification+OR+Embedded+OR+Chip+Student&geoId=101620260&f_E=1,2&f_TPR=r86400&start=0"),
        ("LI_S2:IL_Hebrew_NoExp_Tech", "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=%D7%9C%D7%9C%D7%90+%D7%A0%D7%99%D7%A1%D7%99%D7%95%D7%9F+QA+OR+SOC+OR+%D7%AA%D7%9E%D7%99%D7%9B%D7%94+%D7%98%D7%9B%D7%A0%D7%99%D7%AA&geoId=101620260&f_TPR=r86400&start=0"),
        ("LI_S2:EMEA_Remote_Junior_SWE", "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=Junior+Software+Engineer&location=EMEA&f_WT=2&f_E=1,2&f_TPR=r86400&start=0"),
    ],
}


def classify_telemetry_status(http_status: int, raw_found: int, is_active_board: bool = False) -> Tuple[str, int]:
    """Honest telemetry classification: never masks 0, >=400, or active-board empty 200 as OK."""
    if http_status == 0:
        return "ERR:NO_RESPONSE", 1
    if http_status in (401, 403, 429, 247, 491, 999):
        return f"BLOCKED_{http_status}", 1
    if http_status >= 400:
        return f"ERR:HTTP_{http_status}", 1
    if is_active_board and http_status == 200 and raw_found == 0:
        return "EMPTY_200_SUSPECT", 0
    return "OK", 0


def clean_snippet(raw: str, max_len: int = 400) -> str:
    txt = html.unescape(str(raw or ""))
    txt = re.sub(r"<\s*br\s*/?\s*>", " ", txt, flags=re.I)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt[:max_len]


def clean_job_title(raw: str, max_len: int = 160) -> str:
    txt = html.unescape(str(raw or ""))
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = re.sub(r"[\u200e\u200f]+", "", txt)
    # Strip leading/trailing bare numeric/requisition IDs (e.g. "103294498 - Title", "Title (#5721)", "Title - 5721")
    txt = re.sub(r"^\s*(?:R[-_]?\d{4,}|\d{4,})\s*[-–|:]\s*", "", txt)
    txt = re.sub(r"\s*[\(\[]\s*(?:#|ID[:\s]*|R[-_]?)?\d{4,}\s*[\)\]]\s*$", "", txt, flags=re.I)
    txt = re.sub(r"\s*[-–|]\s*(?:#|ID[:\s]*)?\d{5,}\s*$", "", txt, flags=re.I)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt[:max_len]


def extract_linkedin_job_id(url: str) -> str:
    u = (url or "").strip()
    if "linkedin.com" not in u.lower():
        return ""
    m = LINKEDIN_ID_RE.search(u)
    return m.group(1) if m else ""


def extract_amazon_job_id(url: str) -> str:
    u = (url or "").strip()
    if "amazon.jobs" not in u.lower():
        return ""
    m = AMAZON_ID_RE.search(u)
    return m.group(1) if m else ""


def is_expired_internship(text: str, now_utc: Optional[dt.datetime] = None) -> bool:
    blob = str(text or "")
    now = now_utc or dt.datetime.now(dt.timezone.utc)
    if re.search(r"(?i)\b202[0-5]\s+(?:intern|internship|grad|graduate|cohort)\b", blob):
        return True
    for m in SEASON_COHORT_RE.finditer(blob):
        season = m.group(1).lower()
        year = int(m.group(2))
        if year < now.year:
            return True
        if year == now.year and now.month > SEASON_END_MONTH.get(season, 12):
            return True
    return False


def is_forbidden_url(url: str) -> bool:
    u = (url or "").strip().lower()
    if "linkedin.com/in/" in u:
        return True
    host = urlparse(u).netloc.lower()
    return any(host == fh or host.endswith("." + fh) for fh in FORBIDDEN_HOSTS)


def passes_v16_5_filter(
    title: str,
    location: str,
    snippet: str,
    require_il: bool = True,
    now_utc: Optional[dt.datetime] = None,
) -> bool:
    t = clean_job_title(title)
    if len(t) < 4 or len(t) > 180:
        return False
    snip = clean_snippet(snippet)
    combined = f"{t} {snip}"
    if JOB_SEEKER_RE.search(combined):
        return False
    if TALENT_POOL_RE.search(combined):
        return False
    if is_expired_internship(combined, now_utc=now_utc):
        return False
    if HARD_SENIOR_TITLE_RE.search(t):
        return False
    if SOFT_SENIOR_TITLE_RE.search(t) and not STUDENT_INTERN_EXEMPT_RE.search(t):
        return False
    if HARD_NON_TECH_RE.search(t) or EXTRA_NON_TECH_RE.search(t):
        return False
    if SENIOR_PHRASE_RE.search(combined):
        return False
    if OVER_2_YOE_RE.search(SAFE_YOE_RANGE_RE.sub(" ", combined)):
        return False
    if not JUNIOR_TITLE_RE.search(combined):
        return False
    if not TECH_TITLE_RE.search(combined):
        return False
    loc_blob = f"{t} {location or ''}"
    if require_il:
        if location and US_ONLY_RE.search(location) and not IL_LOC_RE.search(loc_blob):
            return False
        if location and not IL_LOC_RE.search(loc_blob):
            return False
    else:
        if location and US_ONLY_RE.search(location) and not IL_LOC_RE.search(loc_blob):
            return False
        if location and not EMEA_GLOBAL_RE.search(loc_blob):
            return False
    return True


def deduplicate_candidates(candidates: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Deduplicate by LinkedIn ID, Amazon ID, normalized URL, or company+title before staging."""
    seen: Set[str] = set()
    out: List[Dict[str, Any]] = []
    for c in candidates:
        u = str(c.get("url") or "").strip()
        if not u or is_forbidden_url(u):
            continue
        li_id = extract_linkedin_job_id(u)
        amz_id = extract_amazon_job_id(u)
        if li_id:
            key = f"li:{li_id}"
        elif amz_id:
            key = f"amz:{amz_id}"
        else:
            p = urlparse(u)
            key = f"url:{p.netloc.lower()}{p.path.rstrip('/').lower()}"
        if key in seen:
            continue
        seen.add(key)
        c["title"] = clean_job_title(c.get("title", ""))
        c["snippet"] = clean_snippet(c.get("snippet", "") or c["title"])
        out.append(c)
    return out


def parse_telegram_digest_items(msg_el: Any, channel: str, fallback_url: str) -> List[Dict[str, str]]:
    """Split multi-job Telegram digest messages (`🔹`) into clean atomic job records."""
    full_txt = msg_el.get_text("\n", strip=True)
    if JOB_SEEKER_RE.search(full_txt):
        return []
    anchors = [
        (a.get_text(" ", strip=True), a["href"].strip())
        for a in msg_el.find_all("a", href=True)
        if a["href"].startswith("http") and "t.me/" not in a["href"] and not is_forbidden_url(a["href"])
    ]
    if "🔹" in full_txt:
        parts = [p.strip() for p in full_txt.split("🔹")[1:] if p.strip()]
        out: List[Dict[str, str]] = []
        for idx, block in enumerate(parts):
            lines = [ln.strip(" \u200e\u200f·•") for ln in block.splitlines() if ln.strip(" \u200e\u200f·•")]
            if not lines:
                continue
            title = re.sub(r"[\u200e\u200f]+", "", lines[0]).strip()
            comp_m = re.search(r"🏢\s*([^📍🧑\n·]+)", block)
            loc_m = re.search(r"📍\s*([^🏢🧑\n·]+)", block)
            exp_m = re.search(r"🧑\s*([^\n]+)", block)
            comp = comp_m.group(1).strip() if comp_m else channel
            loc = loc_m.group(1).strip() if loc_m else "Israel"
            exp = exp_m.group(1).strip() if exp_m else ""
            # Match hyperlink by title text or positional fallback
            best_url = ""
            for a_txt, a_href in anchors:
                if a_txt and len(a_txt) >= 4 and a_txt.lower() in title.lower():
                    best_url = a_href
                    break
            if not best_url and idx < len(anchors):
                best_url = anchors[idx][1]
            if not best_url or is_forbidden_url(best_url):
                continue
            out.append({
                "company": normalize_company_name(comp),
                "title": title[:160],
                "location": loc[:100],
                "url": best_url,
                "snippet": f"{title} {exp}".strip()[:350],
            })
        return out

    # Non-digest single post
    best_u = anchors[0][1] if anchors else fallback_url
    if not best_u or is_forbidden_url(best_u):
        return []
    first_line = re.sub(r"[\u200e\u200f]+", "", full_txt.splitlines()[0]).strip() if full_txt.splitlines() else ""
    return [{"company": channel, "title": first_line[:140], "location": "Israel", "url": best_u, "snippet": full_txt[:350]}]


async def get_egress_info(session: aiohttp.ClientSession) -> Tuple[str, str]:
    try:
        async with session.get("https://ipinfo.io/json", timeout=aiohttp.ClientTimeout(total=8)) as r:
            if r.status == 200:
                d = await r.json()
                return str(d.get("org", "unknown")), f"{d.get('country', '?')}/{d.get('region', '?')}"
    except Exception:
        pass
    return "unknown", "unknown"


async def run_apis_and_feeds(registry_path: Path) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    reg = json.loads(registry_path.read_text(encoding="utf-8"))
    candidates: List[Dict[str, Any]] = []
    telemetry: List[Dict[str, Any]] = []
    headers = {"User-Agent": "JobRadar-v16.5-StagePoller/1.1", "Accept": "application/json,text/html,application/xml"}

    async with aiohttp.ClientSession(headers=headers) as session:
        # 1. Greenhouse
        for entry in reg.get("greenhouse", []):
            tok, comp = entry["token"], entry["company"]
            req_il = entry.get("tier") != "global_remote"
            t0 = time.monotonic()
            try:
                async with session.get(f"https://boards-api.greenhouse.io/v1/boards/{tok}/jobs", timeout=aiohttp.ClientTimeout(total=15)) as r:
                    if r.status != 200:
                        st_lbl, blk = classify_telemetry_status(r.status, 0, is_active_board=False)
                        telemetry.append({"source": f"Greenhouse:{tok}", "status": st_lbl, "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
                        continue
                    jobs = (await r.json()).get("jobs", [])
                    passed = 0
                    for j in jobs:
                        title, loc, u = j.get("title", ""), (j.get("location") or {}).get("name", ""), j.get("absolute_url", "")
                        if u and not is_forbidden_url(u) and passes_v16_5_filter(title, loc, title, require_il=req_il):
                            passed += 1
                            candidates.append({"source": f"Greenhouse:{tok}", "company": normalize_company_name(comp), "title": title, "location": loc or "Israel", "url": u, "snippet": title})
                    st_lbl, blk = classify_telemetry_status(200, len(jobs), is_active_board=True)
                    telemetry.append({"source": f"Greenhouse:{tok}", "status": st_lbl, "http_status": 200, "raw_found": len(jobs), "passed_v16_filter": passed, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
            except Exception as e:
                telemetry.append({"source": f"Greenhouse:{tok}", "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": 1, "elapsed_sec": round(time.monotonic() - t0, 2)})

        # 2. Ashby
        for entry in reg.get("ashby", []):
            tok, comp = entry["token"], entry["company"]
            req_il = entry.get("tier") != "global_remote"
            t0 = time.monotonic()
            try:
                async with session.get(f"https://api.ashbyhq.com/posting-api/job-board/{tok}", timeout=aiohttp.ClientTimeout(total=15)) as r:
                    if r.status != 200:
                        st_lbl, blk = classify_telemetry_status(r.status, 0, is_active_board=False)
                        telemetry.append({"source": f"Ashby:{tok}", "status": st_lbl, "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
                        continue
                    jobs = (await r.json()).get("jobs", [])
                    passed = 0
                    for j in jobs:
                        title, loc, u = j.get("title", ""), str(j.get("location", "")), j.get("jobUrl", "")
                        if u and not is_forbidden_url(u) and passes_v16_5_filter(title, loc, title, require_il=req_il):
                            passed += 1
                            candidates.append({"source": f"Ashby:{tok}", "company": normalize_company_name(comp), "title": title, "location": loc or "Israel", "url": u, "snippet": title})
                    st_lbl, blk = classify_telemetry_status(200, len(jobs), is_active_board=True)
                    telemetry.append({"source": f"Ashby:{tok}", "status": st_lbl, "http_status": 200, "raw_found": len(jobs), "passed_v16_filter": passed, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
            except Exception as e:
                telemetry.append({"source": f"Ashby:{tok}", "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": 1, "elapsed_sec": round(time.monotonic() - t0, 2)})

        # 3. Lever (US + EU)
        for entry in reg.get("lever", []):
            tok, comp = entry["token"], entry["company"]
            api_host = "api.eu.lever.co" if entry.get("region") == "eu" else "api.lever.co"
            t0 = time.monotonic()
            try:
                async with session.get(f"https://{api_host}/v0/postings/{tok}?mode=json", timeout=aiohttp.ClientTimeout(total=15)) as r:
                    if r.status != 200:
                        st_lbl, blk = classify_telemetry_status(r.status, 0, is_active_board=False)
                        telemetry.append({"source": f"Lever:{tok}", "status": st_lbl, "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
                        continue
                    jobs = await r.json()
                    jobs = jobs if isinstance(jobs, list) else []
                    passed = 0
                    for j in jobs:
                        title, loc, u = j.get("text", ""), (j.get("categories") or {}).get("location", ""), j.get("hostedUrl", "")
                        if u and not is_forbidden_url(u) and passes_v16_5_filter(title, loc, title, require_il=True):
                            passed += 1
                            candidates.append({"source": f"Lever:{tok}", "company": normalize_company_name(comp), "title": title, "location": loc or "Israel", "url": u, "snippet": title})
                    st_lbl, blk = classify_telemetry_status(200, len(jobs), is_active_board=True)
                    telemetry.append({"source": f"Lever:{tok}", "status": st_lbl, "http_status": 200, "raw_found": len(jobs), "passed_v16_filter": passed, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
            except Exception as e:
                telemetry.append({"source": f"Lever:{tok}", "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": 1, "elapsed_sec": round(time.monotonic() - t0, 2)})

        # 4. Comeet Direct API
        for entry in reg.get("comeet", []):
            uid, tok, comp = entry["company_uid"], entry["token"], entry["company"]
            if not tok or tok == uid:
                continue
            t0 = time.monotonic()
            try:
                async with session.get(f"https://www.comeet.co/careers-api/2.0/company/{uid}/positions?token={tok}", timeout=aiohttp.ClientTimeout(total=20)) as r:
                    if r.status != 200:
                        st_lbl, blk = classify_telemetry_status(r.status, 0, is_active_board=False)
                        telemetry.append({"source": f"ComeetAPI:{comp}", "status": st_lbl, "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
                        continue
                    jobs = await r.json()
                    jobs = jobs if isinstance(jobs, list) else []
                    passed = 0
                    for j in jobs:
                        title = j.get("name", "")
                        loc_o = j.get("location") or {}
                        loc = f"{loc_o.get('city', '')} {loc_o.get('country', '')}".strip() or "Israel"
                        u = j.get("url_comeet_hosted_page") or j.get("url_active_page") or ""
                        if u and not is_forbidden_url(u) and passes_v16_5_filter(title, loc, title, require_il=True):
                            passed += 1
                            candidates.append({"source": f"ComeetAPI:{comp}", "company": normalize_company_name(comp), "title": title, "location": loc, "url": u, "snippet": title})
                    st_lbl, blk = classify_telemetry_status(200, len(jobs), is_active_board=True)
                    telemetry.append({"source": f"ComeetAPI:{comp}", "status": st_lbl, "http_status": 200, "raw_found": len(jobs), "passed_v16_filter": passed, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
            except Exception as e:
                telemetry.append({"source": f"ComeetAPI:{comp}", "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": 1, "elapsed_sec": round(time.monotonic() - t0, 2)})

        # 5. SmartRecruiters
        for entry in reg.get("smartrecruiters", []):
            tok, comp = entry["token"], entry["company"]
            t0 = time.monotonic()
            try:
                async with session.get(f"https://api.smartrecruiters.com/v1/companies/{tok}/postings?limit=100", timeout=aiohttp.ClientTimeout(total=15)) as r:
                    if r.status != 200:
                        st_lbl, blk = classify_telemetry_status(r.status, 0, is_active_board=False)
                        telemetry.append({"source": f"SmartRecruiters:{tok}", "status": st_lbl, "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
                        continue
                    jobs = (await r.json()).get("content", [])
                    passed = 0
                    for j in jobs:
                        title = j.get("name", "")
                        loc_o = j.get("location") or {}
                        loc = f"{loc_o.get('city', '')} {loc_o.get('country', '')}".strip()
                        u = f"https://jobs.smartrecruiters.com/{tok}/{j.get('id', '')}"
                        if passes_v16_5_filter(title, loc, title, require_il=True):
                            passed += 1
                            candidates.append({"source": f"SmartRecruiters:{tok}", "company": normalize_company_name(comp), "title": title, "location": loc or "Israel", "url": u, "snippet": title})
                    st_lbl, blk = classify_telemetry_status(200, len(jobs), is_active_board=True)
                    telemetry.append({"source": f"SmartRecruiters:{tok}", "status": st_lbl, "http_status": 200, "raw_found": len(jobs), "passed_v16_filter": passed, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
            except Exception as e:
                telemetry.append({"source": f"SmartRecruiters:{tok}", "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": 1, "elapsed_sec": round(time.monotonic() - t0, 2)})

        # 6. Workable v3 public API
        for entry in reg.get("workable", []):
            tok, comp = entry["token"], entry["company"]
            t0 = time.monotonic()
            try:
                async with session.post(f"https://apply.workable.com/api/v3/accounts/{tok}/jobs", json={"query": "", "location": [], "department": [], "worktype": [], "remote": []}, timeout=aiohttp.ClientTimeout(total=15)) as r:
                    if r.status != 200:
                        st_lbl, blk = classify_telemetry_status(r.status, 0, is_active_board=False)
                        telemetry.append({"source": f"Workable:{tok}", "status": st_lbl, "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
                        continue
                    jobs = (await r.json()).get("results", [])
                    passed = 0
                    for j in jobs:
                        if j.get("isInternal"):
                            continue
                        title = j.get("title", "")
                        loc_o = j.get("location") or {}
                        loc = f"{loc_o.get('city', '')} {loc_o.get('country', '')}".strip() or "Israel"
                        sc = j.get("shortcode", "")
                        u = f"https://apply.workable.com/{tok}/j/{sc}/" if sc else ""
                        if u and passes_v16_5_filter(title, loc, title, require_il=True):
                            passed += 1
                            candidates.append({"source": f"Workable:{tok}", "company": normalize_company_name(comp), "title": title, "location": loc, "url": u, "snippet": title})
                    st_lbl, blk = classify_telemetry_status(200, len(jobs), is_active_board=True)
                    telemetry.append({"source": f"Workable:{tok}", "status": st_lbl, "http_status": 200, "raw_found": len(jobs), "passed_v16_filter": passed, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
            except Exception as e:
                telemetry.append({"source": f"Workable:{tok}", "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": 1, "elapsed_sec": round(time.monotonic() - t0, 2)})

        # 7. Teamtailor RSS/JSON public feed
        for entry in reg.get("teamtailor", []):
            tok, comp = entry["token"], entry["company"]
            t0 = time.monotonic()
            try:
                async with session.get(f"https://{tok}.teamtailor.com/jobs.rss", timeout=aiohttp.ClientTimeout(total=15)) as r:
                    if r.status != 200:
                        st_lbl, blk = classify_telemetry_status(r.status, 0, is_active_board=False)
                        telemetry.append({"source": f"Teamtailor:{tok}", "status": st_lbl, "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
                        continue
                    soup = BeautifulSoup(await r.text(), "xml")
                    items = soup.find_all("item")
                    passed = 0
                    for it in items:
                        title = it.title.get_text(strip=True) if it.title else ""
                        u = it.link.get_text(strip=True) if it.link else ""
                        if u and passes_v16_5_filter(title, "EMEA", title, require_il=False):
                            passed += 1
                            candidates.append({"source": f"Teamtailor:{tok}", "company": normalize_company_name(comp), "title": title, "location": "EMEA Remote", "url": u, "snippet": title})
                    st_lbl, blk = classify_telemetry_status(200, len(items), is_active_board=True)
                    telemetry.append({"source": f"Teamtailor:{tok}", "status": st_lbl, "http_status": 200, "raw_found": len(items), "passed_v16_filter": passed, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
            except Exception as e:
                telemetry.append({"source": f"Teamtailor:{tok}", "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": 1, "elapsed_sec": round(time.monotonic() - t0, 2)})

        # 8. Amazon Israel search.json
        t0 = time.monotonic()
        try:
            async with session.get("https://www.amazon.jobs/en/search.json?base_query=student+OR+intern+OR+junior+OR+graduate&country=ISR&result_limit=30", timeout=aiohttp.ClientTimeout(total=20)) as r:
                if r.status == 200:
                    jobs = (await r.json()).get("jobs", [])
                    passed = 0
                    for j in jobs:
                        title, loc = j.get("title", ""), j.get("normalized_location", "Israel")
                        u = f"https://www.amazon.jobs{j.get('job_path', '')}"
                        qual = str(j.get("basic_qualifications", ""))[:400]
                        if passes_v16_5_filter(title, loc, qual, require_il=True):
                            passed += 1
                            candidates.append({"source": "Amazon_IL_API", "company": "Amazon", "title": title, "location": loc, "url": u, "snippet": qual})
                    st_lbl, blk = classify_telemetry_status(200, len(jobs), is_active_board=True)
                    telemetry.append({"source": "Amazon_IL_API", "status": st_lbl, "http_status": 200, "raw_found": len(jobs), "passed_v16_filter": passed, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
                else:
                    st_lbl, blk = classify_telemetry_status(r.status, 0, is_active_board=True)
                    telemetry.append({"source": "Amazon_IL_API", "status": st_lbl, "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
        except Exception as e:
            telemetry.append({"source": "Amazon_IL_API", "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": 1, "elapsed_sec": round(time.monotonic() - t0, 2)})

        # 9. Microsoft Israel Students & Graduates official Eightfold PCSX public JSON API
        t0 = time.monotonic()
        try:
            ms_url = "https://apply.careers.microsoft.com/api/pcsx/search?domain=microsoft.com&query=student+OR+intern+OR+junior+OR+graduate&location=Israel&start=0&sort_by=timestamp"
            ms_headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
                "Accept": "application/json",
            }
            async with session.get(ms_url, headers=ms_headers, timeout=aiohttp.ClientTimeout(total=20)) as r:
                if r.status == 200:
                    payload_ms = await r.json()
                    jobs = (payload_ms.get("data") or {}).get("positions", [])
                    passed = 0
                    for j in jobs:
                        title = clean_job_title(j.get("name", ""))
                        locs = j.get("locations") or ["Israel"]
                        loc = ", ".join(str(x) for x in locs if x) or "Israel"
                        pos_url = str(j.get("positionUrl") or j.get("canonicalPositionUrl") or "").strip()
                        u = pos_url if pos_url.startswith("http") else (f"https://apply.careers.microsoft.com{pos_url}" if pos_url else "")
                        dept = str(j.get("department", ""))
                        if u and passes_v16_5_filter(title, loc, f"{title} {dept}", require_il=True):
                            passed += 1
                            candidates.append({"source": "Microsoft_IL_API", "company": "Microsoft", "title": title, "location": loc, "url": u, "snippet": clean_snippet(f"{title} - {dept}")})
                    st_lbl, blk = classify_telemetry_status(200, len(jobs), is_active_board=False)
                    telemetry.append({"source": "Microsoft_IL_API", "status": st_lbl, "http_status": 200, "raw_found": len(jobs), "passed_v16_filter": passed, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
                else:
                    st_lbl, blk = classify_telemetry_status(r.status, 0, is_active_board=False)
                    telemetry.append({"source": "Microsoft_IL_API", "status": st_lbl, "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
        except Exception as e:
            telemetry.append({"source": "Microsoft_IL_API", "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": 1, "elapsed_sec": round(time.monotonic() - t0, 2)})

        # 10. Israeli VC Getro API v2 (real employer names + real locations; rejects non-IL roles like Palo Alto)
        for vc in reg.get("getro_vc_api", []):
            t0 = time.monotonic()
            name, col_id = vc["name"], vc["collection_id"]
            api_url = f"https://api.getro.com/api/v2/collections/{col_id}/search/jobs"
            raw_total = 0
            passed = 0
            last_status = 200
            try:
                for page_idx in range(6):
                    async with session.post(
                        api_url,
                        json={"hitsPerPage": 20, "page": page_idx, "filters": {}},
                        headers={"Accept": "application/json", "Content-Type": "application/json"},
                        timeout=aiohttp.ClientTimeout(total=20),
                    ) as r:
                        last_status = r.status
                        if r.status != 200:
                            break
                        data_vc = await r.json()
                        jobs = (data_vc.get("results") or {}).get("jobs", [])
                        if not jobs:
                            break
                        raw_total += len(jobs)
                        for j in jobs:
                            u = str(j.get("url") or "").strip()
                            if not u or is_forbidden_url(u):
                                continue
                            org = str((j.get("organization") or {}).get("name") or "").strip()
                            if not org:
                                continue
                            title = clean_job_title(j.get("title", ""))
                            raw_locs = []
                            for lf in ("locations", "searchable_locations"):
                                lv = j.get(lf)
                                if isinstance(lv, list):
                                    raw_locs.extend(str(x).strip() for x in lv if x)
                                elif lv:
                                    raw_locs.append(str(lv).strip())
                            real_loc = ", ".join(dict.fromkeys(raw_locs))
                            if not real_loc:
                                continue  # Never guess "Israel" blindly if location is missing
                            sen = str(j.get("seniority") or "").lower()
                            skills_txt = ", ".join(str(x) for x in (j.get("skills") or []) if x)
                            snip = clean_snippet(f"{org} - {title} ({sen}) {skills_txt}")
                            if passes_v16_5_filter(title, real_loc, snip, require_il=True):
                                passed += 1
                                candidates.append({
                                    "source": f"VC:{name}",
                                    "company": normalize_company_name(org),
                                    "title": title,
                                    "location": real_loc,
                                    "url": u,
                                    "snippet": snip,
                                })
                        if len(jobs) < 20:
                            break
                    await asyncio.sleep(random.uniform(2.0, 2.7))
                st_lbl, blk = classify_telemetry_status(last_status, raw_total, is_active_board=True)
                telemetry.append({"source": f"VC:{name}", "status": st_lbl, "http_status": last_status, "raw_found": raw_total, "passed_v16_filter": passed, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
            except Exception as e:
                telemetry.append({"source": f"VC:{name}", "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": 1, "elapsed_sec": round(time.monotonic() - t0, 2)})

        # 10b. Drushim IL structured __NEXT_DATA__ HTTP feed + Ethosia Sitemap + Matrix Software RSS
        # Replaces legacy hourly job_radar_poller.yml so ALL discovery stages cleanly into Raw_Poller_Inbox for Gemini
        for dcfg in DRUSHIM_CATEGORIES[:5]:
            cat = dcfg["cat"]
            t0 = time.monotonic()
            d_url = build_drushim_url(cat, 1, experience="1-2")
            try:
                async with session.get(d_url, headers={"Accept": "text/html,application/xhtml+xml,*/*"}, timeout=aiohttp.ClientTimeout(total=20)) as r:
                    if r.status != 200:
                        st_lbl, blk = classify_telemetry_status(r.status, 0, is_active_board=True)
                        telemetry.append({"source": f"DrushimHTTP:{cat}", "status": st_lbl, "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
                        if r.status == 403:
                            break
                        continue
                    parsed_d = parse_drushim_html(await r.text(), cat, True)
                    passed = 0
                    for dj in parsed_d:
                        title_c = clean_job_title(dj.get("title", ""))
                        snip_c = clean_snippet(f"{dj.get('experience', '')} {dj.get('description', '')}")
                        if passes_v16_5_filter(title_c, dj.get("location", "Israel"), snip_c, require_il=True):
                            passed += 1
                            candidates.append({
                                "source": f"DrushimHTTP:{cat}",
                                "company": normalize_company_name(dj.get("company", "")),
                                "title": title_c,
                                "location": dj.get("location", "Israel"),
                                "url": dj.get("url", ""),
                                "snippet": snip_c,
                            })
                    st_lbl, blk = classify_telemetry_status(200, len(parsed_d), is_active_board=True)
                    telemetry.append({"source": f"DrushimHTTP:{cat}", "status": st_lbl, "http_status": 200, "raw_found": len(parsed_d), "passed_v16_filter": passed, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
            except Exception as e:
                telemetry.append({"source": f"DrushimHTTP:{cat}", "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": 1, "elapsed_sec": round(time.monotonic() - t0, 2)})
            await asyncio.sleep(random.uniform(1.2, 2.0))

        for extra_name, extra_url, extra_kind in (
            ("Feed:Ethosia_Sitemap", "https://ethosia.co.il/job-sitemap.xml", "ethosia_sitemap"),
            ("Feed:Matrix_RSS", "https://www.matrix.co.il/jobs/%D7%9E%D7%A9%D7%A8%D7%95%D7%AA/%D7%A4%D7%99%D7%AA%D7%95%D7%97-%D7%AA%D7%95%D7%9B%D7%A0%D7%94/feed/", "matrix_rss"),
        ):
            t0 = time.monotonic()
            try:
                async with session.get(extra_url, timeout=aiohttp.ClientTimeout(total=20)) as r:
                    if r.status != 200:
                        st_lbl, blk = classify_telemetry_status(r.status, 0, is_active_board=True)
                        telemetry.append({"source": extra_name, "status": st_lbl, "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
                        continue
                    raw_bytes = await r.read()
                    parsed_ex = parse_xml_sitemap(raw_bytes, "Ethosia", "/content/") if extra_kind == "ethosia_sitemap" else parse_rss_feed(raw_bytes, "Matrix Careers Software RSS")
                    passed = 0
                    for ej in parsed_ex[:12]:
                        title_c = clean_job_title(ej.get("title", ""))
                        job_u = ej.get("url", "")
                        snip_c = clean_snippet(ej.get("description", ""))
                        # P1 #6: Never stage Ethosia title-only stubs without fetching real description & verifying 0-2 YOE
                        if extra_kind == "ethosia_sitemap":
                            try:
                                async with session.get(job_u, timeout=aiohttp.ClientTimeout(total=12)) as pr:
                                    if pr.status == 200:
                                        psoup = BeautifulSoup(await pr.text(), "lxml")
                                        main_el = psoup.select_one("main, article, .field--name-body, .job-description")
                                        snip_c = clean_snippet(main_el.get_text(" ", strip=True) if main_el else "", 450)
                                await asyncio.sleep(random.uniform(0.6, 1.1))
                            except Exception:
                                snip_c = ""
                            if len(snip_c) < 40:
                                continue
                        if passes_v16_5_filter(title_c, ej.get("location", "Israel"), snip_c or title_c, require_il=True):
                            passed += 1
                            candidates.append({
                                "source": extra_name,
                                "company": normalize_company_name(ej.get("company", "")),
                                "title": title_c,
                                "location": ej.get("location", "Israel"),
                                "url": job_u,
                                "snippet": snip_c or clean_snippet(title_c),
                            })
                    st_lbl, blk = classify_telemetry_status(200, len(parsed_ex), is_active_board=True)
                    telemetry.append({"source": extra_name, "status": st_lbl, "http_status": 200, "raw_found": len(parsed_ex), "passed_v16_filter": passed, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
            except Exception as e:
                telemetry.append({"source": extra_name, "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": 1, "elapsed_sec": round(time.monotonic() - t0, 2)})

        # 11. Telegram Public Channels (atomic digest splitter!)
        for tg in reg.get("telegram_public", []):
            ch = tg["channel"]
            t0 = time.monotonic()
            try:
                async with session.get(f"https://t.me/s/{ch}", timeout=aiohttp.ClientTimeout(total=15)) as r:
                    if r.status != 200:
                        st_lbl, blk = classify_telemetry_status(r.status, 0, is_active_board=True)
                        telemetry.append({"source": f"Telegram:{ch}", "status": st_lbl, "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
                        continue
                    soup = BeautifulSoup(await r.text(), "lxml")
                    msgs = soup.select(".tgme_widget_message_wrap")
                    raw_items = 0
                    passed = 0
                    for m in msgs:
                        te = m.select_one(".tgme_widget_message_text")
                        da = m.select_one("a.tgme_widget_message_date")
                        if not te:
                            continue
                        fb_url = da["href"] if da and da.has_attr("href") else f"https://t.me/{ch}"
                        parsed_jobs = parse_telegram_digest_items(te, ch, fb_url)
                        raw_items += len(parsed_jobs)
                        for pj in parsed_jobs:
                            if passes_v16_5_filter(pj["title"], pj["location"], pj["snippet"], require_il=True):
                                passed += 1
                                candidates.append({"source": f"Telegram:{ch}", **pj})
                    st_lbl, blk = classify_telemetry_status(200, raw_items, is_active_board=True)
                    telemetry.append({"source": f"Telegram:{ch}", "status": st_lbl, "http_status": 200, "raw_found": raw_items, "passed_v16_filter": passed, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
            except Exception as e:
                telemetry.append({"source": f"Telegram:{ch}", "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": 1, "elapsed_sec": round(time.monotonic() - t0, 2)})

        # 12. RSS & Remote APIs
        for feed in reg.get("rss_and_public_apis", []):
            name, url, ftype = feed["name"], feed["url"], feed["type"]
            if ftype == "hn_algolia_json":
                continue
            t0 = time.monotonic()
            try:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=20)) as r:
                    if r.status != 200:
                        st_lbl, blk = classify_telemetry_status(r.status, 0, is_active_board=True)
                        telemetry.append({"source": f"Feed:{name}", "status": st_lbl, "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
                        continue
                    items = []
                    if ftype == "rss":
                        soup = BeautifulSoup(await r.text(), "xml")
                        for it in soup.find_all("item"):
                            raw_t = it.title.get_text(strip=True) if it.title else ""
                            raw_desc = clean_snippet(it.description.get_text(" ", strip=True) if it.description else "")
                            raw_link = it.link.get_text(strip=True) if it.link else ""
                            region_el = it.find("region")
                            region_txt = region_el.get_text(strip=True) if region_el else ""
                            comp_val = name
                            title_val = raw_t
                            if "Secret Tel Aviv" in name:
                                loc_val = "Israel"
                                m_at = re.search(r"^(.+?)\s+at\s+([^|–-]+)$", raw_t, re.I)
                                m_dash = re.search(r"^([^|–:-]{2,40})\s*[-–:]\s*(.+)$", raw_t)
                                if m_at:
                                    title_val, comp_val = m_at.group(1).strip(), m_at.group(2).strip()
                                elif m_dash:
                                    comp_val, title_val = m_dash.group(1).strip(), m_dash.group(2).strip()
                                if US_ONLY_RE.search(f"{raw_t} {raw_desc}") and not IL_LOC_RE.search(f"{raw_t} {raw_desc}"):
                                    loc_val = "US (Non-IL)"
                            else:
                                # P1 #6: WeWorkRemotely / remote RSS — extract REAL region; NEVER blind-default "Worldwide"!
                                m_comp = re.search(r"^([^:]{2,45}):\s*(.+)$", raw_t)
                                if m_comp:
                                    comp_val, title_val = m_comp.group(1).strip(), m_comp.group(2).strip()
                                loc_val = region_txt
                                if not loc_val:
                                    if US_ONLY_RE.search(f"{raw_t} {raw_desc}"):
                                        loc_val = "Non-EMEA / Restricted"
                                    elif EMEA_GLOBAL_RE.search(f"{raw_t} {raw_desc}"):
                                        loc_val = "EMEA / Global"
                                    else:
                                        continue  # Drop remote RSS entries with unverifiable region
                            items.append((comp_val, title_val, loc_val, raw_link, raw_desc))
                    elif ftype == "himalayas_json":
                        for j in (await r.json()).get("jobs", []):
                            items.append((j.get("companyName", ""), j.get("title", ""), ",".join(j.get("locationRestrictions") or ["Worldwide"]), j.get("applicationLink") or j.get("guid", ""), ""))
                    elif ftype == "remoteok_json":
                        d = await r.json()
                        for j in (d[1:60] if isinstance(d, list) else []):
                            items.append((j.get("company", ""), j.get("position", ""), j.get("location", "Worldwide"), j.get("url", ""), ""))
                    elif ftype == "workingnomads_json":
                        d = await r.json()
                        for j in (d[:50] if isinstance(d, list) else []):
                            items.append((j.get("company_name", ""), j.get("title", ""), j.get("location", "Worldwide"), j.get("url", ""), ""))
                    elif ftype == "remotive_json":
                        for j in (await r.json()).get("jobs", []):
                            items.append((j.get("company_name", ""), j.get("title", ""), j.get("candidate_required_location", "Worldwide"), j.get("url", ""), ""))
                    elif ftype == "jobicy_v24_json":
                        for j in (await r.json()).get("jobs", []):
                            items.append((j.get("companyName", ""), j.get("jobTitle", ""), j.get("jobGeo", "Worldwide"), j.get("url", ""), ""))
                    elif ftype == "arbeitnow_json":
                        for j in (await r.json()).get("data", [])[:60]:
                            items.append((j.get("company_name", ""), j.get("title", ""), j.get("location", "Europe"), j.get("url", ""), ""))
                    passed = 0
                    req_il = "Secret Tel Aviv" in name
                    for comp, title, loc, u, desc_txt in items:
                        title_c = clean_job_title(title)
                        snip_c = clean_snippet(desc_txt or title_c)
                        if u and not is_forbidden_url(u) and passes_v16_5_filter(title_c, loc, snip_c, require_il=req_il):
                            passed += 1
                            candidates.append({"source": f"Feed:{name}", "company": normalize_company_name(comp), "title": title_c, "location": loc, "url": u, "snippet": snip_c})
                    st_lbl, blk = classify_telemetry_status(200, len(items), is_active_board=True)
                    telemetry.append({"source": f"Feed:{name}", "status": st_lbl, "http_status": 200, "raw_found": len(items), "passed_v16_filter": passed, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
            except Exception as e:
                telemetry.append({"source": f"Feed:{name}", "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": 1, "elapsed_sec": round(time.monotonic() - t0, 2)})

    return candidates, telemetry


def extract_drushim_next_data(html_str: str) -> List[Dict[str, str]]:
    """Extract structured Drushim jobs from live Next.js __NEXT_DATA__ via poll_drushim parser."""
    parsed = parse_drushim_html(html_str or "", "cat6", True)
    if parsed:
        return [
            {
                "company": normalize_company_name(j.get("company", "מעסיק בדרושים")),
                "title": clean_job_title(j.get("title", "")),
                "location": j.get("location", "Israel"),
                "url": j.get("url", ""),
                "snippet": clean_snippet(f"{j.get('experience', '')} {j.get('description', '')}"),
            }
            for j in parsed
            if j.get("url") and j.get("title")
        ]
    # Legacy JobInfo fallback
    m = re.search(r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>', html_str or "", re.S)
    if not m:
        return []
    try:
        blob = json.loads(m.group(1))
    except Exception:
        return []
    found: List[Dict[str, str]] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if "JobInfo" in node and isinstance(node["JobInfo"], dict):
                ji = node["JobInfo"]
                code = ji.get("Code") or ji.get("JobCode") or node.get("Code")
                title = clean_job_title(str(ji.get("Name") or ji.get("JobTitle") or ""))
                comp = str((node.get("Company") or {}).get("CompanyDisplayName") or "מעסיק בדרושים").strip()
                link = str(ji.get("Link") or (f"/job/{code}/" if code else "")).strip()
                desc = clean_snippet(str(ji.get("Description") or ji.get("Requirements") or ""))
                if title and link:
                    full_u = link if link.startswith("http") else f"https://www.drushim.co.il/{link.lstrip('/')}"
                    found.append({"company": normalize_company_name(comp), "title": title, "location": "Israel", "url": full_u, "snippet": desc})
                return
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for it in node:
                walk(it)

    walk(blob)
    return found


async def run_linkedin_shard(li_shard: int) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    queries = LINKEDIN_SHARDS.get(li_shard, LINKEDIN_SHARDS[0])
    candidates: List[Dict[str, Any]] = []
    telemetry: List[Dict[str, Any]] = []
    user_agents = [
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0",
        "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
    ]
    headers = {
        "User-Agent": random.choice(user_agents),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9,he;q=0.8",
    }
    async with aiohttp.ClientSession(headers=headers) as session:
        # Initial polite jitter before first LinkedIn Guest request
        await asyncio.sleep(random.uniform(2.5, 5.5))
        for idx, (name, url) in enumerate(queries):
            t0 = time.monotonic()
            try:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=20)) as r:
                    if r.status in (403, 429, 999):
                        telemetry.append({"source": name, "status": f"BLOCKED_{r.status}", "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": 1, "elapsed_sec": round(time.monotonic() - t0, 2)})
                        if r.status == 429:
                            # Polite early-exit backoff: do NOT hammer LinkedIn after a 429
                            await asyncio.sleep(random.uniform(22.0, 28.0))
                            break
                    elif r.status == 200:
                        soup = BeautifulSoup(await r.text(), "lxml")
                        cards = soup.select("li")
                        passed = 0
                        req_il = "EMEA_Remote" not in name
                        for card in cards:
                            a = card.select_one("a.base-card__full-link")
                            t_el = card.select_one("h3.base-search-card__title")
                            c_el = card.select_one("h4.base-search-card__subtitle")
                            l_el = card.select_one("span.job-search-card__location")
                            if a and t_el:
                                title = clean_job_title(t_el.get_text(strip=True))
                                comp = c_el.get_text(strip=True) if c_el else "LinkedIn Employer"
                                loc = l_el.get_text(strip=True) if l_el else "Israel"
                                ju = a.get("href", "").split("?")[0]
                                if not is_forbidden_url(ju) and passes_v16_5_filter(title, loc, title, require_il=req_il):
                                    passed += 1
                                    candidates.append({"source": name, "company": normalize_company_name(comp), "title": title, "location": loc, "url": ju, "snippet": title})
                        st_lbl, blk = classify_telemetry_status(200, len(cards), is_active_board=False)
                        telemetry.append({"source": name, "status": st_lbl, "http_status": 200, "raw_found": len(cards), "passed_v16_filter": passed, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
                    else:
                        st_lbl, blk = classify_telemetry_status(r.status, 0, is_active_board=False)
                        telemetry.append({"source": name, "status": st_lbl, "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
            except Exception as e:
                telemetry.append({"source": name, "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": 1, "elapsed_sec": round(time.monotonic() - t0, 2)})
            if idx < len(queries) - 1:
                await asyncio.sleep(random.uniform(12.0, 18.0))
    return candidates, telemetry


async def run_browsers_lane(registry_path: Path, browser_name: str, lane: str, li_shard: int) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    reg = json.loads(registry_path.read_text(encoding="utf-8"))
    candidates: List[Dict[str, Any]] = []
    telemetry: List[Dict[str, Any]] = []

    if async_playwright is None:
        return [], [{"source": "playwright", "status": "ERR:not_installed", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0}]

    workday_list = list(reg.get("workday_cxs", [])) + EXTRA_WORKDAY_IL
    run_workday = lane in ("workday_ff", "all")
    run_il = lane in ("il_boards", "all")
    run_workday_backup = lane == "win_extra"

    async with async_playwright() as pw:
        launcher = {"chromium": pw.chromium, "firefox": pw.firefox, "webkit": pw.webkit}[browser_name]
        launch_args = ["--no-sandbox", "--disable-dev-shm-usage"] if browser_name == "chromium" else []
        browser = await launcher.launch(headless=True, args=launch_args)
        ctx = await browser.new_context(locale="he-IL", timezone_id="Asia/Jerusalem", viewport={"width": 1366, "height": 900})
        page = await ctx.new_page()

        try:
            target_wd = workday_list if run_workday else ([w for w in workday_list if w["company"] in ("Applied Materials", "Altera", "Motorola Solutions")] if run_workday_backup else [])
            for wp in target_wd:
                comp = wp["company"]
                w_url = f"https://{wp['host']}/en-US/{wp['site']}?q={wp.get('search', 'Israel')}"
                t0 = time.monotonic()
                captured: List[Dict[str, str]] = []

                async def on_resp(resp):
                    if "/wday/cxs/" in resp.url and resp.url.endswith("/jobs") and resp.status == 200:
                        try:
                            j = await resp.json()
                            for jp in j.get("jobPostings", []):
                                ext = jp.get("externalPath", "")
                                bullets = " ".join(str(b) for b in (jp.get("bulletFields") or []) if b)
                                captured.append({
                                    "title": clean_job_title(jp.get("title", "")),
                                    "location": jp.get("locationsText", "Israel"),
                                    "snippet": clean_snippet(f"{jp.get('title', '')} {bullets}"),
                                    "url": f"https://{wp['host']}/en-US/{wp['site']}{ext}" if ext else w_url,
                                })
                        except Exception:
                            pass

                page.on("response", on_resp)
                try:
                    resp = await page.goto(w_url, wait_until="domcontentloaded", timeout=30000)
                    st = resp.status if resp else 0
                    try:
                        await page.wait_for_load_state("networkidle", timeout=9000)
                    except Exception:
                        await asyncio.sleep(3.0)
                    if st == 0 or st >= 400:
                        st_lbl, blk = classify_telemetry_status(st, 0, is_active_board=True)
                        telemetry.append({"source": f"WorkdayPW:{comp}", "status": st_lbl, "http_status": st, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
                    else:
                        seen_u: Set[str] = set()
                        passed = 0
                        for it in captured:
                            if it["url"] in seen_u:
                                continue
                            seen_u.add(it["url"])
                            if passes_v16_5_filter(it["title"], it["location"], it.get("snippet", it["title"]), require_il=True):
                                passed += 1
                                candidates.append({"source": f"WorkdayPW:{comp}", "company": normalize_company_name(comp), "title": it["title"], "location": it["location"], "url": it["url"], "snippet": it.get("snippet", it["title"])})
                        st_lbl, blk = classify_telemetry_status(st, len(seen_u), is_active_board=True)
                        telemetry.append({"source": f"WorkdayPW:{comp}", "status": st_lbl, "http_status": st, "raw_found": len(seen_u), "passed_v16_filter": passed, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
                except Exception as e:
                    telemetry.append({"source": f"WorkdayPW:{comp}", "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": 1, "elapsed_sec": round(time.monotonic() - t0, 2)})
                finally:
                    page.remove_listener("response", on_resp)
                await asyncio.sleep(random.uniform(3.5, 5.5))

            if run_il:
                for name, url, btype in ALLOWED_IL_PLAYWRIGHT:
                    if is_forbidden_url(url):
                        continue
                    t0 = time.monotonic()
                    try:
                        resp = await page.goto(url, wait_until="domcontentloaded", timeout=28000)
                        st = resp.status if resp else 0
                        try:
                            await page.wait_for_load_state("networkidle", timeout=7000)
                        except Exception:
                            await asyncio.sleep(2.5)
                        vis = (await page.evaluate("() => document.body ? document.body.innerText : ''")) or ""
                        low_v = vis.lower()
                        if st == 0 or st >= 400 or ("just a moment" in low_v and "cloudflare" in low_v) or ("access denied" in low_v and len(low_v) < 2000):
                            st_lbl, blk = classify_telemetry_status(st if st else 403, 0, is_active_board=True)
                            if st == 0:
                                st_lbl = "ERR:NO_RESPONSE"
                            elif st == 200:
                                st_lbl = "BLOCKED_WAF_200"
                            telemetry.append({"source": name, "status": st_lbl, "http_status": st, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": 1, "elapsed_sec": round(time.monotonic() - t0, 2)})
                            continue
                        html_content = await page.content()
                        seen_u: Set[str] = set()
                        passed = 0
                        if btype == "drushim":
                            nd_jobs = extract_drushim_next_data(html_content)
                            for dj in nd_jobs:
                                if dj["url"] in seen_u or is_forbidden_url(dj["url"]):
                                    continue
                                seen_u.add(dj["url"])
                                if passes_v16_5_filter(dj["title"], dj["location"], dj["snippet"], require_il=True):
                                    passed += 1
                                    candidates.append({"source": name, **dj})
                        if not seen_u:
                            soup = BeautifulSoup(html_content, "lxml")
                            for a in soup.find_all("a", href=True):
                                href = a["href"].strip()
                                txt = clean_job_title(a.get_text(" ", strip=True))
                                hl = href.lower()
                                if len(txt) < 6 or len(txt) > 150:
                                    continue
                                if btype == "drushim" and not re.search(r"/job/\d+", hl):
                                    continue
                                elif btype == "sqlink":
                                    if not re.search(r"/career/.+\d{3,}", hl):
                                        continue
                                elif btype == "gotfriends":
                                    if not re.search(r"/job/\d+|/jobs/\d+", hl):
                                        continue
                                elif btype == "matrix":
                                    if not re.search(r"/jobs/(?:%d7%9e%d7%a9%d7%a8%d7%94|משרה)/", hl):
                                        continue
                                elif btype == "ness":
                                    if not re.search(r"/careers/[^/?#]+|/job/\d+|/position/", hl):
                                        continue
                                elif btype == "elbit":
                                    if not re.search(r"/job/|/jobs/\d+|jobid=|/position", hl):
                                        continue
                                elif btype == "sahbak":
                                    if not re.search(r"/job|/jobs/\d+|/position|/misra|/career", hl):
                                        continue
                                full_u = urljoin(url, href)
                                if full_u.rstrip("/") == url.rstrip("/") or full_u in seen_u or is_forbidden_url(full_u):
                                    continue
                                seen_u.add(full_u)
                                if passes_v16_5_filter(txt, "Israel", txt, require_il=True):
                                    passed += 1
                                    candidates.append({"source": name, "company": normalize_company_name(name.split(":")[1].split("_")[0]), "title": txt, "location": "Israel", "url": full_u, "snippet": txt})
                        st_lbl, blk = classify_telemetry_status(st, len(seen_u), is_active_board=True)
                        telemetry.append({"source": name, "status": st_lbl, "http_status": st, "raw_found": len(seen_u), "passed_v16_filter": passed, "blocked_count": blk, "elapsed_sec": round(time.monotonic() - t0, 2)})
                    except Exception as e:
                        telemetry.append({"source": name, "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": 1, "elapsed_sec": round(time.monotonic() - t0, 2)})
                    await asyncio.sleep(random.uniform(2.0, 3.5))
        finally:
            await ctx.close()
            await browser.close()

    li_cands, li_tel = await run_linkedin_shard(li_shard)
    candidates.extend(li_cands)
    telemetry.extend(li_tel)
    return candidates, telemetry


async def post_to_stage_inbox(stage_url: str, token: str, payload: Dict[str, Any], dry_run: bool) -> Dict[str, Any]:
    if dry_run or not token:
        print(f"[StagePoller] dry_run={dry_run} | candidates={len(payload.get('candidates', []))} | telemetry={len(payload.get('telemetry', []))}")
        return {"ok": True, "dry_run": True}
    async with aiohttp.ClientSession() as session:
        async with session.post(
            stage_url,
            json=payload,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            timeout=aiohttp.ClientTimeout(total=30),
        ) as r:
            txt = await r.text()
            print(f"[StagePoller] POST {stage_url} -> HTTP {r.status}: {txt[:300]}")
            return json.loads(txt) if r.status == 200 else {"ok": False, "status": r.status, "body": txt[:300]}


async def main() -> None:
    p = argparse.ArgumentParser(description="Job Radar v16.5.1 Hardened Parallel Staging Poller")
    p.add_argument("--mode", choices=["apis_and_feeds", "browsers_workday_il", "os_benchmark"], required=True)
    p.add_argument("--registry", default="ats_registry_v16.json")
    p.add_argument("--browser", choices=["chromium", "firefox", "webkit"], default="firefox")
    p.add_argument("--lane", choices=["workday_ff", "il_boards", "win_extra", "all"], default="all")
    p.add_argument("--li-shard", type=int, default=0, choices=[0, 1, 2])
    p.add_argument("--startup-delay", type=int, default=0, help="Stagger delay in seconds to avoid simultaneous bursts")
    p.add_argument("--workflow-name", default=os.environ.get("GITHUB_WORKFLOW", "stage_poller_v16_5"))
    p.add_argument("--stage-url", default=os.environ.get("WORKER_STAGE_INBOX_URL", DEFAULT_STAGE_URL))
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--output-dir", default="reports")
    args = p.parse_args()

    if args.startup_delay > 0:
        await asyncio.sleep(args.startup_delay)

    async with aiohttp.ClientSession() as s:
        egress_asn, egress_region = await get_egress_info(s)

    runner_os = os.environ.get("RUNNER_OS", platform.system())
    run_id = os.environ.get("GITHUB_RUN_ID", f"local-{int(time.time())}")

    if args.mode == "apis_and_feeds":
        candidates, telemetry = await run_apis_and_feeds(Path(args.registry))
        browser_label = "aiohttp"
    elif args.mode == "browsers_workday_il":
        candidates, telemetry = await run_browsers_lane(Path(args.registry), args.browser, args.lane, args.li_shard)
        browser_label = f"{args.browser}_{args.lane}"
    else:
        candidates, telemetry = await run_browsers_lane(Path(args.registry), args.browser, "win_extra", args.li_shard)
        browser_label = f"{args.browser}_bench"

    candidates = deduplicate_candidates(candidates)

    payload = {
        "workflow_name": args.workflow_name,
        "run_id": run_id,
        "runner_os": runner_os,
        "browser_engine": browser_label,
        "egress_asn": egress_asn,
        "egress_region": egress_region,
        "candidates": candidates,
        "telemetry": telemetry,
    }

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"stage_{args.mode}_{runner_os}_{args.browser}_{args.lane}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    token = os.environ.get("WORKER_INGEST_TOKEN", "").strip()
    await post_to_stage_inbox(args.stage_url, token, payload, args.dry_run)


if __name__ == "__main__":
    asyncio.run(main())
