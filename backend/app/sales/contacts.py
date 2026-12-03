"""
Business contact finder (OFFICE-SALES.md): emails, phones and social links for a list of businesses, in the
background, with no browser window.

    1. The list: a Google Places search (needs a Places API key, Settings > Office & sales), a list the model read off
       a Maps page that is already open, or a sheet / batch with a Website column.
    2. For each business with a website, its own pages are fetched directly over HTTPS (home, then up to three
       Contact / About / Team pages on the same site), the way a person would look, one page a second per site.
    3. What the business itself publishes is kept: mailto links and written addresses (also "name [at] site [dot]
       com"), phone numbers, WhatsApp links, Facebook / Instagram / LinkedIn pages. Nothing is guessed: no
       info@<domain> made up, no address that isn't on the page.

Rules that keep this honest and unblocked: robots.txt is respected, a site that answers with a captcha, a challenge
page, 403 or 429 is skipped and listed as "blocked" (never retried or worked around), at most 4 sites at a time.
The result is a batch (and an Excel sheet) the outreach tools can use; drafts still need approval to be sent.
"""

from __future__ import annotations

import html
import logging
import os
import re
import threading
import time
import urllib.parse
import urllib.robotparser
from concurrent.futures import ThreadPoolExecutor

import requests

from . import batches

logger = logging.getLogger(__name__)

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36 Zuvo/4"
TIMEOUT = 12
MAX_PAGES = 4
PAUSE = 1.0
WORKERS = 4
NOTIFY = None  # set by main: callable(payload dict) that reaches the HUD and the phone
PLACES_KEY = "GOOGLE_PLACES_API_KEY"

COLUMNS = ["Business", "Website", "Email", "Phone", "WhatsApp", "Facebook", "Instagram", "LinkedIn", "Address",
           "Maps link", "Status", "Found on"]

_EMAIL = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}")
_OBFUSCATED = re.compile(
    r"([A-Za-z0-9._%+-]+)\s*[\[\(\{]\s*at\s*[\]\)\}]\s*([A-Za-z0-9-]+(?:\s*[\[\(\{]\s*dot\s*[\]\)\}]\s*[A-Za-z0-9-]+)+)", re.I)
_PHONE = re.compile(r"(?<![\w/])(?:\+|00)?\d[\d \-().]{7,17}\d(?![\w/])")
_JUNK_EMAIL = re.compile(r"(example\.|sentry|wixpress|@2x|\.png$|\.jpe?g$|\.gif$|\.webp$|\.svg$|domain\.com|email\.com$|"
                         r"yourname|youremail|test@|noreply|no-reply|@sentry|godaddy|cloudflare)", re.I)
_CHALLENGE = re.compile(r"(captcha|cf-chl|challenge-platform|are you a robot|attention required|access denied|"
                        r"verify you are human|unusual traffic|ddos protection)", re.I)
_CONTACT_LINK = re.compile(r"(contact|about|team|reach|get-in-touch|support|impressum|location|find-us|رابطہ)", re.I)
_SOCIAL = {
    "Facebook": re.compile(r"https?://(?:www\.|m\.)?facebook\.com/(?!sharer|share|plugins|tr\b|dialog)[\w.\-/%]+", re.I),
    "Instagram": re.compile(r"https?://(?:www\.)?instagram\.com/(?!p/|explore)[\w.\-]+", re.I),
    "LinkedIn": re.compile(r"https?://(?:[a-z]{2,3}\.)?linkedin\.com/(?:company|in)/[\w.\-%]+", re.I),
    "WhatsApp": re.compile(r"https?://(?:wa\.me/\d+|api\.whatsapp\.com/send\?phone=\d+|chat\.whatsapp\.com/\w+)", re.I),
}

_jobs: dict[str, dict] = {}
_jobs_lock = threading.Lock()


# ------------------------------------------------------------------ the list


def places_key() -> str:
    return os.environ.get(PLACES_KEY, "").strip()


