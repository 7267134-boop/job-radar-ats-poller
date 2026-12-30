#!/usr/bin/env python3
"""
Job Radar v16.1 — Comprehensive Automated Test Suite (Python)
Covers ALL 4-Agent Shabbat Council QA findings across:
  - ats_registry_v16.json
  - poll_ats_v2.py
  - poll_drushim.py
  - poll_il_boards.py
"""

import datetime as dt
import json
import os
import sys
import unittest
from unittest.mock import MagicMock

KIT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if KIT_DIR not in sys.path:
    sys.path.insert(0, KIT_DIR)

import poll_ats_v2 as ats
import poll_drushim as drushim
import poll_il_boards as il_boards
import shabbat_guard


def make_mock_response(json_data=None, text_data="", status_code=200):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = json_data
    resp.text = text_data
    resp.content = text_data.encode("utf-8") if isinstance(text_data, str) else text_data
    return resp


class TestRegistryIntegrity(unittest.TestCase):
    def setUp(self):
        reg_path = os.path.join(KIT_DIR, "ats_registry_v16.json")
        with open(reg_path, "r", encoding="utf-8") as fh:
            self.reg = json.load(fh)

    def test_registry_has_expected_structure_and_size(self):
        self.assertEqual(self.reg.get("schema_version"), "16.1")
        total = sum(len(v) for k, v in self.reg.items() if isinstance(v, list))
        self.assertGreaterEqual(total, 100)

    def test_no_forbidden_hosts_in_registry(self):
        for k, v in self.reg.items():
            if not isinstance(v, list):
                continue
            for entry in v:
                if not isinstance(entry, dict):
                    continue
                for key in ("url", "endpoint", "sitemap_url", "careers_url"):
                    val = entry.get(key)
                    if val:
                        # Must not raise ValueError
                        ats.check_forbidden_url(val)


class TestSecurityAndGuards(unittest.TestCase):
    def test_forbidden_host_detection_exact_and_subdomain(self):
        for bad in (
            "https://www.alljobs.co.il/SearchResultsGuest.aspx",
            "https://misrotech.com/jobs",
            "https://il.indeed.com/jobs?q=junior",
            "https://www.glassdoor.com/Job/index.htm",
            "https://goozali.com/jobs",
        ):
            with self.assertRaises(ValueError, msg=f"Should block {bad}"):
                ats.check_forbidden_url(bad)

        # Allowed URLs must not raise
        ats.check_forbidden_url("https://boards-api.greenhouse.io/v1/boards/wiz/jobs")
        ats.check_forbidden_url("https://www.drushim.co.il/jobs/cat6/")

    def test_webhook_validation_blocks_http_and_private_ips(self):
        # Valid HTTPS public webhook must not raise
        ats.validate_webhook_url("https://job-radar.example.workers.dev/api/ingest")
        for bad in (
            "http://job-radar.example.workers.dev/api/ingest",
            "https://127.0.0.1/api/ingest",
            "https://localhost/api/ingest",
            "https://169.254.169.254/latest/meta-data",
            "https://10.0.0.1/api",
            "https://192.168.1.1/api",
            "",
        ):
            with self.assertRaises(ValueError, msg=f"Should block webhook {bad}"):
                ats.validate_webhook_url(bad)


class TestFilterPrecisionAndMagicKeywords(unittest.TestCase):
    def test_cpp_csharp_dotnet_boundaries(self):
        self.assertTrue(ats.is_target_job("Junior C++ Developer", "Tel Aviv, Israel", "il_tech", "0-2 years")[0])
        self.assertTrue(ats.is_target_job("C# / .NET Student Developer", "Herzliya, Israel", "il_tech", "")[0])
        self.assertTrue(ats.is_target_job("מפתח C++ מתחיל", "תל אביב", "il_tech", "ללא נסיון")[0])

    def test_hebrew_prefixes_geresh_gershayim_single_yod(self):
        self.assertTrue(ats.is_target_job("משרת סטודנט לפיתוח תוכנה", "תל אביב", "il_tech", "")[0])
        self.assertTrue(ats.is_target_job("לסטודנטים למדעי המחשב - פיתוח", "חיפה", "il_tech", "")[0])
        self.assertTrue(ats.is_target_job("ג׳וניור QA Automation", "רמת גן", "il_tech", "ללא נסיון")[0])
        self.assertTrue(ats.is_target_job("בוגר/ת מדעי המחשב / חייל משוחרר", "תל אביב", "il_tech", "")[0])
        self.assertTrue(ats.is_target_job("SOC Analyst Tier 1", "Petah Tikva, Israel", "il_cyber", "")[0])
        # Senior Hebrew with gershayim MUST be rejected
        self.assertFalse(ats.is_target_job("ר״צ פיתוח תוכנה", "תל אביב", "il_tech", "")[0])
        self.assertFalse(ats.is_target_job("סמנכ״ל טכנולוגיות", "תל אביב", "il_tech", "")[0])
        self.assertFalse(ats.is_target_job("מנהל פיתוח בכיר", "תל אביב", "il_tech", "")[0])

    def test_yoe_nuance_allows_0_to_3_and_rejects_3_plus(self):
        self.assertFalse(ats.is_senior_yoe("Looking for 0-3 years of experience in Python"))
        self.assertFalse(ats.is_senior_yoe("1-3 years experience in QA or SOC"))
        self.assertFalse(ats.is_senior_yoe("3+ years of B.Sc. study in Computer Science"))
        self.assertTrue(ats.is_senior_yoe("Requires 3+ years of hands-on experience in Go"))
        self.assertTrue(ats.is_senior_yoe("Minimum 4 years of production experience"))
        self.assertTrue(ats.is_senior_yoe("2-5 years of software engineering experience"))
        self.assertTrue(ats.is_senior_yoe("לפחות 3 שנות ניסיון בפיתוח"))

    def test_student_intern_exemptions_and_soft_senior_rules(self):
        self.assertFalse(ats.is_senior_title("Product Manager Intern"))
        self.assertFalse(ats.is_senior_title("IT Support Staff - Student"))
        self.assertTrue(ats.is_senior_title("Senior Software Engineer"))
        self.assertTrue(ats.is_senior_title("Staff Security Engineer"))
        self.assertTrue(ats.is_senior_title("Mid-Level Backend Engineer"))
        self.assertTrue(ats.is_senior_title("SOC Analyst Tier 3"))
        self.assertTrue(ats.is_senior_title("Principal Architect"))

    def test_location_and_us_only_filtering(self):
        self.assertTrue(ats.is_target_job("Junior Software Engineer", "Tel Aviv, Israel", "il_tech", "")[0])
        self.assertTrue(ats.is_target_job("Junior Backend Engineer", "Remote - EMEA", "global_remote", "")[0])
        self.assertFalse(ats.is_target_job("Junior Software Engineer", "Remote - US Only", "global_remote", "")[0])
        self.assertFalse(ats.is_target_job("Junior Software Engineer", "San Francisco, CA", "global_remote", "")[0])

    def test_non_tech_noise_rejected(self):
        self.assertFalse(ats.is_target_job("Junior Accountant", "Tel Aviv, Israel", "il_tech", "")[0])
        self.assertFalse(ats.is_target_job("Sales Intern", "Tel Aviv, Israel", "il_tech", "")[0])
        self.assertFalse(ats.is_target_job("Associate Attorney", "Tel Aviv, Israel", "il_tech", "")[0])


