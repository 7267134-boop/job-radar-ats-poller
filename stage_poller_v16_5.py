#!/usr/bin/env python3
"""
Job Radar v16.5.1 — Hardened Parallel Staging Discovery & Telemetry Poller
--------------------------------------------------------------------------
Stages clean, atomic, deduplicated 0-2 YOE junior/student tech jobs + full
OS/browser/ASN telemetry into Cloudflare Worker `POST /api/poller/stage-inbox`
so Gemini curates, formats bilingual Hebrew+English cards, and promotes approved
rows into `Gemini_Jobs_Live_Feed`.

v16.5.1 Hardening Upgrades:
  - Atomic Telegram digest splitter (parses each `🔹` entry with `🏢` company,
    `📍` location, `🧑` experience, and exact per-job link; rejects `3+ years`
    and `linkedin.com/in/` personal seeker profiles).
  - Clean VC Getro company/title extraction (`/companies/<org>/jobs/<id>-<slug>`).
  - Drushim `__NEXT_DATA__` JSON extraction inside Playwright (eliminates `raw=0`).
  - SQLink category-hub rejection & expanded FPA/finance/admin non-tech filter.
  - Added Microsoft Israel Students & Graduates JSON API, Workable, Teamtailor,
    and expanded Israeli Workday portals (Altera, Cadence, Synopsys, Motorola).
  - 12 diverse LinkedIn Guest queries using official `geoId=101620260` (Israel)
    and `f_E=1,2` (Internship / Entry-Level), cleanly sharded 4 queries/runner
    (`--browser-lane workday_ff | il_boards_ch | li_extra_win`) so runners NEVER
    hammer the same targets simultaneously.

Strictly enforces FORBIDDEN_HOSTS (never scrapes misrotech, alljobs, goozali, indeed, glassdoor).
"""

from __future__ import annotations

import argparse
import asyncio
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

try:
    from playwright.async_api import async_playwright
except ImportError:
    async_playwright = None


DEFAULT_STAGE_URL = "https://job-radar-api.7267134.workers.dev/api/poller/stage-inbox"

IL_LOC_RE = re.compile(
    r"(?i)\b(israel|tel\s+aviv|herzliya|haifa|jerusalem|ra'?anana|petah\s+tikva|ramat\s+gan|beer\s+sheva|rehovot|yokneam|netanya|holon|modiin|hod\s+hasharon|kfar\s+saba|lod|caesarea|migdal\s+haemek|ashdod|kiryat|tirat\s+carmel|isr|il)\b|ישראל|תל\s+אביב|הרצליה|חיפה|ירושלים|רעננה|פתח\s+תקווה|רמת\s+גן|באר\s+שבע|רחובות|יקנעם|נתניה|לוד|מרכז|צפון|דרום|שרון|שפלה|אשדוד|קריית"
)
EMEA_GLOBAL_RE = re.compile(r"(?i)\b(israel|emea|europe|worldwide|global|anywhere|international)\b|ישראל")
US_ONLY_RE = re.compile(r"(?i)\b(us\s+only|usa\s+only|united\s+states\s+only|americas?\s+only|remote,?\s*amer|new\s+york|san\s+francisco|seattle|austin|boston|chicago|california|canada\s+only)\b")
OVER_2_YOE_RE = re.compile(r"(?i)(?:\b[3-9]\+?\s*(?:years?|yrs?)|לפחות\s+[3-9]\s+שנות|מינימום\s+[3-9]\s+שנות|[3-9]\+?\s+שנות\s+ניסיון)")
EXTRA_NON_TECH_RE = re.compile(
    r"(?i)\b(fp&?a|financial\s+planning|bookkeeper|payroll|office\s+operations|administrative\s+support|legal\s+operations|employee\s+experience|general\s+counsel|sales\s+development|customer\s+experience|hr\s+coordinator|accountant|marketing\s+intern|social\s+media|content\s+writer)\b|אדמיניסטרציה|פיננסית|תפ[\"״]י|תעשיה\s+וניהול|הנהלת\s+חשבונות|משאבי\s+אנוש|שיווק|מכירות"
)
JOB_SEEKER_RE = re.compile(r"(?i)\b(hi\s+everyone,?\s+my\s+name\s+is|looking\s+for\s+my\s+next|open\s+to\s+work|seeking\s+a\s+new\s+role)\b|מחפש(?:ת)?\s+עבודה")

