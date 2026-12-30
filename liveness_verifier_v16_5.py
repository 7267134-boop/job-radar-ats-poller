#!/usr/bin/env python3
"""
Job Radar v16.5.0 — Production Two-Strike Full-Catalog Liveness & Soft-404 Verifier
-----------------------------------------------------------------------------------
Reads live jobs from `/api/jobs/public`, slices deterministically across 5 shards,
verifies every non-RED host using official APIs (Greenhouse, Ashby, Lever US+EU,
Amazon search.json, Workday CXS) or Playwright Chromium (with context recycling),
and POSTs shard verdicts + per-host telemetry to `POST /api/poller/liveness-report`.

Safety guarantees:
  - NEVER deletes on first failure (Two-Strike Rule enforced server-side in D1).
  - NEVER treats BLOCKED_WAF / ERROR_NETWORK / SUSPECT_NO_APPLY as dead.
  - NEVER touches misrotech.com.
  - Skips known cloud-blocked RED hosts cleanly and logs them for Gemini fallback.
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
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import aiohttp
from bs4 import BeautifulSoup

try:
    from playwright.async_api import async_playwright
except ImportError:
    async_playwright = None


DEFAULT_API_URL = "https://job-radar-api.7267134.workers.dev/api/jobs/public"
DEFAULT_REPORT_URL = "https://job-radar-api.7267134.workers.dev/api/poller/liveness-report"


def load_json(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def resolve_engine(url: str, routing: Dict[str, str]) -> str:
    host = urlparse(url).netloc.lower()
    if host == "misrotech.com" or host.endswith(".misrotech.com"):
        return "skip_forbidden"
    if host in routing:
        return routing[host]
    if "myworkdayjobs.com" in host:
        return "playwright_dom"
    if "greenhouse.io" in host:
        return "api_greenhouse"
    if "ashbyhq.com" in host:
        return "api_ashby"
    if "lever.co" in host:
        return "api_lever"
    if "linkedin.com" in host:
        return "linkedin_guest"
    return "playwright_dom"


def is_in_gemini_sheet(job: Dict[str, Any]) -> bool:
    sources = job.get("sources") or []
    ps = str(job.get("primary_source") or "").lower()
    return any("gemini" in str(s).lower() or "sheet" in str(s).lower() for s in sources) or "gemini" in ps


def strip_html_to_text(html_str: str) -> str:
    soup = BeautifulSoup(html_str or "", "lxml")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    return soup.get_text(" ", strip=True)


def detect_silent_redirect(orig_url: str, final_url: str, cfg: Dict[str, Any]) -> Optional[str]:
    if not final_url:
        return None
    op = urlparse(orig_url)
    fp = urlparse(final_url)
    orig_path = op.path.rstrip("/")
    final_path = fp.path.lower()
    generic_paths = set(cfg.get("generic_redirect_paths", []))
    generic_prefixes = tuple(cfg.get("generic_redirect_prefixes", []))

    if orig_path and orig_path not in generic_paths and fp.path in generic_paths:
        return f"Redirected from '{orig_path}' to generic '{fp.path}'"
    if orig_path and any(final_path.startswith(pref) for pref in generic_prefixes) and not orig_path.lower().startswith(generic_prefixes):
        return f"Redirected from job page '{orig_path}' to category/search '{fp.path}'"
    if "comeet.com" in op.netloc.lower():
        o_parts = [p for p in op.path.split("/") if p]
        f_parts = [p for p in fp.path.split("/") if p]
        if len(o_parts) >= 4 and len(f_parts) <= 3:
            return f"Comeet position dropped to company lobby ('{fp.path}')"
    m_orig = re.search(r"/job/(\d+)", op.path)
    m_final = re.search(r"/job/(\d+)", fp.path)
    if m_orig and m_final and m_orig.group(1) != m_final.group(1):
        return f"Job ID replaced on redirect ({m_orig.group(1)} -> {m_final.group(1)})"
    return None


def classify_rendered_page(
    job: Dict[str, Any],
    http_status: Optional[int],
    final_url: str,
    rendered_text: str,
    cfg: Dict[str, Any],
) -> Tuple[str, str, str]:
    orig_url = job.get("url") or ""
    raw_text = rendered_text or ""
    low_text = raw_text.lower()

    if http_status in (404, 410):
        return "DEAD_404", "HIGH", f"HTTP {http_status}"
    if http_status in (401, 403, 429, 247, 491, 999, 503):
        return "BLOCKED_WAF", "HIGH", f"HTTP {http_status}"
    if final_url and ("/authwall" in final_url.lower() or "linkedin.com/login" in final_url.lower() or "linkedin.com/uas/login" in final_url.lower()):
        return "BLOCKED_WAF", "HIGH", f"Authwall redirect: {final_url}"

    authwall_phrases = {"authwall", "sign in to view more jobs", "join linkedin"}
    for phrase in cfg.get("waf_block_phrases", []):
        if phrase.lower() in authwall_phrases:
            continue
        if phrase.lower() in low_text and len(low_text) < 4000:
            return "BLOCKED_WAF", "HIGH", f"WAF/Block phrase: '{phrase}'"

    for phrase in cfg.get("closed_phrases_he", []):
        if phrase in raw_text:
            return "DEAD_SOFT_404", "HIGH", f"Explicit Hebrew closure: '{phrase}'"
    for phrase in cfg.get("closed_phrases_en", []):
        if phrase.lower() in low_text:
            return "DEAD_SOFT_404", "HIGH", f"Explicit English closure: '{phrase}'"

    has_apply = any(sig.lower() in low_text for sig in cfg.get("active_apply_signals", []))
    for phrase in cfg.get("waf_block_phrases", []):
        if phrase.lower() in authwall_phrases and phrase.lower() in low_text and not has_apply and len(low_text) < 4000:
            return "BLOCKED_WAF", "HIGH", f"Authwall phrase: '{phrase}'"

    redir_reason = detect_silent_redirect(orig_url, final_url, cfg)
    if redir_reason:
        # High-confidence deterministic closure redirects: Drushim, Comeet lobby drop, or numeric job ID swap.
        # Generic homepage/search redirects on other hosts are downgraded to SUSPECT_NO_APPLY to avoid WAF/geo-redirect FPs.
        host_low = urlparse(orig_url).netloc.lower()
        is_deterministic = (
            "drushim.co.il" in host_low
            or "comeet.com" in host_low
            or "Job ID replaced" in redir_reason
        )
        if is_deterministic:
            return "DEAD_REDIRECT", "HIGH", redir_reason
        return "SUSPECT_NO_APPLY", "MEDIUM", f"Generic redirect (possible geo/WAF): {redir_reason}"

    title = (job.get("title") or "").strip()
    title_tokens = [t.lower() for t in re.split(r"[\s/\-()|,]+", title) if len(t) >= 3]
    matched_tokens = [t for t in title_tokens if t in low_text]
    title_match_ratio = (len(matched_tokens) / len(title_tokens)) if title_tokens else 0.0

    if has_apply and (title_match_ratio >= 0.3 or not title_tokens):
        return "LIVE", "HIGH", f"Apply CTA + title match ({len(matched_tokens)}/{len(title_tokens)})"
    if has_apply and len(raw_text.strip()) >= 20:
        return "LIVE", "MEDIUM", f"Apply CTA present (title match {len(matched_tokens)}/{len(title_tokens)})"
    if len(raw_text.strip()) < 120:
        return "SUSPECT_NO_APPLY", "MEDIUM", f"Very short rendered text ({len(raw_text.strip())} chars)"
    if title_match_ratio >= 0.5:
        return "LIVE", "MEDIUM", f"Title tokens present ({len(matched_tokens)}/{len(title_tokens)})"
    return "SUSPECT_NO_APPLY", "LOW", f"No Apply CTA and low title match ({len(matched_tokens)}/{len(title_tokens)})"


async def verify_via_greenhouse(session: aiohttp.ClientSession, url: str) -> Tuple[Optional[int], str, str]:
    parsed = urlparse(url)
    parts = [p for p in parsed.path.split("/") if p]
    m_jid = re.search(r"gh_jid=(\d+)", parsed.query)
    if len(parts) >= 3 and parts[1] == "jobs":
        board, jid = parts[0], parts[2]
    elif parts and m_jid:
        board, jid = parts[0], m_jid.group(1)
    else:
        return None, url, ""
    api_url = f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{jid}"
    async with session.get(api_url, timeout=aiohttp.ClientTimeout(total=15)) as resp:
        text = await resp.text()
        if resp.status == 200:
            return 200, str(resp.url), f"apply now {text[:2500]}"
        if resp.status == 404 and ".eu." in parsed.netloc.lower():
            return None, url, ""
        return resp.status, str(resp.url), text[:1000]


async def verify_via_ashby(session: aiohttp.ClientSession, url: str) -> Tuple[Optional[int], str, str]:
    parsed = urlparse(url)
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) < 2:
        return None, url, ""
    org, job_id = parts[0], parts[1]
    api_url = f"https://api.ashbyhq.com/posting-api/job-board/{org}"
    async with session.get(api_url, timeout=aiohttp.ClientTimeout(total=15)) as resp:
        if resp.status != 200:
            return resp.status, str(resp.url), ""
        data = await resp.json()
        for j in data.get("jobs", []):
            if str(j.get("id")) == job_id or job_id in str(j.get("jobUrl", "")):
                return 200, url, f"apply now {j.get('title', '')} {j.get('location', '')}"
        return 404, url, "Job ID not found in active Ashby posting API"


async def verify_via_lever(session: aiohttp.ClientSession, url: str) -> Tuple[Optional[int], str, str]:
    parsed = urlparse(url)
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) < 2:
        return None, url, ""
    org, job_id = parts[0], parts[1]
    api_host = "api.eu.lever.co" if ".eu." in parsed.netloc.lower() else "api.lever.co"
    api_url = f"https://{api_host}/v0/postings/{org}/{job_id}?mode=json"
    async with session.get(api_url, timeout=aiohttp.ClientTimeout(total=15)) as resp:
        text = await resp.text()
        if resp.status == 200:
            return 200, api_url, f"apply now {text[:2500]}"
        return resp.status, api_url, text[:1000]


async def verify_via_amazon(session: aiohttp.ClientSession, url: str) -> Tuple[Optional[int], str, str]:
    m = re.search(r"/jobs/(\d+)", url)
    if not m:
        return None, url, ""
    jid = m.group(1)
    api_url = f"https://www.amazon.jobs/en/search.json?base_query={jid}"
    async with session.get(api_url, headers={"Accept": "application/json"}, timeout=aiohttp.ClientTimeout(total=15)) as resp:
        if resp.status != 200:
            return resp.status, api_url, ""
        data = await resp.json()
        for j in data.get("jobs", []):
            if str(j.get("id_icims", "")) == jid or f"/{jid}" in str(j.get("job_path", "")):
                return 200, api_url, f"apply now {j.get('title', '')} {j.get('normalized_location', '')}"
        return 404, api_url, f"Amazon search.json returned 0 active hits for job_id={jid}"


async def verify_via_linkedin_guest(session: aiohttp.ClientSession, url: str) -> Tuple[Optional[int], str, str]:
    m = re.search(r"/view/(?:[^/]*-)?(\d+)", url) or re.search(r"currentJobId=(\d+)", url)
    if not m:
        return None, url, ""
    jid = m.group(1)
    guest_url = f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{jid}"
    async with session.get(guest_url, timeout=aiohttp.ClientTimeout(total=20)) as resp:
        raw_html = await resp.text()
        clean_text = strip_html_to_text(raw_html)
        if "closed-job" in raw_html.lower() and "no longer accepting applications" not in clean_text.lower():
            clean_text = f"No longer accepting applications {clean_text}"
        return resp.status, guest_url, clean_text


async def verify_via_playwright(page, url: str) -> Tuple[Optional[int], str, str]:
    resp = await page.goto(url, wait_until="domcontentloaded", timeout=28000)
    status = resp.status if resp else None
    try:
        await page.wait_for_load_state("networkidle", timeout=7000)
    except Exception:
        await asyncio.sleep(2.0)
    final_url = page.url
    try:
        # Prefer primary job container (<main>, <article>, [role=main]) excluding sidebars/footers/navs
        # so "Similar Jobs" or footer disclaimers never trigger false Soft-404s.
        text = await page.evaluate("""() => {
            const primary = document.querySelector('main, article, [role="main"], .job-description, #job-details');
            if (primary) {
                const clone = primary.cloneNode(true);
                clone.querySelectorAll('aside, footer, nav, script, style').forEach(el => el.remove());
                const t = (clone.innerText || '').trim();
                if (t.length >= 120) return t;
            }
            if (!document.body) return '';
            const clone = document.body.cloneNode(true);
            clone.querySelectorAll('aside, footer, nav, script, style').forEach(el => el.remove());
            const cleaned = (clone.innerText || '').trim();
            return cleaned.length >= 80 ? cleaned : (document.body.innerText || '');
        }""")
    except Exception:
        text = ""
    return status, final_url, text or ""


async def run_shard(args: argparse.Namespace) -> None:
    cfg = load_json(Path(args.config))
    headers = {"User-Agent": cfg.get("user_agent", "Mozilla/5.0"), "Accept-Language": "he-IL,he;q=0.9,en-US;q=0.8"}
    delays = cfg.get("slow_lane_delay_sec", {})

    async with aiohttp.ClientSession(headers=headers) as session:
        async with session.get(args.api_url, timeout=aiohttp.ClientTimeout(total=30)) as r:
            r.raise_for_status()
            data = await r.json()
            jobs = data if isinstance(data, list) else data.get("jobs", data.get("data", []))
        egress_asn, egress_region = "unknown", "unknown"
        try:
            async with session.get("https://ipinfo.io/json", timeout=aiohttp.ClientTimeout(total=8)) as ir:
                if ir.status == 200:
                    id_j = await ir.json()
                    egress_asn = str(id_j.get("org", "unknown"))
                    egress_region = f"{id_j.get('country', '?')}/{id_j.get('region', '?')}"
        except Exception:
            pass

    jobs = sorted(jobs, key=lambda j: str(j.get("id") or j.get("url") or ""))
    shard_jobs = [j for idx, j in enumerate(jobs) if idx % args.shard_total == args.shard_index]
    if args.max_jobs > 0:
        shard_jobs = shard_jobs[: args.max_jobs]
    print(f"[Liveness Shard {args.shard_index}/{args.shard_total}] Catalog={len(jobs)} | Assigned={len(shard_jobs)}")

    results: List[Dict[str, Any]] = []
    host_counts: Dict[str, Counter] = defaultdict(Counter)

    pw_ctx = None
    browser = None
    context = None
    page = None
    pw_pages_used = 0

    async def ensure_fresh_page():
        nonlocal context, page, pw_pages_used
        if browser is None:
            return None
        if page is None or pw_pages_used >= 30:
            if context is not None:
                await context.close()
            context = await browser.new_context(
                user_agent=cfg.get("user_agent"),
                locale="he-IL",
                timezone_id="Asia/Jerusalem",
                viewport={"width": 1366, "height": 900},
            )
            page = await context.new_page()
            pw_pages_used = 0
        pw_pages_used += 1
        return page

    if async_playwright is not None:
        pw_ctx = await async_playwright().start()
        browser = await pw_ctx.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])

    try:
        async with aiohttp.ClientSession(headers=headers) as session:
            for i, job in enumerate(shard_jobs, 1):
                url = job.get("url") or ""
                host = urlparse(url).netloc.lower()
                engine = resolve_engine(url, cfg.get("host_routing", {}))
                if engine in ("skip_forbidden", "skip_red_gemini"):
                    verdict = "BLOCKED_WAF" if engine == "skip_red_gemini" else "SKIPPED_FORBIDDEN"
                    host_counts[host][verdict] += 1
                    continue

                t0 = time.monotonic()
                http_status: Optional[int] = None
                final_url = url
                body = ""
                try:
                    if engine == "api_greenhouse":
                        http_status, final_url, body = await verify_via_greenhouse(session, url)
                    elif engine == "api_ashby":
                        http_status, final_url, body = await verify_via_ashby(session, url)
                    elif engine == "api_lever":
                        http_status, final_url, body = await verify_via_lever(session, url)
                    elif engine == "api_amazon":
                        http_status, final_url, body = await verify_via_amazon(session, url)
                    elif engine == "linkedin_guest":
                        http_status, final_url, body = await verify_via_linkedin_guest(session, url)

                    if http_status is None:
                        active_page = await ensure_fresh_page()
                        if active_page is not None:
                            http_status, final_url, body = await verify_via_playwright(active_page, url)
                        else:
                            async with session.get(url, timeout=aiohttp.ClientTimeout(total=20), allow_redirects=True) as resp:
                                http_status = resp.status
                                final_url = str(resp.url)
                                body = strip_html_to_text(await resp.text(errors="ignore"))

                    verdict, conf, quote = classify_rendered_page(job, http_status, final_url, body, cfg)
                except Exception as exc:
                    verdict, conf, quote = "ERROR_NETWORK", "LOW", f"{type(exc).__name__}: {str(exc)[:180]}"

                elapsed_ms = int((time.monotonic() - t0) * 1000)
                host_counts[host][verdict] += 1
                results.append({
                    "id": job.get("id"),
                    "canonical_key": job.get("canonical_key"),
                    "company": job.get("company"),
                    "title": job.get("title"),
                    "url": url,
                    "host": host,
                    "engine": engine,
                    "in_gemini_sheet": is_in_gemini_sheet(job),
                    "http_status": http_status,
                    "final_url": final_url,
                    "verdict": verdict,
                    "confidence": conf,
                    "evidence_quote": quote,
                    "elapsed_ms": elapsed_ms,
                })
                if i % 15 == 0 or i == len(shard_jobs):
                    print(f"[Shard {args.shard_index}] {i}/{len(shard_jobs)} | last={host} -> {verdict}")
                lo, hi = delays.get(engine, delays.get("api_default", [0.4, 0.8]))
                await asyncio.sleep(random.uniform(lo, hi))
    finally:
        if context is not None:
            await context.close()
        if browser is not None:
            await browser.close()
        if pw_ctx is not None:
            await pw_ctx.stop()

    DEAD_SET = {"DEAD_404", "DEAD_SOFT_404", "DEAD_REDIRECT"}
    telemetry = []
    for host, cnt in host_counts.items():
        tot = sum(cnt.values())
        blocked = cnt["BLOCKED_WAF"] + cnt["ERROR_NETWORK"]
        live_c = cnt["LIVE"]
        dead_c = sum(cnt[v] for v in DEAD_SET)
        suspect_c = cnt["SUSPECT_NO_APPLY"]
        if tot > 0 and blocked == tot:
            h_status = "BLOCKED"
        elif blocked > 0:
            h_status = "PARTIAL_BLOCKED"
        elif tot > 0 and suspect_c > 0 and live_c == 0 and dead_c == 0:
            h_status = "SUSPECT"
        elif suspect_c > 0:
            h_status = "PARTIAL_SUSPECT"
        else:
            h_status = "OK"
        telemetry.append({
            "host": host,
            "status": h_status,
            "total": tot,
            "live": live_c,
            "dead": dead_c,
            "suspect": suspect_c,
            "blocked_or_err": blocked,
        })

    payload = {
        "workflow_name": os.environ.get("GITHUB_WORKFLOW", "wf_full_liveness_twostrike"),
        "run_id": os.environ.get("GITHUB_RUN_ID", f"local-{int(time.time())}"),
        "runner_os": os.environ.get("RUNNER_OS", platform.system()),
        "browser_engine": "chromium",
        "egress_asn": egress_asn,
        "egress_region": egress_region,
        "results": results,
        "telemetry": telemetry,
    }

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"liveness_v16_5_shard_{args.shard_index}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    token = os.environ.get("WORKER_INGEST_TOKEN", "").strip()
    if args.dry_run or not token:
        print(f"[Liveness Shard {args.shard_index}] dry_run={args.dry_run} | results={len(results)} | hosts={len(telemetry)}")
        return

    async with aiohttp.ClientSession() as session:
        async with session.post(
            args.report_url,
            json=payload,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            timeout=aiohttp.ClientTimeout(total=30),
        ) as r:
            txt = await r.text()
            print(f"[Liveness Shard {args.shard_index}] POST {args.report_url} -> HTTP {r.status}: {txt[:300]}")


def main() -> None:
    p = argparse.ArgumentParser(description="Job Radar v16.5.0 Production Liveness Verifier")
    p.add_argument("--api-url", default=DEFAULT_API_URL)
    p.add_argument("--report-url", default=os.environ.get("WORKER_LIVENESS_REPORT_URL", DEFAULT_REPORT_URL))
    p.add_argument("--config", default="platforms_liveness_v16_5.json")
    p.add_argument("--shard-index", type=int, default=0)
    p.add_argument("--shard-total", type=int, default=5)
    p.add_argument("--max-jobs", type=int, default=0)
    p.add_argument("--output-dir", default="reports")
    p.add_argument("--dry-run", action="store_true")
    asyncio.run(run_shard(p.parse_args()))


if __name__ == "__main__":
    main()