class TestApiAndPaginationFixes(unittest.TestCase):
    def test_greenhouse_double_escaped_html_unescape(self):
        client = MagicMock()
        client.get.return_value = make_mock_response(
            {
                "jobs": [
                    {
                        "id": 101,
                        "title": "Software Engineer",
                        "location": {"name": "Tel Aviv, Israel"},
                        "absolute_url": "https://boards.greenhouse.io/acme/jobs/101",
                        "content": "&lt;p&gt;Requires 5+ years of experience&lt;/p&gt;",
                    },
                    {
                        "id": 102,
                        "title": "Junior QA Engineer",
                        "location": {"name": "Tel Aviv, Israel"},
                        "absolute_url": "https://boards.greenhouse.io/acme/jobs/102",
                        "content": "&lt;p&gt;0-2 years of experience in Python&lt;/p&gt;",
                    },
                ]
            }
        )
        entry = {"company": "Acme", "token": "acme", "tier": "il_tech"}
        jobs = ats.poll_greenhouse_entry(client, entry)
        urls = [j["url"] for j in jobs]
        self.assertNotIn("https://boards.greenhouse.io/acme/jobs/101", urls)
        self.assertIn("https://boards.greenhouse.io/acme/jobs/102", urls)

    def test_comeet_token_equals_uid_guard_skips_bad_call(self):
        client = MagicMock()
        entry = {
            "company": "BadComeet",
            "company_uid": "43.001",
            "token": "43.001",
            "tier": "il_unicorn",
        }
        jobs = ats.poll_comeet_entry(client, entry)
        self.assertEqual(jobs, [])
        client.get.assert_not_called()

    def test_himalayas_cursor_pagination(self):
        client = MagicMock()
        client.get.side_effect = [
            make_mock_response(
                {
                    "jobs": [
                        {
                            "guid": "h1",
                            "title": "Junior Backend Developer",
                            "companyName": "CloudCo",
                            "locationRestrictions": ["EMEA"],
                            "applicationLink": "https://himalayas.app/jobs/1",
                            "description": "0-2 years experience",
                        }
                    ],
                    "nextCursor": "cur_page_2",
                }
            ),
            make_mock_response(
                {
                    "jobs": [
                        {
                            "guid": "h2",
                            "title": "QA Engineer Intern",
                            "companyName": "CloudCo",
                            "locationRestrictions": ["Israel"],
                            "applicationLink": "https://himalayas.app/jobs/2",
                            "description": "Student role",
                        }
                    ],
                    "nextCursor": None,
                }
            ),
        ]
        entry = {
            "name": "Himalayas",
            "type": "himalayas_json",
            "url": "https://himalayas.app/jobs/api?seniority=Entry-level&limit=20",
        }
        now_utc = dt.datetime(2026, 12, 29, 12, 0, tzinfo=dt.timezone.utc)
        jobs = ats.poll_rss_or_api_entry(client, entry, now_utc)
        self.assertEqual(len(jobs), 2)
        self.assertEqual(client.get.call_count, 2)

    def test_amazon_urljoin_and_is_intern(self):
        client = MagicMock()
        client.get.return_value = make_mock_response(
            {
                "jobs": [
                    {
                        "id_icims": "2888123",
                        "title": "Software Development Engineer Intern",
                        "location": "IL, Tel Aviv",
                        "job_path": "/en/jobs/2888123/sde-intern",
                        "basic_qualifications": "Currently enrolled in B.Sc.",
                    }
                ]
            }
        )
        entry = {"company": "Amazon Israel", "country": "ISR", "tier": "il_global"}
        jobs = ats.poll_amazon_entry(client, entry)
        self.assertEqual(len(jobs), 1)
        self.assertTrue(jobs[0]["url"].startswith("https://www.amazon.jobs/en/jobs/2888123"))

    def test_workday_offset_pagination_handles_zero_total_on_page2(self):
        client = MagicMock()
        client.post_json.side_effect = [
            make_mock_response(
                {
                    "total": 25,
                    "jobPostings": [
                        {
                            "title": f"Junior Software Engineer {i}",
                            "locationsText": "Tel Aviv, Israel",
                            "externalPath": f"/job/tel-aviv/jse-{i}",
                        }
                        for i in range(20)
                    ],
                }
            ),
            make_mock_response(
                {
                    "total": 0,  # Workday quirk: total=0 on offset>0
                    "jobPostings": [
                        {
                            "title": "Junior QA Engineer 21",
                            "locationsText": "Tel Aviv, Israel",
                            "externalPath": "/job/tel-aviv/jqa-21",
                        }
                    ],
                }
            ),
        ]
        entry = {
            "company": "WDTest",
            "host": "wd5.myworkdayjobs.com",
            "tenant": "acme",
            "site": "careers",
            "search": "Israel",
        }
        jobs = ats.poll_workday_entry(client, entry)
        self.assertEqual(len(jobs), 21)

    def test_workable_skips_internal_and_unpublished(self):
        client = MagicMock()
        client.post_json.return_value = make_mock_response(
            {
                "results": [
                    {
                        "shortcode": "PUB1",
                        "title": "Junior DevOps Engineer",
                        "location": {"country": "Israel", "city": "Tel Aviv"},
                        "isInternal": False,
                        "published": "2026-12-28T10:00:00Z",
                    },
                    {
                        "shortcode": "INT1",
                        "title": "Junior DevOps Engineer Internal",
                        "location": {"country": "Israel", "city": "Tel Aviv"},
                        "isInternal": True,
                        "published": "2026-12-28T10:00:00Z",
                    },
                ],
                "nextPage": None,
            }
        )
        entry = {"company": "WorkableCo", "token": "workableco", "tier": "il_startup"}
        jobs = ats.poll_workable_entry(client, entry)
        self.assertEqual(len(jobs), 1)
        self.assertIn("PUB1", jobs[0]["url"])


