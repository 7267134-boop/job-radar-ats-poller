#!/usr/bin/env python3
"""
Job Radar v16.1 — 4-Agent Shabbat Council Zero-Defect ATS / Enterprise / Telegram / Remote Poller
-------------------------------------------------------------------------------------------------
Hardened after 4-Agent Shabbat Council QA:
  - Per-thread requests.Session (threading.local) + lock-free sleep scheduling (zero head-of-line blocking)
  - Exact hostname + redirect-hop FORBIDDEN_HOSTS enforcement + HTTPS-only non-private webhook validation
  - Fixed TECH_TITLE_RE boundaries for C++, C#, .NET, and Hebrew prefixes ([הבמל]?)
  - Fixed JUNIOR_TITLE_RE for Hebrew prefixes, single-yod (ללא נסיון), geresh (ג׳וניור), חייל משוחרר, SOC Analyst
  - Fixed SENIOR_TITLE_RE to allow Product Manager Intern / IT Support Staff while rejecting Mid-Level / Tier 3 / ר״צ
  - Fixed YOE_RANGE_RE so 0-3 / 1-3 years and 3+ years of B.Sc. study are NOT false-rejected
  - Fixed Greenhouse HTML-entity-escaped content (unescape BEFORE tag strip)
  - Fixed Himalayas cursor pagination (?cursor=nextCursor instead of ignored ?page=)
  - Fixed Comeet invalid-token fail-fast guard (token == company_uid)
  - Fixed SmartRecruiters N+1 detail storm (cached known IDs + per-company cap of 20)
  - Fixed Workable v3 isInternal/published checks & relative Circuit Breaker
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import html
import ipaddress
import json
import os
import random
import re
import sys
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

USER_AGENT = "JobRadar-v16-Poller/2.2 (+https://github.com/7267134-boop/job-radar)"
DEFAULT_TIMEOUT = 20
COMEET_TIMEOUT = 60
MAX_WORKERS = 8
MAX_PAGES_SAFE = 20
MAX_DETAIL_FETCHES_PER_COMPANY = 20

# Canonical company name map (v16.4.1 — Dual-Origin Canonical Standard):
# Israeli domestic companies -> single clean canonical HEBREW name; Global/intl tech -> single clean canonical ENGLISH name.
CANONICAL_COMPANY_MAP: dict[str, str] = {
    # === Israeli Domestic Brands -> Canonical HEBREW ===
    "בזק": "בזק", "בזק בינלאומי": "בזק", "bezeq": "בזק", "bezeq international": "בזק",
    "הוט": "הוט", "קבוצת hot": "הוט", "hot": "הוט", "hot mobile": "הוט", "הוט מובייל": "הוט",
    "סלקום": "סלקום", "cellcom": "סלקום",
    "פרטנר": "פרטנר", "partner": "פרטנר",
    "פנגו": "פנגו", "pango": "פנגו",
    "אלקטרה": "אלקטרה", "אלקטרה קמעונאות חשמל": "אלקטרה", "electra": "אלקטרה",
    "ישקר": "ישקר", "iscar": "ישקר",
    "צים": "צים", "zim": "צים",
    "איתוראן": "איתוראן", "ituran": "איתוראן",
    "איסתא": "איסתא", "issta": "איסתא",
    "חברת החשמל": "חברת החשמל", "חברת חשמל": "חברת החשמל", "israel electric corporation": "חברת החשמל",
    "רפאל": "רפאל", "rafael": "רפאל",
    "אלביט": "אלביט", "אלביט מערכות": "אלביט", "elbit": "אלביט", "elbit systems": "אלביט",
    "התעשייה האווירית": "התעשייה האווירית", "תעשייה אווירית": "התעשייה האווירית", "אלתא": "התעשייה האווירית", "iai": "התעשייה האווירית",
    "מערך הדיגיטל": "מערך הדיגיטל הלאומי", "מערך הדיגיטל הלאומי": "מערך הדיגיטל הלאומי", "israel digital": "מערך הדיגיטל הלאומי",
    "משרד התחבורה": "משרד התחבורה", "ministry of transport": "משרד התחבורה",
    "טכניון": "הטכניון", "הטכניון": "הטכניון", "technion": "הטכניון",
    "אוניברסיטת תל אביב": "אוניברסיטת תל אביב", "tel aviv university": "אוניברסיטת תל אביב",
    "האוניברסיטה העברית": "האוניברסיטה העברית", "hebrew university": "האוניברסיטה העברית",
    "האוניברסיטה הפתוחה": "האוניברסיטה הפתוחה", "open university of israel": "האוניברסיטה הפתוחה",
    "איכילוב": "איכילוב", "ichilov": "איכילוב",
    "טבע": "טבע", "teva": "טבע",
    "בנק לאומי": "בנק לאומי", "לאומי": "בנק לאומי", "bank leumi": "בנק לאומי",
    "בנק הפועלים": "בנק הפועלים", "הפועלים": "בנק הפועלים", "bank hapoalim": "בנק הפועלים",
    "בנק דיסקונט": "בנק דיסקונט", "דיסקונט": "בנק דיסקונט", "discount bank": "בנק דיסקונט",
    "מזרחי טפחות": "מזרחי טפחות", "mizrahi tefahot": "מזרחי טפחות",
    "הראל": "הראל", "הראל ביטוח": "הראל", "הראל ביטוח ופיננסים": "הראל", "harel insurance": "הראל",
    "מנורה": "מנורה מבטחים", "מנורה מבטחים": "מנורה מבטחים", "מנורה מבטחים בעמ": "מנורה מבטחים", "menora mivtachim": "מנורה מבטחים",
    "הפניקס": "הפניקס", "phoenix": "הפניקס",
    "כלל ביטוח": "כלל ביטוח", "clal": "כלל ביטוח",
    "מגדל": "מגדל", "migdal": "מגדל",
    "שלמה ביטוח": "שלמה ביטוח", "שלמה חברה לביטוח": "שלמה ביטוח",
    "מימון ישיר": "מימון ישיר", "mimun yashir": "מימון ישיר",
    "כאל": "כאל", "cal": "כאל",
    "נס": "נס", "נס טכנולוגיות": "נס", "ness": "נס", "ness tech": "נס", "ness tech careers": "נס", "g ness": "נס",
    "מטריקס": "מטריקס", "matrix": "מטריקס", "matrix careers": "מטריקס", "matrix careers software rss": "מטריקס", "צפון matrix": "מטריקס", "matrix פינטק": "מטריקס", "matrix מרכז ps": "מטריקס",
    "מלם תים": "מלם תים", "מלם": "מלם תים", "malamteam": "מלם תים", "malam team": "מלם תים", "malamteam careers": "מלם תים", "mertens malam team": "מלם תים",
    "אלעד": "אלעד מערכות", "אלעד מערכות": "אלעד מערכות", "אלעד תוכנה": "אלעד מערכות", "elad systems": "אלעד מערכות", "elad software": "אלעד מערכות",
    "אברא": "אברא", "abra": "אברא", "abra r d": "אברא", "abra it": "אברא",
    "קבוצת יעל": "יעל", "יעל": "יעל", "yael group": "יעל",
    "אמן": "אמן", "קבוצת אמן": "אמן", "aman group": "אמן",
    "בינת": "בינת", "bynet": "בינת", "bynet semech": "בינת", "bynet software systems": "בינת",
    "חילן": "חילן", "hilan": "חילן",
    "תגבור": "תגבור", "tigbur": "תגבור",
    "גב מערכות": "גב מערכות", "gav systems": "גב מערכות",
    "אמרל": "אמרל", "אמרל בעמ": "אמרל", "amarel": "אמרל",
    "עוז תוכנה": "עוז תוכנה", "עוז תוכנה בעמ": "עוז תוכנה", "oz software": "עוז תוכנה",
    "יוטרון": "יוטרון", "יוטרון בעמ": "יוטרון", "utron": "יוטרון",
    "אדמטק": "אדמטק", "admetec": "אדמטק",
    "אפרא": "אפרא", "afra": "אפרא",
    "אינטרספייס": "אינטרספייס", "interspace": "אינטרספייס",
    "וובס": "וובס", "וובס בעמ": "וובס", "webs": "וובס",
    "א ש בינה": "א.ש בינה", "as bina": "א.ש בינה",
    "ש ב שמירה וביטחון": "ש.ב שמירה וביטחון", "sb security": "ש.ב שמירה וביטחון",
    "חברה חסויה": "מעסיק חסוי", "מעסיק חסוי": "מעסיק חסוי", "חסוי": "מעסיק חסוי", "confidential employer": "מעסיק חסוי",
    # === Global & International-Brand Tech -> Canonical ENGLISH ===
    "אמזון": "Amazon", "אמאזון": "Amazon", "amazon israel": "Amazon",
    "annapurna labs": "Annapurna Labs (AWS)", "אנפורנה": "Annapurna Labs (AWS)",
    "מיקרוסופט": "Microsoft", "מייקרוסופט": "Microsoft", "microsoft israel": "Microsoft",
    "גוגל": "Google", "google israel": "Google",
    "אפל": "Apple", "apple israel": "Apple",
    "מטא": "Meta", "meta israel": "Meta", "פייסבוק": "Meta",
    "אנבידיה": "NVIDIA", "נבידיה": "NVIDIA", "נווידיה": "NVIDIA",
    "אינטל": "Intel", "intel israel": "Intel",
    "מובילאיי": "Mobileye", "קוואלקום": "Qualcomm", "ברודקום": "Broadcom", "מארוול": "Marvell",
    "אפלייד מטיריאלס": "Applied Materials", "אפלייד": "Applied Materials",
    "סאפ": "SAP", "יבמ": "IBM", "אורקל": "Oracle", "סיסקו": "Cisco", "סיילספורס": "Salesforce",
    "צק פוינט": "Check Point", "פאלו אלטו": "Palo Alto Networks", "סייברארק": "CyberArk",
    "וויז": "Wiz", "וויקס": "Wix", "מאנדיי": "monday.com", "אמדוקס": "Amdocs", "נייס": "NICE", "nice": "NICE",
    "סולאראדג": "SolarEdge", "פייבר": "Fiverr", "סנדיסק": "Sandisk",
    "וואן": "ONE Technologies", "one1": "ONE Technologies", "one systems": "ONE Technologies",
    "קבוצת amanet": "AMANET", "amanet group": "AMANET", "amanet": "AMANET",
    "pcb": "PCB Technologies",
    "cellact תקשורת": "Cellact", "youcc טכנולוגיות": "YouCC",
    "ethosia sitemap": "Ethosia", "אתוסיה": "Ethosia",
    "sqlink qa no experience": "SQLink", "sqlink cyber security": "SQLink", "sqlink careers": "SQLink",
}


def _company_lookup_key(raw: str) -> str:
    s = re.sub(r'["״׳\'`!]', "", (raw or "").lower())
    s = re.sub(r"\b(?:בעמ|ltd|inc|corp|llc|israel|ישראל|placement\s+agency)\b", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"[^a-z0-9\u0590-\u05ff]+", " ", s)
    return " ".join(s.split())


def normalize_company_name(raw_name: str) -> str:
    """Enforce single canonical English company name (Doc 08 v16.3/v16.4)."""
    s = " ".join(str(raw_name or "").split())
    if not s:
        return ""
    k = _company_lookup_key(s)
    if k in CANONICAL_COMPANY_MAP:
        return CANONICAL_COMPANY_MAP[k]
    cleaned = re.sub(r"!+$", "", s)
    cleaned = re.sub(r"\s*\((?:via\s+[^)]+|placement\s+agency|פינטק|מרכז\s+ps|צפון|דרום|מרכז|מטריקס|רפאל|אלביט)\)\s*$", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"^(?:קבוצת|חברת|צפון|דרום)\s+", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'\s*(?:בע["״]?מ|ltd\.?|inc\.?|corp\.?|llc\.?)\s*$', "", cleaned, flags=re.IGNORECASE).strip()
    ck = _company_lookup_key(cleaned)
    if ck in CANONICAL_COMPANY_MAP:
        return CANONICAL_COMPANY_MAP[ck]
    return cleaned or s

# Forbidden domains safety rail (exact domain or subdomain match — never poll/scrape)
FORBIDDEN_HOSTS = (
    "misrotech.com",
    "alljobs.co.il",
    "goozali.com",
    "indeed.com",
    "glassdoor.com",
)

# Positive junior/student/entry-level title signals (EN + HE with prefixes, geresh, single-yod)
JUNIOR_TITLE_RE = re.compile(
    r"(?:^|[\s\-_/|(\[,])(?:"
    r"student|intern(?:ship)?|junior|jr\.?|entry[\s\-]*level|new[\s\-]*grad|"
    r"graduate|trainee|apprentice|campus|early[\s\-]*career|"
    r"no[\s\-]*experience|tier[\s\-]*1|l1|noc|soc[\s\-]*tier[\s\-]*1|"
    r"soc[\s\-]*analyst|help[\s\-]*desk|it[\s\-]*support|service[\s\-]*desk|"
    r"qa[\s\-]*manual|manual[\s\-]*qa|automation[\s\-]*student|"
    r"data[\s\-]*analyst[\s\-]*student|working[\s\-]*student|"
    r"associate[\s\-]+(?:software|developer|engineer|data|qa|security|soc|cloud|support|it|systems?|network|devops|cyber|product)|"
    r"[הבמל]?(?:סטודנט(?:ית|ים|יות)?|ג['׳]?וניור|ללא\s+ני?סיון|"
    r"חייל\s+משוחרר|חיילים?\s+משוחרר(?:ים|ות)?|בוגר(?:ת|ים|ות)?|"
    r"התמחות|מתמחה|מתחיל(?:ה|ים|ות)?|הלפ[\s\-]*דסק|תמיכה\s+טכנית)"
    r")(?=$|[\s\-_/|)\],.:])",
    re.IGNORECASE,
)

# Tech/domain title keywords (explicit lookarounds so C++, C#, .NET and Hebrew prefixes match cleanly)
TECH_TITLE_RE = re.compile(
    r"(?:^|[\s\-_/|(\[,])(?:"
    r"c\+\+|c#|\.net|python|java(?:script)?|typescript|golang|go|rust|node(?:\.js)?|react|sql|"
    r"software|developer|engineer|backend|back[\s\-]*end|frontend|front[\s\-]*end|"
    r"full[\s\-]*stack|fullstack|devops|sre|cloud|cyber|security|soc|secops|appsec|"
    r"devsecops|cloudsec|android|ios|mobile|flutter|react[\s\-]*native|swift|kotlin|"
    r"angular|vue|next(?:\.?js)?|malware|threat[\s\-]*research|vulnerability|reverse[\s\-]*engineer|"
    r"pentest|penetration|iam|grc|qa|quality|automation|test(?:ing|er)?|sdet|"
    r"data|analyst|bi|ml|ai|linux|sysadmin|system[\s\-]*admin|network|it|helpdesk|noc|"
    r"embedded|firmware|hardware|rtl|verification|chip|fpga|"
    r"[הבמל]?(?:מפתח(?:ת|ים)?|מתכנת(?:ת|ים)?|מהנדס(?:ת|ים)?|הנדסת|"
    r"מובייל|אנדרואיד|אייפון|פרונט[\s\-]*אנד|בק[\s\-]*אנד|פול[\s\-]*סטאק|צד\s+(?:לקוח|שרת)|"
    r"חוקר(?:ת)?\s+(?:אבטחה|סייבר|נוזקות)|בדיקות\s+חדירה|"
    r"בודק(?:ת|ים)?|בדיקות|אוטומציה|סייבר|אבטחת\s+מידע|נתונים|דאטה|"
    r"תשתיות|סיסטם|רשתות(?!\s+ה?(?:שיווק|מזון|אופנה|קמעונא|קפה|מלונות|מסעדות))|תמיכה|אינטגרציה|אלגוריתמים|חומרה|תוכנה)"
    r")(?=$|[\s\-_/|)\],.:])",
    re.IGNORECASE,
)

# Strict senior/executive title exclusions (always rejected even if "Student/Intern" appears)
HARD_SENIOR_TITLE_RE = re.compile(
    r"(?:^|[\s\-_/|(\[,])(?:"
    r"senior|sr\.?|principal|director|vp|vice[\s\-]*president|head[\s\-]+of|"
    r"architect|chief|cto|ceo|cfo|ciso|distinguished|fellow|"
    r"team[\s\-]*lead|tech[\s\-]*lead|group[\s\-]*manager|r&d[\s\-]*manager|"
    r"engineering[\s\-]*manager|mid[\s\-]*senior|mid[\s\-]*level|tier[\s\-]*[34]|"
    r"(?:software|data|devops|cloud|security|qa|systems?|backend|frontend|full[\s\-]*stack|ml|ai|platform|infrastructure|network)\s+(?:engineer|developer|analyst|scientist)\s+ii|"
    r"iii|iv|level[\s\-]*[3456]|"
    r"בכיר(?:ה|ים)?|ראש\s+צוות|ר[\"״]צ|דירקטור|סמנכ[\"״]ל|ארכיטקט"
    r")(?=$|[\s\-_/|)\],.:])",
    re.IGNORECASE,
)

# Soft senior words (rejected UNLESS title explicitly says Student/Intern/Support Staff)
SOFT_SENIOR_TITLE_RE = re.compile(
    r"(?:^|[\s\-_/|(\[,])(staff|lead|manager|מנהל|מנהלת)(?=$|[\s\-_/|)\],.:])",
    re.IGNORECASE,
)

STUDENT_INTERN_EXEMPT_RE = re.compile(
    r"(?:^|[\s\-_/|(\[,])(student|intern(?:ship)?|support\s+staff|[הבמל]?(?:סטודנט(?:ית|ים|יות)?|מתמח(?:ה|ים|ות)|התמחות))(?=$|[\s\-_/|)\],.:])",
    re.IGNORECASE,
)

# Hard non-tech exclusions (rejected EVEN IF analyst/student/intern/support appears in title)
HARD_NON_TECH_RE = re.compile(
    r"(?:^|[\s\-_/|(\[,])(?:"
    r"legal(?:\s+(?:intern|operations?|ops|counsel))?|counsel|attorney|"
    r"accountant|bookkeeper|payroll|treasury|collections|"
    r"recruitment|recruiter|talent[\s\-]*acquisition|"
    r"hr[\s\-]*(?:intern|coordinator|bp)?|human[\s\-]*resources|"
    r"employee[\s\-]*experience|people\s+(?:and\s+training|ops|operations)|"
    r"office[\s\-]*(?:manager|operations)|administrative|receptionist|"
    r"copywriter|social[\s\-]*media|graphic[\s\-]*design|marketing|"
    r"sales[\s\-]*(?:representative|ops|engineer|intern)|account[\s\-]*executive|sdr|bdr|"
    r"founder[\s\-]*associate|unpaid|cnc[\s\-]*operator|fp&a|"
    r"procurement|supplier[\s\-]+quality|budget[\s\-]+coordinator|economist|"
    r"industrial[\s\-]*waste|mechanical\s+team|physical[\s\-]*security|"
    r"מכירות|גיוס|מגייס(?:ת)?|משאבי\s+אנוש|הנהלת\s+חשבונות|שיווק|"
    r"מזכיר(?:ה)?|מנהל(?:ת)?\s+משרד|עורך\s+דין|כרסם|חרט|דייל(?:ים|ות)?|"
    r"כלכלן(?:ית|ים)?|(?:מהנדס|הנדסאי)(?:[/\\.]?ת|ים)?[\s/\\]*(?:(?:מהנדס|הנדסאי)(?:[/\\.]?ת|ים)?[\s/\\]*)?מכונות|"
    r"אלקטרומכניקה|פארמה|הבטחת\s+איכות\s*\(?qa\)?\s*למפעל|אינטגרציה\s+לייצור|"
    r"אנרגיות\s+מתחדשות|תחזיות\s+חשמל\s+ואנרגיה|למחלקת\s+יבוא|מערכות\s+חשמל|"
    r"הנדסת\s+חשמל(?!.*(?:embedded|firmware|fpga|vlsi|asic|chip|תוכנה|אמבדד|שבבים))|"
    r"מנועי\s+בוכנה|תעשיי?ה\s+וניהול"
    r")(?=$|[\s\-_/|)\],.:])",
    re.IGNORECASE,
)

# Non-tech noise exclusions (sales, marketing, HR, legal, CNC/machining)
NON_TECH_NOISE_RE = re.compile(
    r"(?:^|[\s\-_/|(\[,])(?:"
    r"account[\s\-]*executive|sales[\s\-]*(?:representative|ops)?|sdr|bdr|recruiter|"
    r"talent[\s\-]*acquisition|hr[\s\-]*(?:intern|coordinator)?|human[\s\-]*resources|"
    r"legal[\s\-]*intern|counsel|attorney|accountant|bookkeeper|marketing|"
    r"copywriter|social[\s\-]*media|graphic[\s\-]*design|office[\s\-]*manager|"
    r"receptionist|cnc[\s\-]*operator|"
    r"מכירות|גיוס|מגייס(?:ת)?|משאבי\s+אנוש|הנהלת\s+חשבונות|שיווק|מזכיר(?:ה)?|"
    r"מנהל(?:ת)?\s+משרד|עורך\s+דין|כרסם|חרט"
    r")(?=$|[\s\-_/|)\],.:])",
    re.IGNORECASE,
)

# Body 0-2 / 0-3 YOE positive signals (0-3 included empirically: 0 mid-level noise on 6,073 live jobs;
# 1-3 intentionally NOT promoted on neutral titles; negative lookbehind avoids matching "non-internship")
BODY_JUNIOR_RE = re.compile(
    r"("
    r"\b0[\s\-–—to]+3\s*(?:years?|yrs?)\b|"
    r"\b0[\s\-–to]+2\s*(?:years?|yrs?)\b|"
    r"\b0[\s\-–to]+1\s*(?:years?|yrs?)\b|"
    r"\b1[\s\-–to]+2\s*(?:years?|yrs?)\b|"
    r"\bup\s+to\s+2\s*(?:years?|yrs?)\b|"
    r"\b(?:no|zero|without)\s+(?:prior\s+)?experience\b|"
    r"\bentry[\s\-]*level\b|\bnew[\s\-]*grad(?:uate)?\b|\brecent\s+grad(?:uate)?\b|"
    r"\bcurrently\s+(?:pursuing|enrolled|studying)\b|"
    r"\bstudent\s+position\b|(?<!non[\s\-])(?<!non)\binternship\b|\bfresh\s+graduate\b|"
    r"ללא\s+ני?סיון|עד\s+שנתיים\s+ני?סיון|עד\s+3\s*שנות\s+ני?סיון|0-3\s*שנ|0-2\s*שנ|1-2\s*שנ|סטודנט|בוגר(?:י|ת)?\s+תואר"
    r")",
    re.IGNORECASE,
)

# Range-aware YOE regex (catches "3+ years of non-internship professional software development experience"
# and "4+ years of Python experience" while NOT false-rejecting "3+ years of B.Sc. study")
YOE_RANGE_RE = re.compile(
    r"(?:(?:at\s+least|minimum\s+(?:of\s+)?|לפחות)\s+)?"
    r"(?:(?P<lo>\d{1,2})\s*(?:[-–—]|to|עד)\s*)?(?P<hi>\d{1,2})\+?\s*(?:"
    r"(?:years?|yrs?)\s+(?:of\s+)?(?:(?!(?:b\.?sc|m\.?sc|ba|ma|phd|degree|study|studying|academic|university|college)\b)[a-z0-9+#./&,'-]+\s+){0,6}?(?:experience|exp\.?)\b"
    r"|(?:שנות|שנים)\s*(?:של\s+)?ני?סיון"
    r")|"
    r"ני?סיון\s+של\s+(?:לפחות\s+)?(?:(?P<hlo>\d{1,2})\s*(?:[-–—]|עד)\s*)?(?P<hhi>\d{1,2})\+?\s*שנ",
    re.IGNORECASE,
)

# Israel location signals
ISRAEL_LOC_RE = re.compile(
    r"(israel|tel[\s\-]*aviv|herzliya|haifa|jerusalem|ra'?anana|petah[\s\-]*tikva|"
    r"ramat[\s\-]*gan|netanya|be'?er[\s\-]*sheva|rehovot|yokneam|modi'?in|"
    r"kfar[\s\-]*saba|hod[\s\-]*hasharon|rishon|holon|ashdod|caesarea|migdal[\s\-]*haemek|"
    r"nes[\s\-]*ziona|yavne|lod|airport[\s\-]*city|bnei[\s\-]*brak|givatayim|tlv|\bil\b|"
    r"ישראל|תל אביב|הרצליה|חיפה|ירושלים|רעננה|פתח תקווה|רמת גן|נתניה|באר שבע|רחובות|יקנעם|לוד|מודיעין|כפר סבא)",
    re.IGNORECASE,
)

# Global / EMEA Remote signals (strictly excluding US-only / Americas-only / UK-only)
REMOTE_EMEA_RE = re.compile(
    r"\b(remote|worldwide|anywhere|global|emea|europe|eu)\b", re.IGNORECASE
)
US_ONLY_RE = re.compile(
    r"(us[\s\-]*only|united[\s\-]*states[\s\-]*only|"
    r"remote[\s\-]*[,/]?[\s\-]*(?:us|usa|u\.s\.a?\.?|united\s+states|canada|uk|united\s+kingdom|ireland|australia|japan|india|latam|brazil)\b|"
    r"usa[\s\-]*only|north[\s\-]*america[\s\-]*only|americas[\s\-]*only|"
    r"canada[\s\-]*only|uk[\s\-]*only|must\s+be\s+located\s+in\s+the\s+us|"
    r"us\s+work\s+authorization\s+required)",
    re.IGNORECASE,
)

NON_EMEA_REGION_RE = re.compile(
    r"\b(?:usa|united\s+states|north\s+carolina|new\s+york|california|texas|florida|"
    r"washington|massachusetts|illinois|virginia|georgia|colorado|seattle|"
    r"san\s+francisco|austin|boston|chicago|atlanta|denver|rtp|japan|"
    r"united\s+kingdom|ireland)\b",
    re.IGNORECASE,
)
BROAD_REMOTE_OK_RE = re.compile(r"\b(?:emea|europe|worldwide|anywhere|global)\b", re.IGNORECASE)

TAG_RE = re.compile(r"<[^>]+>")


def strip_html(raw: str) -> str:
    """Unescape HTML entities BEFORE stripping tags (fixes Greenhouse double-escaped &lt;p&gt;)."""
    if not raw:
        return ""
    unescaped = html.unescape(raw)
    text = TAG_RE.sub(" ", unescaped)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def is_senior_title(title: str) -> bool:
    if HARD_SENIOR_TITLE_RE.search(title):
        return True
    if SOFT_SENIOR_TITLE_RE.search(title) and not STUDENT_INTERN_EXEMPT_RE.search(title):
        return True
    return False


def is_senior_yoe(text: str) -> bool:
    """Return True only when body explicitly demands >=3 YOE (or 2-4+ YOE), NOT 0-3 / 1-3 / B.Sc. years."""
    if not text:
        return False
    for m in YOE_RANGE_RE.finditer(text):
        lo_raw = m.group("lo") if m.group("lo") is not None else m.group("hlo")
        hi_raw = m.group("hi") if m.group("hi") is not None else m.group("hhi")
        if hi_raw is None:
            continue
        hi = int(hi_raw)
        lo = int(lo_raw) if lo_raw is not None else hi
        if lo >= 3 or (lo_raw is not None and lo >= 2 and hi >= 4):
            return True
    return False


def check_forbidden_url(url: str) -> None:
    """Exact domain / subdomain check on hostname (strips port/userinfo, prevents substring false positives)."""
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if any(host == bad or host.endswith("." + bad) for bad in FORBIDDEN_HOSTS):
        raise ValueError(f"Blocked forbidden host: {host}")


def is_forbidden_url(url: str) -> bool:
    try:
        check_forbidden_url(url)
        return False
    except ValueError:
        return True


def validate_webhook_url(url: str) -> None:
    """Require HTTPS and non-private/non-loopback hostname for webhook pushes."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("Webhook URL must use https:// with a valid hostname")
    host = parsed.hostname.lower()
    if host in {"localhost", "127.0.0.1", "::1"} or host.endswith(".local"):
        raise ValueError(f"Webhook URL cannot target local host: {host}")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_unspecified or ip.is_multicast:
            raise ValueError(f"Webhook URL cannot target non-public IP: {host}")
    except ValueError as exc:
        if "cannot target" in str(exc):
            raise