EXTRA_WORKDAY_IL = [
    {"company": "Altera", "host": "altera.wd1.myworkdayjobs.com", "site": "Altera", "search": "Israel"},
    {"company": "Cadence", "host": "cadence.wd1.myworkdayjobs.com", "site": "External_Careers", "search": "Israel"},
    {"company": "Synopsys", "host": "synopsys.wd5.myworkdayjobs.com", "site": "External_Careers", "search": "Israel"},
    {"company": "Motorola Solutions", "host": "motorolasolutions.wd5.myworkdayjobs.com", "site": "Careers", "search": "Israel"},
]

ALLOWED_IL_PLAYWRIGHT = [
    ("PW:Drushim_Software", "https://www.drushim.co.il/jobs/cat6/?experience=1", "drushim"),
    ("PW:Drushim_Cyber", "https://www.drushim.co.il/jobs/cat30/?experience=1", "drushim"),
    ("PW:Drushim_QA_IT", "https://www.drushim.co.il/jobs/cat24/?experience=1", "drushim"),
    ("PW:SQLink", "https://www.sqlink.com/career/", "sqlink"),
    ("PW:GotFriends", "https://www.gotfriends.co.il/jobslobby/software/", "gotfriends"),
    ("PW:Matrix", "https://www.matrix.co.il/jobs/", "generic"),
    ("PW:NessTech", "https://www.ness-tech.co.il/careers/", "generic"),
    ("PW:Elbit", "https://elbitsystemscareer.com/", "generic"),
    ("PW:Sahbak", "https://www.sahbak.co.il/jobs", "generic"),
]

# 12 targeted LinkedIn Guest queries (geoId=101620260 = Israel, f_E=1 Internship, f_E=2 Entry-Level, f_TPR=r86400 = 24h)
# Sharded 4 queries per runner lane so each runner makes only 4 polite 9-12s requests (zero flood!)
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


def is_forbidden_url(url: str) -> bool:
    u = (url or "").strip().lower()
    if "linkedin.com/in/" in u:
        return True
    host = urlparse(u).netloc.lower()
    return any(host == fh or host.endswith("." + fh) for fh in FORBIDDEN_HOSTS)


