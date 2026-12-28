"""Rank jobs from LinkedIn / Naukri / Indeed alert emails against your resume.
It only reads your Gmail (read-only). It never logs in to or applies on job sites."""
import csv, json, urllib.parse, urllib.request, email, html, imaplib, os, re, smtplib, sys
from email.message import EmailMessage
from datetime import date, timedelta
from email.header import decode_header, make_header
from getpass import getpass
from html.parser import HTMLParser

DAYS = 3          # how far back to read
MAX_EXPERIENCE = 5   # skip jobs asking for more than this many years
LOCATION = "hyderabad"
MIN_SCORE = 5     # raise for fewer, closer matches
SENDERS = ["linkedin.com", "naukri.com", "indeed.com"]
ROLES = {
    r"\.net|dot ?net": 6,
    r"c#": 5,
    r"asp\.?net": 5,
    r"\.net core|dotnet core": 4,
    r"angular": 5,
    r"full[ -]?stack": 3,
    r"web api|rest ?api": 2,
    r"sql server|ms ?sql|t-sql|postgres(?:ql)?|stored procedure": 2,
    r"entity framework|ef core|ado\.net|\blinq\b": 2,
    r"software (engineer|developer)": 2,
    r"react|typescript|javascript": 1,
}
EXCLUDE = r"\b(intern|fresher|trainee|architect|manager|principal|lead|java(?!script)|php|sap|sales executive)\b"
JOB_URL = r"linkedin\.com/(comm/)?jobs/view|naukri\.com/.*job|indeed\.[a-z.]+/.*(clk|viewjob|jk=)"

class Links(HTMLParser):
    def __init__(self):
        super().__init__(); self.out, self.href, self.text = [], None, []
    def handle_starttag(self, tag, attrs):
        if tag == "a": self.href, self.text = dict(attrs).get("href"), []
    def handle_data(self, d):
        if self.href and d.strip(): self.text.append(d.strip())
    def handle_endtag(self, tag):
        if tag == "a" and self.href:
            self.out.append((self.href, " | ".join(self.text))); self.href = None

def score(text):
    t = text.lower()
    if re.search(EXCLUDE, t): return 0
    asks = [int(m) for m in re.findall(r"(\d{1,2})\s*(?:\+|-|to|–)?\s*(?:\d{1,2}\s*)?(?:years|yrs)", t)]
    if asks and min(asks) > MAX_EXPERIENCE: return 0
    return sum(w for p, w in ROLES.items() if re.search(p, t))

def jobs_from_html(body):
    p = Links(); p.feed(body)
    for url, title in p.out:
        if title and re.search(JOB_URL, url or "", re.I):
            yield title, url

QUERIES = [".NET full stack developer", "ASP.NET Core Angular developer",
           "C# .NET developer", "ASP.NET Web API developer"]
WHERE = "Hyderabad"

def search_adzuna(app_id, app_key):
    """Official Adzuna job-search API (India). Free key: developer.adzuna.com"""
    for q in QUERIES:
        qs = urllib.parse.urlencode({"app_id": app_id, "app_key": app_key,
            "what": q, "where": WHERE, "results_per_page": 30, "max_days_old": 7})
        url = f"https://api.adzuna.com/v1/api/jobs/in/search/1?{qs}"
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                data = json.load(r)
        except Exception as e:
            print(f"Adzuna search failed for '{q}': {e}"); continue
        for j in data.get("results", []):
            title = f'{j.get("title","")} | {j.get("company",{}).get("display_name","")} | {j.get("location",{}).get("display_name","")}'
            title = re.sub(r"<[^>]+>", "", title)
            if LOCATION not in title.lower() and "telangana" not in title.lower(): continue
            yield title, j.get("redirect_url", ""), j.get("description", "")

def fetch_bodies(user, password):
    box = imaplib.IMAP4_SSL("imap.gmail.com")
    box.login(user, password)
    box.select("INBOX", readonly=True)
    since = (date.today() - timedelta(days=DAYS)).strftime("%d-%b-%Y")
    for sender in SENDERS:
        _, ids = box.search(None, f'(FROM "{sender}" SINCE {since})')
        for i in ids[0].split():
            _, data = box.fetch(i, "(BODY.PEEK[])")
            msg = email.message_from_bytes(data[0][1])
            for part in msg.walk():
                if part.get_content_type() == "text/html":
                    yield part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "replace")
    box.logout()

def send_mail(user, password, rows):
    items = "".join(f'<li><a href="{html.escape(u)}">{html.escape(t)}</a> (score {s})</li>' for s, t, u in rows)
    msg = EmailMessage()
    msg["Subject"] = f"{len(rows)} matching jobs for {date.today():%d %b %Y}"
    msg["From"] = msg["To"] = user
    msg.set_content("Open this email in an HTML-capable mail app to see the job links.")
    msg.add_alternative(f"<h3>Jobs to apply today</h3><ol>{items}</ol>", subtype="html")
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as smtp:
        smtp.login(user, password)
        smtp.send_message(msg)

def load_env(path=".env"):
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), path)
    if not os.path.exists(env_path):
        return
    with open(env_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))

def main():
    load_env()
    user = os.getenv("GMAIL_USER") or input("Gmail address: ")
    password = os.getenv("GMAIL_APP_PASSWORD") or getpass("Gmail app password: ")
    seen = set()
    if os.path.exists("seen.txt"):
        seen = set(open("seen.txt", encoding="utf-8").read().split("\n"))
    found = {}
    aid, akey = os.getenv("ADZUNA_ID"), os.getenv("ADZUNA_KEY")
    if aid and akey:
        for title, url, desc in search_adzuna(aid, akey):
            key = re.sub(r"\W+", "", title.lower())
            s = score(title + " " + desc)
            if s >= MIN_SCORE and key not in seen and url:
                found[key] = (s, title, url)
    else:
        print("ADZUNA_ID / ADZUNA_KEY not set: skipping job search, reading alert emails only.")
    for body in fetch_bodies(user, password):
        for title, url in jobs_from_html(body):
            key = re.sub(r"\W+", "", title.lower())
            s = score(title)
            if s >= MIN_SCORE and key not in seen:
                found[key] = (s, title, url)
    rows = sorted(found.values(), reverse=True)
    if not rows:
        print("No new matches. Check your job alerts, or lower MIN_SCORE.")
        return
    items = "".join(f'<li><a href="{html.escape(u)}" target="_blank">{html.escape(t)}</a> (score {s})</li>' for s, t, u in rows)
    with open("apply_today.html", "w", encoding="utf-8") as f:
        f.write(f'<meta charset="utf-8"><h2>{len(rows)} jobs to apply</h2><ol>{items}</ol>')
    new_file = not os.path.exists("tracker.csv")
    with open("tracker.csv", "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new_file: w.writerow(["date", "score", "job", "link", "status"])
        w.writerows([date.today(), s, t, u, ""] for s, t, u in rows)
    with open("seen.txt", "a", encoding="utf-8") as f:
        f.write("".join(k + "\n" for k in found))
    send_mail(user, password, rows)
    print(f"{len(rows)} matches. Emailed to {user} and saved to apply_today.html")

if __name__ == "__main__":
    main()