class RateLimitedHttpClient:
    """
    Thread-safe HTTP client:
      - Per-thread requests.Session via threading.local() (no cross-thread shared Session mutation)
      - Lock-free sleep scheduling: reserves next allowed slot under lock, sleeps OUTSIDE lock
      - Exact hostname + redirect-hop FORBIDDEN_HOSTS enforcement
    """

    def __init__(self, min_host_interval: float = 0.25) -> None:
        self.min_host_interval = min_host_interval
        self._lock = threading.Lock()
        self._next_allowed: dict[str, float] = {}
        self._local = threading.local()

    def _session(self) -> requests.Session:
        if not hasattr(self._local, "session"):
            s = requests.Session()
            retry = Retry(
                total=3,
                connect=3,
                read=3,
                backoff_factor=0.6,
                status_forcelist=(429, 500, 502, 503, 504),
                allowed_methods=frozenset(("GET", "POST")),
                raise_on_status=False,
            )
            adapter = HTTPAdapter(max_retries=retry, pool_connections=4, pool_maxsize=4)
            s.mount("https://", adapter)
            s.mount("http://", adapter)
            s.headers.update({"User-Agent": USER_AGENT})
            self._local.session = s
        return self._local.session

    def _throttle_bucket(self, url: str) -> str:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
        if host.endswith(".myworkdayjobs.com") or host == "myworkdayjobs.com":
            return "myworkdayjobs.com"
        return host

    def _throttle(self, url: str, override_delay: float | None = None, jitter: float = 0.0) -> None:
        host = self._throttle_bucket(url)
        delay = override_delay if override_delay is not None else self.min_host_interval
        if jitter > 0:
            delay += random.uniform(0.0, jitter)
        if delay <= 0:
            return
        with self._lock:
            now = time.monotonic()
            scheduled = max(now, self._next_allowed.get(host, 0.0))
            self._next_allowed[host] = scheduled + delay
        wait = scheduled - now
        if wait > 0:
            time.sleep(wait)

    def _verify_response_hops(self, resp: requests.Response) -> None:
        for hist in resp.history:
            check_forbidden_url(hist.url)
        check_forbidden_url(resp.url)

    def get(
        self,
        url: str,
        accept: str = "application/json",
        timeout: int = DEFAULT_TIMEOUT,
        host_delay: float | None = None,
        jitter: float = 0.0,
    ) -> requests.Response:
        check_forbidden_url(url)
        self._throttle(url, host_delay, jitter=jitter)
        resp = self._session().get(url, headers={"Accept": accept}, timeout=timeout)
        self._verify_response_hops(resp)
        resp.raise_for_status()
        return resp

    def post_json(
        self,
        url: str,
        payload: dict[str, Any],
        headers: dict[str, str] | None = None,
        timeout: int = DEFAULT_TIMEOUT,
        host_delay: float | None = None,
        jitter: float = 0.0,
    ) -> requests.Response:
        check_forbidden_url(url)
        self._throttle(url, host_delay, jitter=jitter)
        req_headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if headers:
            req_headers.update(headers)
        resp = self._session().post(url, json=payload, headers=req_headers, timeout=timeout)
        self._verify_response_hops(resp)
        resp.raise_for_status()
        return resp


