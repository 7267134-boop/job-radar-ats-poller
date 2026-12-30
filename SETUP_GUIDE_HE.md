# Job Radar v15 — מדריך פריסה מהיר (Hybrid ATS Poller + Worker D1 Patch + התראות מייל)

ערכה זו משלימה את השדרוג הארכיטקטוני של **Job Radar** למקסימום התיאורטי האפשרי בעלות **\$0/חודש**, תוך שמירה מלאה על **שבת (לוד / מרכז)**, **מדיניות Zero-Deletion**, והתאמה ממוקדת ל**סטודנטים, בוגרים טריים, ג'וניורים וחסרי ניסיון (0–2 שנות ניסיון)**.

---

## חלק 1: פריסת ה-ATS Poller ב-GitHub Actions (חינמי, רץ כל שעה, 90+ חברות)
1. צור ריפוזיטורי **ציבורי** חדש ב-GitHub (למשל `job-radar-ats-poller`) — בריפוזיטורי ציבורי GitHub Actions חינמי ללא הגבלת דקות.
2. העלה את כל הקבצים מתיקיית הערכה:
   - `ats_registry.json`
   - `poll_ats.py`
   - `.github/workflows/job_radar_poller.yml`
3. (אופציונלי) הוסף ב-**Settings → Secrets and variables → Actions** את:
   - `JOB_RADAR_WEBHOOK_URL` — כתובת ה-Webhook של ה-Cloudflare Worker או Google Apps Script.
   - `JOB_RADAR_WEBHOOK_SECRET` — טוקן אימות סודי.
4. הפעל ידנית פעם אחת דרך לשונית **Actions → Run workflow** כדי לבנות את `state/known_jobs.json` הראשוני.
5. **שמירת שבת מובנית:** ה-Workflow בודק בזמן אמת מול Hebcal (לוד, `geonameid=294421`) עם מרווח ביטחון של 15 דקות לפני הדלקת נרות ואחרי הבדלה, וכולל מנגנון Fail-Closed אם ה-API לא זמין.

---

## חלק 2: תיקון באג הפער בין הגיליון ל-Cloudflare D1 (`worker_d1_pruning_patch.js`)
הבדיקה המקיפה חשפה שה-Worker (`14.3.0-muse-shareable`) מבצע Upsert מהגיליון אל D1 אך **אינו מסיר/מארכב** משרות שג'מיני כבר ארכב או סימן כ-`נסגרה/הוסרה` (מה שיצר ~143 משרות רפאים ב-API).
1. פתח את `worker.js` ב-Cloudflare Dashboard (או בקוד המקור שלך).
2. שלב את הפונקציה `pruneStaleSheetJobs(env, activeSheetKeys, activeSheetUrls)` מתוך `worker_d1_pruning_patch.js` מיד בסיום לולאת ה-CSV Upsert.
3. עדכן את שאילתת `/api/jobs/public` כך שתסנן `freshness NOT LIKE '%נסגרה%' AND freshness NOT LIKE '%הוסרה%'`.
4. בצע Deploy ואמת ב-`/api/health` שמספר המשרות ב-API התיישר מול `Gemini_Jobs_Live_Feed`.

---

## חלק 3: הרשמה להתראות מייל חדשות (מזינות ישירות את משימת המייל שכבר שודרגה ל-72 שעות)
משימות המייל של ג'מיני כבר עודכנו לזהות אוטומטית את כל השולחים הבאים:
1. **קרנות הון סיכון (Getro — פלטפורמות דרושים של סטארטאפים ישראליים):**
   - הירשם להתראת מייל (Junior / Student / Entry-Level / Israel) ב-`jobs.viola-group.com`, `jobs.pitango.com`, `jobs.tlv.partners`, `jobs.grovevc.com`, `jobs.glilotcapital.com`, `jobs.lool.vc`.