def passes_v16_5_filter(title: str, location: str, snippet: str, require_il: bool = True) -> bool:
    t = (title or "").strip()
    if len(t) < 4 or len(t) > 180:
        return False
    combined = f"{t} {snippet or ''}"
    if JOB_SEEKER_RE.search(combined):
        return False
    if HARD_SENIOR_TITLE_RE.search(t):
        return False
    if SOFT_SENIOR_TITLE_RE.search(t) and not STUDENT_INTERN_EXEMPT_RE.search(t):
        return False
    if HARD_NON_TECH_RE.search(t) or EXTRA_NON_TECH_RE.search(t):
        return False
    if OVER_2_YOE_RE.search(combined):
        return False
    if not JUNIOR_TITLE_RE.search(combined):
        return False
    if not TECH_TITLE_RE.search(combined):
        return False
    loc_blob = f"{t} {location or ''}"
    if require_il:
        if location and not IL_LOC_RE.search(loc_blob):
            return False
    else:
        if location and US_ONLY_RE.search(location) and not IL_LOC_RE.search(loc_blob):
            return False
        if location and not EMEA_GLOBAL_RE.search(loc_blob):
            return False
    return True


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
                        telemetry.append({"source": f"Greenhouse:{tok}", "status": f"HTTP_{r.status}", "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "elapsed_sec": round(time.monotonic() - t0, 2)})
                        continue
                    jobs = (await r.json()).get("jobs", [])
                    passed = 0
                    for j in jobs:
                        title, loc, u = j.get("title", ""), (j.get("location") or {}).get("name", ""), j.get("absolute_url", "")
                        if u and not is_forbidden_url(u) and passes_v16_5_filter(title, loc, title, require_il=req_il):
                            passed += 1
                            candidates.append({"source": f"Greenhouse:{tok}", "company": normalize_company_name(comp), "title": title, "location": loc or "Israel", "url": u, "snippet": title})
                    telemetry.append({"source": f"Greenhouse:{tok}", "status": "OK", "http_status": 200, "raw_found": len(jobs), "passed_v16_filter": passed, "elapsed_sec": round(time.monotonic() - t0, 2)})
            except Exception as e:
                telemetry.append({"source": f"Greenhouse:{tok}", "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "elapsed_sec": round(time.monotonic() - t0, 2)})

        # 2. Ashby
        for entry in reg.get("ashby", []):
            tok, comp = entry["token"], entry["company"]
            req_il = entry.get("tier") != "global_remote"
            t0 = time.monotonic()
            try:
                async with session.get(f"https://api.ashbyhq.com/posting-api/job-board/{tok}", timeout=aiohttp.ClientTimeout(total=15)) as r:
                    if r.status != 200:
                        telemetry.append({"source": f"Ashby:{tok}", "status": f"HTTP_{r.status}", "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "elapsed_sec": round(time.monotonic() - t0, 2)})
                        continue
                    jobs = (await r.json()).get("jobs", [])
                    passed = 0
                    for j in jobs:
                        title, loc, u = j.get("title", ""), str(j.get("location", "")), j.get("jobUrl", "")
                        if u and not is_forbidden_url(u) and passes_v16_5_filter(title, loc, title, require_il=req_il):
                            passed += 1
                            candidates.append({"source": f"Ashby:{tok}", "company": normalize_company_name(comp), "title": title, "location": loc or "Israel", "url": u, "snippet": title})
                    telemetry.append({"source": f"Ashby:{tok}", "status": "OK", "http_status": 200, "raw_found": len(jobs), "passed_v16_filter": passed, "elapsed_sec": round(time.monotonic() - t0, 2)})
            except Exception as e:
                telemetry.append({"source": f"Ashby:{tok}", "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "elapsed_sec": round(time.monotonic() - t0, 2)})

        # 3. Lever (US + EU)
        for entry in reg.get("lever", []):
            tok, comp = entry["token"], entry["company"]
            api_host = "api.eu.lever.co" if entry.get("region") == "eu" else "api.lever.co"
            t0 = time.monotonic()
            try:
                async with session.get(f"https://{api_host}/v0/postings/{tok}?mode=json", timeout=aiohttp.ClientTimeout(total=15)) as r:
                    if r.status != 200:
                        telemetry.append({"source": f"Lever:{tok}", "status": f"HTTP_{r.status}", "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "elapsed_sec": round(time.monotonic() - t0, 2)})
                        continue
                    jobs = await r.json()
                    jobs = jobs if isinstance(jobs, list) else []
                    passed = 0
                    for j in jobs:
                        title, loc, u = j.get("text", ""), (j.get("categories") or {}).get("location", ""), j.get("hostedUrl", "")
                        if u and not is_forbidden_url(u) and passes_v16_5_filter(title, loc, title, require_il=True):
                            passed += 1
                            candidates.append({"source": f"Lever:{tok}", "company": normalize_company_name(comp), "title": title, "location": loc or "Israel", "url": u, "snippet": title})
                    telemetry.append({"source": f"Lever:{tok}", "status": "OK", "http_status": 200, "raw_found": len(jobs), "passed_v16_filter": passed, "elapsed_sec": round(time.monotonic() - t0, 2)})
            except Exception as e:
                telemetry.append({"source": f"Lever:{tok}", "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "elapsed_sec": round(time.monotonic() - t0, 2)})

        # 4. Comeet Direct API
        for entry in reg.get("comeet", []):
            uid, tok, comp = entry["company_uid"], entry["token"], entry["company"]
            if not tok or tok == uid:
                continue
            t0 = time.monotonic()
            try:
                async with session.get(f"https://www.comeet.co/careers-api/2.0/company/{uid}/positions?token={tok}", timeout=aiohttp.ClientTimeout(total=20)) as r:
                    if r.status != 200:
                        telemetry.append({"source": f"ComeetAPI:{comp}", "status": f"HTTP_{r.status}", "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "elapsed_sec": round(time.monotonic() - t0, 2)})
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
                    telemetry.append({"source": f"ComeetAPI:{comp}", "status": "OK", "http_status": 200, "raw_found": len(jobs), "passed_v16_filter": passed, "elapsed_sec": round(time.monotonic() - t0, 2)})
            except Exception as e:
                telemetry.append({"source": f"ComeetAPI:{comp}", "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "elapsed_sec": round(time.monotonic() - t0, 2)})

        # 5. SmartRecruiters
        for entry in reg.get("smartrecruiters", []):
            tok, comp = entry["token"], entry["company"]
            t0 = time.monotonic()
            try:
                async with session.get(f"https://api.smartrecruiters.com/v1/companies/{tok}/postings?limit=100", timeout=aiohttp.ClientTimeout(total=15)) as r:
                    if r.status != 200:
                        telemetry.append({"source": f"SmartRecruiters:{tok}", "status": f"HTTP_{r.status}", "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "elapsed_sec": round(time.monotonic() - t0, 2)})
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
                    telemetry.append({"source": f"SmartRecruiters:{tok}", "status": "OK", "http_status": 200, "raw_found": len(jobs), "passed_v16_filter": passed, "elapsed_sec": round(time.monotonic() - t0, 2)})
            except Exception as e:
                telemetry.append({"source": f"SmartRecruiters:{tok}", "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "elapsed_sec": round(time.monotonic() - t0, 2)})

        # 6. Workable v3 public API
        for entry in reg.get("workable", []):
            tok, comp = entry["token"], entry["company"]
            t0 = time.monotonic()
            try:
                async with session.post(f"https://apply.workable.com/api/v3/accounts/{tok}/jobs", json={"query": "", "location": [], "department": [], "worktype": [], "remote": []}, timeout=aiohttp.ClientTimeout(total=15)) as r:
                    if r.status != 200:
                        telemetry.append({"source": f"Workable:{tok}", "status": f"HTTP_{r.status}", "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "elapsed_sec": round(time.monotonic() - t0, 2)})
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
                    telemetry.append({"source": f"Workable:{tok}", "status": "OK", "http_status": 200, "raw_found": len(jobs), "passed_v16_filter": passed, "elapsed_sec": round(time.monotonic() - t0, 2)})
            except Exception as e:
                telemetry.append({"source": f"Workable:{tok}", "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "elapsed_sec": round(time.monotonic() - t0, 2)})

        # 7. Teamtailor RSS/JSON public feed
        for entry in reg.get("teamtailor", []):
            tok, comp = entry["token"], entry["company"]
            t0 = time.monotonic()
            try:
                async with session.get(f"https://{tok}.teamtailor.com/jobs.rss", timeout=aiohttp.ClientTimeout(total=15)) as r:
                    if r.status != 200:
                        telemetry.append({"source": f"Teamtailor:{tok}", "status": f"HTTP_{r.status}", "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "elapsed_sec": round(time.monotonic() - t0, 2)})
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
                    telemetry.append({"source": f"Teamtailor:{tok}", "status": "OK", "http_status": 200, "raw_found": len(items), "passed_v16_filter": passed, "elapsed_sec": round(time.monotonic() - t0, 2)})
            except Exception as e:
                telemetry.append({"source": f"Teamtailor:{tok}", "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "elapsed_sec": round(time.monotonic() - t0, 2)})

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
                    telemetry.append({"source": "Amazon_IL_API", "status": "OK", "http_status": 200, "raw_found": len(jobs), "passed_v16_filter": passed, "elapsed_sec": round(time.monotonic() - t0, 2)})
                else:
                    telemetry.append({"source": "Amazon_IL_API", "status": f"HTTP_{r.status}", "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "elapsed_sec": round(time.monotonic() - t0, 2)})
        except Exception as e:
            telemetry.append({"source": "Amazon_IL_API", "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "elapsed_sec": round(time.monotonic() - t0, 2)})

        # 9. Microsoft Israel Students & Graduates official JSON API
        t0 = time.monotonic()
        try:
            ms_url = "https://gcsservices.careers.microsoft.com/search/api/v1/search?l=en_us&lc=Israel&exp=Students%20and%20graduates&pg=1&pgSz=20"
            async with session.get(ms_url, timeout=aiohttp.ClientTimeout(total=20)) as r:
                if r.status == 200:
                    jobs = ((await r.json()).get("operationResult") or {}).get("result", {}).get("jobs", [])
                    passed = 0
                    for j in jobs:
                        jid = j.get("jobId", "")
                        title = j.get("title", "")
                        props = j.get("properties") or {}
                        loc = props.get("primaryLocation", "Israel")
                        u = f"https://jobs.careers.microsoft.com/global/en/job/{jid}" if jid else ""
                        if u and passes_v16_5_filter(title, loc, f"{title} student graduate", require_il=True):
                            passed += 1
                            candidates.append({"source": "Microsoft_IL_API", "company": "Microsoft", "title": title, "location": loc, "url": u, "snippet": str(props.get("description", ""))[:350]})
                    telemetry.append({"source": "Microsoft_IL_API", "status": "OK", "http_status": 200, "raw_found": len(jobs), "passed_v16_filter": passed, "elapsed_sec": round(time.monotonic() - t0, 2)})
                else:
                    telemetry.append({"source": "Microsoft_IL_API", "status": f"HTTP_{r.status}", "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "elapsed_sec": round(time.monotonic() - t0, 2)})
        except Exception as e:
            telemetry.append({"source": "Microsoft_IL_API", "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "elapsed_sec": round(time.monotonic() - t0, 2)})

        # 10. Israeli VC Sitemaps (clean company & title extraction from /companies/<org>/jobs/<id>-<slug>)
        for vc in reg.get("getro_vc_sitemaps", []):
            t0 = time.monotonic()
            name, sm_url = vc["name"], vc["sitemap_url"]
            try:
                async with session.get(sm_url, timeout=aiohttp.ClientTimeout(total=15)) as r:
                    if r.status != 200:
                        telemetry.append({"source": f"VC:{name}", "status": f"HTTP_{r.status}", "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "elapsed_sec": round(time.monotonic() - t0, 2)})
                        continue
                    urls = [u for u in re.findall(r"<loc>(https?://[^<]+)</loc>", await r.text()) if "/jobs/" in u]
                    passed = 0
                    for u in urls:
                        if is_forbidden_url(u):
                            continue
                        parts = [p for p in urlparse(u).path.split("/") if p]
                        comp_slug = parts[parts.index("companies") + 1] if "companies" in parts and parts.index("companies") + 1 < len(parts) else name
                        raw_slug = parts[-1]
                        clean_title = re.sub(r"^\d+[\s\-]+", "", raw_slug).replace("-", " ").strip().title()
                        clean_comp = normalize_company_name(comp_slug.replace("-", " ").title())
                        if passes_v16_5_filter(clean_title, "Israel", clean_title, require_il=True):
                            passed += 1
                            candidates.append({"source": f"VC:{name}", "company": clean_comp, "title": clean_title, "location": "Israel", "url": u, "snippet": f"{clean_comp} - {clean_title}"})
                    telemetry.append({"source": f"VC:{name}", "status": "OK", "http_status": 200, "raw_found": len(urls), "passed_v16_filter": passed, "elapsed_sec": round(time.monotonic() - t0, 2)})
            except Exception as e:
                telemetry.append({"source": f"VC:{name}", "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "elapsed_sec": round(time.monotonic() - t0, 2)})

        # 11. Telegram Public Channels (atomic digest splitter!)
        for tg in reg.get("telegram_public", []):
            ch = tg["channel"]
            t0 = time.monotonic()
            try:
                async with session.get(f"https://t.me/s/{ch}", timeout=aiohttp.ClientTimeout(total=15)) as r:
                    if r.status != 200:
                        telemetry.append({"source": f"Telegram:{ch}", "status": f"HTTP_{r.status}", "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "elapsed_sec": round(time.monotonic() - t0, 2)})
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
                    telemetry.append({"source": f"Telegram:{ch}", "status": "OK", "http_status": 200, "raw_found": raw_items, "passed_v16_filter": passed, "elapsed_sec": round(time.monotonic() - t0, 2)})
            except Exception as e:
                telemetry.append({"source": f"Telegram:{ch}", "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "elapsed_sec": round(time.monotonic() - t0, 2)})

        # 12. RSS & Remote APIs
        for feed in reg.get("rss_and_public_apis", []):
            name, url, ftype = feed["name"], feed["url"], feed["type"]
            if ftype == "hn_algolia_json":
                continue
            t0 = time.monotonic()
            try:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=20)) as r:
                    if r.status != 200:
                        telemetry.append({"source": f"Feed:{name}", "status": f"HTTP_{r.status}", "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "elapsed_sec": round(time.monotonic() - t0, 2)})
                        continue
                    items = []
                    if ftype == "rss":
                        soup = BeautifulSoup(await r.text(), "xml")
                        for it in soup.find_all("item"):
                            items.append((name, it.title.get_text(strip=True) if it.title else "", "Israel" if "Secret Tel Aviv" in name else "Worldwide", it.link.get_text(strip=True) if it.link else ""))
                    elif ftype == "himalayas_json":
                        for j in (await r.json()).get("jobs", []):
                            items.append((j.get("companyName", ""), j.get("title", ""), ",".join(j.get("locationRestrictions") or ["Worldwide"]), j.get("applicationLink") or j.get("guid", "")))
                    elif ftype == "remoteok_json":
                        d = await r.json()
                        for j in (d[1:60] if isinstance(d, list) else []):
                            items.append((j.get("company", ""), j.get("position", ""), j.get("location", "Worldwide"), j.get("url", "")))
                    elif ftype == "workingnomads_json":
                        d = await r.json()
                        for j in (d[:50] if isinstance(d, list) else []):
                            items.append((j.get("company_name", ""), j.get("title", ""), j.get("location", "Worldwide"), j.get("url", "")))
                    elif ftype == "remotive_json":
                        for j in (await r.json()).get("jobs", []):
                            items.append((j.get("company_name", ""), j.get("title", ""), j.get("candidate_required_location", "Worldwide"), j.get("url", "")))
                    elif ftype == "jobicy_v24_json":
                        for j in (await r.json()).get("jobs", []):
                            items.append((j.get("companyName", ""), j.get("jobTitle", ""), j.get("jobGeo", "Worldwide"), j.get("url", "")))
                    elif ftype == "arbeitnow_json":
                        for j in (await r.json()).get("data", [])[:60]:
                            items.append((j.get("company_name", ""), j.get("title", ""), j.get("location", "Europe"), j.get("url", "")))
                    passed = 0
                    req_il = "Secret Tel Aviv" in name
                    for comp, title, loc, u in items:
                        if u and not is_forbidden_url(u) and passes_v16_5_filter(title, loc, title, require_il=req_il):
                            passed += 1
                            candidates.append({"source": f"Feed:{name}", "company": normalize_company_name(comp), "title": title, "location": loc, "url": u, "snippet": title})
                    telemetry.append({"source": f"Feed:{name}", "status": "OK", "http_status": 200, "raw_found": len(items), "passed_v16_filter": passed, "elapsed_sec": round(time.monotonic() - t0, 2)})
            except Exception as e:
                telemetry.append({"source": f"Feed:{name}", "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "elapsed_sec": round(time.monotonic() - t0, 2)})

    return candidates, telemetry


def extract_drushim_next_data(html_str: str) -> List[Dict[str, str]]:
    """Extract structured Drushim jobs from Next.js __NEXT_DATA__ script tag."""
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
                title = str(ji.get("Name") or ji.get("JobTitle") or "").strip()
                comp = str((node.get("Company") or {}).get("CompanyDisplayName") or "מעסיק בדרושים").strip()
                link = str(ji.get("Link") or (f"/job/{code}/" if code else "")).strip()
                desc = str(ji.get("Description") or ji.get("Requirements") or "")[:350]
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
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"}
    async with aiohttp.ClientSession(headers=headers) as session:
        for name, url in queries:
            t0 = time.monotonic()
            try:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=20)) as r:
                    if r.status in (403, 429, 999):
                        telemetry.append({"source": name, "status": f"BLOCKED_{r.status}", "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": 1, "elapsed_sec": round(time.monotonic() - t0, 2)})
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
                                title = t_el.get_text(strip=True)
                                comp = c_el.get_text(strip=True) if c_el else "LinkedIn Employer"
                                loc = l_el.get_text(strip=True) if l_el else "Israel"
                                ju = a.get("href", "").split("?")[0]
                                if not is_forbidden_url(ju) and passes_v16_5_filter(title, loc, title, require_il=req_il):
                                    passed += 1
                                    candidates.append({"source": name, "company": normalize_company_name(comp), "title": title, "location": loc, "url": ju, "snippet": title})
                        telemetry.append({"source": name, "status": "OK", "http_status": 200, "raw_found": len(cards), "passed_v16_filter": passed, "elapsed_sec": round(time.monotonic() - t0, 2)})
                    else:
                        telemetry.append({"source": name, "status": f"HTTP_{r.status}", "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "elapsed_sec": round(time.monotonic() - t0, 2)})
            except Exception as e:
                telemetry.append({"source": name, "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": 1, "elapsed_sec": round(time.monotonic() - t0, 2)})
            await asyncio.sleep(random.uniform(9.0, 12.0))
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
                                captured.append({
                                    "title": jp.get("title", ""),
                                    "location": jp.get("locationsText", "Israel"),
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
                    if st in (403, 429):
                        telemetry.append({"source": f"WorkdayPW:{comp}", "status": f"BLOCKED_{st}", "http_status": st, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": 1, "elapsed_sec": round(time.monotonic() - t0, 2)})
                    else:
                        seen_u: Set[str] = set()
                        passed = 0
                        for it in captured:
                            if it["url"] in seen_u:
                                continue
                            seen_u.add(it["url"])
                            if passes_v16_5_filter(it["title"], it["location"], it["title"], require_il=True):
                                passed += 1
                                candidates.append({"source": f"WorkdayPW:{comp}", "company": normalize_company_name(comp), "title": it["title"], "location": it["location"], "url": it["url"], "snippet": it["title"]})
                        telemetry.append({"source": f"WorkdayPW:{comp}", "status": "OK", "http_status": st, "raw_found": len(seen_u), "passed_v16_filter": passed, "elapsed_sec": round(time.monotonic() - t0, 2)})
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
                        if st in (401, 403, 429, 247, 491) or ("just a moment" in low_v and "cloudflare" in low_v) or ("access denied" in low_v and len(low_v) < 2000):
                            telemetry.append({"source": name, "status": f"BLOCKED_{st}", "http_status": st, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": 1, "elapsed_sec": round(time.monotonic() - t0, 2)})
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
                                txt = a.get_text(" ", strip=True)
                                hl = href.lower()
                                if len(txt) < 6 or len(txt) > 150:
                                    continue
                                if btype == "drushim" and not re.search(r"/job/\d+", hl):
                                    continue
                                elif btype == "sqlink":
                                    # Reject category hubs; keep only job pages containing numeric job IDs
                                    if not re.search(r"/career/.+\d{3,}", hl):
                                        continue
                                elif btype == "gotfriends":
                                    if not re.search(r"/job/\d+|/jobs/\d+", hl):
                                        continue
                                elif btype == "generic" and not any(k in hl for k in ("/job/", "jid=", "/משרה/", "misra")):
                                    continue
                                full_u = urljoin(url, href)
                                if full_u in seen_u or is_forbidden_url(full_u):
                                    continue
                                seen_u.add(full_u)
                                if passes_v16_5_filter(txt, "Israel", txt, require_il=True):
                                    passed += 1
                                    candidates.append({"source": name, "company": normalize_company_name(name.split(":")[1]), "title": txt, "location": "Israel", "url": full_u, "snippet": txt})
                        telemetry.append({"source": name, "status": "OK", "http_status": st, "raw_found": len(seen_u), "passed_v16_filter": passed, "elapsed_sec": round(time.monotonic() - t0, 2)})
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
