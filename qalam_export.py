#!/usr/bin/env python3
"""
QALAM -> JSON exporter.

Uses your logged-in QALAM session to read your dashboard, gradebooks and
attendance, then asks Google Gemini to turn that text into one clean JSON file
you can hand to Claude (or anything else) for planning.

Inputs (asked for when you run it, or set as environment variables):
  QALAM_SESSION   the value of the `session_id` cookie from a logged-in browser
  GEMINI_API_KEY  your Gemini API key (https://aistudio.google.com/apikey)
  GEMINI_MODEL    optional, e.g. gemini-3.8-flash
  QALAM_USER / QALAM_PASS   optional: if set and you leave the session blank,
                            the script logs in with these instead

Usage:
  python qalam_export.py            # scrape + Gemini -> qalam_data.json
  python qalam_export.py --no-llm   # scrape only -> qalam_data.json (no Gemini)
  python qalam_export.py --auto     # never ask; use saved login + key (background use)

Outputs (in ~/storage/downloads if it exists, else the current folder):
  qalam_raw.txt    the page text that was scraped
  qalam_data.json  the structured result
"""
import getpass
import json
import os
import re
import sys
import time

import requests
from bs4 import BeautifulSoup

BASE = "https://qalam.nust.edu.pk"
DASHBOARD_URL = f"{BASE}/student/dashboard"
COURSE_PAGES = ["gradebook", "attendance"]  # /student/course/<page>/<id>
HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"}

AUTO = "--auto" in sys.argv  # no questions asked; used by the background checker

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
GEMINI_MODELS = [m for m in [os.environ.get("GEMINI_MODEL"),
                             "gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.6-flash"] if m]

SCHEMA_HINT = """{
  "student": {"name": string|null, "program": string|null, "semester": string|null},
  "generated_at": string,              // ISO date-time, given below
  "courses": [
    {
      "code": string|null,             // e.g. "ECO-114"
      "name": string,                  // e.g. "Business Economics"
      "instructor": string|null,
      "credit_hours": number|null,
      "attendance": {
        "percentage": number|null,
        "classes_attended": integer|null,
        "classes_total": integer|null,
        "absences": integer|null
      },
      "assessments": [
        {
          "category": string|null,     // e.g. "Quiz", "Assignment", "Mid", "Final", "Lab"
          "name": string,              // e.g. "Quiz 2"
          "obtained": number|null,
          "total": number|null,
          "weightage_percent": number|null,
          "class_average": number|null,
          "date": string|null          // ISO date if shown
        }
      ],
      "totals": {"obtained_weighted": number|null, "max_weighted_so_far": number|null},
      "notes": string|null             // anything important that doesn't fit above
    }
  ]
}"""


# ------------------------------------------------------------------ input ---
def ask(env_name, prompt, secret=True):
    """Value from the environment, else typed by the user (never prompts in --auto)."""
    val = os.environ.get(env_name, "").strip()
    if val or AUTO:
        return val
    try:
        tty = open("/dev/tty")  # works even when run via `curl | bash`
    except OSError:
        return ""
    if secret:
        return getpass.getpass(prompt, stream=sys.stderr).strip()
    print(prompt, end="", flush=True)
    return tty.readline().strip()


def output_dir():
    d = os.path.expanduser("~/storage/downloads")
    return d if os.path.isdir(d) else os.getcwd()


# ---------------------------------------------------------------- session ---
def session_from_cookie(raw):
    raw = raw.strip().strip('"').strip("'")
    raw = re.sub(r"^session_id\s*=\s*", "", raw).split(";")[0].strip()
    s = requests.Session()
    s.headers.update(HEADERS)
    s.cookies.set("session_id", raw, domain="qalam.nust.edu.pk", path="/")
    return s


def session_from_password():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from qalam_notifier import login  # reuse the notifier's login
    return login(os.environ["QALAM_USER"], os.environ["QALAM_PASS"])


def get_session():
    has_login = bool(os.environ.get("QALAM_USER") and os.environ.get("QALAM_PASS"))
    if os.environ.get("QALAM_SESSION") or not (AUTO or has_login):
        raw = ask("QALAM_SESSION", "Paste your QALAM session_id (hidden): ")
        if raw:
            return session_from_cookie(raw)
    if has_login:
        print("Logging in with saved QALAM_USER / QALAM_PASS.")
        return session_from_password()
    sys.exit("No session_id given and no saved login found.")


# --------------------------------------------------------------- scraping ---
def clean(text):
    return re.sub(r"\s+", " ", text or "").strip()