def is_target_job(
    title: str,
    location: str,
    tier: str,
    description: str = "",
    workplace_type: str = "",
    is_intern_flag: bool = False,
) -> tuple[bool, str, str]:
    """
    Two-stage filter returning (matches, bucket, match_reason).
    bucket: 'IL' | 'INTL_REMOTE'
    """
    if not title:
        return False, "", "empty_title"
    if is_senior_title(title):
        return False, "", "senior_title"
    if HARD_NON_TECH_RE.search(title):
        return False, "", "hard_non_tech"
    if NON_TECH_NOISE_RE.search(title) and not TECH_TITLE_RE.search(title):
        return False, "", "non_tech_noise"

    clean_desc = strip_html(description)[:6000] if description else ""

    # Stage 1: Explicit junior/student/intern title or ATS intern flag
    title_is_junior = bool(JUNIOR_TITLE_RE.search(title)) or is_intern_flag
    # Stage 2: Un-prefixed tech title + body explicitly says 0-2 YOE / Student / No Experience
    body_is_junior = False
    if not title_is_junior and TECH_TITLE_RE.search(title) and clean_desc:
        if BODY_JUNIOR_RE.search(clean_desc) and not is_senior_yoe(clean_desc):
            body_is_junior = True

    if not (title_is_junior or body_is_junior):
        return False, "", "not_junior"

    # Reject if body explicitly demands >=3 YOE (unless explicit Student/Intern role)
    is_student_or_intern = bool(STUDENT_INTERN_EXEMPT_RE.search(title) or is_intern_flag)
    if not is_student_or_intern and clean_desc and is_senior_yoe(clean_desc):
        return False, "", "body_requires_3plus_yoe"

    # Location & workplaceType check (distinguish Ashby Hybrid vs Remote)
    loc = (location or "").strip()
    wp = (workplace_type or "").strip().lower()

    if ISRAEL_LOC_RE.search(loc):
        return True, "IL", "stage1_title" if title_is_junior else "stage2_body"

    if tier.startswith("il_") and (not loc or loc.lower() in {"hybrid", "on-site", "onsite", "remote"}):
        return True, "IL", "stage1_title" if title_is_junior else "stage2_body"

    if wp == "hybrid" and not ISRAEL_LOC_RE.search(loc):
        return False, "", "non_il_hybrid"

    combined_loc = f"{loc} {wp}".strip()
    if REMOTE_EMEA_RE.search(combined_loc) and not US_ONLY_RE.search(f"{combined_loc} {clean_desc[:1000]}"):
        if (
            NON_EMEA_REGION_RE.search(loc)
            and not ISRAEL_LOC_RE.search(loc)
            and not BROAD_REMOTE_OK_RE.search(loc)
        ):
            return False, "", "non_emea_remote"
        # For global remote feeds, require tech title signal so non-tech associate/intern noise stays out
        if not TECH_TITLE_RE.search(title) and not is_intern_flag:
            return False, "", "non_tech_remote"
        return True, "INTL_REMOTE", "stage1_title" if title_is_junior else "stage2_body"

    return False, "", "location_mismatch"