class TestDrushimAndIlBoards(unittest.TestCase):
    def test_drushim_url_builder_experience_and_page(self):
        u1 = drushim.build_drushim_url("cat6", 1)
        u2 = drushim.build_drushim_url("cat6", 2)
        self.assertIn("experience=1-2", u1)
        self.assertIn("page=1", u1)
        self.assertIn("experience=1-2", u2)
        self.assertIn("page=2", u2)

    def test_drushim_cat6_rejects_non_tech_title(self):
        ok_bad, _ = drushim.is_valid_drushim_job(
            "מנהל חשבונות מתחיל",
            "חברה כללית",
            "ללא ניסיון",
            require_tech_title=True,
        )
        self.assertFalse(ok_bad)
        ok_good, _ = drushim.is_valid_drushim_job(
            "מפתח Python ג׳וניור",
            "חברת הייטק",
            "ללא ניסיון",
            require_tech_title=True,
        )
        self.assertTrue(ok_good)

    def test_ethosia_numeric_id_and_trailing_slash_sitemap(self):
        xml = b"""<?xml version="1.0" encoding="UTF-8"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url><loc>https://www.ethosia.co.il/content/junior-python-developer-12345/</loc></url>
          <url><loc>https://www.ethosia.co.il/content/senior-vp-engineering-99999/</loc></url>
          <url><loc>https://www.ethosia.co.il/content/junior-accountant-11111/</loc></url>
        </urlset>"""
        jobs = il_boards.parse_xml_sitemap(xml, "Ethosia IL", "/content/")
        self.assertEqual(len(jobs), 1)
        self.assertIn("junior-python-developer", jobs[0]["url"])

    def test_drushim_next_data_parsing_and_filters(self):
        payload = {
            "props": {
                "pageProps": {
                    "dehydratedState": {
                        "queries": [
                            {
                                "queryKey": ["search-results", {"catdir": 6, "experience": "1-2"}],
                                "state": {
                                    "data": {
                                        "pages": [
                                            {
                                                "count": 28,
                                                "jobs": [
                                                    {
                                                        "id": "39001122",
                                                        "title": "מפתח Python ג׳וניור",
                                                        "companyName": "TechCorp",
                                                        "city": "תל אביב",
                                                        "experience": "ללא נסיון",
                                                        "description": "פיתוח שרתים בפייתון",
                                                        "jobUrl": "/job/39001122/abc/",
                                                        "publishedAtIso": "2026-12-28T10:00:00",
                                                    },
                                                    {
                                                        "id": "39001123",
                                                        "title": "מפתח Python ג׳וניור",
                                                        "companyName": "- חסוי -",
                                                        "city": "תל אביב",
                                                        "experience": "ללא נסיון",
                                                        "description": "חברה חסויה",
                                                    },
                                                    {
                                                        "id": "39001124",
                                                        "title": "דיילים/ות לרשתות השיווק",
                                                        "companyName": "RetailCo",
                                                        "city": "חיפה",
                                                        "experience": "ללא נסיון",
                                                        "description": "מכירות בשטח",
                                                    },
                                                ],
                                            }
                                        ]
                                    }
                                },
                            }
                        ]
                    }
                }
            }
        }
        html_doc = f'<html><head><script id="__NEXT_DATA__" type="application/json">{json.dumps(payload, ensure_ascii=False)}</script></head><body></body></html>'
        jobs = drushim.parse_drushim_html(html_doc, "cat6", True)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["external_id"], "39001122")