def places_search(query: str, limit: int = 20, key: str = "") -> list[dict]:
    """Businesses for a Maps-style search ('restaurants in Gulberg Lahore') from the Google Places API."""
    key = key or places_key()
    if not key:
        raise ValueError("Searching Maps in the background needs a Google Places API key. Add it in Settings > "
                         "Office & sales, or give me the list (open the Maps results and I'll read them, or a sheet).")
    out: list[dict] = []
    token = ""
    while len(out) < limit:
        body = {"textQuery": query, "pageSize": min(20, limit - len(out))}
        if token:
            body["pageToken"] = token
        r = requests.post(
            "https://places.googleapis.com/v1/places:searchText", json=body, timeout=TIMEOUT,
            headers={"X-Goog-Api-Key": key, "X-Goog-FieldMask": "places.displayName,places.formattedAddress,"
                     "places.nationalPhoneNumber,places.internationalPhoneNumber,places.websiteUri,places.googleMapsUri,nextPageToken"})
        if r.status_code in (400, 401, 403):
            raise ValueError(f"Google Places refused the key ({r.status_code}). Check it's enabled for 'Places API (New)'.")
        r.raise_for_status()
        data = r.json()
        for p in data.get("places", []):
            out.append({
                "Business": (p.get("displayName") or {}).get("text", ""),
                "Website": p.get("websiteUri", ""),
                "Phone": p.get("internationalPhoneNumber") or p.get("nationalPhoneNumber", ""),
                "Address": p.get("formattedAddress", ""),
                "Maps link": p.get("googleMapsUri", ""),
            })
        token = data.get("nextPageToken", "")
        if not token:
            break
        time.sleep(1.5)
    return out[:limit]


# ------------------------------------------------------------------ one site


def _norm_url(u: str) -> str:
    u = (u or "").strip()
    if not u:
        return ""
    if not re.match(r"^https?://", u, re.I):
        u = "https://" + u
    return u


def _robots(base: str, session: requests.Session):
    rp = urllib.robotparser.RobotFileParser()
    try:
        r = session.get(urllib.parse.urljoin(base, "/robots.txt"), timeout=6)
        if r.status_code == 200 and len(r.text) < 300_000:
            rp.parse(r.text.splitlines())
        else:
            rp.parse([])
    except requests.RequestException:
        rp.parse([])
    return rp


def _fetch(session: requests.Session, url: str) -> tuple[str, str]:
    """(html, '') or ('', why it was skipped)."""
    try:
        r = session.get(url, timeout=TIMEOUT, allow_redirects=True)
    except requests.RequestException as e:
        return "", f"unreachable ({type(e).__name__})"
    if r.status_code in (401, 403, 429, 503):
        return "", f"blocked ({r.status_code})"
    if r.status_code >= 400:
        return "", f"error {r.status_code}"
    ctype = r.headers.get("content-type", "")
    if "html" not in ctype and "text" not in ctype:
        return "", "not a web page"
    body = r.text[:1_500_000]
    if _CHALLENGE.search(body[:20000]) and len(_EMAIL.findall(body)) == 0:
        return "", "blocked (captcha or challenge page)"
    return body, ""


