#!/usr/bin/env python3
"""
Job Radar v16.5.0 — Parallel Staging Discovery & Telemetry Poller
-----------------------------------------------------------------
Stages raw discovered junior/student/0-2 YOE jobs + full OS/browser/ASN telemetry
directly into Cloudflare Worker `POST /api/poller/stage-inbox` so Gemini curates,
formats bilingual Hebrew+English cards, and promotes approved rows into
`Gemini_Jobs_Live_Feed` (Option C + A — zero collisions, full speed attribution).

Modes:
  - apis_and_feeds:      100+ verified ATS APIs (Greenhouse, Ashby, Lever US+EU,
                         Comeet API, SmartRecruiters, Workable, Teamtailor, Amazon IL),
                         Getro VCs, 9 Telegram IL channels, 10 RSS/Remote APIs.
  - browsers_workday_il: Playwright Chromium/Firefox/WebKit across 7 Workday IL portals,
                         allowed Israeli Playwright boards (Drushim, SQLink, GotFriends,
                         Matrix, Ness, Elbit), and LinkedIn Guest slow-lane (8-11s).
  - os_benchmark:        Lightweight multi-OS/browser/ASN health benchmark logging pure
                         telemetry to `poller_telemetry_runs`.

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
from collections import Counter
from datetime import datetime, timezone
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
    r"(?i)\b(israel|tel\s+aviv|herzliya|haifa|jerusalem|ra'?anana|petah\s+tikva|ramat\s+gan|beer\s+sheva|rehovot|yokneam|netanya|holon|modiin|hod\s+hasharon|kfar\s+saba|lod|caesarea|migdal\s+haemek|isr|il)\b|ישראל|תל\s+אביב|הרצליה|חיפה|ירושלים|רעננה|פתח\s+תקווה|רמת\s+גן|באר\s+שבע|רחובות|יקנעם|נתניה|לוד|מרכז|צפון|דרום|שרון|שפלה"
)
EMEA_GLOBAL_RE = re.compile(r"(?i)\b(israel|emea|europe|worldwide|global|anywhere|international)\b|ישראל")
US_ONLY_RE = re.compile(r"(?i)\b(us\s+only|usa\s+only|united\s+states\s+only|americas?\s+only|remote,?\s*amer|new\s+york|san\s+francisco|seattle|austin|boston|chicago|california|canada\s+only)\b")
OVER_2_YOE_RE = re.compile(r"(?i)(?:\b[4-9]\+?\s*(?:years?|yrs?)|לפחות\s+[4-9]\s+שנות|מינימום\s+[4-9]\s+שנות|[4-9]\+?\s+שנות\s+ניסיון)")

ALLOWED_IL_PLAYWRIGHT = [
    ("PW:Drushim_Software", "https://www.drushim.co.il/jobs/cat6/?experience=1", "drushim"),
    ("PW:Drushim_Cyber", "https://www.drushim.co.il/jobs/cat30/?experience=1", "drushim"),
    ("PW:Drushim_QA_IT", "https://www.drushim.co.il/jobs/cat24/?experience=1", "drushim"),
    ("PW:SQLink", "https://www.sqlink.com/career/", "sqlink"),
    ("PW:GotFriends", "https://www.gotfriends.co.il/jobslobby/software/", "gotfriends"),
    ("PW:Matrix", "https://www.matrix.co.il/jobs/", "generic"),
    ("PW:NessTech", "https://www.ness-tech.co.il/careers/", "generic"),
    ("PW:Elbit", "https://elbitsystemscareer.com/", "generic"),
]

LINKEDIN_SLOW_QUERIES = [
    ("LinkedInGuest:IL_Junior_SWE", "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=Junior+Software+Engineer&location=Israel&f_TPR=r86400&start=0"),
    ("LinkedInGuest:IL_Student_Tech", "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=Student+Developer+OR+Intern&location=Israel&f_TPR=r86400&start=0"),
    ("LinkedInGuest:IL_Junior_Cyber_QA", "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=Junior+SOC+OR+QA+Automation&location=Israel&f_TPR=r86400&start=0"),
]


def is_forbidden_url(url: str) -> bool:
    host = urlparse(url or "").netloc.lower()
    return any(host == fh or host.endswith("." + fh) for fh in FORBIDDEN_HOSTS)


def passes_v16_5_filter(title: str, location: str, snippet: str, require_il: bool = True) -> bool:
    t = (title or "").strip()
    if len(t) < 4 or len(t) > 180:
        return False
    combined = f"{t} {snippet or ''}"
    if HARD_SENIOR_TITLE_RE.search(t):
        return False
    if SOFT_SENIOR_TITLE_RE.search(t) and not STUDENT_INTERN_EXEMPT_RE.search(t):
        return False
    if HARD_NON_TECH_RE.search(t):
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
    headers = {"User-Agent": "JobRadar-v16.5-StagePoller/1.0", "Accept": "application/json,text/html,application/xml"}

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
                    data = await r.json()
                    jobs = data.get("jobs", [])
                    passed = 0
                    for j in jobs:
                        title = j.get("title", "")
                        loc = (j.get("location") or {}).get("name", "")
                        u = j.get("absolute_url", "")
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
                    data = await r.json()
                    jobs = data.get("jobs", [])
                    passed = 0
                    for j in jobs:
                        title = j.get("title", "")
                        loc = str(j.get("location", ""))
                        u = j.get("jobUrl", "")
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
                        title = j.get("text", "")
                        loc = (j.get("categories") or {}).get("location", "")
                        u = j.get("hostedUrl", "")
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
                        loc_obj = j.get("location") or {}
                        loc = f"{loc_obj.get('city', '')} {loc_obj.get('country', '')}".strip() or "Israel"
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

        # 6. Amazon Israel search.json
        t0 = time.monotonic()
        try:
            async with session.get("https://www.amazon.jobs/en/search.json?base_query=student+OR+intern+OR+junior+OR+graduate&country=ISR&result_limit=30", timeout=aiohttp.ClientTimeout(total=20)) as r:
                if r.status == 200:
                    jobs = (await r.json()).get("jobs", [])
                    passed = 0
                    for j in jobs:
                        title = j.get("title", "")
                        loc = j.get("normalized_location", "Israel")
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

        # 7. Israeli VC Sitemaps (Vertex, TLV Partners)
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
                        slug = urlparse(u).path.rstrip("/").split("/")[-1].replace("-", " ")
                        if passes_v16_5_filter(slug, "Israel", slug, require_il=True):
                            passed += 1
                            candidates.append({"source": f"VC:{name}", "company": name, "title": slug, "location": "Israel", "url": u, "snippet": slug})
                    telemetry.append({"source": f"VC:{name}", "status": "OK", "http_status": 200, "raw_found": len(urls), "passed_v16_filter": passed, "elapsed_sec": round(time.monotonic() - t0, 2)})
            except Exception as e:
                telemetry.append({"source": f"VC:{name}", "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "elapsed_sec": round(time.monotonic() - t0, 2)})

        # 8. Telegram Public Channels (t.me/s/)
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
                    passed = 0
                    for m in msgs:
                        te = m.select_one(".tgme_widget_message_text")
                        da = m.select_one("a.tgme_widget_message_date")
                        if not te:
                            continue
                        txt = te.get_text(" ", strip=True)
                        links = [a["href"] for a in te.find_all("a", href=True) if a["href"].startswith("http") and not is_forbidden_url(a["href"]) and "t.me/" not in a["href"]]
                        best_u = links[0] if links else (da["href"] if da and da.has_attr("href") else f"https://t.me/{ch}")
                        if is_forbidden_url(best_u):
                            continue
                        first_line = txt.split("\n")[0][:140]
                        if passes_v16_5_filter(first_line, "Israel", txt[:350], require_il=True):
                            passed += 1
                            candidates.append({"source": f"Telegram:{ch}", "company": ch, "title": first_line, "location": "Israel", "url": best_u, "snippet": txt[:400]})
                    telemetry.append({"source": f"Telegram:{ch}", "status": "OK", "http_status": 200, "raw_found": len(msgs), "passed_v16_filter": passed, "elapsed_sec": round(time.monotonic() - t0, 2)})
            except Exception as e:
                telemetry.append({"source": f"Telegram:{ch}", "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "elapsed_sec": round(time.monotonic() - t0, 2)})

        # 9. RSS & Remote APIs (using tolerant lxml-xml parser for WordPress RSS feeds like SecretTelAviv)
        for feed in reg.get("rss_and_public_apis", []):
            name, url, ftype = feed["name"], feed["url"], feed["type"]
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


async def run_browsers_workday_il(registry_path: Path, browser_name: str, include_linkedin: bool = True) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    reg = json.loads(registry_path.read_text(encoding="utf-8"))
    candidates: List[Dict[str, Any]] = []
    telemetry: List[Dict[str, Any]] = []

    if async_playwright is None:
        return [], [{"source": "playwright", "status": "ERR:not_installed", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0}]

    async with async_playwright() as pw:
        launcher = {"chromium": pw.chromium, "firefox": pw.firefox, "webkit": pw.webkit}[browser_name]
        launch_args = ["--no-sandbox", "--disable-dev-shm-usage"] if browser_name == "chromium" else []
        browser = await launcher.launch(headless=True, args=launch_args)
        ctx = await browser.new_context(
            locale="he-IL",
            timezone_id="Asia/Jerusalem",
            viewport={"width": 1366, "height": 900},
        )
        page = await ctx.new_page()

        try:
            # 1. All 7 Workday IL portals via real Playwright browser XHR interception
            for wp in reg.get("workday_cxs", []):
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

            # 2. Allowed Israeli Playwright boards (ZERO FORBIDDEN_HOSTS)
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
                    soup = BeautifulSoup(await page.content(), "lxml")
                    seen_u: Set[str] = set()
                    passed = 0
                    for a in soup.find_all("a", href=True):
                        href = a["href"].strip()
                        txt = a.get_text(" ", strip=True)
                        hl = href.lower()
                        if len(txt) < 6 or len(txt) > 150:
                            continue
                        if btype == "drushim" and not re.search(r"/job/\d+", hl):
                            continue
                        elif btype == "sqlink" and ("/career/" not in hl or hl.rstrip("/").endswith("/career")):
                            continue
                        elif btype == "gotfriends" and ("/job" not in hl or "/jobslobby/" in hl):
                            continue
                        elif btype == "generic" and not any(k in hl for k in ("/job/", "jid=", "/career/", "misra")):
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

    # 3. LinkedIn Guest Ultra-Slow Lane (8-11s jitter)
    if include_linkedin:
        async with aiohttp.ClientSession(headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"}) as session:
            for name, url in LINKEDIN_SLOW_QUERIES:
                t0 = time.monotonic()
                try:
                    async with session.get(url, timeout=aiohttp.ClientTimeout(total=20)) as r:
                        if r.status in (403, 429, 999):
                            telemetry.append({"source": name, "status": f"BLOCKED_{r.status}", "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": 1, "elapsed_sec": round(time.monotonic() - t0, 2)})
                        elif r.status == 200:
                            soup = BeautifulSoup(await r.text(), "lxml")
                            cards = soup.select("li")
                            passed = 0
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
                                    if passes_v16_5_filter(title, loc, title, require_il=True):
                                        passed += 1
                                        candidates.append({"source": name, "company": normalize_company_name(comp), "title": title, "location": loc, "url": ju, "snippet": title})
                            telemetry.append({"source": name, "status": "OK", "http_status": 200, "raw_found": len(cards), "passed_v16_filter": passed, "elapsed_sec": round(time.monotonic() - t0, 2)})
                        else:
                            telemetry.append({"source": name, "status": f"HTTP_{r.status}", "http_status": r.status, "raw_found": 0, "passed_v16_filter": 0, "elapsed_sec": round(time.monotonic() - t0, 2)})
                except Exception as e:
                    telemetry.append({"source": name, "status": f"ERR:{type(e).__name__}", "http_status": 0, "raw_found": 0, "passed_v16_filter": 0, "blocked_count": 1, "elapsed_sec": round(time.monotonic() - t0, 2)})
                await asyncio.sleep(random.uniform(8.0, 11.0))

    return candidates, telemetry


async def post_to_stage_inbox(
    stage_url: str,
    token: str,
    payload: Dict[str, Any],
    dry_run: bool,
) -> Dict[str, Any]:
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
    p = argparse.ArgumentParser(description="Job Radar v16.5.0 Parallel Staging Poller")
    p.add_argument("--mode", choices=["apis_and_feeds", "browsers_workday_il", "os_benchmark"], required=True)
    p.add_argument("--registry", default="ats_registry_v16.json")
    p.add_argument("--browser", choices=["chromium", "firefox", "webkit"], default="chromium")
    p.add_argument("--workflow-name", default=os.environ.get("GITHUB_WORKFLOW", "stage_poller_v16_5"))
    p.add_argument("--stage-url", default=os.environ.get("WORKER_STAGE_INBOX_URL", DEFAULT_STAGE_URL))
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--output-dir", default="reports")
    args = p.parse_args()

    async with aiohttp.ClientSession() as s:
        egress_asn, egress_region = await get_egress_info(s)

    runner_os = os.environ.get("RUNNER_OS", platform.system())
    run_id = os.environ.get("GITHUB_RUN_ID", f"local-{int(time.time())}")

    if args.mode == "apis_and_feeds":
        candidates, telemetry = await run_apis_and_feeds(Path(args.registry))
        browser_label = "aiohttp"
    elif args.mode == "browsers_workday_il":
        candidates, telemetry = await run_browsers_workday_il(Path(args.registry), args.browser, include_linkedin=True)
        browser_label = args.browser
    else:
        # Lightweight OS/browser benchmark (Workday + LinkedIn only, telemetry focus)
        candidates, telemetry = await run_browsers_workday_il(Path(args.registry), args.browser, include_linkedin=True)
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
    (out_dir / f"stage_{args.mode}_{runner_os}_{args.browser}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    token = os.environ.get("WORKER_INGEST_TOKEN", "").strip()
    await post_to_stage_inbox(args.stage_url, token, payload, args.dry_run)


if __name__ == "__main__":
    asyncio.run(main())