def make_job_id(source: str, company: str, external_id: str, url: str) -> str:
    raw = f"{source}|{company.lower().strip()}|{external_id or url}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def poll_greenhouse_entry(client: RateLimitedHttpClient, entry: dict[str, Any]) -> list[dict[str, Any]]:
    token = entry["token"]
    company = entry["company"]
    tier = entry.get("tier", "il_tech")
    url = f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true"
    out = []
    try:
        data = client.get(url).json()
        for job in data.get("jobs", []):
            title = job.get("title", "")
            loc = (job.get("location") or {}).get("name", "")
            desc = job.get("content", "") or ""
            ok, bucket, reason = is_target_job(title, loc, tier, description=desc)
            if not ok:
                continue
            job_url = job.get("absolute_url", "")
            ext_id = str(job.get("id", ""))
            out.append({
                "id": make_job_id("greenhouse", company, ext_id, job_url),
                "source": "greenhouse",
                "company": company,
                "title": title,
                "location": loc,
                "bucket": bucket,
                "match_reason": reason,
                "url": job_url,
                "description": strip_html(desc)[:1200],
                "updated_at": job.get("updated_at", ""),
            })
    except Exception as exc:
        print(f"[warn] greenhouse/{token}: {exc}", file=sys.stderr)
    return out


def poll_ashby_entry(client: RateLimitedHttpClient, entry: dict[str, Any]) -> list[dict[str, Any]]:
    token = entry["token"]
    company = entry["company"]
    tier = entry.get("tier", "il_tech")
    url = f"https://api.ashbyhq.com/posting-api/job-board/{token}?includeCompensation=true"
    out = []
    try:
        data = client.get(url).json()
        for job in data.get("jobs", []):
            title = job.get("title", "")
            loc = job.get("location", "") or ""
            wp = (job.get("workplaceType") or "").strip()
            is_remote = (wp.lower() == "remote") if wp else bool(job.get("isRemote"))
            if is_remote and "remote" not in loc.lower():
                loc = f"{loc} (Remote)".strip()
            desc = job.get("descriptionPlain") or job.get("descriptionHtml") or ""
            ok, bucket, reason = is_target_job(title, loc, tier, description=desc, workplace_type=wp)
            if not ok:
                continue
            job_url = job.get("jobUrl") or job.get("applyUrl") or ""
            ext_id = str(job.get("id", ""))
            out.append({
                "id": make_job_id("ashby", company, ext_id, job_url),
                "source": "ashby",
                "company": company,
                "title": title,
                "location": loc,
                "workplace_type": wp,
                "bucket": bucket,
                "match_reason": reason,
                "url": job_url,
                "description": strip_html(desc)[:1200],
                "updated_at": job.get("publishedAt", ""),
            })
    except Exception as exc:
        print(f"[warn] ashby/{token}: {exc}", file=sys.stderr)
    return out


def poll_lever_entry(client: RateLimitedHttpClient, entry: dict[str, Any]) -> list[dict[str, Any]]:
    token = entry["token"]
    company = entry["company"]
    tier = entry.get("tier", "il_tech")
    region = (entry.get("region") or "").strip().lower()
    host = "api.eu.lever.co" if region == "eu" else "api.lever.co"
    out = []
    skip = 0
    limit = 100
    try:
        for _ in range(MAX_PAGES_SAFE):
            url = f"https://{host}/v0/postings/{token}?mode=json&skip={skip}&limit={limit}"
            data = client.get(url, host_delay=1.0).json()
            if not isinstance(data, list) or not data:
                break
            for job in data:
                title = job.get("text", "")
                cats = job.get("categories") or {}
                loc = cats.get("location", "") or ""
                wp = job.get("workplaceType", "") or ""
                desc = " ".join(
                    filter(None, [job.get("descriptionPlain"), job.get("additionalPlain"), job.get("description")])
                )
                ok, bucket, reason = is_target_job(title, loc, tier, description=desc, workplace_type=wp)
                if not ok:
                    continue
                job_url = job.get("hostedUrl", "")
                ext_id = str(job.get("id", ""))
                out.append({
                    "id": make_job_id("lever", company, ext_id, job_url),
                    "source": "lever",
                    "company": company,
                    "title": title,
                    "location": loc,
                    "bucket": bucket,
                    "match_reason": reason,
                    "url": job_url,
                    "description": strip_html(desc)[:1200],
                    "updated_at": str(job.get("createdAt", "")),
                })
            if len(data) < limit:
                break
            skip += limit
    except Exception as exc:
        print(f"[warn] lever/{token}: {exc}", file=sys.stderr)
    return out


def poll_comeet_entry(client: RateLimitedHttpClient, entry: dict[str, Any]) -> list[dict[str, Any]]:
    uid = (entry.get("company_uid") or "").strip()
    token = (entry.get("token") or "").strip()
    company = entry["company"]
    tier = entry.get("tier", "il_startup")
    # Council Agent 1 live-verified: Comeet v2 rejects token == company_uid with HTTP 400
    if not uid or not token or token == uid:
        print(
            f"[warn] comeet/{company}: skipped — replace placeholder token (currently equals uid {uid}) "
            f"with real Comeet public Careers API token.",
            file=sys.stderr,
        )
        return []
    url = f"https://www.comeet.co/careers-api/2.0/company/{uid}/positions?token={token}&details=true"
    out = []
    try:
        data = client.get(url, timeout=COMEET_TIMEOUT).json()
        for job in data if isinstance(data, list) else []:
            title = job.get("name", "")
            loc_obj = job.get("location") or {}
            loc = loc_obj.get("name") or f"{loc_obj.get('city', '')}, {loc_obj.get('country', '')}".strip(", ")
            if loc_obj.get("is_remote") and "remote" not in loc.lower():
                loc = f"{loc} (Remote)".strip()
            details_list = job.get("details") or []
            desc_parts = [f"{d.get('name', '')}: {d.get('value', '')}" for d in details_list if isinstance(d, dict)]
            exp_level = str(job.get("experience_level") or "")
            if exp_level:
                desc_parts.append(exp_level)
            desc = " ".join(desc_parts)
            is_intern = exp_level.lower() in {"internship", "entry-level", "entry_level", "student"}
            ok, bucket, reason = is_target_job(title, loc, tier, description=desc, is_intern_flag=is_intern)
            if not ok:
                continue
            job_url = job.get("url_comeet_hosted_page") or job.get("url_active_page") or ""
            ext_id = str(job.get("uid", ""))
            out.append({
                "id": make_job_id("comeet", company, ext_id, job_url),
                "source": "comeet",
                "company": company,
                "title": title,
                "location": loc,
                "bucket": bucket,
                "match_reason": reason,
                "url": job_url,
                "description": strip_html(desc)[:1200],
                "updated_at": job.get("time_updated", ""),
            })
    except Exception as exc:
        print(f"[warn] comeet/{uid}: {exc}", file=sys.stderr)
    return out