class TestIndependentAuditFixes(unittest.TestCase):
    def test_all_comeet_entries_have_real_tokens(self):
        reg_path = os.path.join(KIT_DIR, "ats_registry_v16.json")
        with open(reg_path, "r", encoding="utf-8") as fh:
            reg = json.load(fh)
        comeet = reg.get("comeet", [])
        self.assertGreaterEqual(len(comeet), 8)
        for entry in comeet:
            self.assertTrue(entry.get("token"), f"Missing token for {entry['company']}")
            self.assertNotEqual(
                entry["token"],
                entry["company_uid"],
                f"Placeholder token==uid for {entry['company']}",
            )

    def test_amazon_non_internship_3plus_yoe_rejected(self):
        desc = "3+ years of non-internship professional software development experience. 2+ years of architecture."
        ok, _, reason = ats.is_target_job("Software Developer Engineer, AWS Transform", "Haifa, Israel", "il_global", desc)
        self.assertFalse(ok)
        self.assertIn(reason, ("not_junior", "body_requires_3plus_yoe"))

        desc6 = "6+ years of non-internship professional software development experience. Python/C++."
        self.assertFalse(ats.is_target_job("Software Development Engineer", "Tel Aviv, Israel", "il_global", desc6)[0])

    def test_body_junior_0_3_vs_1_3_calibration(self):
        self.assertTrue(ats.is_target_job("Software Engineer", "Tel Aviv, Israel", "il_tech", "0-3 years experience in Python")[0])
        # Neutral title + 1-3 years must NOT be auto-promoted
        self.assertFalse(ats.is_target_job("Software Engineer", "Tel Aviv, Israel", "il_tech", "1-3 years of software engineering experience")[0])
        # Explicit junior title + 1-3 years IS allowed
        self.assertTrue(ats.is_target_job("Junior Software Engineer", "Tel Aviv, Israel", "il_tech", "1-3 years of software engineering experience")[0])

    def test_broad_3plus_yoe_rejected_but_bsc_study_allowed(self):
        self.assertTrue(ats.is_senior_yoe("Requires 4+ years of Python experience"))
        self.assertTrue(ats.is_senior_yoe("3+ years of non-internship professional software development experience"))
        self.assertFalse(ats.is_senior_yoe("3+ years of B.Sc. study in Computer Science"))

    def test_us_and_non_emea_remote_rejected(self):
        for bad_loc in (
            "Remote - USA",
            "RTP, North Carolina (Remote)",
            "New York (Remote)",
            "Remote - Ireland",
            "Remote, United Kingdom",
            "Japan - Remote",
        ):
            ok, _, _ = ats.is_target_job("Junior Software Engineer", bad_loc, "global_remote", "0-2 years experience")
            self.assertFalse(ok, f"Should reject non-EMEA remote location: {bad_loc}")
        self.assertTrue(ats.is_target_job("Junior Software Engineer", "Home based - EMEA", "global_remote", "")[0])
        self.assertTrue(ats.is_target_job("Junior Software Engineer", "Remote - Worldwide", "global_remote", "")[0])

    def test_hard_non_tech_exclusions(self):
        for bad_title in (
            "Student Position - Legal Operations Internship",
            "Global Collections Analyst Intern",
            "Graduate Recruitment Analyst",
            "Treasury Analyst",
            "Wix Store – Employee Experience Student",
            "People and Training Programs Support Student",
            "Office Operations & Administrative Support (Student / Temp)",
            "Industrial Waste Systems Practical Engineering Student",
            "Founder Associate Intern (AI-First Startup)",
            "Unpaid Internship - AI Image Generation",
            "Ubuntu Sales Engineer (Entry-Level)",
            "דיילים/ות לרשתות השיווק",
        ):
            ok, _, _ = ats.is_target_job(bad_title, "Tel Aviv, Israel", "il_tech", "0-2 years")
            self.assertFalse(ok, f"Should reject non-tech title: {bad_title}")

    def test_webhook_rejects_unspecified_ip(self):
        with self.assertRaises(ValueError):
            ats.validate_webhook_url("https://0.0.0.0/api/ingest")

    def test_workday_shared_throttle_bucket_and_extra_non_tech_filters(self):
        c = ats.RateLimitedHttpClient()
        self.assertEqual(
            c._throttle_bucket("https://nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/site/jobs"),
            "myworkdayjobs.com",
        )
        self.assertEqual(
            c._throttle_bucket("https://intel.wd1.myworkdayjobs.com/wday/cxs/intel/External/jobs"),
            "myworkdayjobs.com",
        )
        self.assertEqual(
            c._throttle_bucket("https://boards-api.greenhouse.io/v1/boards/wiz/jobs"),
            "boards-api.greenhouse.io",
        )
        for bad_title in (
            "Junior FP&A Analyst",
            "מהנדס/ת מנועי בוכנה",
            "מהנדס תעשיה וניהול",
        ):
            ok, _, _ = ats.is_target_job(bad_title, "Tel Aviv, Israel", "il_tech", "0-2 years")
            self.assertFalse(ok, f"Should reject non-tech title: {bad_title}")

    def test_shabbat_guard_url_and_state_machine(self):
        from zoneinfo import ZoneInfo
        il_tz = ZoneInfo("Asia/Jerusalem")
        url = shabbat_guard.build_hebcal_url(dt.datetime(2026, 9, 21, 12, 0, tzinfo=il_tz))
        self.assertIn("geonameid=294421", url)
        self.assertIn("maj=on", url)
        self.assertIn("i=on", url)

        # 3-day sequence: Rosh Hashanah (Thu+Fri) + Shabbat (Sat)
        items_3day = [
            {"category": "candles", "date": "2024-10-02T18:03:00+03:00", "title": "Candle lighting"},
            {"category": "candles", "date": "2024-10-03T18:59:00+03:00", "title": "Candle lighting"},
            {"category": "candles", "date": "2024-10-04T18:01:00+03:00", "title": "Candle lighting"},
            {"category": "havdalah", "date": "2024-10-05T18:56:00+03:00", "title": "Havdalah"},
        ]
        self.assertTrue(shabbat_guard.evaluate_sacred_windows(items_3day, dt.datetime(2024, 10, 2, 17, 10, tzinfo=il_tz))[0])  # 53m before (within 60m buffer)
        self.assertTrue(shabbat_guard.evaluate_sacred_windows(items_3day, dt.datetime(2024, 10, 3, 12, 0, tzinfo=il_tz))[0])
        self.assertTrue(shabbat_guard.evaluate_sacred_windows(items_3day, dt.datetime(2024, 10, 4, 12, 0, tzinfo=il_tz))[0])
        self.assertTrue(shabbat_guard.evaluate_sacred_windows(items_3day, dt.datetime(2024, 10, 5, 19, 45, tzinfo=il_tz))[0])  # 49m after (within 60m buffer)
        self.assertFalse(shabbat_guard.evaluate_sacred_windows(items_3day, dt.datetime(2024, 10, 5, 20, 10, tzinfo=il_tz))[0])  # 74m after (outside 60m buffer)
        self.assertEqual(shabbat_guard.DEFAULT_BUFFER_MINUTES, 60)

        # Midweek Yom Kippur
        items_yk = [
            {"category": "candles", "date": "2026-09-20T18:20:00+03:00"},
            {"category": "havdalah", "date": "2026-09-21T19:15:00+03:00"},
        ]
        self.assertTrue(shabbat_guard.evaluate_sacred_windows(items_yk, dt.datetime(2026, 9, 21, 12, 0, tzinfo=il_tz))[0])
        self.assertFalse(shabbat_guard.evaluate_sacred_windows(items_yk, dt.datetime(2026, 9, 22, 10, 0, tzinfo=il_tz))[0])

        # Pesach Chol HaMoed weekday is NOT frozen
        items_pesach = [
            {"category": "candles", "date": "2027-04-21T18:53:00+03:00"},
            {"category": "havdalah", "date": "2027-04-22T19:52:00+03:00"},
            {"category": "candles", "date": "2027-04-23T18:54:00+03:00"},
            {"category": "havdalah", "date": "2027-04-24T19:54:00+03:00"},
        ]
        self.assertTrue(shabbat_guard.evaluate_sacred_windows(items_pesach, dt.datetime(2027, 4, 22, 12, 0, tzinfo=il_tz))[0])
        self.assertFalse(shabbat_guard.evaluate_sacred_windows(items_pesach, dt.datetime(2027, 4, 23, 10, 0, tzinfo=il_tz))[0])
        self.assertTrue(shabbat_guard.evaluate_sacred_windows(items_pesach, dt.datetime(2027, 4, 24, 12, 0, tzinfo=il_tz))[0])

        # Fail-closed when requests.get raises
        from unittest.mock import patch
        with patch("shabbat_guard.requests.get", side_effect=RuntimeError("network down")):
            frozen, reason = shabbat_guard.is_sacred_time_now(dt.datetime(2026, 12, 29, 12, 0, tzinfo=il_tz))
            self.assertTrue(frozen)
            self.assertIn("Fail-closed", reason)

    def test_v16_2_registry_expansion_and_no_duplicates(self):
        reg_path = os.path.join(KIT_DIR, "ats_registry_v16.json")
        with open(reg_path, "r", encoding="utf-8") as fh:
            reg = json.load(fh)

        self.assertGreaterEqual(len(reg.get("comeet", [])), 21)
        for c in reg["comeet"]:
            self.assertNotEqual(c.get("token"), c.get("company_uid"), f"Placeholder Comeet token for {c.get('company')}")

        self.assertGreaterEqual(len(reg.get("getro_vc_api", [])), 2)
        mobileye = [e for e in reg.get("lever", []) if e.get("company") == "Mobileye"]
        self.assertEqual(len(mobileye), 1)
        self.assertEqual(mobileye[0].get("region"), "eu")

        seen = set()
        for section, key in (
            ("greenhouse", "token"),
            ("ashby", "token"),
            ("lever", "token"),
            ("comeet", "company_uid"),
            ("smartrecruiters", "token"),
            ("getro_vc_api", "collection_id"),
        ):
            for entry in reg.get(section, []):
                ident = (section, str(entry.get(key)).lower())
                self.assertNotIn(ident, seen, f"Duplicate registry entry: {ident}")
                seen.add(ident)

    def test_v16_2_telegram_digest_splitting_and_forbidden_url_guard(self):
        html_body = (
            '<div data-post="hitechjobsjunior/3047">'
            '<div class="tgme_widget_message_text">'
            '<b>📬</b> <b>Goozali on Telegram</b> — all our channels<br/>'
            '<b>🔹</b> <a href="https://t.me/hitechjobsisrael">Software Engineering</a>'
            '</div></div>'
            '<div data-post="hitechjobsjunior/3048">'
            '<div class="tgme_widget_message_text">'
            '<b>📬</b> <b>Junior roles</b> — 3 new roles<br/><br/>'
            '<b>🔹</b> <a href="https://galooli.com/careers/#opening-full-stack">Full Stack Developer (C# / .NET /React)</a><br/>'
            '<b>🏢</b> <a href="https://goozali.com/company/galooli">Galooli</a> · <b>📍</b> Tel Aviv<br/><br/>'
            '<b>🔹</b> <a href="https://example.com/economist">כלכלן/ית ג׳וניור/ית - כפר סבא</a><br/>'
            '<b>🏢</b> <a href="https://goozali.com/company/econ">EconCo</a><br/><br/>'
            '<b>🔹</b> <a href="https://novidea.com/career/1cd2f5ba">Technical Support Engineer - Night Shifts (Student)</a><br/>'
            '<b>🏢</b> <a href="https://goozali.com/company/novidea">Novidea</a> · <b>📍</b> Netanya'
            '</div></div>'
        )
        client = MagicMock()
        client.get.return_value = make_mock_response(text_data=html_body)
        rows = ats.poll_telegram_entry(client, {"name": "HiTech Jobs Junior IL", "channel": "hitechjobsjunior"})
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["company"], "Galooli")
        self.assertEqual(rows[0]["url"], "https://galooli.com/careers/#opening-full-stack")
        self.assertEqual(rows[0]["location"], "Tel Aviv")
        self.assertEqual(rows[1]["company"], "Novidea")
        self.assertEqual(rows[1]["url"], "https://novidea.com/career/1cd2f5ba")
        self.assertEqual(rows[1]["location"], "Netanya")
        for r in rows:
            self.assertNotIn("goozali.com", r["url"])

    def test_v16_2_eu_lever_url_construction(self):
        client = MagicMock()
        client.get.return_value = make_mock_response(json_data=[])
        ats.poll_lever_entry(client, {"company": "Mobileye", "token": "mobileye", "region": "eu", "tier": "il_public"})
        called_url = client.get.call_args[0][0]
        self.assertTrue(called_url.startswith("https://api.eu.lever.co/v0/postings/mobileye"))

    def test_v16_2_getro_api_v2_fields_and_forbidden_filter(self):
        payload = {
            "results": {
                "jobs": [
                    {
                        "id": 101,
                        "title": "Software Engineer",
                        "url": "https://jobs.ashbyhq.com/coolstartup/101",
                        "organization": {"name": "CoolStartup"},
                        "locations": [],
                        "searchable_locations": ["Tel Aviv, Israel"],
                        "work_mode": "hybrid",
                        "seniority": "internship",
                        "skills": ["React", "TypeScript"],
                        "created_at": 1798549162,
                    },
                    {
                        "id": 102,
                        "title": "Junior Backend Engineer",
                        "url": "https://www.alljobs.co.il/job/102",
                        "organization": {"name": "BadBoard"},
                        "locations": ["Tel Aviv, Israel"],
                        "work_mode": "on_site",
                        "seniority": "entry_level",
                    },
                ]
            }
        }
        client = MagicMock()
        client.post_json.return_value = make_mock_response(json_data=payload)
        rows = ats.poll_getro_api_entry(client, {"name": "Vertex Ventures IL", "collection_id": 393, "tier": "il_vc"})
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["company"], "CoolStartup")
        self.assertEqual(rows[0]["location"], "Tel Aviv, Israel")
        self.assertEqual(rows[0]["bucket"], "IL")

    def test_v16_2_skip_workday_flag(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as td:
            reg_path = Path(td) / "reg.json"
            reg_path.write_text(
                json.dumps({
                    "workday_cxs": [
                        {"company": "NVIDIA", "host": "nvidia.wd5.myworkdayjobs.com", "tenant": "nvidia", "site": "Ext", "search": "Israel"}
                    ]
                }),
                encoding="utf-8",
            )
            with patch.object(ats, "poll_workday_entry", return_value=[]) as mock_wd:
                ats.run_poller(reg_path, Path(td), dry_run=True, skip_workday=True)
                mock_wd.assert_not_called()

    def test_v16_2_new_nontech_and_midlevel_vs_mobile_frontend_appsec(self):
        for bad in (
            "Software Engineer II",
            "Data Engineer II",
            "IT Procurement and Budget Coordinator",
            "Supplier Quality Engineer",
            "כלכלן/ית ג'וניור/ית",
            "מהנדס/ת מכונות לתפקיד שטח",
            "מהנדס.ת מערכות אלקטרומכניקה",
            "רפרנט/ית הבטחת איכות (QA) למפעל פארמה",
            "הנדסאי.ת אינטגרציה לייצור",
            "מהנדס/ת תחזיות חשמל ואנרגיה",
        ):
            self.assertFalse(ats.is_target_job(bad, "Tel Aviv, Israel", "il_tech", "0-2 years")[0], f"Should reject: {bad}")

        for good_title, good_desc in (
            ("Junior Android Developer", ""),
            ("React Frontend Student", ""),
            ("AppSec Engineer", "0-2 years experience in application security"),
            ("Threat Research Intern", ""),
        ):
            self.assertTrue(ats.is_target_job(good_title, "Tel Aviv, Israel", "il_tech", good_desc)[0], f"Should accept: {good_title}")

    def test_v16_2_drushim_non_tech_and_structured_hebrew_fields(self):
        self.assertFalse(drushim.is_valid_drushim_job("מהנדס/ת מכונות", "חברה לשיווק מזון", "", True)[0])
        self.assertFalse(drushim.is_valid_drushim_job("הנדסאי.ת אינטגרציה לייצור", "רפאל", "", True)[0])
        self.assertFalse(drushim.is_valid_drushim_job("נציג תמיכה טכנית", "סלקום", "מענק עד 6,000 ₪", True)[0])
        self.assertFalse(drushim.is_valid_drushim_job("סטודנט/ית הנדסת חשמל", "אל-מור אנרגיות מתחדשות", "", True)[0])

        nd = {
            "props": {
                "pageProps": {
                    "dehydratedState": {
                        "queries": [
                            {
                                "queryKey": ["search-results", "cat6"],
                                "state": {
                                    "data": {
                                        "pages": [
                                            {
                                                "count": 1,
                                                "jobs": [
                                                    {
                                                        "id": "99887766",
                                                        "title": "מפתח/ת תוכנה ג'וניור",
                                                        "companyName": "טכנולוגיות אבג",
                                                        "city": "תל אביב",
                                                        "cities": ["תל אביב"],
                                                        "experience": "ללא נסיון",
                                                        "scope": "משרה מלאה",
                                                        "scopes": ["משרה מלאה", "עבודה מהבית"],
                                                        "description": "דרוש מפתח תוכנה ללא ניסיון. ידע ב-Python ו-SQL.",
                                                        "publishedAtIso": "2026-12-29T10:00:00",
                                                        "jobUrl": "/job/99887766/abc/",
                                                    }
                                                ],
                                            }
                                        ]
                                    }
                                },
                            }
                        ]
                    }
                }
            }
        }
        html_doc = f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(nd, ensure_ascii=False)}</script>'
        parsed = drushim.parse_drushim_html(html_doc, "cat6", True)
        self.assertEqual(len(parsed), 1)
        item = parsed[0]
        self.assertIn("Python", item["description"])
        self.assertEqual(item["experience"], "ללא נסיון")
        self.assertEqual(item["scope"], "משרה מלאה")
        self.assertEqual(item["work_mode"], "Remote")
        self.assertEqual(item["published_date"], "2026-12-29")

    def test_v164_normalize_company_name(self):
        import poll_ats_v2 as _p
        cases = [
            ("אמזון", "Amazon"),
            ("PCB", "PCB Technologies"),
            ("Ethosia Sitemap", "Ethosia"),
            ("נס טכנולוגיות", "נס"),
            ("Ness", "נס"),
            ("רפאל", "רפאל"),
            ("Rafael", "רפאל"),
            ("Elbit Systems", "אלביט"),
            ('אמרל בע"מ', "אמרל"),
            ("Iscar", "ישקר"),
            ("בזק בינלאומי", "בזק"),
            ("Bezeq", "בזק"),
            ("קבוצת HOT!", "הוט"),
            ("HOT", "הוט"),
            ("Matrix Careers", "מטריקס"),
            ("matrix (מרכז PS)", "מטריקס"),
            ("Elad Software", "אלעד מערכות"),
            ("abra R&D", "אברא"),
            ("Hilan", "חילן"),
        ]
        for raw, expected in cases:
            self.assertEqual(_p.normalize_company_name(raw), expected, raw)