def extract(page: str, base: str = "") -> dict:
    """Contacts a page publishes: emails, phones, WhatsApp and social links, and same-site contact/about links."""
    text = html.unescape(re.sub(r"<script.*?</script>|<style.*?</style>", " ", page, flags=re.S | re.I))
    emails: list[str] = []
    for m in re.finditer(r'href=["\']mailto:([^"\'?#]+)', page, re.I):
        emails.append(urllib.parse.unquote(m.group(1)).strip())
    plain = re.sub(r"<[^>]+>", " ", text)
    emails += _EMAIL.findall(plain)
    for m in _OBFUSCATED.finditer(plain):
        emails.append(m.group(1) + "@" + re.sub(r"\s*[\[\(\{]\s*dot\s*[\]\)\}]\s*", ".", m.group(2), flags=re.I))
    seen: set[str] = set()
    clean = []
    for e in emails:
        e = e.strip().strip(".,;:").lower()
        if _EMAIL.fullmatch(e) and not _JUNK_EMAIL.search(e) and e not in seen:
            seen.add(e)
            clean.append(e)
    phones = [urllib.parse.unquote(m.group(1)).strip() for m in re.finditer(r'href=["\']tel:([^"\']+)', page, re.I)]
    for m in _PHONE.finditer(plain):
        digits = re.sub(r"\D", "", m.group(0))
        if 9 <= len(digits) <= 15 and not (len(digits) == 8 and digits[:2] in ("19", "20")):
            phones.append(m.group(0).strip())
    pseen, pclean = set(), []
    for p in phones:
        key = re.sub(r"\D", "", p)[-9:]
        if key and key not in pseen:
            pseen.add(key)
            pclean.append(" ".join(p.split()))
    social = {}
    for name, rx in _SOCIAL.items():
        m = rx.search(page)
        if m:
            social[name] = m.group(0).rstrip("/\"'")
    links = []
    host = urllib.parse.urlparse(base).netloc.lower().removeprefix("www.")
    for m in re.finditer(r'<a\s[^>]*href=["\']([^"\'#]+)["\'][^>]*>(.*?)</a>', page, re.I | re.S):
        href, label = m.group(1), re.sub(r"<[^>]+>", "", m.group(2))
        full = urllib.parse.urljoin(base, href)
        u = urllib.parse.urlparse(full)
        if u.scheme in ("http", "https") and u.netloc.lower().removeprefix("www.") == host:
            if _CONTACT_LINK.search(href) or _CONTACT_LINK.search(label):
                if full not in links:
                    links.append(full)
    return {"emails": clean, "phones": pclean[:5], "social": social, "links": links}


def scan_site(website: str, pause: float = PAUSE, session: requests.Session | None = None) -> dict:
    """Up to MAX_PAGES pages of one site. {'emails', 'phones', 'social', 'pages', 'status', 'found_on'}."""
    base = _norm_url(website)
    out = {"emails": [], "phones": [], "social": {}, "pages": 0, "status": "", "found_on": ""}
    if not base:
        out["status"] = "no website"
        return out
    s = session or requests.Session()
    s.headers.update({"User-Agent": UA, "Accept-Language": "en;q=0.9"})
    rp = _robots(base, s)
    queue, done = [base], []
    while queue and len(done) < MAX_PAGES:
        url = queue.pop(0)
        if url in done:
            continue
        if not rp.can_fetch(UA, url):
            out["status"] = out["status"] or "robots.txt asks not to"
            done.append(url)
            continue
        if done:
            time.sleep(pause)
        page, why = _fetch(s, url)
        done.append(url)
        if not page:
            if not out["pages"]:
                out["status"] = why
                return out
            continue
        out["pages"] += 1
        got = extract(page, url)
        for e in got["emails"]:
            if e not in out["emails"]:
                out["emails"].append(e)
                out["found_on"] = out["found_on"] or url
        for p in got["phones"]:
            if p not in out["phones"]:
                out["phones"].append(p)
        for k, v in got["social"].items():
            out["social"].setdefault(k, v)
        for link in got["links"]:
            if link not in done and link not in queue:
                queue.append(link)
        if out["emails"] and len(done) >= 2:
            break  # enough: an email from the home page plus the contact page
    out["status"] = "found" if out["emails"] else (out["status"] or "no email published")
    return out


# ------------------------------------------------------------------ the job


