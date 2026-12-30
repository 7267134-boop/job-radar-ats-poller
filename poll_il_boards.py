#!/usr/bin/env python3
"""
Job Radar v16.1 — Deterministic Open-HTTP Israeli Boards & Sitemaps Poller (Live-Verified)
------------------------------------------------------------------------------------------
Audit fixes over recommended kit:
  - Ethosia Sitemap `url_filter` fixed from `/jobs/` -> `/content/` (all 573 live URLs use `/content/`).
  - Matrix Careers switched to verified RSS feed `/jobs/משרות/פיתוח-תוכנה/feed/` (plus HTML pattern
    strictly matching `/משרה/` so category links `/משרות/` are never scraped).
  - JobMaster Student Tech strictly enforces `TECH_TITLE_RE` & `HARD_NON_TECH_RE` (blocks retail promos).
  - Graceful HTTP 403/WAF skip logging for SQLink & MalamTeam (no traceback/crash).
  - Supports `--state` and `--dry-run` CLI flags + optional webhook push.
  - Strictly ZERO HTML scraping of AllJobs, Goozali, Indeed, Glassdoor, or misrotech.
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
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import requests
from bs4 import BeautifulSoup

from poll_ats_v2 import (
    HARD_NON_TECH_RE,
    JUNIOR_TITLE_RE,
    NON_TECH_NOISE_RE,
    RateLimitedHttpClient,
    TECH_TITLE_RE,
    is_senior_title,
    is_target_job,
    normalize_company_name,
    validate_webhook_url,
)

OPEN_IL_SOURCES = [
    {
        "name": "Ethosia Sitemap",
        "kind": "xml_sitemap",
        "url": "https://ethosia.co.il/job-sitemap.xml",
        "url_filter": "/content/",
    },
    {
        "name": "JobMaster Student Tech",
        "kind": "html_links",
        "url": "https://www.jobmaster.co.il/jobs/?jobtype=30&headcatnum=72",
        "href_pattern": r"/jobs/checknum\.asp\?key=\d+",
    },
    {
        "name": "SQLink QA No-Experience",
        "kind": "html_links",
        "url": "https://www.sqlink.com/career/qa-automation/qa-no-experience/",
        "href_pattern": r"/career/[^/]+/[^/]+/\d+",
    },
    {
        "name": "SQLink Cyber Security",
        "kind": "html_links",
        "url": "https://www.sqlink.com/career/cyber-security/",
        "href_pattern": r"/career/[^/]+/[^/]+/\d+",
    },
    {
        "name": "DIGIJOB Israel Gov",
        "kind": "html_links",
        "url": "https://govextra.gov.il/national-digital-agency/jobs/home/",
        "href_pattern": r"/national-digital-agency/jobs/",
    },
    {
        "name": "Jobify360 Student Tech",
        "kind": "html_links",
        "url": "https://www.jobify360.co.il/",
        "href_pattern": r"/job/|/jobs/|/position/",
    },
    {
        "name": "Matrix Careers Software RSS",
        "kind": "rss",
        "url": "https://www.matrix.co.il/jobs/%D7%9E%D7%A9%D7%A8%D7%95%D7%AA/%D7%A4%D7%99%D7%AA%D7%95%D7%97-%D7%AA%D7%95%D7%9B%D7%A0%D7%94/feed/",
    },
    {
        "name": "Matrix Careers",
        "kind": "html_links",
        "url": "https://www.matrix.co.il/jobs/",
        "href_pattern": r"/jobs/(?:%D7%9E%D7%A9%D7%A8%D7%94|משרה)/[^/]+",
    },
    {
        "name": "Ness Tech Careers",
        "kind": "html_links",
        "url": "https://www.ness-tech.co.il/careers/",
        "href_pattern": r"/careers/|/job/",
    },
    {
        "name": "MalamTeam Careers",
        "kind": "html_links",
        "url": "https://www.malamteam.com/careers/",
        "href_pattern": r"/careers/|/job/",
    },
]


def make_il_board_id(source_name: str, url: str) -> str:
    raw = f"il_board|{source_name.lower().strip()}|{url.strip()}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def parse_xml_sitemap(
    raw_xml: bytes,
    source_name: str,
    url_filter: str,
    client: RateLimitedHttpClient | None = None,
    max_numeric_fetches: int = 10,
) -> list[dict[str, Any]]:
    """Parse XML sitemap; gracefully handles trailing slashes and optional numeric-ID title hydration."""
    root = ET.fromstring(raw_xml)
    ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    nodes = root.findall(".//sm:url", ns) or root.findall(".//url")
    out: list[dict[str, Any]] = []
    numeric_fetches = 0

    for node in nodes:
        loc_el = node.find("sm:loc", ns)
        if loc_el is None:
            loc_el = node.find("loc")
        lastmod_el = node.find("sm:lastmod", ns)
        if lastmod_el is None:
            lastmod_el = node.find("lastmod")
        job_url = (loc_el.text or "").strip() if loc_el is not None else ""
        if not job_url or (url_filter and url_filter not in job_url):
            continue

        slug = (
            urllib.parse.unquote(job_url.rstrip("/").split("/")[-1])
            .replace("-", " ")
            .replace("_", " ")
            .strip()
        )
        title_candidate = slug

        if not slug or slug.isdigit():
            if client is not None and numeric_fetches < max_numeric_fetches:
                numeric_fetches += 1
                try:
                    page_html = client.get(job_url, accept="text/html", host_delay=1.0, jitter=0.5).text
                    psoup = BeautifulSoup(page_html, "lxml")
                    h1 = psoup.find("h1") or psoup.find("title")
                    title_candidate = " ".join(h1.get_text(" ", strip=True).split()) if h1 else ""
                except Exception:
                    continue
            else:
                continue

        if not title_candidate or HARD_NON_TECH_RE.search(title_candidate) or is_senior_title(title_candidate):
            continue
        if NON_TECH_NOISE_RE.search(title_candidate) and not TECH_TITLE_RE.search(title_candidate):
            continue
        if not JUNIOR_TITLE_RE.search(title_candidate):
            continue
        if not TECH_TITLE_RE.search(title_candidate):
            continue

        out.append(
            {
                "id": make_il_board_id(source_name, job_url),
                "source": source_name,
                "company": normalize_company_name(source_name),
                "title": title_candidate[:140],
                "location": "Israel",
                "bucket": "IL",
                "url": job_url,
                "updated_at": (lastmod_el.text or "").strip() if lastmod_el is not None else "",
            }
        )
    return out


def parse_rss_feed(raw_xml: bytes, source_name: str) -> list[dict[str, Any]]:
    """Parse RSS XML feeds (e.g. Matrix Software RSS) with stray-ampersand resilience."""
    raw_xml = raw_xml.lstrip()
    try:
        root = ET.fromstring(raw_xml)
    except ET.ParseError:
        fixed = re.sub(
            r"&(?![a-zA-Z0-9#]+;)",
            "&amp;",
            raw_xml.decode("utf-8", errors="ignore"),
        ).lstrip()
        root = ET.fromstring(fixed.encode("utf-8"))

    out: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for item in root.findall(".//item")[:50]:
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub = (item.findtext("pubDate") or "").strip()
        desc = (item.findtext("description") or "").strip()
        if not title or not link or link in seen_urls:
            continue
        if HARD_NON_TECH_RE.search(title) or is_senior_title(title):
            continue
        ok, bucket, _ = is_target_job(title, "Israel", "il_tech", description=desc)
        if not ok:
            continue
        seen_urls.add(link)
        out.append(
            {
                "id": make_il_board_id(source_name, link),
                "source": source_name,
                "company": normalize_company_name(source_name.replace(" Software RSS", "")),
                "title": title[:140],
                "location": "Israel",
                "bucket": bucket,
                "url": link,
                "updated_at": pub,
            }
        )
    return out


def parse_html_job_links(
    html_text: str,
    base_url: str,
    source_name: str,
    href_pattern: str,
) -> list[dict[str, Any]]:
    soup = BeautifulSoup(html_text, "lxml")
    href_re = re.compile(href_pattern, re.IGNORECASE)
    out: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    today_iso = dt.datetime.now(dt.timezone.utc).date().isoformat()

    for a in soup.select("a[href]"):
        href = (a.get("href") or "").strip()
        if not href or not href_re.search(href):
            continue
        full_url = urllib.parse.urljoin(base_url, href)
        if full_url in seen_urls or full_url.rstrip("/") == base_url.rstrip("/"):
            continue
        title = " ".join(a.get_text(" ", strip=True).split())
        if len(title) < 4:
            continue
        if HARD_NON_TECH_RE.search(title):
            continue
        if "jobmaster" in base_url.lower() and not TECH_TITLE_RE.search(title):
            continue
        parent_text = " ".join(a.parent.get_text(" ", strip=True).split())[:400] if a.parent else ""
        is_noexp_page = ("no-experience" in base_url) or ("jobtype=30" in base_url)
        ok, bucket, _ = is_target_job(
            title,
            "Israel",
            "il_tech",
            description=parent_text,
            is_intern_flag=is_noexp_page and bool(TECH_TITLE_RE.search(title)),
        )
        if not ok:
            continue
        seen_urls.add(full_url)
        out.append(
            {
                "id": make_il_board_id(source_name, full_url),
                "source": source_name,
                "company": normalize_company_name(source_name),
                "title": title[:140],
                "location": "Israel",
                "bucket": bucket,
                "url": full_url,
                "updated_at": today_iso,
            }
        )
    return out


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
        print(f"[warn] IL Boards webhook skipped (invalid URL): {exc}", file=sys.stderr)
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
            {"source": "IL Boards Poller v16.1", "jobs": new_jobs},
            headers=headers,
        )
        print(f"[info] IL Boards webhook pushed {len(new_jobs)} new jobs")
    except Exception as exc:
        print(f"[warn] IL Boards webhook push failed: {exc}", file=sys.stderr)


def poll_il_boards(
    state_dir: Path,
    known_filename: str = "il_boards_known.json",
    dry_run: bool = False,
) -> dict[str, Any]:
    if not dry_run:
        state_dir.mkdir(parents=True, exist_ok=True)
    known_path = state_dir / known_filename
    prev_jobs: dict[str, dict[str, Any]] = {}
    if known_path.exists():
        prev_jobs = json.loads(known_path.read_text(encoding="utf-8"))

    client = RateLimitedHttpClient(min_host_interval=1.0)
    now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    curr_jobs: dict[str, dict[str, Any]] = {}

    for src in OPEN_IL_SOURCES:
        name = src["name"]
        url = src["url"]
        kind = src["kind"]
        try:
            if kind == "xml_sitemap":
                raw = client.get(url, accept="application/xml, text/xml, */*", host_delay=1.0, jitter=0.5).content
                rows = parse_xml_sitemap(raw, name, src.get("url_filter", ""), client=client)
            elif kind == "rss":
                raw = client.get(url, accept="application/rss+xml, application/xml, */*", host_delay=1.0, jitter=0.5).content
                rows = parse_rss_feed(raw, name)
            else:
                text = client.get(url, accept="text/html,application/xhtml+xml,*/*", host_delay=1.0, jitter=0.6).text
                rows = parse_html_job_links(text, url, name, src.get("href_pattern", ""))
            for job in rows:
                jid = job["id"]
                job["last_seen_utc"] = now_iso
                job["first_seen_utc"] = prev_jobs.get(jid, {}).get("first_seen_utc", now_iso)
                curr_jobs[jid] = job
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else 0
            if status == 403:
                print(f"[warn] il_board/{name}: HTTP 403/WAF skipped politely", file=sys.stderr)
            else:
                print(f"[warn] il_board/{name}: HTTP {status}", file=sys.stderr)
        except Exception as exc:
            print(f"[warn] il_board/{name}: {exc}", file=sys.stderr)

    if len(curr_jobs) < 3 and len(prev_jobs) >= 20:
        print(
            f"[warn] IL Boards circuit breaker tripped: curr={len(curr_jobs)} < 3 while prev={len(prev_jobs)}.",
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
            f"[dry-run] IL Boards active: {len(curr_jobs)} | New: {len(new_jobs)} | Vanished: {len(vanished_jobs)}"
        )
        for sample in list(curr_jobs.values())[:10]:
            print(f"  - [{sample['source']}] {sample['title'][:75]} | {sample['url'][:70]}")
    else:
        known_path.write_text(json.dumps(curr_jobs, ensure_ascii=False, indent=2), encoding="utf-8")
        (state_dir / "il_boards_new.json").write_text(
            json.dumps(new_jobs, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (state_dir / "il_boards_vanished.json").write_text(
            json.dumps(vanished_jobs, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(
            f"[ok] IL Boards active: {len(curr_jobs)} | New: {len(new_jobs)} | Vanished: {len(vanished_jobs)}"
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
    parser = argparse.ArgumentParser(description="Job Radar v16.1 Open IL Boards Poller")
    base_dir = Path(__file__).resolve().parent
    parser.add_argument(
        "--state",
        default=str(base_dir / "state" / "il_boards_known.json"),
        help="Path to state directory or il_boards_known.json file",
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
        known_name = "il_boards_known.json"
    poll_il_boards(state_dir, known_filename=known_name, dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
