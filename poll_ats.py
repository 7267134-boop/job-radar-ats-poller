#!/usr/bin/env python3
"""
Job Radar v15 — Zero-Cost Deterministic ATS / Telegram / RSS Poller
-------------------------------------------------------------------
Polls ALL 100 live-verified Israeli & Global Remote-First sources across:
  - Greenhouse (47), Ashby (17), Lever (1), Comeet (8), SmartRecruiters (8),
  - Workable (2), Teamtailor (2), Workday CXS (7), Telegram Public (`t.me/s/`, 2),
  - RSS & Public APIs (6: Secret Tel Aviv, WeWorkRemotely x2, Remotive, Jobicy, Arbeitnow).

Filters strictly for Student / Intern / New Grad / Junior / No-Experience (0-2 YOE)
roles in Israel or EMEA/Worldwide Remote, computes deterministic diffs against
`state/known_jobs.json`, and outputs:
  - state/known_jobs.json    (full active snapshot)
  - state/new_jobs.json      (newly discovered roles for Gemini enrichment / Sheets staging)
  - state/vanished_jobs.json (roles that disappeared from ATS -> instant closed/404 signal)

Optional webhook push:
  Set env var JOB_RADAR_WEBHOOK_URL (and optional JOB_RADAR_WEBHOOK_SECRET)
  to push new + vanished job diffs directly to your Cloudflare Worker or Apps Script endpoint.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

USER_AGENT = "JobRadar-v15-Poller/1.1 (+https://github.com/job-radar-poller)"
TIMEOUT = 15

# Positive junior/student/entry-level title signals (EN + HE)
JUNIOR_TITLE_RE = re.compile(
    r"\b("
    r"student|intern|internship|junior|jr\.?|entry[\s-]*level|new[\s-]*grad|"
    r"graduate|trainee|apprentice|associate|campus|early[\s-]*career|"
    r"no[\s-]*experience|tier[\s-]*1|l1|noc|soc[\s-]*tier[\s-]*1|help[\s-]*desk|"
    r"qa[\s-]*manual|manual[\s-]*qa|automation[\s-]*student|data[\s-]*analyst[\s-]*student|"
    r"סטודנט|סטודנטים|ג'וניור|גוניור|ללא ניסיון|בוגר|בוגרים|התמחות|מתמחה|מתחיל"
    r")\b",
    re.IGNORECASE,
)

# Negative senior/executive title exclusions
SENIOR_TITLE_RE = re.compile(
    r"\b("
    r"senior|sr\.?|staff|principal|lead|manager|director|vp|head\s+of|"
    r"architect|chief|cto|ceo|cfo|distinguished|fellow|team\s+lead|"
    r"tech\s+lead|group\s+manager|r&d\s+manager|engineering\s+manager|"
    r"בכיר|ראש צוות|מנהל|דירקטור|סמנכ\"ל"
    r")\b",
    re.IGNORECASE,
)

# Israel location signals
ISRAEL_LOC_RE = re.compile(
    r"(israel|tel\s*aviv|herzliya|haifa|jerusalem|ra'anana|raanana|petah\s*tikva|"
    r"ramat\s*gan|netanya|beer\s*sheva|be'er\s*sheva|rehovot|yokneam|modiin|"
    r"kfar\s*saba|hod\s*hasharon|rishon|holon|ashdod|caesarea|migdal\s*haemek|"
    r"nes\s*ziona|yavne|lod|airport\s*city|bnei\s*brak|givatayim|tlv|il\b|"
    r"ישראל|תל אביב|הרצליה|חיפה|ירושלים|רעננה|פתח תקווה|רמת גן|נתניה|באר שבע|רחובות|יקנעם)",
    re.IGNORECASE,
)

# Global / EMEA Remote signals (strictly excluding US-only / Americas-only)
REMOTE_EMEA_RE = re.compile(
    r"(remote|worldwide|anywhere|global|emea|europe|eu\b)", re.IGNORECASE
)
US_ONLY_RE = re.compile(
    r"(us\s*only|united\s*states\s*only|remote\s*-\s*us\b|remote,\s*us\b|"
    r"north\s*america\s*only|americas\s*only|canada\s*only|uk\s*only)",
    re.IGNORECASE,
)


def http_get(url: str, accept: str = "application/json") -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": accept,
        },
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return resp.read()


def http_post_json(url: str, payload: dict[str, Any], headers: dict[str, str] | None = None) -> bytes:
    data = json.dumps(payload).encode("utf-8")
    req_headers = {
        "User-Agent": USER_AGENT,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return resp.read()


def is_target_job(title: str, location: str, tier: str) -> tuple[bool, str]:
    """Return (matches, bucket) where bucket is 'IL' or 'INTL_REMOTE'."""
    if not title:
        return False, ""
    title_check = re.sub(r"אגף\s+בכיר", "אגף", title)
    title_check = re.sub(
        r"\b(?:junior|jr\.?|associate|entry[\s-]*level|graduate|new\s+grad|student|intern)\s+(?:technical\s+)?product\s+manager\b",
        "junior product role",
        title_check,
        flags=re.IGNORECASE,
    )
    title_check = re.sub(
        r"\b(?:junior|jr\.?|associate|entry[\s-]*level|graduate|new\s+grad|student|intern)\s+(?:cloud\s+|technical\s+)?solutions?\s+architect\b",
        "junior solutions role",
        title_check,
        flags=re.IGNORECASE,
    )
    if re.search(r"\b(junior|jr\.?|graduate|new\s+grad|entry[\s-]*level|intern|student|early[\s-]*career)\b", title, re.IGNORECASE):
        title_check = re.sub(
            r"\b(?:early[\s-]*career|entry[\s-]*level|graduate|new\s+grad|junior|jr\.?|intern|student)\s*(?:/|to|[-–—]|,)\s*(?:(?:junior|jr\.?|mid[\s-]*level|mid|senior|sr\.?)\s*(?:/|to|[-–—]|,)\s*)*(?:mid[\s-]*level|mid|senior|sr\.?)\b",
            "entry-band",
            title_check,
            flags=re.IGNORECASE,
        )
    if SENIOR_TITLE_RE.search(title_check):
        return False, ""
    if not JUNIOR_TITLE_RE.search(title):
        return False, ""

    loc = location or ""
    if ISRAEL_LOC_RE.search(loc):
        return True, "IL"

    # For Israeli companies where location may be blank or HQ-implied
    if tier.startswith("il_") and (not loc.strip() or loc.strip().lower() in {"hybrid", "on-site", "remote"}):
        return True, "IL"

    # International Remote (No IL Office) check
    if REMOTE_EMEA_RE.search(loc) and not US_ONLY_RE.search(loc):
        return True, "INTL_REMOTE"

    return False, ""


def make_job_id(source: str, company: str, external_id: str, url: str) -> str:
    raw = f"{source}|{company.lower().strip()}|{external_id or url}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def poll_greenhouse(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results = []
    for entry in entries:
        token = entry["token"]
        company = entry["company"]
        tier = entry.get("tier", "il_tech")
        url = f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs"
        try:
            data = json.loads(http_get(url))
            for job in data.get("jobs", []):
                title = job.get("title", "")
                loc = (job.get("location") or {}).get("name", "")
                ok, bucket = is_target_job(title, loc, tier)
                if not ok:
                    continue
                job_url = job.get("absolute_url", "")
                ext_id = str(job.get("id", ""))
                results.append({
                    "id": make_job_id("greenhouse", company, ext_id, job_url),
                    "source": "greenhouse",
                    "company": company,
                    "title": title,
                    "location": loc,
                    "bucket": bucket,
                    "url": job_url,
                    "updated_at": job.get("updated_at", ""),
                })
        except Exception as exc:
            print(f"[warn] greenhouse/{token}: {exc}", file=sys.stderr)
    return results


def poll_ashby(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results = []
    for entry in entries:
        token = entry["token"]
        company = entry["company"]
        tier = entry.get("tier", "il_tech")
        url = f"https://api.ashbyhq.com/posting-api/job-board/{token}"
        try:
            data = json.loads(http_get(url))
            for job in data.get("jobs", []):
                title = job.get("title", "")
                loc = job.get("location", "") or ""
                if job.get("isRemote") and "remote" not in loc.lower():
                    loc = f"{loc} (Remote)".strip()
                ok, bucket = is_target_job(title, loc, tier)
                if not ok:
                    continue
                job_url = job.get("jobUrl") or job.get("applyUrl") or ""
                ext_id = str(job.get("id", ""))
                results.append({
                    "id": make_job_id("ashby", company, ext_id, job_url),
                    "source": "ashby",
                    "company": company,
                    "title": title,
                    "location": loc,
                    "bucket": bucket,
                    "url": job_url,
                    "updated_at": job.get("publishedAt", ""),
                })
        except Exception as exc:
            print(f"[warn] ashby/{token}: {exc}", file=sys.stderr)
    return results


def poll_lever(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results = []
    for entry in entries:
        token = entry["token"]
        company = entry["company"]
        tier = entry.get("tier", "il_tech")
        url = f"https://api.lever.co/v0/postings/{token}?mode=json"
        try:
            data = json.loads(http_get(url))
            for job in data if isinstance(data, list) else []:
                title = job.get("text", "")
                loc = (job.get("categories") or {}).get("location", "")
                ok, bucket = is_target_job(title, loc, tier)
                if not ok:
                    continue
                job_url = job.get("hostedUrl", "")
                ext_id = str(job.get("id", ""))
                results.append({
                    "id": make_job_id("lever", company, ext_id, job_url),
                    "source": "lever",
                    "company": company,
                    "title": title,
                    "location": loc,
                    "bucket": bucket,
                    "url": job_url,
                    "updated_at": str(job.get("createdAt", "")),
                })
        except Exception as exc:
            print(f"[warn] lever/{token}: {exc}", file=sys.stderr)
    return results


def poll_comeet(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results = []
    for entry in entries:
        uid = entry["company_uid"]
        company = entry["company"]
        tier = entry.get("tier", "il_startup")
        url = f"https://www.comeet.co/careers-api/2.0/company/{uid}/positions?token={entry['token']}"
        try:
            data = json.loads(http_get(url))
            for job in data if isinstance(data, list) else []:
                title = job.get("name", "")
                loc_obj = job.get("location") or {}
                loc = loc_obj.get("name") or f"{loc_obj.get('city', '')}, {loc_obj.get('country', '')}".strip(", ")
                ok, bucket = is_target_job(title, loc, tier)
                if not ok:
                    continue
                job_url = job.get("url_comeet_hosted_page") or job.get("url_active_page") or ""
                ext_id = str(job.get("uid", ""))
                results.append({
                    "id": make_job_id("comeet", company, ext_id, job_url),
                    "source": "comeet",
                    "company": company,
                    "title": title,
                    "location": loc,
                    "bucket": bucket,
                    "url": job_url,
                    "updated_at": job.get("time_updated", ""),
                })
        except Exception as exc:
            print(f"[warn] comeet/{uid}: {exc}", file=sys.stderr)
    return results


def poll_smartrecruiters(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results = []
    for entry in entries:
        token = entry["token"]
        company = entry["company"]
        tier = entry.get("tier", "il_public")
        url = f"https://api.smartrecruiters.com/v1/companies/{token}/postings?limit=100"
        try:
            data = json.loads(http_get(url))
            for job in data.get("content", []):
                title = job.get("name", "")
                loc_obj = job.get("location") or {}
                loc = f"{loc_obj.get('city', '')}, {loc_obj.get('country', '')}".strip(", ")
                ok, bucket = is_target_job(title, loc, tier)
                if not ok:
                    continue
                ext_id = str(job.get("id", ""))
                job_url = f"https://jobs.smartrecruiters.com/{token}/{ext_id}"
                results.append({
                    "id": make_job_id("smartrecruiters", company, ext_id, job_url),
                    "source": "smartrecruiters",
                    "company": company,
                    "title": title,
                    "location": loc,
                    "bucket": bucket,
                    "url": job_url,
                    "updated_at": job.get("releasedDate", ""),
                })
        except Exception as exc:
            print(f"[warn] smartrecruiters/{token}: {exc}", file=sys.stderr)
    return results


def poll_workable(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results = []
    for entry in entries:
        token = entry["token"]
        company = entry["company"]
        tier = entry.get("tier", "il_startup")
        url = f"https://apply.workable.com/api/v3/accounts/{token}/jobs"
        try:
            data = json.loads(http_post_json(url, {"query": "", "location": [], "department": [], "worktype": [], "remote": []}))
            for job in data.get("results", []):
                title = job.get("title", "")
                loc_obj = job.get("location") or {}
                loc = f"{loc_obj.get('city', '')}, {loc_obj.get('country', '')}".strip(", ")
                if job.get("remote") and "remote" not in loc.lower():
                    loc = f"{loc} (Remote)".strip()
                ok, bucket = is_target_job(title, loc, tier)
                if not ok:
                    continue
                shortcode = str(job.get("shortcode") or job.get("id") or "")
                job_url = f"https://apply.workable.com/{token}/j/{shortcode}/" if shortcode else f"https://apply.workable.com/{token}/"
                results.append({
                    "id": make_job_id("workable", company, shortcode, job_url),
                    "source": "workable",
                    "company": company,
                    "title": title,
                    "location": loc,
                    "bucket": bucket,
                    "url": job_url,
                    "updated_at": job.get("published", ""),
                })
        except Exception as exc:
            print(f"[warn] workable/{token}: {exc}", file=sys.stderr)
    return results


def poll_teamtailor(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results = []
    for entry in entries:
        token = entry["token"]
        company = entry["company"]
        tier = entry.get("tier", "global_remote")
        url = f"https://{token}.teamtailor.com/jobs.rss"
        try:
            raw = http_get(url, accept="application/rss+xml, application/xml, */*")
            root = ET.fromstring(raw)
            for item in root.findall(".//item")[:50]:
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                pub = (item.findtext("pubDate") or "").strip()
                desc = (item.findtext("description") or "").strip()
                loc = "Remote" if "remote" in f"{title} {desc}".lower() else ("Israel" if "israel" in f"{title} {desc}".lower() else "")
                ok, bucket = is_target_job(title, loc, tier)
                if not ok:
                    continue
                results.append({
                    "id": make_job_id("teamtailor", company, link, link),
                    "source": "teamtailor",
                    "company": company,
                    "title": title,
                    "location": loc or "Remote",
                    "bucket": bucket,
                    "url": link,
                    "updated_at": pub,
                })
        except Exception as exc:
            print(f"[warn] teamtailor/{token}: {exc}", file=sys.stderr)
    return results


def poll_workday(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results = []
    for entry in entries:
        company = entry["company"]
        url = f"https://{entry['host']}/wday/cxs/{entry['tenant']}/{entry['site']}/jobs"
        payload = {
            "appliedFacets": {},
            "limit": 20,
            "offset": 0,
            "searchText": entry.get("search", "Israel"),
        }
        try:
            data = json.loads(http_post_json(url, payload))
            for job in data.get("jobPostings", []):
                title = job.get("title", "")
                loc = job.get("locationsText", "") or "Israel"
                ok, bucket = is_target_job(title, loc, "il_global")
                if not ok:
                    continue
                ext_path = job.get("externalPath", "")
                job_url = f"https://{entry['host']}/en-US/{entry['site']}{ext_path}"
                results.append({
                    "id": make_job_id("workday", company, ext_path, job_url),
                    "source": "workday",
                    "company": company,
                    "title": title,
                    "location": loc,
                    "bucket": bucket,
                    "url": job_url,
                    "updated_at": job.get("postedOn", ""),
                })
        except Exception as exc:
            print(f"[warn] workday/{company}: {exc}", file=sys.stderr)
    return results


def poll_telegram_public(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Parse public Telegram web preview pages (`https://t.me/s/<channel>`) without API keys."""
    results = []
    msg_block_re = re.compile(
        r'data-post="(?P<post>[^"]+)"[\s\S]*?<div class="tgme_widget_message_text[^"]*"[^>]*>(?P<text>[\s\S]*?)</div>',
        re.IGNORECASE,
    )
    href_re = re.compile(r'href="(https?://[^"]+)"', re.IGNORECASE)
    tag_re = re.compile(r"<[^>]+>")

    for entry in entries:
        channel = entry["channel"]
        name = entry.get("name", channel)
        url = f"https://t.me/s/{channel}"
        try:
            body = http_get(url, accept="text/html").decode("utf-8", errors="ignore")
            for match in msg_block_re.finditer(body):
                post_id = match.group("post")
                raw_html = match.group("text")
                clean_text = html.unescape(tag_re.sub(" ", raw_html))
                clean_text = re.sub(r"\s+", " ", clean_text).strip()
                first_line = clean_text[:120]
                ok, bucket = is_target_job(first_line, "Israel", "il_tech")
                if not ok:
                    continue
                links = [u for u in href_re.findall(raw_html) if "t.me/" not in u]
                job_url = links[0] if links else f"https://t.me/{post_id}"
                results.append({
                    "id": make_job_id("telegram", channel, post_id, job_url),
                    "source": "telegram_public",
                    "company": name,
                    "title": first_line,
                    "location": "Israel",
                    "bucket": bucket,
                    "url": job_url,
                    "updated_at": dt.datetime.now(dt.timezone.utc).date().isoformat(),
                })
        except Exception as exc:
            print(f"[warn] telegram/{channel}: {exc}", file=sys.stderr)
    return results