def page_text(html):
    """Readable text of a page, with each table row as 'a | b | c'."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "header"]):
        tag.decompose()
    for table in soup.find_all("table"):
        lines = []
        for tr in table.find_all("tr"):
            cells = [clean(c.get_text(" ")) for c in tr.find_all(["td", "th"])]
            cells = [c for c in cells if c]
            if cells:
                lines.append(" | ".join(cells))
        table.replace_with(soup.new_string("\n[TABLE]\n" + "\n".join(lines) + "\n[/TABLE]\n"))
    text = soup.get_text("\n")
    lines = [clean(l) for l in text.splitlines()]
    out, prev = [], None
    for l in lines:
        if l and l != prev:
            out.append(l)
        prev = l
    return "\n".join(out)


def table_rows(html):
    soup = BeautifulSoup(html, "html.parser")
    rows = []
    for tr in soup.select("table tr"):
        cells = [clean(c.get_text(" ")) for c in tr.find_all(["td", "th"])]
        cells = [c for c in cells if c]
        if cells:
            rows.append(cells)
    return rows


def fetch(s, url):
    r = s.get(url, timeout=30)
    if "/web/login" in r.url:
        sys.exit("QALAM sent us to the login page: the session_id is wrong or expired. "
                 "Log in again in your browser and copy a fresh one.")
    return r


def scrape(s):
    dash = fetch(s, DASHBOARD_URL)
    dash.raise_for_status()
    soup = BeautifulSoup(dash.text, "html.parser")
    courses = {}
    for a in soup.find_all("a", href=True):
        m = re.search(r"/student/course/[a-z_]+/(\d+)", a["href"])
        if m:
            name = clean(a.get_text(" "))
            cid = m.group(1)
            if cid not in courses or len(name) > len(courses[cid]["title"]):
                courses[cid] = {"title": name or f"Course {cid}"}
    if not courses:
        sys.exit("Logged in, but found no courses on the dashboard. QALAM's layout may have changed.")

    print(f"Found {len(courses)} courses. Downloading pages", end="", flush=True)
    raw = [f"=== DASHBOARD ===\n{page_text(dash.text)}"]
    for cid, c in courses.items():
        c["pages"] = {}
        for page in COURSE_PAGES:
            r = fetch(s, f"{BASE}/student/course/{page}/{cid}")
            print(".", end="", flush=True)
            if r.status_code != 200:
                continue
            c["pages"][page] = table_rows(r.text)
            raw.append(f"=== COURSE {cid}: {c['title']} — {page.upper()} ===\n{page_text(r.text)}")
            time.sleep(0.3)  # be gentle with QALAM
    print(" done.")
    return courses, "\n\n".join(raw)


# ----------------------------------------------------------------- gemini ---
def gemini_json(raw_text, api_key):
    now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    prompt = (
        "You convert a university student's LMS (QALAM, NUST Pakistan) pages into JSON.\n"
        "Return ONLY JSON matching this shape (// lines are explanations, not output):\n"
        f"{SCHEMA_HINT}\n\n"
        "Rules:\n"
        "- Use only facts present in the text. Never guess or invent numbers; use null when unknown.\n"
        "- One entry per course. Parse code, instructor and credit hours out of the course title when present.\n"
        "- Every gradebook row that is an assessment becomes one item in 'assessments'.\n"
        f"- generated_at = \"{now}\".\n\n"
        "PAGES:\n" + raw_text
    )
    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0},
    }
    last_err = None
    for model in GEMINI_MODELS:
        print(f"Asking Gemini ({model})...")
        r = requests.post(GEMINI_URL.format(model=model), json=body, timeout=180,
                          headers={"x-goog-api-key": api_key, "Content-Type": "application/json"})
        if r.status_code == 404:  # model name not available: try the next one
            last_err = f"{model}: not found"
            continue
        if r.status_code in (400, 401, 403) and "API key" in r.text:
            sys.exit("Gemini rejected the API key. Check it at https://aistudio.google.com/apikey")
        if r.status_code == 429:
            sys.exit("Gemini rate limit / quota reached. Wait a minute and try again.")
        r.raise_for_status()
        cand = (r.json().get("candidates") or [{}])[0]
        text = "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", []))
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
        return json.loads(text)
    sys.exit(f"No Gemini model worked ({last_err}). Set GEMINI_MODEL to a current model name.")


def plain_json(courses):
    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "note": "Raw tables, not cleaned by an LLM. Each row is a list of cell texts.",
        "courses": [{"id": cid, "title": c["title"], **c["pages"]} for cid, c in courses.items()],
    }


# ------------------------------------------------------------------- main ---
def main():
    use_llm = "--no-llm" not in sys.argv
    api_key = ask("GEMINI_API_KEY", "Gemini API key (hidden): ") if use_llm else None
    if use_llm and not api_key:
        if not AUTO:
            sys.exit("No Gemini API key given (or run with --no-llm).")
        print("No GEMINI_API_KEY saved; writing raw tables without Gemini.")
        use_llm = False

    s = get_session()
    courses, raw_text = scrape(s)

    out = output_dir()
    raw_path = os.path.join(out, "qalam_raw.txt")
    with open(raw_path, "w", encoding="utf-8") as f:
        f.write(raw_text)

    data = gemini_json(raw_text, api_key) if use_llm else plain_json(courses)
    json_path = os.path.join(out, "qalam_data.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)

    n = len(data.get("courses", []))
    print(f"\nSaved {n} courses to:\n  {json_path}\n  {raw_path} (raw page text)")
    print("Open qalam_data.json and paste or attach it in Claude to plan.")


if __name__ == "__main__":
    main()