class TestV1652AuditRemediation(unittest.TestCase):
    def test_linkedin_and_amazon_numeric_id_dedup(self):
        import stage_poller_v16_5 as sp

        self.assertEqual(
            sp.extract_linkedin_job_id("https://il.linkedin.com/jobs/view/junior-python-at-wix-4505865468?position=1"),
            "4505865468",
        )
        self.assertEqual(
            sp.extract_linkedin_job_id("https://www.linkedin.com/jobs/view/4505865468/"),
            "4505865468",
        )
        self.assertEqual(
            sp.extract_amazon_job_id("https://www.amazon.jobs/en/jobs/10594018/software-intern"),
            "10594018",
        )
        self.assertEqual(
            sp.extract_amazon_job_id("https://www.amazon.jobs/en-gb/jobs/10594018"),
            "10594018",
        )

        deduped = sp.deduplicate_candidates([
            {"source": "LI_S0", "company": "Wix", "title": "103294498 - Junior Python Developer", "location": "Tel Aviv", "url": "https://il.linkedin.com/jobs/view/junior-python-4505865468", "snippet": "Line1<br/>Line2"},
            {"source": "LI_S1", "company": "Wix", "title": "Junior Python Developer", "location": "Tel Aviv", "url": "https://www.linkedin.com/jobs/view/4505865468/", "snippet": "dup"},
            {"source": "Amazon_IL_API", "company": "Amazon", "title": "SDE Intern (#5721)", "location": "Haifa, Israel", "url": "https://www.amazon.jobs/en/jobs/10594018/sde-intern", "snippet": "Req<br>text"},
            {"source": "Amazon_IL_API", "company": "Amazon", "title": "SDE Intern", "location": "Haifa, Israel", "url": "https://www.amazon.jobs/en-gb/jobs/10594018", "snippet": "dup"},
            {"source": "Telegram:test", "company": "Seeker", "title": "Junior SWE", "location": "Israel", "url": "https://www.linkedin.com/in/john-doe-123/", "snippet": "open to work"},
        ])
        self.assertEqual(len(deduped), 2)
        self.assertEqual(deduped[0]["title"], "Junior Python Developer")
        self.assertNotIn("<br", deduped[0]["snippet"].lower())
        self.assertEqual(deduped[1]["title"], "SDE Intern")

    def test_pre_inbox_noise_and_yoe_rejection(self):
        import stage_poller_v16_5 as sp

        now_dec = dt.datetime(2026, 12, 30, 10, 0, tzinfo=dt.timezone.utc)
        self.assertTrue(sp.is_forbidden_url("https://www.linkedin.com/in/someone/"))
        # Workday Talent Pool / Evergreen
        self.assertFalse(sp.passes_v16_5_filter("Junior Software Engineer", "Tel Aviv, Israel", "This requisition is used to advertise potential job opportunities and may not be open today", True, now_dec))
        self.assertFalse(sp.passes_v16_5_filter("Software Student - Future Opportunities", "Haifa, Israel", "Join our talent pool", True, now_dec))
        # "3 years" WITHOUT '+' sign, plus experienced engineer / leading tasks
        self.assertFalse(sp.passes_v16_5_filter("Junior Backend Engineer", "Tel Aviv, Israel", "At least 3 years of Python experience", True, now_dec))
        self.assertFalse(sp.passes_v16_5_filter("Junior Software Engineer", "Tel Aviv, Israel", "We seek an experienced engineer capable of leading tasks end to end", True, now_dec))
        # Non-Tech roles (incl. fire safety / sprinklers / call-center grant)
        for bad_t in ("Junior FP&A Analyst", "FPA Intern", "Junior Finance Specialist", "HR Intern", "Legal Operations Student", "Procurement Coordinator", "טכנאי גילוי וכיבוי אש", "בודק בטיחות ספרינקלרים", "נציג תמיכה טכנית - מענק עד 6,000 ₪"):
            self.assertFalse(sp.passes_v16_5_filter(bad_t, "Tel Aviv, Israel", bad_t, True, now_dec), bad_t)
        # Non-EMEA remote (Brazil / LATAM / APAC) MUST be rejected even when require_il=False
        for bad_rem in ("Brazil", "LATAM Only", "APAC Remote"):
            self.assertFalse(sp.passes_v16_5_filter("Junior Software Engineer", bad_rem, "0-2 years", False, now_dec), bad_rem)
        # Expired internship & US-only location
        self.assertFalse(sp.passes_v16_5_filter("Software Engineering Intern - Summer 2026", "Tel Aviv, Israel", "Summer 2026 cohort", True, now_dec))
        self.assertFalse(sp.passes_v16_5_filter("Junior Software Engineer", "Palo Alto, CA", "0-2 years", True, now_dec))
        # Valid junior & B.Sc. 3-year degree mention MUST pass
        self.assertTrue(sp.passes_v16_5_filter("Junior Software Engineer", "Tel Aviv, Israel", "0-2 years experience, 3 years of B.Sc. Computer Science degree", True, now_dec))

    def test_telemetry_never_masks_failures_as_ok_and_workday_is_firefox_only(self):
        import stage_poller_v16_5 as sp

        st404, blk404 = sp.classify_telemetry_status(404, 0, is_active_board=True)
        self.assertEqual(st404, "ERR:HTTP_404")
        self.assertEqual(blk404, 1)

        st0, blk0 = sp.classify_telemetry_status(0, 0, is_active_board=True)
        self.assertEqual(st0, "ERR:NO_RESPONSE")
        self.assertEqual(blk0, 1)

        st429, blk429 = sp.classify_telemetry_status(429, 0, is_active_board=True)
        self.assertEqual(st429, "BLOCKED_429")
        self.assertEqual(blk429, 1)

        st_empty, blk_empty = sp.classify_telemetry_status(200, 0, is_active_board=True)
        self.assertEqual(st_empty, "EMPTY_200_SUSPECT")
        self.assertEqual(blk_empty, 0)

        st_ok, blk_ok = sp.classify_telemetry_status(200, 12, is_active_board=True)
        self.assertEqual(st_ok, "OK")
        self.assertEqual(blk_ok, 0)

        # Verify workflow runs Firefox only (zero Chromium on Workday!)
        wf_path = os.path.join(KIT_DIR, ".github", "workflows", "wf_stage_discovery_browsers.yml")
        with open(wf_path, "r", encoding="utf-8") as fh:
            wf_txt = fh.read()
        self.assertNotIn("browser: chromium", wf_txt)
        self.assertIn("browser: firefox", wf_txt)


if __name__ == "__main__":
    unittest.main(verbosity=2)
