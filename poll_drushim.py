#!/usr/bin/env python3
"""
Job Radar v16.1 — Deterministic Open-HTTP Drushim IL Poller (Live-Verified)
---------------------------------------------------------------------------
Audit fixes over recommended kit:
  - Primary parser reads `__NEXT_DATA__` dehydrated `search-results` JSON
    (live Drushim renders via Next.js SSR; legacy CSS card selectors matched 0
    on 6 of 7 categories!).
  - Fallback BeautifulSoup card parser retained for HTML-card compatibility.
  - Enforces `require_tech_title=True` on ALL categories (prevents HR/Sales/
    Mechanical/Retail leaks across cat6, cat30, cat24, cat5, cat4, cat28, cat10).
  - Live Drushim SSR always returns page 0 (top 25 newest) regardless of `&page=N`.
    When `count > 25`, additionally polls `experience=1` and `experience=2`
    (deduped by job id) with polite jitter and immediate abort on HTTP 403.
  - Supports `--state` and `--dry-run` CLI flags + optional webhook push.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
import urllib.parse
from pathlib import Path
from typing import Any

import requests
from bs4 import BeautifulSoup

from poll_ats_v2 import (
    HARD_NON_TECH_RE,
    NON_TECH_NOISE_RE,
    RateLimitedHttpClient,
    STUDENT_INTERN_EXEMPT_RE,
    TECH_TITLE_RE,
    is_senior_title,
    is_senior_yoe,
    normalize_company_name,
    validate_webhook_url,
)

MAX_PAGES_PER_CAT = 1

# Verified live Drushim category labels (2026-12-29)
DRUSHIM_CATEGORIES = [
    {"cat": "cat6", "label": "High-Tech Software", "require_tech_title": True},
    {"cat": "cat30", "label": "InfoSec & Cyber", "require_tech_title": True},
    {"cat": "cat24", "label": "High-Tech QA", "require_tech_title": True},
    {"cat": "cat5", "label": "High-Tech General", "require_tech_title": True},
    {"cat": "cat4", "label": "High-Tech Hardware", "require_tech_title": True},
    {"cat": "cat28", "label": "Internet & Digital", "require_tech_title": True},
    {"cat": "cat10", "label": "Engineering (Tech-Filtered)", "require_tech_title": True},
]

CONFIDENTIAL_COMPANY_RE = re.compile(
    r"(^\s*-\s*חסוי\s*-\s*$|^\s*חסוי\s*$|חברה\s+חסויה|confidential\s+company)",
    re.IGNORECASE,
)

DRUSHIM_NON_TECH_RE = re.compile(
    r"(מהנדס.*מכונות|הנדסאי.*מכונות|אלקטרומכניקה|למפעל\s+פארמה|הבטחת\s+איכות.*פארמה|"
    r"אינטגרציה\s+לייצור|אנרגיות\s+מתחדשות|תחזיות\s+חשמל|למחלקת\s+יבוא|"
    r"מענק\s+עד\s+[\d,]+\s*₪|מערכות\s+חשמל)",
    re.IGNORECASE,
)

DRUSHIM_NON_TECH_COMPANY_RE = re.compile(
    r"(אל-מור|חרמון מעבדות|נגה-?\s*ניהול מערכת החשמל|חברה לשיווק מזון|דוד וגוליית פארמה)",
    re.IGNORECASE,
)

DRUSHIM_EXPLICIT_SW_RE = re.compile(
    r"(תוכנה|software|embedded|firmware|fpga|vlsi|cyber|סייבר|אבטחת\s+מידע|python|c\+\+)",
    re.IGNORECASE,
)

DRUSHIM_EXPLICIT_SW_IT_DATA_RE = re.compile(
    r"(תוכנה|software|embedded|firmware|fpga|vlsi|cyber|סייבר|אבטחת\s+מידע|python|c\+\+|"
    r"\bit\b|help\s*desk|תמיכה\s+טכנית|סיסטם|רשתות|data\s+(?:analyst|engineer|scientist)|"
    r"דאטה|מפתח|מתכנת|בדיקות\s+תוכנה|\bqa\b|אוטומציה)",
    re.IGNORECASE,
)

DRUSHIM_JOB_URL_RE = re.compile(r"^https?://(?:www\.)?drushim\.co\.il/job/(\d+)", re.IGNORECASE)
NEXT_DATA_RE = re.compile(r'<script id="__NEXT_DATA__"[^>]*>([\s\S]*?)</script>', re.IGNORECASE)


def build_drushim_url(cat: str, page: int, experience: str = "1-2") -> str:
    return f"https://www.drushim.co.il/jobs/{cat}/?experience={experience}&page={page}"


def make_drushim_id(job_num: str, url: str) -> str:
    raw = f"drushim_il|{job_num or url}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def is_valid_drushim_job(
    title: str,
    company: str,
    snippet: str,
    require_tech_title: bool,
) -> tuple[bool, str]:
    """Validate a Drushim IL listing against v16.1 quality & 0-2 YOE rules."""
    if not title or len(title.strip()) < 3:
        return False, "empty_title"
    if CONFIDENTIAL_COMPANY_RE.search(company or ""):
        return False, "confidential_company"
    if DRUSHIM_NON_TECH_RE.search(title) and not DRUSHIM_EXPLICIT_SW_RE.search(title):
        return False, "drushim_non_tech"
    if DRUSHIM_NON_TECH_RE.search(snippet or "") and not DRUSHIM_EXPLICIT_SW_RE.search(title):
        return False, "drushim_non_tech_snippet"
    if DRUSHIM_NON_TECH_COMPANY_RE.search(company or "") and not DRUSHIM_EXPLICIT_SW_IT_DATA_RE.search(title):
        return False, "drushim_non_tech_company"
    if HARD_NON_TECH_RE.search(title):
        return False, "hard_non_tech"
    if is_senior_title(title):
        return False, "senior_title"
    if NON_TECH_NOISE_RE.search(title) and not TECH_TITLE_RE.search(title):
        return False, "non_tech_noise"
    if require_tech_title and not TECH_TITLE_RE.search(title):
        return False, "not_tech_title"
    if snippet and is_senior_yoe(snippet) and not STUDENT_INTERN_EXEMPT_RE.search(title):
        return False, "snippet_requires_3plus_yoe"
    return True, "ok"


def extract_next_data_search_page(html_text: str) -> tuple[list[dict[str, Any]], int]:
    """Return (jobs_list, total_count) from Drushim Next.js `__NEXT_DATA__` payload."""
    m = NEXT_DATA_RE.search(html_text or "")
    if not m:
        return [], 0
    try:
        nd = json.loads(m.group(1))
        queries = (
            nd.get("props", {})
            .get("pageProps", {})
            .get("dehydratedState", {})
            .get("queries", [])
        )
        for q in queries:
            qk = q.get("queryKey")
            if isinstance(qk, list) and qk and qk[0] == "search-results":
                pages = (q.get("state") or {}).get("data", {}).get("pages", [])
                if pages and isinstance(pages[0], dict):
                    p0 = pages[0]
                    jobs = p0.get("jobs") or []
                    total = int(p0.get("count") or len(jobs))
                    return jobs if isinstance(jobs, list) else [], total
    except Exception:
        return [], 0
    return [], 0


def parse_drushim_html(html_text: str, cat_code: str, require_tech_title: bool) -> list[dict[str, Any]]:
    """
    Parse Drushim IL HTML.
    Primary: Next.js `__NEXT_DATA__` JSON (live Drushim structure).
    Fallback: BeautifulSoup job card selectors (for legacy/unit-test HTML).
    """
    found: list[dict[str, Any]] = []
    seen_nums: set[str] = set()
    today_iso = dt.datetime.now(dt.timezone.utc).date().isoformat()

    # Path A: Live Next.js SSR __NEXT_DATA__
    nd_jobs, _total = extract_next_data_search_page(html_text)
    if nd_jobs:
        for job in nd_jobs:
            if not isinstance(job, dict):
                continue
            job_num = str(job.get("id") or "").strip()
            if not job_num or job_num in seen_nums:
                continue
            title = " ".join(str(job.get("title") or "").split())
            company = " ".join(str(job.get("companyName") or "").split())
            cities = job.get("cities") if isinstance(job.get("cities"), list) else []
            city = str(job.get("city") or "").strip()
            loc_parts = [p for p in ([city] + [str(c).strip() for c in cities]) if p]
            location = ", ".join(dict.fromkeys(loc_parts)) or "Israel"
            exp_str = str(job.get("experience") or "").strip()
            scope_str = str(job.get("scope") or "").strip()
            scopes = job.get("scopes") if isinstance(job.get("scopes"), list) else []
            if any("מהבית" in str(sc) or "מרחוק" in str(sc) for sc in scopes):
                work_mode = "Remote"
            elif any("היברידי" in str(sc) for sc in scopes):
                work_mode = "Hybrid"
            else:
                work_mode = ""
            desc_str = str(job.get("description") or "").strip()
            pub_date = str(job.get("publishedAtIso") or today_iso)[:10]
            snippet = " ".join(f"{desc_str} {exp_str} {scope_str}".split())[:500]
            raw_url = str(job.get("jobUrl") or "").strip()
            job_url = (
                urllib.parse.urljoin("https://www.drushim.co.il", raw_url)
                if raw_url
                else f"https://www.drushim.co.il/job/{job_num}/"
            )
            ok, _ = is_valid_drushim_job(title, company, snippet, require_tech_title)
            if not ok:
                continue
            seen_nums.add(job_num)
            found.append(
                {
                    "id": make_drushim_id(job_num, job_url),
                    "source": "Drushim IL",
                    "category": cat_code,
                    "external_id": job_num,
                    "company": normalize_company_name(company) or "Confidential Employer",
                    "title": title,
                    "location": location,
                    "bucket": "IL",
                    "url": f"https://www.drushim.co.il/job/{job_num}/",
                    "updated_at": pub_date,
                    "published_date": pub_date,
                    "description": desc_str[:1600],
                    "experience": exp_str,
                    "scope": scope_str,
                    "work_mode": work_mode,
                }
            )
        return found

    # Path B: BeautifulSoup card fallback (no blind a[href*='/job/'] button scraping)
    soup = BeautifulSoup(html_text, "lxml")
    cards = soup.select("div.job-item-main, div.job-item, article.job-item")
    for card in cards:
        link_el = card.select_one("a[href*='/job/']")
        if not link_el:
            continue
        href = (link_el.get("href") or "").strip()
        full_url = urllib.parse.urljoin("https://www.drushim.co.il", href)
        m = DRUSHIM_JOB_URL_RE.match(full_url)
        if not m:
            continue
        job_num = m.group(1)
        if job_num in seen_nums:
            continue

        title_el = card.select_one("h2, h3, .job-url, .display-22") or link_el
        title = " ".join(title_el.get_text(" ", strip=True).split())
        comp_el = card.select_one(".company-name, .job-company, [data-cy='company-name']")
        company = " ".join(comp_el.get_text(" ", strip=True).split()) if comp_el else "Drushim Employer"
        loc_el = card.select_one(".job-location, .location, [data-cy='job-location']")
        location = " ".join(loc_el.get_text(" ", strip=True).split()) if loc_el else "Israel"
        snippet = " ".join(card.get_text(" ", strip=True).split())[:500]

        ok, _ = is_valid_drushim_job(title, company, snippet, require_tech_title)
        if not ok:
            continue

        seen_nums.add(job_num)
        found.append(
            {
                "id": make_drushim_id(job_num, full_url),
                "source": "Drushim IL",
                "category": cat_code,
                "external_id": job_num,
                "company": normalize_company_name(company) or "Confidential Employer",
                "title": title,
                "location": location,
                "bucket": "IL",
                "url": f"https://www.drushim.co.il/job/{job_num}/",
                "updated_at": today_iso,
            }
        )

    return found


def push_new_jobs_webhook(client: RateLimitedHttpClient, new_jobs: list[dict[str, Any]]) -> None:
    webhook_url = (
        os.environ.get("WORKER_WEBHOOK_URL")
        or os.environ.get("JOB_RADAR_WEBHOOK_URL")
        or ""
    ).strip()
    if not webhook_url or not new_jobs:
        return
    try:
        validate_webhook_url(webhook_url)
    except ValueError as exc:
        print(f"[warn] Drushim webhook skipped (invalid URL): {exc}", file=sys.stderr)
        return
    secret = (
        os.environ.get("WORKER_INGEST_TOKEN")
        or os.environ.get("JOB_RADAR_WEBHOOK_SECRET")
        or ""
    ).strip()
    headers = {"Authorization": f"Bearer {secret}"} if secret else {}
    try:
        client.post_json(
            webhook_url,
            {"source": "Drushim IL Poller v16.1", "jobs": new_jobs},
            headers=headers,
        )
        print(f"[info] Drushim webhook pushed {len(new_jobs)} new jobs")
    except Exception as exc:
        print(f"[warn] Drushim webhook push failed: {exc}", file=sys.stderr)


def poll_drushim(
    state_dir: Path,
    known_filename: str = "drushim_known.json",
    dry_run: bool = False,
) -> dict[str, Any]:
    if not dry_run:
        state_dir.mkdir(parents=True, exist_ok=True)
    known_path = state_dir / known_filename
    prev_jobs: dict[str, dict[str, Any]] = {}
    if known_path.exists():
        prev_jobs = json.loads(known_path.read_text(encoding="utf-8"))

    client = RateLimitedHttpClient(min_host_interval=1.2)
    curr_jobs: dict[str, dict[str, Any]] = {}
    now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    waf_blocked = False
    accept_html = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"

    for cfg in DRUSHIM_CATEGORIES:
        if waf_blocked:
            break
        cat = cfg["cat"]
        req_tech = bool(cfg["require_tech_title"])
        exp_queue = ["1-2"]
        seen_exps: set[str] = set()
        while exp_queue and not waf_blocked:
            exp = exp_queue.pop(0)
            if exp in seen_exps:
                continue
            seen_exps.add(exp)
            url = build_drushim_url(cat, 1, experience=exp)
            try:
                resp = client.get(url, accept=accept_html, host_delay=1.2, jitter=1.1)
                page_jobs = parse_drushim_html(resp.text, cat, req_tech)
                for job in page_jobs:
                    jid = job["id"]
                    job["last_seen_utc"] = now_iso
                    job["first_seen_utc"] = prev_jobs.get(jid, {}).get("first_seen_utc", now_iso)
                    curr_jobs[jid] = job
                # Live Drushim SSR always returns page 0 (25 jobs max). If count > 25,
                # split experience=1-2 into experience=1 and experience=2 to widen recall.
                if exp == "1-2":
                    _, total_count = extract_next_data_search_page(resp.text)
                    if total_count > 25:
                        exp_queue.extend(["1", "2"])
            except requests.HTTPError as exc:
                status = exc.response.status_code if exc.response is not None else 0
                print(f"[warn] drushim/{cat}/exp={exp}: HTTP {status}", file=sys.stderr)
                if status == 403:
                    print("[warn] Drushim HTTP 403/WAF detected — aborting run politely.", file=sys.stderr)
                    waf_blocked = True
                break
            except Exception as exc:
                print(f"[warn] drushim/{cat}/exp={exp}: {exc}", file=sys.stderr)
                break

    if (len(curr_jobs) < 5 and len(prev_jobs) >= 25) or (waf_blocked and prev_jobs):
        print(
            f"[warn] Drushim circuit breaker tripped: curr={len(curr_jobs)}, prev={len(prev_jobs)}, waf={waf_blocked}.",
            file=sys.stderr,
        )
        return {
            "run_utc": now_iso,
            "circuit_breaker": True,
            "total_active": len(prev_jobs),
            "new_count": 0,
            "vanished_count": 0,
            "new_jobs": [],
            "vanished_jobs": [],
        }

    new_jobs = [job for jid, job in curr_jobs.items() if jid not in prev_jobs]
    vanished_jobs = [job for jid, job in prev_jobs.items() if jid not in curr_jobs]

    if dry_run:
        print(
            f"[dry-run] Drushim IL active: {len(curr_jobs)} | New: {len(new_jobs)} | Vanished: {len(vanished_jobs)}"
        )
        for sample in list(curr_jobs.values())[:10]:
            print(
                f"  - [{sample['category']}] {sample['company']} — {sample['title'][:70]} | {sample['location'][:30]}"
            )
    else:
        known_path.write_text(json.dumps(curr_jobs, ensure_ascii=False, indent=2), encoding="utf-8")
        (state_dir / "drushim_new.json").write_text(
            json.dumps(new_jobs, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (state_dir / "drushim_vanished.json").write_text(
            json.dumps(vanished_jobs, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(
            f"[ok] Drushim IL active: {len(curr_jobs)} | New: {len(new_jobs)} | Vanished: {len(vanished_jobs)}"
        )
        if new_jobs:
            push_new_jobs_webhook(client, new_jobs)

    return {
        "run_utc": now_iso,
        "circuit_breaker": False,
        "total_active": len(curr_jobs),
        "new_count": len(new_jobs),
        "vanished_count": len(vanished_jobs),
        "new_jobs": new_jobs,
        "vanished_jobs": vanished_jobs,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Job Radar v16.1 Drushim IL Poller")
    base_dir = Path(__file__).resolve().parent
    parser.add_argument(
        "--state",
        default=str(base_dir / "state" / "drushim_known.json"),
        help="Path to state directory or drushim_known.json file",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run live poll without modifying state files or pushing webhooks",
    )
    args = parser.parse_args(argv)
    state_arg = Path(args.state)
    if state_arg.suffix.lower() == ".json":
        state_dir = state_arg.parent
        known_name = state_arg.name
    else:
        state_dir = state_arg
        known_name = "drushim_known.json"
    poll_drushim(state_dir, known_filename=known_name, dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