2. **F5Bot (חינמי — התראות Reddit/HN בזמן אמת):**
   - צור חשבון ב-`f5bot.com` על כתובת המייל של Job Radar עם מילות מפתח: `"hiring junior israel"`, `"student position tel aviv"`, `"entry level developer israel"`.
3. **Secret Tel Aviv + JobMaster + Welcome to the Jungle:**
   - הפעל התראת מייל יומית ל-Tech Junior/Student על אותו חשבון Gmail.

---

## חלק 4: סנכרון חשבונות Muse-2 / Muse-3 / Muse-4
- ודא שחשבונות Muse קוראים רק את **Doc 08** כמקור האמת היחיד (המסמך המתנגש `12_GEMINI_TASKS_MASTER_DATA_TAXONOMY_AND_ENRICHMENT_PROTOCOL_v14.1` סומן כ-DEPRECATED).
- לאחר שסבב הלוגואים v14.2 ימשיך (כשהמכסה תתחדש), השלם את שאר 150 החברות המוכנות לייצור.

---

## חלק 5: עדכון v16.1 (2026-12-29) — הפרדת מקורות API מול משימות ג'מיני מתוזמנות
לאחר פריסה חיה ומאומתת של **v16.1** (`poll_ats_v2.py`, `poll_drushim.py`, `poll_il_boards.py`, `shabbat_guard.py` עם `&maj=on&i=on`, ו-Cloudflare Worker `16.1.0-d1-edge-opt` עם הזדהות דו-סודית `INGEST_KEY` + `INGEST_TOKEN` ואותות webhook אל `/api/ingest` ו-`/api/poller/diff`), נקבעה החלוקה המעודכנת:

### מקורות שעוברים למשימות ג'מיני מתוזמנות (`7267133@gmail.com`) במקום API לא-תקין/חסום
1. **Workday CXS (6 חברות — `HTTP 429` מ-IP משותף של GitHub Actions Azure גם לאחר serialization `1.5s+jitter` ו-`Origin`/`Referer`):** `NVIDIA`, `Applied Materials`, `KLA`, `Cisco`, `Intel`, `Marvell`.
2. **חברות Greenhouse לשעבר ללא API ציבורי פתוח (`HTTP 404`):** `Guesty`, `Papaya Global`, `Tipalti`, `SentinelOne`, `Cellebrite`. *(הערה: `Redis` ו-`monday.com` הועברו ל-Ashby, ו-`WalkMe` הועברה ל-Lever — ונשארו באוטומציית GitHub Actions).*
3. **לוחות ישראליים / ממשלתי חסומים ב-WAF (`HTTP 403`), SPA או Timeout מול HTTP ישיר:** `SQLink`, `MalamTeam`, `Jobify360` (`403` מ-GitHub Actions), `DIGIJOB` (`govextra.gov.il` — SPA), `Ness Tech` (`Timeout`).
4. **ערוצי טלגרם ללא פיד ציבורי פתוח (`0` הודעות ב-`t.me/s/`):** `jobsincyber`, `juniorjobseekersacademy` (הוסרו מהפולר האוטומטי).

### מה נשאר 100% אוטומטי ב-GitHub Actions → Cloudflare Worker (`16.1.0-d1-edge-opt`)
- `44` Greenhouse, `21` Ashby, `3` Lever, `8` Comeet (עם טוקני API ציבוריים חיים שחולצו ואומתו), `8` SmartRecruiters, `2` Workable, `2` Teamtailor, `Amazon Israel`, `2` Getro VC Sitemaps, `9` ערוצי טלגרם פעילים, `10` RSS/Public APIs (כולל `Secret Tel Aviv RSS` המתוקן), `Drushim IL` (`__NEXT_DATA__`), `Ethosia` (`/content/`) ו-`Matrix` (`/משרה/`).
- בכל המשימות המתוזמנות של ג'מיני נשמרים כללי הברזל: אפס עלות, הקפאת שבת ויום טוב 100% (לוד `294421`, Fail-Closed), Zero-Deletion, ואיסור גישה למשאבים האסורים (`AllJobs`/`Goozali`/`Indeed`/`Glassdoor` HTML, `misrotech.com`, `JobRadar_CV_Vault`, `JobRadar_Private_CV_Queue`).