def poll_rss_and_apis(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results = []
    for entry in entries:
        name = entry["name"]
        url = entry["url"]
        kind = entry["type"]
        try:
            raw = http_get(url, accept="*/*")
            if kind == "rss":
                root = ET.fromstring(raw)
                for item in root.findall(".//item")[:40]:
                    title = (item.findtext("title") or "").strip()
                    link = (item.findtext("link") or "").strip()
                    pub = (item.findtext("pubDate") or "").strip()
                    tier = "il_tech" if "secrettelaviv" in url else "global_remote"
                    loc = "Israel" if tier == "il_tech" else "Remote"
                    ok, bucket = is_target_job(title, loc, tier)
                    if not ok:
                        continue
                    results.append({
                        "id": make_job_id("rss", name, link, link),
                        "source": "rss",
                        "company": name,
                        "title": title,
                        "location": loc,
                        "bucket": bucket,
                        "url": link,
                        "updated_at": pub,
                    })
            elif kind == "remotive_json":
                for job in json.loads(raw).get("jobs", []):
                    title = job.get("title", "")
                    loc = job.get("candidate_required_location", "") or "Remote"
                    ok, bucket = is_target_job(title, loc, "global_remote")
                    if not ok:
                        continue
                    job_url = job.get("url", "")
                    results.append({
                        "id": make_job_id("remotive", job.get("company_name", name), str(job.get("id", "")), job_url),
                        "source": "remotive",
                        "company": job.get("company_name", name),
                        "title": title,
                        "location": loc,
                        "bucket": bucket,
                        "url": job_url,
                        "updated_at": job.get("publication_date", ""),
                    })
            elif kind == "jobicy_json":
                for job in json.loads(raw).get("jobs", []):
                    title = job.get("jobTitle", "")
                    loc = job.get("jobGeo", "") or "EMEA Remote"
                    ok, bucket = is_target_job(title, loc, "global_remote")
                    if not ok:
                        continue
                    job_url = job.get("url", "")
                    results.append({
                        "id": make_job_id("jobicy", job.get("companyName", name), str(job.get("id", "")), job_url),
                        "source": "jobicy",
                        "company": job.get("companyName", name),
                        "title": title,
                        "location": loc,
                        "bucket": bucket,
                        "url": job_url,
                        "updated_at": job.get("pubDate", ""),
                    })
            elif kind == "arbeitnow_json":
                for job in json.loads(raw).get("data", []):
                    title = job.get("title", "")
                    loc = job.get("location", "") or ""
                    if job.get("remote") and "remote" not in loc.lower():
                        loc = f"{loc} (Remote)".strip()
                    ok, bucket = is_target_job(title, loc, "global_remote")
                    if not ok:
                        continue
                    job_url = job.get("url", "")
                    slug = str(job.get("slug", ""))
                    results.append({
                        "id": make_job_id("arbeitnow", job.get("company_name", name), slug, job_url),
                        "source": "arbeitnow",
                        "company": job.get("company_name", name),
                        "title": title,
                        "location": loc,
                        "bucket": bucket,
                        "url": job_url,
                        "updated_at": str(job.get("created_at", "")),
                    })
        except Exception as exc:
            print(f"[warn] feed/{name}: {exc}", file=sys.stderr)
    return results


def push_webhook(payload: dict[str, Any]) -> None:
    webhook_url = os.environ.get("JOB_RADAR_WEBHOOK_URL", "").strip()
    if not webhook_url:
        return
    headers = {}
    secret = os.environ.get("JOB_RADAR_WEBHOOK_SECRET", "").strip()
    if secret:
        headers["Authorization"] = f"Bearer {secret}"
    try:
        http_post_json(webhook_url, payload, headers=headers)
        print(f"[info] Pushed diff to webhook: {len(payload['new_jobs'])} new, {len(payload['vanished_jobs'])} vanished")
    except Exception as exc:
        print(f"[warn] Webhook push failed: {exc}", file=sys.stderr)


def main() -> int:
    base_dir = Path(__file__).resolve().parent
    registry = json.loads((base_dir / "ats_registry.json").read_text(encoding="utf-8"))
    state_dir = base_dir / "state"
    state_dir.mkdir(exist_ok=True)
    known_path = state_dir / "known_jobs.json"

    prev_jobs: dict[str, dict[str, Any]] = {}
    if known_path.exists():
        prev_jobs = json.loads(known_path.read_text(encoding="utf-8"))

    all_found: list[dict[str, Any]] = []
    all_found.extend(poll_greenhouse(registry.get("greenhouse", [])))
    all_found.extend(poll_ashby(registry.get("ashby", [])))
    all_found.extend(poll_lever(registry.get("lever", [])))
    all_found.extend(poll_comeet(registry.get("comeet", [])))
    all_found.extend(poll_smartrecruiters(registry.get("smartrecruiters", [])))
    all_found.extend(poll_workable(registry.get("workable", [])))
    all_found.extend(poll_teamtailor(registry.get("teamtailor", [])))
    all_found.extend(poll_workday(registry.get("workday_cxs", [])))
    all_found.extend(poll_telegram_public(registry.get("telegram_public", [])))
    all_found.extend(poll_rss_and_apis(registry.get("rss_and_public_apis", [])))

    now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    curr_jobs: dict[str, dict[str, Any]] = {}
    for job in all_found:
        jid = job["id"]
        job["last_seen_utc"] = now_iso
        job["first_seen_utc"] = prev_jobs.get(jid, {}).get("first_seen_utc", now_iso)
        curr_jobs[jid] = job

    new_jobs = [job for jid, job in curr_jobs.items() if jid not in prev_jobs]
    vanished_jobs = [job for jid, job in prev_jobs.items() if jid not in curr_jobs]

    known_path.write_text(json.dumps(curr_jobs, ensure_ascii=False, indent=2), encoding="utf-8")
    (state_dir / "new_jobs.json").write_text(json.dumps(new_jobs, ensure_ascii=False, indent=2), encoding="utf-8")
    (state_dir / "vanished_jobs.json").write_text(json.dumps(vanished_jobs, ensure_ascii=False, indent=2), encoding="utf-8")

    summary = {
        "run_utc": now_iso,
        "total_active": len(curr_jobs),
        "new_count": len(new_jobs),
        "vanished_count": len(vanished_jobs),
        "new_jobs": new_jobs,
        "vanished_jobs": vanished_jobs,
    }
    print(f"[ok] Active junior/student jobs: {len(curr_jobs)} | New: {len(new_jobs)} | Vanished: {len(vanished_jobs)}")
    if new_jobs or vanished_jobs:
        push_webhook(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