def _row(biz: dict, got: dict) -> dict:
    low = {str(k).lower(): v for k, v in biz.items()}
    phone = str(low.get("phone") or "") or (got["phones"][0] if got["phones"] else "")
    return {
        "Business": str(low.get("business") or low.get("name") or low.get("company") or ""),
        "Website": str(low.get("website") or low.get("url") or ""),
        "Email": ", ".join(got["emails"][:3]),
        "Phone": phone if phone else "",
        "WhatsApp": got["social"].get("WhatsApp", ""),
        "Facebook": got["social"].get("Facebook", ""),
        "Instagram": got["social"].get("Instagram", ""),
        "LinkedIn": got["social"].get("LinkedIn", ""),
        "Address": str(low.get("address") or ""),
        "Maps link": str(low.get("maps link") or low.get("maps") or ""),
        "Status": got["status"],
        "Found on": got["found_on"],
    }


def run(businesses: list[dict], name: str = "business contacts", progress=None, scan=scan_site) -> dict:
    """Scan every business (4 at a time). Returns the batch."""
    rows: list[dict | None] = [None] * len(businesses)

    def one(i: int) -> None:
        biz = businesses[i]
        site = str({str(k).lower(): v for k, v in biz.items()}.get("website") or "")
        try:
            got = scan(site) if site else {"emails": [], "phones": [], "social": {}, "status": "no website", "found_on": ""}
        except Exception as e:  # noqa: BLE001 - one bad site never stops the rest
            got = {"emails": [], "phones": [], "social": {}, "status": f"failed ({type(e).__name__})", "found_on": ""}
        rows[i] = _row(biz, got)
        if progress:
            progress(sum(1 for r in rows if r is not None), len(rows))

    with ThreadPoolExecutor(WORKERS, thread_name_prefix="zuvo-contacts") as pool:
        list(pool.map(one, range(len(businesses))))
    done = [r for r in rows if r]
    b = batches.create(name, COLUMNS, done, "contact finder")
    return b


def summary(b: dict) -> str:
    rows = b["rows"]
    with_email = sum(1 for r in rows if r.get("Email"))
    with_phone = sum(1 for r in rows if r.get("Phone"))
    blocked = [r["Business"] for r in rows if str(r.get("Status", "")).startswith(("blocked", "robots"))]
    no_site = sum(1 for r in rows if r.get("Status") == "no website")
    text = (f"Checked {len(rows)} businesses: {with_email} with an email, {with_phone} with a phone number"
            + (f", {no_site} with no website" if no_site else "") + ".")
    if blocked:
        text += f" Skipped {len(blocked)} that block automated visits: {', '.join(blocked[:8])}" + ("..." if len(blocked) > 8 else "") + "."
    return text


def start(businesses: list[dict], name: str = "business contacts", excel: str = "") -> str:
    """Run in a background thread; the HUD hears when it's done. Returns the job id."""
    jid = f"c{int(time.time()) % 100000}"
    state = {"id": jid, "name": name, "total": len(businesses), "done": 0, "status": "running", "batch": "", "text": ""}
    with _jobs_lock:
        _jobs[jid] = state

    def work() -> None:
        try:
            def prog(n, total):
                state["done"] = n

            b = run(businesses, name, prog)
            state["batch"] = b["id"]
            text = summary(b)
            if excel:
                from ..office import excel as xl, out_path

                cols, data = batches.table(b)
                p = out_path(excel, ".xlsx")
                xl.build(p, [{"name": "Contacts", "columns": cols, "rows": data}])
                text += f" Saved to {p}."
            state["text"] = text + f" (batch {b['id']})"
            state["status"] = "done"
        except Exception as e:  # noqa: BLE001
            logger.exception("contact finder failed")
            state["status"], state["text"] = "failed", f"The contact search stopped: {e}"
        if NOTIFY:
            try:
                NOTIFY({"type": "reply", "text": state["text"], "speak": False, "status": "completed" if state["status"] == "done" else "error"})
            except Exception:
                logger.debug("contact notify failed", exc_info=True)

    threading.Thread(target=work, name=f"zuvo-contacts-{jid}", daemon=True).start()
    return jid


def status() -> list[dict]:
    with _jobs_lock:
        return [dict(j) for j in list(_jobs.values())[-5:]]