---

## חלק 6: שדרוג v16.5.2 (2026-12-30) — ארכיטקטורת Parallel Staging, Firefox Workday (0% 429), Two-Strike וטלמטריה כנה
מאז **v16.5.0–v16.5.2** המערכת עברה מ-Poller שעתי יחיד ל-**4 Workflows מדורגים ונעולי שבת/חג** שמזינים תור Staging (`JobRadar_Poller_Staging_Hub` דרך `Cloudflare D1`) כך ש-Gemini נותר השער היחיד לניסוח דו-לשוני והכנסה ל-`Gemini_Jobs_Live_Feed`:

1. **`wf_stage_discovery_apis.yml` (`:11 UTC` כל שעתיים):** Greenhouse, Ashby, Lever, Comeet, SmartRecruiters, Workable, Teamtailor, Amazon Israel, **Microsoft Israel Eightfold PCSX API** (`apply.careers.microsoft.com/api/pcsx/search` — פתר את תקלת ה-TLS של `gcsservices`), **Getro VC API v2** (חברה ומיקום אמיתיים ללא הקשחת `"Israel"`), **DrushimHTTP (`__NEXT_DATA__`)**, **Ethosia Sitemap**, **Matrix Software RSS**, Telegram (מפוצל אטומית לפי `🔹`), ו-Remote APIs.
2. **`wf_stage_discovery_browsers.yml` (`:33 UTC` כל שעתיים — 3 נתיבי Firefox בלבד):**
   - **11 פורטלי Workday ישראל על Firefox בלבד (`0%` חסימות 429!)** — Chromium הוסר לחלוטין ממסלול Workday.
   - לוחות ישראליים מותרים ב-Playwright (`Drushim`, `SQLink`, `GotFriends`, `Matrix`, `NessTech`, `Elbit /search-results/`, `Sahbak`).
   - 12 שאילתות LinkedIn Guest (`geoId=101620260&f_E=1,2`) מדורגות עם Backoff של `12–18s` ועצירה מנומסת ב-`429` הראשון.
3. **`wf_full_liveness_twostrike.yml` (`01:11` ו-`13:11 UTC`, 5 Shards):** מאמת חיות של 100% המשרות הפעילות (בדיקת Soft-404 על תוכן ראשי בלבד, ללא `aside`/`footer`/`nav`). ארכוב מותר רק ב-**Two-Strike קשיח**: `run_id` שונה + פער ≥ 6 שעות + שמירת שני ציטוטי ההוכחה `[S1] ... || [S2] ...`.
4. **`wf_telemetry_os_benchmark.yml` (`:51 UTC` כל 6 שעות):** השוואת Ubuntu / Windows / macOS.
5. **ניטרול `job_radar_poller.yml` הישן:** הטריגר השעתי `cron: '7 * * * *'` הוסר (`workflow_dispatch` ידני בלבד).
6. **טלמטריה כנה וסינון קשיח:** `http_status=0` → `ERR:NO_RESPONSE`, `>=400` → `ERR:HTTP_<code>` / `BLOCKED_<code>`, ו-`200` עם `raw=0` בלוחות פעילים → `EMPTY_200_SUSPECT`. נחסמים לפני ה-Inbox: `linkedin.com/in/`, Workday Talent Pools/Evergreen, `"3 years"` ללא `+`, `"experienced engineer"`/`"leading tasks"`, התמחויות שפגו (`Summer 2026`), תפקידי `FPA`/`Finance`/`Procurement`/`HR`/`Legal`, וכפילויות לפי LinkedIn ID + Amazon Numeric ID.
7. **6 האתרים החסומים לענן נשארים אצל Gemini/Muse:** `Goozali`, `Jobify360`, `Rafael` ישיר, `IAI` ישיר, `MalamTeam` ו-`Indeed`.
