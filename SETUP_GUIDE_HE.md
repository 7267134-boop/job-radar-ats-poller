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