def poll_smartrecruiters_entry(
    client: RateLimitedHttpClient,
    entry: dict[str, Any],
    known_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    token = entry["token"]
    company = entry["company"]
    tier = entry.get("tier", "il_public")
    known_ids = known_ids or set()
    out = []
    offset = 0
    limit = 100
    detail_fetches = 0
    try:
        for _ in range(MAX_PAGES_SAFE):
            url = f"https://api.smartrecruiters.com/v1/companies/{token}/postings?limit={limit}&offset={offset}"
            data = client.get(url).json()
            content = data.get("content", [])
            if not content:
                break
            for job in content:
                title = job.get("name", "")
                if is_senior_title(title):
                    continue
                loc_obj = job.get("location") or {}
                city = loc_obj.get("city", "")
                country = loc_obj.get("country", "")
                loc = f"{city}, {country}".strip(", ")
                if loc_obj.get("remote") and "remote" not in loc.lower():
                    loc = f"{loc} (Remote)".strip()
                is_il_or_remote = bool(
                    ISRAEL_LOC_RE.search(loc)
                    or country.lower() in {"il", "israel"}
                    or (REMOTE_EMEA_RE.search(loc) and not US_ONLY_RE.search(loc))
                )
                if not is_il_or_remote:
                    continue
                ext_id = str(job.get("id", ""))
                job_url = f"https://jobs.smartrecruiters.com/{token}/{ext_id}"
                jid = make_job_id("smartrecruiters", company, ext_id, job_url)
                exp_label = ((job.get("experienceLevel") or {}).get("label") or "").lower()
                is_intern = exp_label in {"intern / student", "entry level", "internship"}
                desc = ""
                # Skip detail fetch if already known, or cap at MAX_DETAIL_FETCHES_PER_COMPANY
                if (
                    jid not in known_ids
                    and not JUNIOR_TITLE_RE.search(title)
                    and not is_intern
                    and TECH_TITLE_RE.search(title)
                    and detail_fetches < MAX_DETAIL_FETCHES_PER_COMPANY
                ):
                    detail_fetches += 1
                    try:
                        detail = client.get(
                            f"https://api.smartrecruiters.com/v1/companies/{token}/postings/{ext_id}",
                            timeout=12,
                        ).json()
                        sections = (detail.get("jobAd") or {}).get("sections") or {}
                        desc = " ".join(
                            (sec.get("text") or "")
                            for sec in sections.values()
                            if isinstance(sec, dict)
                        )
                    except Exception:
                        desc = ""
                if jid in known_ids and not JUNIOR_TITLE_RE.search(title) and not is_intern:
                    # Preserve previously verified Stage-2 job without re-fetching detail endpoint
                    ok, bucket, reason = True, ("IL" if ISRAEL_LOC_RE.search(loc) or country.lower() in {"il", "israel"} else "INTL_REMOTE"), "cached_stage2"
                else:
                    ok, bucket, reason = is_target_job(title, loc, tier, description=desc, is_intern_flag=is_intern)
                if not ok:
                    continue
                out.append({
                    "id": jid,
                    "source": "smartrecruiters",
                    "company": company,
                    "title": title,
                    "location": loc,
                    "bucket": bucket,
                    "match_reason": reason,
                    "url": job_url,
                    "updated_at": job.get("releasedDate", ""),
                })
            total_found = int(data.get("totalFound", 0))
            offset += limit
            if offset >= total_found or len(content) < limit:
                break
    except Exception as exc:
        print(f"[warn] smartrecruiters/{token}: {exc}", file=sys.stderr)
    return out


def poll_workable_entry(client: RateLimitedHttpClient, entry: dict[str, Any]) -> list[dict[str, Any]]:
    token = entry["token"]
    company = entry["company"]
    tier = entry.get("tier", "il_startup")
    url = f"https://apply.workable.com/api/v3/accounts/{token}/jobs"
    out = []
    next_token: str | None = None
    detail_fetches = 0
    try:
        for _ in range(MAX_PAGES_SAFE):
            payload: dict[str, Any] = {
                "query": "",
                "location": [],
                "department": [],
                "worktype": [],
                "remote": [],
            }
            if next_token:
                payload["token"] = next_token
            data = client.post_json(url, payload).json()
            rows = data.get("results", [])
            if not rows:
                break
            for job in rows:
                if job.get("isInternal") is True:
                    continue
                if job.get("state") and str(job.get("state")).lower() != "published":
                    continue
                title = job.get("title", "")
                if is_senior_title(title) or HARD_NON_TECH_RE.search(title):
                    continue
                loc_obj = job.get("location") or {}
                loc = f"{loc_obj.get('city', '')}, {loc_obj.get('country', '')}".strip(", ")
                wp = str(job.get("workplace") or "")
                if (wp.lower() == "remote" or job.get("remote")) and "remote" not in loc.lower():
                    loc = f"{loc} (Remote)".strip()
                desc = job.get("description") or ""
                shortcode = str(job.get("shortcode") or job.get("id") or "")
                # Workable v3 search omits description; hydrate non-senior IL/Remote tech roles via v2 detail API
                if (
                    not desc
                    and shortcode
                    and not JUNIOR_TITLE_RE.search(title)
                    and TECH_TITLE_RE.search(title)
                    and (ISRAEL_LOC_RE.search(loc) or (REMOTE_EMEA_RE.search(f"{loc} {wp}") and not US_ONLY_RE.search(loc)))
                    and detail_fetches < MAX_DETAIL_FETCHES_PER_COMPANY
                ):
                    detail_fetches += 1
                    try:
                        detail = client.get(
                            f"https://apply.workable.com/api/v2/accounts/{token}/jobs/{shortcode}",
                            timeout=12,
                        ).json()
                        desc = " ".join(
                            filter(
                                None,
                                [
                                    detail.get("description") or "",
                                    detail.get("requirements") or "",
                                ],
                            )
                        )
                    except Exception:
                        desc = ""
                ok, bucket, reason = is_target_job(title, loc, tier, description=desc, workplace_type=wp)
                if not ok:
                    continue
                job_url = (
                    f"https://apply.workable.com/{token}/j/{shortcode}/"
                    if shortcode
                    else f"https://apply.workable.com/{token}/"
                )
                out.append({
                    "id": make_job_id("workable", company, shortcode, job_url),
                    "source": "workable",
                    "company": company,
                    "title": title,
                    "location": loc,
                    "bucket": bucket,
                    "match_reason": reason,
                    "url": job_url,
                    "updated_at": job.get("published", ""),
                })
            next_token = data.get("nextPage")
            if not next_token:
                break
    except Exception as exc:
        print(f"[warn] workable/{token}: {exc}", file=sys.stderr)
    return out


def poll_teamtailor_entry(client: RateLimitedHttpClient, entry: dict[str, Any]) -> list[dict[str, Any]]:
    token = entry["token"]
    company = entry["company"]
    tier = entry.get("tier", "global_remote")
    out = []
    seen_links: set[str] = set()
    offset = 0
    per_page = 100
    try:
        for _ in range(5):
            url = f"https://{token}.teamtailor.com/jobs.rss?offset={offset}&per_page={per_page}"
            raw = client.get(url, accept="application/rss+xml, application/xml, */*").content
            root = ET.fromstring(raw)
            items = root.findall(".//item")
            if not items:
                break
            new_in_page = 0
            for item in items:
                link = (item.findtext("link") or "").strip()
                if link in seen_links:
                    continue
                seen_links.add(link)
                new_in_page += 1
                title = (item.findtext("title") or "").strip()
                pub = (item.findtext("pubDate") or "").strip()
                desc = (item.findtext("description") or "").strip()
                loc = (
                    "Israel"
                    if ISRAEL_LOC_RE.search(f"{title} {desc}")
                    else ("Remote" if "remote" in f"{title} {desc}".lower() else "")
                )
                ok, bucket, reason = is_target_job(title, loc, tier, description=desc)
                if not ok:
                    continue
                out.append({
                    "id": make_job_id("teamtailor", company, link, link),
                    "source": "teamtailor",
                    "company": company,
                    "title": title,
                    "location": loc or "Remote",
                    "bucket": bucket,
                    "match_reason": reason,
                    "url": link,
                    "updated_at": pub,
                })
            if len(items) < per_page or new_in_page == 0:
                break
            offset += per_page
    except Exception as exc:
        print(f"[warn] teamtailor/{token}: {exc}", file=sys.stderr)
    return out


def poll_workday_entry(client: RateLimitedHttpClient, entry: dict[str, Any]) -> list[dict[str, Any]]:
    """Workday CXS: strict limit=20; cache total from offset=0 (offset>0 returns total=0)."""
    company = entry["company"]
    url = f"https://{entry['host']}/wday/cxs/{entry['tenant']}/{entry['site']}/jobs"
    out = []
    offset = 0
    limit = 20
    cached_total: int | None = None
    try:
        for _ in range(MAX_PAGES_SAFE):
            payload = {
                "appliedFacets": {},
                "limit": limit,
                "offset": offset,
                "searchText": entry.get("search", "Israel"),
            }
            headers = {
                "Origin": f"https://{entry['host']}",
                "Referer": f"https://{entry['host']}/en-US/{entry['site']}",
            }
            data = client.post_json(url, payload, headers=headers, host_delay=1.5, jitter=0.6).json()
            if offset == 0:
                cached_total = int(data.get("total") or 0)
            postings = data.get("jobPostings") or []
            if not postings:
                break
            for job in postings:
                title = job.get("title", "")
                loc = job.get("locationsText", "") or "Israel"
                ok, bucket, reason = is_target_job(title, loc, "il_global")
                if not ok:
                    continue
                ext_path = job.get("externalPath", "")
                job_url = f"https://{entry['host']}/en-US/{entry['site']}{ext_path}"
                out.append({
                    "id": make_job_id("workday", company, ext_path, job_url),
                    "source": "workday",
                    "company": company,
                    "title": title,
                    "location": loc,
                    "bucket": bucket,
                    "match_reason": reason,
                    "url": job_url,
                    "updated_at": job.get("postedOn", ""),
                })
            offset += len(postings)
            if cached_total is not None and offset >= cached_total:
                break
            if len(postings) < limit:
                break
    except Exception as exc:
        print(f"[warn] workday/{company}: {exc}", file=sys.stderr)
    return out


def poll_amazon_entry(client: RateLimitedHttpClient, entry: dict[str, Any]) -> list[dict[str, Any]]:
    company = entry.get("company", "Amazon Israel")
    country = entry.get("country", "ISR")
    tier = entry.get("tier", "il_global")
    out = []
    offset = 0
    limit = 100
    try:
        for _ in range(MAX_PAGES_SAFE):
            url = (
                f"https://www.amazon.jobs/en/search.json"
                f"?base_query=&country={urllib.parse.quote(country)}&result_limit={limit}&offset={offset}"
            )
            data = client.get(url).json()
            jobs = data.get("jobs") or []
            if not jobs:
                break
            for job in jobs:
                title = job.get("title", "")
                loc = job.get("normalized_location") or job.get("location") or "Israel"
                desc = " ".join(
                    filter(None, [job.get("description", ""), job.get("basic_qualifications", "")])
                )
                is_intern = bool(job.get("is_intern"))
                ok, bucket, reason = is_target_job(
                    title, loc, tier, description=desc, is_intern_flag=is_intern
                )
                if not ok:
                    continue
                job_url = urllib.parse.urljoin("https://www.amazon.jobs", job.get("job_path") or "")
                ext_id = str(job.get("id_icims") or job.get("id") or "")
                out.append({
                    "id": make_job_id("amazon", company, ext_id, job_url),
                    "source": "amazon_jobs",
                    "company": company,
                    "title": title,
                    "location": loc,
                    "bucket": bucket,
                    "match_reason": reason,
                    "url": job_url,
                    "description": strip_html(desc)[:1200],
                    "updated_at": job.get("updated_time") or job.get("posted_date") or "",
                })
            hits = int(data.get("hits") or 0)
            offset += len(jobs)
            if offset >= hits or len(jobs) < limit:
                break
    except Exception as exc:
        print(f"[warn] amazon/{country}: {exc}", file=sys.stderr)
    return out


def poll_breezyhr_entry(client: RateLimitedHttpClient, entry: dict[str, Any]) -> list[dict[str, Any]]:
    token = entry["token"]
    company = entry["company"]
    tier = entry.get("tier", "il_startup")
    url = f"https://{token}.breezy.hr/json"
    out = []
    try:
        data = client.get(url).json()
        for job in data if isinstance(data, list) else []:
            title = job.get("name", "")
            loc_obj = job.get("location") or {}
            loc = loc_obj.get("name") or f"{loc_obj.get('city', '')}, {(loc_obj.get('country') or {}).get('name', '')}".strip(", ")
            if loc_obj.get("is_remote") and "remote" not in loc.lower():
                loc = f"{loc} (Remote)".strip()
            ok, bucket, reason = is_target_job(title, loc, tier)
            if not ok:
                continue
            job_url = job.get("url", "")
            ext_id = str(job.get("id") or job.get("friendly_id") or "")
            out.append({
                "id": make_job_id("breezyhr", company, ext_id, job_url),
                "source": "breezyhr",
                "company": company,
                "title": title,
                "location": loc,
                "bucket": bucket,
                "match_reason": reason,
                "url": job_url,
                "updated_at": job.get("published_date", ""),
            })
    except Exception as exc:
        print(f"[warn] breezyhr/{token}: {exc}", file=sys.stderr)
    return out


def poll_rippling_entry(client: RateLimitedHttpClient, entry: dict[str, Any]) -> list[dict[str, Any]]:
    token = entry["token"]
    company = entry["company"]
    tier = entry.get("tier", "il_startup")
    out = []
    try:
        for page in range(MAX_PAGES_SAFE):
            url = f"https://ats.rippling.com/api/v2/board/{token}/jobs?page={page}"
            data = client.get(url).json()
            items = data.get("items", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
            if not items:
                break
            for job in items:
                title = job.get("name") or job.get("title") or ""
                loc = ", ".join(
                    w.get("label", "") for w in (job.get("workLocations") or []) if isinstance(w, dict)
                ) or str(job.get("location") or "")
                desc = job.get("description") or ""
                ok, bucket, reason = is_target_job(title, loc, tier, description=desc)
                if not ok:
                    continue
                job_url = job.get("url") or f"https://ats.rippling.com/{token}/jobs/{job.get('id', '')}"
                ext_id = str(job.get("id") or job.get("uuid") or "")
                out.append({
                    "id": make_job_id("rippling", company, ext_id, job_url),
                    "source": "rippling",
                    "company": company,
                    "title": title,
                    "location": loc,
                    "bucket": bucket,
                    "match_reason": reason,
                    "url": job_url,
                    "updated_at": job.get("updatedAt") or job.get("createdAt") or "",
                })
            if not isinstance(data, dict) or not data.get("nextPage"):
                break
    except Exception as exc:
        print(f"[warn] rippling/{token}: {exc}", file=sys.stderr)
    return out


def poll_recruitee_entry(client: RateLimitedHttpClient, entry: dict[str, Any]) -> list[dict[str, Any]]:
    token = entry["token"]
    company = entry["company"]
    tier = entry.get("tier", "il_startup")
    url = f"https://{token}.recruitee.com/api/offers/"
    out = []
    try:
        data = client.get(url).json()
        for job in data.get("offers", []):
            title = job.get("title", "")
            loc = job.get("location") or f"{job.get('city', '')}, {job.get('country', '')}".strip(", ")
            if job.get("remote") and "remote" not in loc.lower():
                loc = f"{loc} (Remote)".strip()
            desc = " ".join(filter(None, [job.get("description", ""), job.get("requirements", "")]))
            ok, bucket, reason = is_target_job(title, loc, tier, description=desc)
            if not ok:
                continue
            job_url = job.get("careers_url") or job.get("url") or ""
            ext_id = str(job.get("id") or job.get("slug") or "")
            out.append({
                "id": make_job_id("recruitee", company, ext_id, job_url),
                "source": "recruitee",
                "company": company,
                "title": title,
                "location": loc,
                "bucket": bucket,
                "match_reason": reason,
                "url": job_url,
                "updated_at": job.get("published_at") or job.get("created_at") or "",
            })
    except Exception as exc:
        print(f"[warn] recruitee/{token}: {exc}", file=sys.stderr)
    return out


def poll_pinpoint_entry(client: RateLimitedHttpClient, entry: dict[str, Any]) -> list[dict[str, Any]]:
    token = entry["token"]
    company = entry["company"]
    tier = entry.get("tier", "global_remote")
    url = f"https://{token}.pinpointhq.com/postings.json"
    out = []
    try:
        data = client.get(url).json()
        for job in data.get("data", []):
            title = job.get("title", "")
            loc_obj = job.get("location") or {}
            loc = loc_obj.get("name") or f"{loc_obj.get('city', '')}, {loc_obj.get('province', '')}".strip(", ")
            wp = job.get("workplace_type", "") or ""
            desc = job.get("description") or ""
            ok, bucket, reason = is_target_job(title, loc, tier, description=desc, workplace_type=wp)
            if not ok:
                continue
            job_url = job.get("url", "")
            ext_id = str(job.get("id", ""))
            out.append({
                "id": make_job_id("pinpoint", company, ext_id, job_url),
                "source": "pinpoint",
                "company": company,
                "title": title,
                "location": loc,
                "bucket": bucket,
                "match_reason": reason,
                "url": job_url,
                "updated_at": job.get("updated_at", ""),
            })
    except Exception as exc:
        print(f"[warn] pinpoint/{token}: {exc}", file=sys.stderr)
    return out


def poll_gem_entry(client: RateLimitedHttpClient, entry: dict[str, Any]) -> list[dict[str, Any]]:
    token = entry["token"]
    company = entry["company"]
    tier = entry.get("tier", "global_remote")
    url = f"https://api.gem.com/job_board/v0/{token}/job_posts/"
    out = []
    try:
        data = client.get(url).json()
        rows = data if isinstance(data, list) else data.get("results", [])
        for job in rows:
            title = job.get("title", "")
            loc = (job.get("location") or {}).get("name", "") if isinstance(job.get("location"), dict) else str(job.get("location") or "")
            wp = job.get("location_type", "") or ""
            desc = job.get("content") or job.get("content_plain") or ""
            ok, bucket, reason = is_target_job(title, loc, tier, description=desc, workplace_type=wp)
            if not ok:
                continue
            job_url = job.get("absolute_url", "")
            ext_id = str(job.get("id", ""))
            out.append({
                "id": make_job_id("gem", company, ext_id, job_url),
                "source": "gem",
                "company": company,
                "title": title,
                "location": loc,
                "bucket": bucket,
                "match_reason": reason,
                "url": job_url,
                "updated_at": job.get("updated_at", ""),
            })
    except Exception as exc:
        print(f"[warn] gem/{token}: {exc}", file=sys.stderr)
    return out


def poll_getro_api_entry(client: RateLimitedHttpClient, entry: dict[str, Any]) -> list[dict[str, Any]]:
    """Getro VC API: Accept: application/json, 0-indexed page, >=2.0s + jitter for Datadog WAF."""
    collection_id = entry["collection_id"]
    name = entry["name"]
    tier = entry.get("tier", "il_vc")
    url = f"https://api.getro.com/api/v2/collections/{collection_id}/search/jobs"
    out = []
    try:
        for page in range(10):
            payload = {"hitsPerPage": 20, "page": page, "filters": {}}
            data = client.post_json(url, payload, host_delay=2.0, jitter=0.7).json()
            results = (data.get("results") or {}).get("jobs", [])
            if not results:
                break
            for job in results:
                job_url = (job.get("url") or "").strip()
                if not job_url or is_forbidden_url(job_url):
                    continue
                title = job.get("title", "")
                org = (job.get("organization") or {}).get("name") or name
                raw_locs = []
                for field in ("locations", "searchable_locations"):
                    val = job.get(field)
                    if isinstance(val, list):
                        raw_locs.extend(str(x).strip() for x in val if x)
                    elif val:
                        raw_locs.append(str(val).strip())
                loc = ", ".join(dict.fromkeys(raw_locs))
                raw_wm = str(job.get("work_mode") or "").strip().lower()
                if raw_wm == "remote":
                    wp = "remote"
                elif raw_wm == "hybrid":
                    wp = "hybrid"
                elif raw_wm in {"on_site", "onsite"}:
                    wp = "onsite"
                else:
                    wp = raw_wm
                if (job.get("remote") or wp == "remote") and "remote" not in loc.lower():
                    loc = f"{loc} (Remote)".strip()
                seniority = str(job.get("seniority") or "").strip().lower()
                is_intern = "intern" in seniority
                skills = job.get("skills")
                skills_hint = ", ".join(str(x) for x in skills if x) if isinstance(skills, list) else ""
                ok, bucket, reason = is_target_job(
                    title,
                    loc,
                    tier,
                    description=skills_hint,
                    workplace_type=wp,
                    is_intern_flag=is_intern,
                )
                if not ok:
                    continue
                ext_id = str(job.get("id") or "")
                out.append({
                    "id": make_job_id("getro", org, ext_id, job_url),
                    "source": "getro_vc",
                    "company": org,
                    "title": title,
                    "location": loc or "Israel",
                    "bucket": bucket,
                    "match_reason": reason,
                    "url": job_url,
                    "updated_at": str(job.get("created_at") or ""),
                })
            if len(results) < 20:
                break
    except Exception as exc:
        print(f"[warn] getro_api/{collection_id}: {exc}", file=sys.stderr)
    return out


def poll_getro_sitemap_entry(client: RateLimitedHttpClient, entry: dict[str, Any]) -> list[dict[str, Any]]:
    """Lightweight XML sitemap scanner for Getro VC boards (e.g., Vertex Ventures IL, TLV Partners)."""
    name = entry["name"]
    sitemap_url = entry["sitemap_url"]
    tier = entry.get("tier", "il_vc")
    out = []
    try:
        raw = client.get(sitemap_url, accept="application/xml, text/xml, */*", host_delay=1.0).content
        root = ET.fromstring(raw)
        ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
        url_nodes = root.findall(".//sm:url", ns) or root.findall(".//url")
        for node in url_nodes:
            loc_el = node.find("sm:loc", ns)
            if loc_el is None:
                loc_el = node.find("loc")
            lastmod_el = node.find("sm:lastmod", ns)
            if lastmod_el is None:
                lastmod_el = node.find("lastmod")
            job_url = (loc_el.text or "").strip() if loc_el is not None else ""
            if "/jobs/" not in job_url:
                continue
            slug = urllib.parse.unquote(job_url.rstrip("/").split("/")[-1]).replace("-", " ")
            if not slug or slug.isdigit():
                continue
            ok, bucket, reason = is_target_job(slug, "Israel", tier)
            if not ok:
                continue
            out.append({
                "id": make_job_id("getro_sitemap", name, job_url, job_url),
                "source": "getro_vc_sitemap",
                "company": name,
                "title": slug.title()[:140],
                "location": "Israel",
                "bucket": bucket,
                "match_reason": reason,
                "url": job_url,
                "updated_at": (lastmod_el.text or "").strip() if lastmod_el is not None else "",
            })
    except Exception as exc:
        print(f"[warn] getro_sitemap/{name}: {exc}", file=sys.stderr)
    return out


def poll_telegram_entry(client: RateLimitedHttpClient, entry: dict[str, Any]) -> list[dict[str, Any]]:
    """Parse public Telegram web preview pages (`https://t.me/s/<channel>`) without API keys."""
    channel = entry["channel"]
    name = entry.get("name", channel)
    url = f"https://t.me/s/{channel}"
    msg_block_re = re.compile(
        r'data-post="(?P<post>[^"]+)"[\s\S]*?<div class="tgme_widget_message_text[^"]*"[^>]*>(?P<text>[\s\S]*?)</div>',
        re.IGNORECASE,
    )
    anchor_re = re.compile(r'<a[^>]+href="(https?://[^"]+)"[^>]*>([\s\S]*?)</a>', re.IGNORECASE)
    href_re = re.compile(r'href="(https?://[^"]+)"', re.IGNORECASE)
    digest_split_re = re.compile(r'(?:<i[^>]*>\s*)?<b>\s*🔹\s*</b>(?:\s*</i>)?|🔹', re.IGNORECASE)
    company_re = re.compile(r'🏢(?:\s*</b>(?:\s*</i>)?)?\s*(?:<a[^>]*>([\s\S]*?)</a>|([^<\n·]+))', re.IGNORECASE)
    loc_re = re.compile(r'📍(?:\s*</b>(?:\s*</i>)?)?\s*([^<\n]+)', re.IGNORECASE)
    today_iso = dt.datetime.now(dt.timezone.utc).date().isoformat()
    out = []
    try:
        body = client.get(url, accept="text/html", host_delay=0.5).text
        for match in msg_block_re.finditer(body):
            post_id = match.group("post")
            raw_html = match.group("text")
            if re.search(
                r"goozali on telegram|all our channels|interested in advertising|"
                r"buy me a coffee|t\.me/boost|פרסום בערוץ|תרומ",
                raw_html,
                re.IGNORECASE,
            ):
                continue

            if "🔹" in raw_html:
                parts = digest_split_re.split(raw_html)
                digest_header = strip_html(parts[0]).lower()
                is_junior_digest = bool(
                    re.search(r"\b(?:junior|student|entry|new\s*grad|intern)\b|ג['׳]?וניור|סטודנט|ללא\s+ני?סיון", digest_header)
                )
                for idx, block in enumerate(parts[1:], start=1):
                    item_url = ""
                    item_title = ""
                    for a_match in anchor_re.finditer(block):
                        cand_url = html.unescape(html.unescape(a_match.group(1))).strip()
                        if "t.me/" in cand_url.lower() or is_forbidden_url(cand_url):
                            continue
                        item_url = cand_url
                        item_title = strip_html(a_match.group(2))[:140]
                        break
                    if not item_url or not item_title:
                        continue
                    comp_match = company_re.search(block)
                    if comp_match:
                        raw_comp = comp_match.group(1) or comp_match.group(2) or ""
                        item_company = strip_html(raw_comp).strip(" ·|-\u200e\u200f")[:80] or name
                    else:
                        item_company = name
                    loc_match = loc_re.search(block)
                    item_loc = strip_html(loc_match.group(1)).strip(" ·|-\u200e\u200f")[:80] if loc_match else "Israel"
                    if not item_loc:
                        item_loc = "Israel"
                    block_desc = strip_html(block)
                    if is_junior_digest:
                        # Require a tech title inside curated junior digests so non-tech junior roles (e.g. economist) stay out
                        if not TECH_TITLE_RE.search(item_title):
                            continue
                        block_desc = f"junior entry-level {block_desc}"
                    ok, bucket, reason = is_target_job(
                        item_title,
                        item_loc,
                        "il_tech",
                        description=block_desc,
                    )
                    if not ok:
                        continue
                    out.append({
                        "id": make_job_id("telegram", channel, f"{post_id}_{idx}", item_url),
                        "source": "telegram_public",
                        "company": item_company,
                        "title": item_title,
                        "location": item_loc,
                        "bucket": bucket,
                        "match_reason": reason,
                        "url": item_url,
                        "updated_at": today_iso,
                    })
                continue

            clean_text = strip_html(raw_html)
            bold_at = re.search(r"<b>([\s\S]*?)</b>\s+at\s+([^<\n]+)", raw_html, re.IGNORECASE)
            if bold_at:
                title = strip_html(bold_at.group(1))[:140]
                company = strip_html(bold_at.group(2))[:80]
            else:
                title = clean_text[:140]
                company = name
            ok, bucket, reason = is_target_job(title, "Israel", "il_tech", description=clean_text)
            if not ok:
                continue
            links = [
                html.unescape(html.unescape(u)).strip()
                for u in href_re.findall(raw_html)
                if "t.me/" not in u.lower() and not is_forbidden_url(html.unescape(html.unescape(u)).strip())
            ]
            job_url = links[0] if links else f"https://t.me/{post_id}"
            out.append({
                "id": make_job_id("telegram", channel, post_id, job_url),
                "source": "telegram_public",
                "company": company,
                "title": title,
                "location": "Israel",
                "bucket": bucket,
                "match_reason": reason,
                "url": job_url,
                "updated_at": today_iso,
            })
    except Exception as exc:
        print(f"[warn] telegram/{channel}: {exc}", file=sys.stderr)
    return out


def poll_rss_or_api_entry(
    client: RateLimitedHttpClient,
    entry: dict[str, Any],
    now_utc: dt.datetime,
) -> list[dict[str, Any]]:
    name = entry["name"]
    url = entry["url"]
    kind = entry["type"]
    out = []
    try:
        if kind == "remotive_json" and now_utc.hour not in (0, 6, 12, 18):
            return []

        if kind == "rss":
            raw = client.get(url, accept="application/rss+xml, application/xml, */*").content.lstrip()
            try:
                root = ET.fromstring(raw)
            except ET.ParseError:
                fixed = re.sub(
                    r"&(?![a-zA-Z0-9#]+;)",
                    "&amp;",
                    raw.decode("utf-8", errors="ignore"),
                ).lstrip()
                root = ET.fromstring(fixed.encode("utf-8"))
            for item in root.findall(".//item")[:60]:
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                pub = (item.findtext("pubDate") or "").strip()
                desc = (item.findtext("description") or "").strip()
                tier = "il_tech" if "secrettelaviv" in url else "global_remote"
                loc = "Israel" if tier == "il_tech" else "Remote"
                ok, bucket, reason = is_target_job(title, loc, tier, description=desc)
                if not ok:
                    continue
                out.append({
                    "id": make_job_id("rss", name, link, link),
                    "source": "rss",
                    "company": name,
                    "title": title,
                    "location": loc,
                    "bucket": bucket,
                    "match_reason": reason,
                    "url": link,
                    "updated_at": pub,
                })

        elif kind == "himalayas_json":
            # Council Agent 1 live-verified: Himalayas paginates via cursor=nextCursor (NOT ?page=)
            cursor: str | None = None
            seen_cursors: set[str] = set()
            for _ in range(5):
                req_url = f"{url}&cursor={urllib.parse.quote(cursor)}" if cursor else url
                data = client.get(req_url, host_delay=0.5).json()
                jobs = data.get("jobs", [])
                if not jobs:
                    break
                for job in jobs:
                    title = job.get("title", "")
                    locs = job.get("locationRestrictions") or []
                    loc = ", ".join(locs) if locs else "Worldwide Remote"
                    desc = job.get("description") or job.get("excerpt") or ""
                    ok, bucket, reason = is_target_job(title, loc, "global_remote", description=desc)
                    if not ok:
                        continue
                    job_url = job.get("applicationLink") or job.get("guid") or ""
                    ext_id = str(job.get("guid") or job_url)
                    out.append({
                        "id": make_job_id("himalayas", job.get("companyName", name), ext_id, job_url),
                        "source": "himalayas",
                        "company": job.get("companyName", name),
                        "title": title,
                        "location": loc,
                        "bucket": bucket,
                        "match_reason": reason,
                        "url": job_url,
                        "updated_at": str(job.get("pubDate", "")),
                    })
                next_cur = data.get("nextCursor")
                if not next_cur or next_cur in seen_cursors:
                    break
                seen_cursors.add(next_cur)
                cursor = next_cur

        elif kind == "remoteok_json":
            data = client.get(url, host_delay=1.0).json()
            rows = data[1:] if isinstance(data, list) and len(data) > 1 else []
            for job in rows:
                if not isinstance(job, dict) or not job.get("position"):
                    continue
                title = job.get("position", "")
                loc = job.get("location", "") or "Worldwide Remote"
                desc = job.get("description", "") or ""
                ok, bucket, reason = is_target_job(title, loc, "global_remote", description=desc)
                if not ok:
                    continue
                # Preserve direct remoteok.com URL per RemoteOK free API attribution terms
                job_url = job.get("url") or job.get("apply_url") or ""
                ext_id = str(job.get("id") or job.get("slug") or "")
                out.append({
                    "id": make_job_id("remoteok", job.get("company", name), ext_id, job_url),
                    "source": "remoteok",
                    "company": job.get("company", name),
                    "title": title,
                    "location": loc,
                    "bucket": bucket,
                    "match_reason": reason,
                    "url": job_url,
                    "updated_at": job.get("date", ""),
                })

        elif kind == "workingnomads_json":
            data = client.get(url, host_delay=0.5).json()
            for job in data if isinstance(data, list) else []:
                title = job.get("title", "")
                loc = job.get("location", "") or "Remote"
                desc = job.get("description", "") or ""
                ok, bucket, reason = is_target_job(title, loc, "global_remote", description=desc)
                if not ok:
                    continue
                job_url = job.get("url", "")
                out.append({
                    "id": make_job_id("workingnomads", job.get("company_name", name), job_url, job_url),
                    "source": "workingnomads",
                    "company": job.get("company_name", name),
                    "title": title,
                    "location": loc,
                    "bucket": bucket,
                    "match_reason": reason,
                    "url": job_url,
                    "updated_at": job.get("pub_date", ""),
                })

        elif kind == "remotive_json":
            data = client.get(url, host_delay=35.0).json()
            for job in data.get("jobs", []):
                title = job.get("title", "")
                loc = job.get("candidate_required_location", "") or "Remote"
                desc = job.get("description", "") or ""
                ok, bucket, reason = is_target_job(title, loc, "global_remote", description=desc)
                if not ok:
                    continue
                job_url = job.get("url", "")
                out.append({
                    "id": make_job_id("remotive", job.get("company_name", name), str(job.get("id", "")), job_url),
                    "source": "remotive",
                    "company": job.get("company_name", name),
                    "title": title,
                    "location": loc,
                    "bucket": bucket,
                    "match_reason": reason,
                    "url": job_url,
                    "updated_at": job.get("publication_date", ""),
                })

        elif kind == "jobicy_v24_json":
            cursor = None
            seen_cursors = set()
            for _ in range(5):
                req_url = f"{url}&cursor={urllib.parse.quote(cursor)}" if cursor else url
                data = client.get(req_url, host_delay=0.5).json()
                jobs = data.get("jobs", [])
                if not jobs:
                    break
                for job in jobs:
                    title = job.get("jobTitle", "")
                    loc = job.get("jobGeo", "") or "EMEA Remote"
                    desc = job.get("jobDescription") or job.get("jobExcerpt") or ""
                    ok, bucket, reason = is_target_job(title, loc, "global_remote", description=desc)
                    if not ok:
                        continue
                    job_url = job.get("url", "")
                    out.append({
                        "id": make_job_id("jobicy", job.get("companyName", name), str(job.get("id", "")), job_url),
                        "source": "jobicy",
                        "company": job.get("companyName", name),
                        "title": title,
                        "location": loc,
                        "bucket": bucket,
                        "match_reason": reason,
                        "url": job_url,
                        "updated_at": job.get("pubDate", ""),
                    })
                next_cur = data.get("nextCursor")
                if not data.get("hasMore") or not next_cur or next_cur in seen_cursors:
                    break
                seen_cursors.add(next_cur)
                cursor = next_cur

        elif kind == "arbeitnow_json":
            for page in range(1, 4):
                paged_url = f"{url}?page={page}"
                data = client.get(paged_url, host_delay=0.5).json()
                rows = data.get("data", [])
                if not rows:
                    break
                for job in rows:
                    title = job.get("title", "")
                    loc = job.get("location", "") or ""
                    if job.get("remote") and "remote" not in loc.lower():
                        loc = f"{loc} (Remote)".strip()
                    desc = job.get("description", "") or ""
                    ok, bucket, reason = is_target_job(title, loc, "global_remote", description=desc)
                    if not ok:
                        continue
                    job_url = job.get("url", "")
                    slug = str(job.get("slug", ""))
                    out.append({
                        "id": make_job_id("arbeitnow", job.get("company_name", name), slug, job_url),
                        "source": "arbeitnow",
                        "company": job.get("company_name", name),
                        "title": title,
                        "location": loc,
                        "bucket": bucket,
                        "match_reason": reason,
                        "url": job_url,
                        "updated_at": str(job.get("created_at", "")),
                    })
                if not (data.get("links") or {}).get("next"):
                    break

        elif kind == "hn_algolia_json":
            story_data = client.get(url, host_delay=0.5).json()
            hits = story_data.get("hits", [])
            if not hits:
                return []
            story_id = hits[0].get("objectID")
            if not story_id:
                return []
            for page in range(3):
                comments_url = (
                    f"https://hn.algolia.com/api/v1/search_by_date"
                    f"?tags=comment,story_{story_id}&hitsPerPage=100&page={page}"
                )
                c_data = client.get(comments_url, host_delay=0.5).json()
                c_hits = c_data.get("hits", [])
                if not c_hits:
                    break
                for comment in c_hits:
                    raw_text = comment.get("comment_text") or ""
                    clean = strip_html(raw_text)
                    if not clean:
                        continue
                    first_line = clean.split("|")[0][:120]
                    loc_hint = "Israel" if ISRAEL_LOC_RE.search(clean) else ("Remote" if "remote" in clean.lower() else "")
                    if not loc_hint:
                        continue
                    ok, bucket, reason = is_target_job(clean[:180], loc_hint, "global_remote", description=clean)
                    if not ok:
                        continue
                    cid = str(comment.get("objectID", ""))
                    job_url = f"https://news.ycombinator.com/item?id={cid}"
                    out.append({
                        "id": make_job_id("hn_hiring", first_line[:40], cid, job_url),
                        "source": "hn_whos_hiring",
                        "company": first_line[:60],
                        "title": clean[:140],
                        "location": loc_hint,
                        "bucket": bucket,
                        "match_reason": reason,
                        "url": job_url,
                        "updated_at": comment.get("created_at", ""),
                    })
                if page + 1 >= int(c_data.get("nbPages") or 1):
                    break

    except Exception as exc:
        print(f"[warn] feed/{name}: {exc}", file=sys.stderr)
    return out


def push_webhook(client: RateLimitedHttpClient, payload: dict[str, Any]) -> None:
    webhook_url = (
        os.environ.get("WORKER_WEBHOOK_URL")
        or os.environ.get("JOB_RADAR_WEBHOOK_URL")
        or ""
    ).strip()
    diff_url = os.environ.get("WORKER_DIFF_WEBHOOK_URL", "").strip()
    secret = (
        os.environ.get("WORKER_INGEST_TOKEN")
        or os.environ.get("JOB_RADAR_WEBHOOK_SECRET")
        or ""
    ).strip()
    headers = {"Authorization": f"Bearer {secret}"} if secret else {}

    new_jobs = payload.get("new_jobs") or []
    vanished_jobs = payload.get("vanished_jobs") or []

    if webhook_url and new_jobs:
        try:
            validate_webhook_url(webhook_url)
            client.post_json(
                webhook_url,
                {"source": "ATS Poller v16.1", "jobs": new_jobs},
                headers=headers,
            )
            print(f"[info] Pushed {len(new_jobs)} new jobs to ingest webhook")
        except Exception as exc:
            print(f"[warn] Webhook ingest push failed: {exc}", file=sys.stderr)

    if diff_url and vanished_jobs:
        try:
            validate_webhook_url(diff_url)
            client.post_json(
                diff_url,
                {
                    "vanished_jobs": [
                        {"id": j["id"], "url": j["url"]}
                        for j in vanished_jobs
                        if isinstance(j, dict) and j.get("id")
                    ]
                },
                headers=headers,
            )
            print(f"[info] Pushed {len(vanished_jobs)} vanished jobs to diff webhook")
        except Exception as exc:
            print(f"[warn] Webhook diff push failed: {exc}", file=sys.stderr)


def run_poller(
    registry_path: Path,
    state_dir: Path,
    known_filename: str = "known_jobs.json",
    dry_run: bool = False,
    skip_workday: bool = False,
) -> dict[str, Any]:
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    if not dry_run:
        state_dir.mkdir(parents=True, exist_ok=True)
    known_path = state_dir / known_filename

    prev_jobs: dict[str, dict[str, Any]] = {}
    if known_path.exists():
        prev_jobs = json.loads(known_path.read_text(encoding="utf-8"))
    known_ids = set(prev_jobs.keys())

    client = RateLimitedHttpClient(min_host_interval=0.25)
    now_utc = dt.datetime.now(dt.timezone.utc)
    tasks: list[tuple[Any, tuple[Any, ...]]] = []

    for e in registry.get("greenhouse", []):
        tasks.append((poll_greenhouse_entry, (client, e)))
    for e in registry.get("ashby", []):
        tasks.append((poll_ashby_entry, (client, e)))
    for e in registry.get("lever", []):
        tasks.append((poll_lever_entry, (client, e)))
    for e in registry.get("comeet", []):
        tasks.append((poll_comeet_entry, (client, e)))
    for e in registry.get("smartrecruiters", []):
        tasks.append((poll_smartrecruiters_entry, (client, e, known_ids)))
    for e in registry.get("workable", []):
        tasks.append((poll_workable_entry, (client, e)))
    for e in registry.get("teamtailor", []):
        tasks.append((poll_teamtailor_entry, (client, e)))
    if not skip_workday:
        for e in registry.get("workday_cxs", []):
            tasks.append((poll_workday_entry, (client, e)))
    for e in registry.get("amazon_jobs", []):
        tasks.append((poll_amazon_entry, (client, e)))
    for e in registry.get("breezyhr", []):
        tasks.append((poll_breezyhr_entry, (client, e)))
    for e in registry.get("rippling", []):
        tasks.append((poll_rippling_entry, (client, e)))
    for e in registry.get("recruitee", []):
        tasks.append((poll_recruitee_entry, (client, e)))
    for e in registry.get("pinpoint", []):
        tasks.append((poll_pinpoint_entry, (client, e)))
    for e in registry.get("gem", []):
        tasks.append((poll_gem_entry, (client, e)))
    for e in registry.get("getro_vc_api", []):
        tasks.append((poll_getro_api_entry, (client, e)))
    for e in registry.get("getro_vc_sitemaps", []):
        tasks.append((poll_getro_sitemap_entry, (client, e)))
    for e in registry.get("telegram_public", []):
        tasks.append((poll_telegram_entry, (client, e)))
    for e in registry.get("rss_and_public_apis", []):
        tasks.append((poll_rss_or_api_entry, (client, e, now_utc)))

    all_found: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = [pool.submit(fn, *args) for fn, args in tasks]
        for fut in as_completed(futures):
            try:
                all_found.extend(fut.result())
            except Exception as exc:
                print(f"[warn] worker task failed: {exc}", file=sys.stderr)

    now_iso = now_utc.isoformat()
    curr_jobs: dict[str, dict[str, Any]] = {}
    for job in all_found:
        jid = job["id"]
        if job.get("company"):
            job["company"] = normalize_company_name(job["company"])
        job["last_seen_utc"] = now_iso
        job["first_seen_utc"] = prev_jobs.get(jid, {}).get("first_seen_utc", now_iso)
        curr_jobs[jid] = job

    # Absolute + Relative Circuit Breaker: protects both large (>=50) and mid-sized (>=10) snapshots
    tripped = (len(prev_jobs) >= 50 and len(curr_jobs) < 10) or (
        len(prev_jobs) >= 10 and len(curr_jobs) < int(len(prev_jobs) * 0.2)
    )
    if tripped:
        print(
            f"[warn] Circuit breaker tripped: curr={len(curr_jobs)} vs prev={len(prev_jobs)}. Preserving snapshot.",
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

    summary = {
        "run_utc": now_iso,
        "circuit_breaker": False,
        "total_active": len(curr_jobs),
        "new_count": len(new_jobs),
        "vanished_count": len(vanished_jobs),
        "new_jobs": new_jobs,
        "vanished_jobs": vanished_jobs,
    }
    if dry_run:
        by_src: dict[str, int] = {}
        by_bucket: dict[str, int] = {}
        by_reason: dict[str, int] = {}
        for j in curr_jobs.values():
            by_src[j["source"]] = by_src.get(j["source"], 0) + 1
            by_bucket[j["bucket"]] = by_bucket.get(j["bucket"], 0) + 1
            by_reason[j.get("match_reason", "?")] = by_reason.get(j.get("match_reason", "?"), 0) + 1
        print(
            f"[dry-run] Active 0-2/0-3 YOE jobs: {len(curr_jobs)} | New: {len(new_jobs)} | Vanished: {len(vanished_jobs)}"
        )
        print(f"[dry-run] By source: {dict(sorted(by_src.items()))}")
        print(f"[dry-run] By bucket: {by_bucket} | By reason: {by_reason}")
        return summary

    known_path.write_text(json.dumps(curr_jobs, ensure_ascii=False, indent=2), encoding="utf-8")
    (state_dir / "new_jobs.json").write_text(json.dumps(new_jobs, ensure_ascii=False, indent=2), encoding="utf-8")
    (state_dir / "vanished_jobs.json").write_text(
        json.dumps(vanished_jobs, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        f"[ok] Active 0-2/0-3 YOE jobs: {len(curr_jobs)} | New: {len(new_jobs)} | Vanished: {len(vanished_jobs)}"
    )
    if new_jobs or vanished_jobs:
        push_webhook(client, summary)
    return summary


def main(argv: list[str] | None = None) -> int:
    base_dir = Path(__file__).resolve().parent
    default_reg = base_dir / "ats_registry_v16.json"
    if not default_reg.exists():
        default_reg = base_dir / "ats_registry.json"
    parser = argparse.ArgumentParser(description="Job Radar v16.1 Master ATS Poller")
    parser.add_argument("--registry", default=str(default_reg), help="Path to ATS registry JSON")
    parser.add_argument(
        "--state",
        default=str(base_dir / "state" / "known_jobs.json"),
        help="Path to state directory or known_jobs.json file",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run live poll without modifying state files or pushing webhooks",
    )
    parser.add_argument(
        "--skip-workday",
        action="store_true",
        default=os.environ.get("SKIP_WORKDAY", "").strip().lower() in {"1", "true", "yes"},
        help="Skip Workday CXS entries (e.g., on CI where Azure IPs hit HTTP 429)",
    )
    args = parser.parse_args(argv)
    state_arg = Path(args.state)
    if state_arg.suffix.lower() == ".json":
        state_dir = state_arg.parent
        known_name = state_arg.name
    else:
        state_dir = state_arg
        known_name = "known_jobs.json"
    run_poller(
        Path(args.registry),
        state_dir,
        known_filename=known_name,
        dry_run=args.dry_run,
        skip_workday=args.skip_workday,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
