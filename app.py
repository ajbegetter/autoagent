#!/usr/bin/env python3
"""Lead Agent: finds local businesses area by area, reads their websites and
prepares a message and flyer. Run: python app.py"""
import csv, io, ipaddress, json, os, re, socket, sqlite3, ssl, subprocess, sys, threading, time
import urllib.error, urllib.parse, urllib.request, urllib.robotparser, webbrowser
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.environ.get("LEAD_DB", os.path.join(HERE, "leads.db"))
PORT = int(os.environ.get("LEAD_PORT", "8765"))
VERSION = "1.2"                                    # shown at the top of the page
UA = "LeadAgent/1.0 (personal desktop tool; low volume)"
GEOCODER = os.environ.get("LEAD_GEOCODER", "https://nominatim.openstreetmap.org/search")
STAC = os.environ.get("LEAD_STAC", "https://stac.overturemaps.org")      # Overture Maps open business data
LOCAL_PLACES = os.environ.get("LEAD_PLACES")       # test data file instead of the online data
ALLOW_LOCAL = os.environ.get("LEAD_TEST") == "1"   # used only by the offline test
PAUSE = 0 if ALLOW_LOCAL else 15                   # seconds between areas

# words looked for in each business's category names
CATEGORIES = {
    "Restaurants and cafes": r"restaurant|cafe|coffee_shop|eatery|diner",
    "Dentists": r"dentist|dental|orthodont",
    "Salons and beauty": r"salon|barber|spa\b|\bspas\b|beauty_s",
    "Gyms": r"\bgym|fitness",
    "Auto repair": r"auto\w*_(repair|body|service)|car_repair|tire_|mechanic",
    "Home services": r"plumb|electrician|hvac|roof|painter|house_painting|carpenter|landscap|handyman|garage_door|home_cleaning",
    "Lawyers and accountants": r"lawyer|attorney|law_firm|accountant|tax_|bookkeep",
    "Real estate": r"real_estate",
    "Hotels": r"hotel|motel|\binn\b|bed_and_breakfast",
    "Pet services": r"\bpet_|veterinar|animal_hospital",
}
DEFAULTS = {
    "my_name": "", "my_company": "", "my_phone": "", "my_site": "",
    "services": "Websites\nLocal SEO\nSocial media\nWhatsApp chatbots",
    "areas": "\n".join(["Austin, Texas", "Tampa, Florida", "Charlotte, North Carolina",
        "Columbus, Ohio", "Phoenix, Arizona", "Nashville, Tennessee", "Denver, Colorado",
        "Kansas City, Missouri", "Raleigh, North Carolina", "Sacramento, California",
        "Orlando, Florida", "San Antonio, Texas", "Indianapolis, Indiana", "Tucson, Arizona",
        "Richmond, Virginia", "Boise, Idaho", "Omaha, Nebraska", "Tulsa, Oklahoma",
        "Louisville, Kentucky", "Salt Lake City, Utah"]),
    "categories": ["Restaurants and cafes", "Dentists", "Salons and beauty"],
    "per_area": 40, "daily_limit": 15,
    "message": "Hi {business} team, I'm {my_name} from {my_company}. {finding} "
               "We help {category} in {area} with {offer}. I made a small flyer to show the idea. "
               "Would you like to see more? If not, just say no and I won't message again.",
}
STATUSES = {"new", "messaged", "replied", "customer", "no_whatsapp", "do_not_contact"}
lock = threading.RLock()
db = sqlite3.connect(DB, check_same_thread=False)
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS leads(
 id INTEGER PRIMARY KEY, name TEXT, category TEXT, area TEXT, address TEXT,
 phone TEXT UNIQUE, website TEXT, audit TEXT, score INTEGER, status TEXT DEFAULT 'new',
 message TEXT, headline TEXT, notes TEXT DEFAULT '', followed INTEGER DEFAULT 0,
 messaged_at REAL, created REAL);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS sends(id INTEGER PRIMARY KEY, lead INTEGER, day TEXT);
""")

def q(sql, args=(), write=False):
    with lock:
        rows = db.execute(sql, args)
        if write:
            db.commit(); return rows
        return [dict(r) for r in rows.fetchall()]

def kv(key, default=None):
    r = q("SELECT v FROM kv WHERE k=?", (key,))
    return json.loads(r[0]["v"]) if r else default

def put(key, val):
    q("INSERT OR REPLACE INTO kv VALUES(?,?)", (key, json.dumps(val)), True)

def settings():
    return {**DEFAULTS, **(kv("settings") or {})}

# ---------- finding businesses ----------
def spare_certs():
    """Python on Windows can hold outdated certificates. pip carries a current list."""
    try: import certifi
    except ImportError:
        try: from pip._vendor import certifi
        except ImportError: return None
    return ssl.create_default_context(cafile=certifi.where())

def cert_error(ex):
    return isinstance(ex, ssl.SSLCertVerificationError) or isinstance(getattr(ex, "reason", None), ssl.SSLCertVerificationError)

def open_url(url, timeout, handlers=()):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try: return urllib.request.build_opener(*handlers).open(req, timeout=timeout)
    except urllib.error.HTTPError: raise
    except Exception as ex:
        ctx = spare_certs() if cert_error(ex) else None
        if not ctx: raise
        return urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx), *handlers).open(req, timeout=timeout)

def fetch(url):
    try:
        with open_url(url, 60) as r: return r.read(60_000_000)
    except Exception as ex:
        if cert_error(ex):
            raise RuntimeError("the security certificate check failed for %s. Check that this computer's date and time are correct (%s)"
                               % (urllib.parse.urlparse(url).hostname, ex))
        raise RuntimeError("%s did not answer (%s)" % (urllib.parse.urlparse(url).hostname, ex))

def us_phone(raw):
    d = re.sub(r"\D", "", re.split(r"[;,/]|\bx|\bext", str(raw or ""), flags=re.I)[0])
    if len(d) == 10: d = "1" + d
    return d if re.fullmatch(r"1[2-9]\d{2}[2-9]\d{6}", d) else None

def clean_url(u):
    u = (u or "").split(";")[0].strip()
    if not u: return ""
    if not re.match(r"https?://", u, re.I):
        if ":" in u.split("/")[0]: return ""
        u = "http://" + u
    return u if urllib.parse.urlparse(u).hostname else ""

files_cache = {}

def place_files(w, s, e, n):
    """Which files of the newest Overture release cover this area."""
    import pyarrow.parquet as pq
    if "index" not in files_cache:
        release = json.loads(fetch(STAC + "/catalog.json"))["latest"]
        files_cache["index"] = [r for r in pq.read_table(io.BytesIO(fetch("%s/%s/collections.parquet" % (STAC, release))),
            columns=["collection", "type", "bbox", "assets"]).to_pylist() if r["collection"] == "place" and r["type"] == "Feature"]
    out = [r["assets"]["aws"]["alternate"]["s3"]["href"].replace("s3://", "", 1) for r in files_cache["index"]
           if r["bbox"]["xmin"] < e and r["bbox"]["xmax"] > w and r["bbox"]["ymin"] < n and r["bbox"]["ymax"] > s]
    if not files_cache["index"]: files_cache.clear(); raise RuntimeError("the business data list was empty")
    return out

def load_places(w, s, e, n):
    import pyarrow.dataset as ds
    if LOCAL_PLACES: data = ds.dataset(LOCAL_PLACES)
    else:
        from pyarrow import fs
        files = place_files(w, s, e, n)
        if not files: return []
        data = ds.dataset(files, filesystem=fs.S3FileSystem(anonymous=True, region="us-west-2", connect_timeout=20, request_timeout=90))
    f = ds.field
    want = ["names", "taxonomy", "basic_category", "phones", "websites", "addresses", "brand", "confidence", "operating_status"]
    return data.to_table(columns=[c for c in want if c in data.schema.names],
        filter=(f("bbox", "xmin") > w) & (f("bbox", "xmin") < e) & (f("bbox", "ymin") > s) & (f("bbox", "ymin") < n)
               & (f("confidence") >= 0.6) & f("phones").is_valid()).to_pylist()

def find_businesses(area, cats, limit):
    g = json.loads(fetch(GEOCODER + "?" + urllib.parse.urlencode(
        {"q": area, "format": "json", "limit": 1, "countrycodes": "us"})))
    if not g: raise ValueError("could not find that place in the US")
    s, n, w, e = map(float, g[0]["boundingbox"])
    if n - s > 1.5 or e - w > 1.5:
        raise ValueError("area is too large; use a city or neighborhood")
    known = {r["phone"] for r in q("SELECT phone FROM leads")}
    seen, names, rows = set(), {}, []
    for t in load_places(w, s, e, n):
        name = ((t.get("names") or {}).get("primary") or "").strip()
        tax, brand = t.get("taxonomy") or {}, t.get("brand") or {}
        ad = (t.get("addresses") or [{}])[0] or {}
        if not name or (ad.get("country") or "US") != "US": continue
        if t.get("operating_status") not in (None, "open"): continue
        if brand.get("wikidata") or (brand.get("names") or {}).get("primary"): continue      # chains
        names[name.lower()] = names.get(name.lower(), 0) + 1
        main = "%s %s" % (tax.get("primary") or "", t.get("basic_category") or "")
        cat = next((c for c in cats if re.search(CATEGORIES[c], main)), None) or \
              next((c for c in cats if re.search(CATEGORIES[c], " ".join(tax.get("hierarchy") or []))), None)
        phone = next(filter(None, map(us_phone, t.get("phones") or [])), None)
        if not cat or not phone or phone in known or phone in seen: continue
        seen.add(phone)
        rows.append((-(t.get("confidence") or 0), name, {"name": name, "category": cat, "area": area,
            "address": ad.get("freeform") or "", "phone": phone, "website": clean_url((t.get("websites") or [""])[0])}))
    rows.sort(key=lambda r: r[:2])
    # take turns between types, and between businesses with and without a website
    groups = {(c, site): [] for site in (False, True) for c in cats}
    for _, name, b in rows:
        if names[name.lower()] <= 3: groups[(b["category"], bool(b["website"]))].append(b)
    out = []
    while len(out) < limit and any(groups.values()):
        for grp in groups.values():
            if grp and len(out) < limit: out.append(grp.pop(0))
    return out

# ---------- reading websites ----------
def check_public(url):
    """Map data is public and editable, so never let it point us at a private address."""
    p = urllib.parse.urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname: raise ValueError("bad address")
    if ALLOW_LOCAL: return
    for info in socket.getaddrinfo(p.hostname, p.port or 80):
        if not ipaddress.ip_address(info[4][0].split("%")[0]).is_global: raise ValueError("private address")

class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_public(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)

class Page(HTMLParser):
    def __init__(self):
        super().__init__(); self.title = self.desc = ""; self.view = self.form = self.in_title = False; self.links = []
    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        if tag == "title": self.in_title = True
        if tag == "meta":
            n = a.get("name", "").lower()
            if n == "viewport": self.view = True
            if n == "description": self.desc = a.get("content", "").strip()
        if tag == "form": self.form = True
        for k in ("href", "src"):
            if a.get(k): self.links.append(a[k].lower())
    def handle_endtag(self, tag):
        if tag == "title": self.in_title = False
    def handle_data(self, data):
        if self.in_title: self.title += data

# key: (label, points, sentence for message, flyer headline, what we would offer)
ISSUES = {
 "no_site":  ("No website found in business data", 50, "I couldn't find a website listed for you online.", "Get found online with your own website", "a simple, modern website"),
 "down":     ("Website did not open", 45, "I tried to open your website and it didn't load for me.", "A website that is always open", "a fast, reliable website"),
 "mobile":   ("Not set up for phones", 30, "I looked at your website and it doesn't seem to be set up for phones.", "Look great on every phone", "a mobile-friendly website"),
 "https":    ("No secure (https) connection", 20, "I noticed your website opens without a secure connection.", "A website customers can trust", "a secure, up-to-date website"),
 "seo":      ("Missing title or search description", 15, "I noticed your website has no description set for Google search results.", "Be easier to find on Google", "local SEO"),
 "contact":  ("No contact form or booking link on home page", 12, "I didn't see an online booking or contact form on your home page.", "Turn visitors into bookings", "online booking and enquiry forms"),
 "social":   ("No social media links on home page", 10, "I didn't see any social media links on your home page.", "Stay in front of your customers", "social media marketing"),
 "chat":     ("No chat on home page", 5, "I looked at your website and didn't see a chat option.", "Answer customers day and night", "a website or WhatsApp chatbot"),
}
FALLBACK = ("I had a look at your website.", "More customers from your website", "online marketing")

def audit(url):
    if not url: return {"issues": ["no_site"], "title": "", "read": False}
    try:
        check_public(url)
        root = "{0.scheme}://{0.netloc}".format(urllib.parse.urlparse(url))
        try:
            rp = urllib.robotparser.RobotFileParser()
            with open_url(root + "/robots.txt", 8, [SafeRedirect]) as r:
                rp.parse(r.read(100_000).decode("utf-8", "replace").splitlines())
            if not rp.can_fetch(UA, url):
                return {"issues": [], "title": "", "read": False, "note": "The site asks automated tools not to read it. Check it by hand."}
        except Exception: pass
        with open_url(url, 12, [SafeRedirect]) as r:
            final, raw = r.geturl(), r.read(800_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as ex:
        if ex.code in (404, 410, 500, 502, 503):
            return {"issues": ["down"], "title": "", "read": False, "note": "Error %d. Open it yourself before you mention this." % ex.code}
        return {"issues": [], "title": "", "read": False, "note": "The site blocked the reader (%d). Check it by hand." % ex.code}
    except Exception as ex:
        if cert_error(ex):
            return {"issues": [], "title": "", "read": False, "note": "The site's security certificate could not be checked. Open it yourself to see if there is a warning."}
        return {"issues": ["down"], "title": "", "read": False, "note": "Did not open. Open it yourself before you mention this."}
    p = Page()
    try: p.feed(raw)
    except Exception: pass
    links, low, bad = " ".join(p.links), raw.lower(), []
    if not p.view: bad.append("mobile")
    if not final.lower().startswith("https"): bad.append("https")
    if not p.title.strip() or not p.desc: bad.append("seo")
    if not p.form and not re.search(r"book|appointment|reserv|contact|quote|opentable|calendly", links): bad.append("contact")
    if not re.search(r"facebook\.com|instagram\.com|tiktok\.com|linkedin\.com|youtube\.com", links): bad.append("social")
    if not re.search(r"wa\.me|whatsapp|intercom|tawk\.to|crisp\.chat|tidio|livechat|drift\.com|zdassets", low): bad.append("chat")
    return {"issues": bad, "title": " ".join(p.title.split())[:150], "read": True}

def pitch(lead, aud, s):
    top = aud["issues"][0] if aud["issues"] else None
    finding, headline, offer = ISSUES[top][2:] if top else FALLBACK
    if not top and not aud["read"]: finding = "I came across your business online."
    vals = {"business": lead["name"], "area": (lead["area"] or "your area").split(",")[0],
            "category": lead["category"].lower() if lead["category"] in CATEGORIES else "local businesses",
            "finding": finding, "offer": offer, "my_name": s["my_name"] or "[your name]",
            "my_company": s["my_company"] or "[your company]", "phone": lead["phone"], "website": lead["website"]}
    msg = re.sub(r"\{(\w+)\}", lambda m: str(vals.get(m[1], m[0])), s["message"])
    return msg, headline

def save_lead(b):
    a = audit(b["website"]); s = settings()
    msg, head = pitch(b, a, s)
    score = min(100, sum(ISSUES[i][1] for i in a["issues"]) + (20 if a["issues"] else 0))
    cur = q("INSERT OR IGNORE INTO leads(name,category,area,address,phone,website,audit,score,message,headline,created) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)", (b["name"], b["category"], b["area"], b["address"], b["phone"],
            b["website"], json.dumps(a), score, msg, head, time.time()), True)
    return cur.rowcount

# ---------- the agent: one area after another ----------
state = {"running": False, "text": "Ready", "area": ""}
stop = threading.Event()

def agent():
    try:
        fails = 0
        while not stop.is_set():
            s = settings()
            done = kv("done", {})
            todo = [a.strip() for a in s["areas"].splitlines() if a.strip() and a.strip() not in done]
            if not todo: state["text"] = "All areas are finished. Add more in Setup."; return
            area = todo[0]; state.update(area=area, text="Searching %s. This can take a few minutes." % area)
            cats = [c for c in s["categories"] if c in CATEGORIES]
            if not cats: state["text"] = "Choose at least one business type in Setup."; return
            try:
                found = find_businesses(area, cats, int(s["per_area"])); fails = 0
            except ValueError as ex:
                done[area] = "Skipped: %s" % ex; put("done", done); continue
            except Exception as ex:
                fails += 1
                if fails >= 3:
                    state["text"] = "Stopped at %s: %s. Check your internet and try again later." % (area, ex); return
                state["text"] = "%s: %s. Trying again in a minute." % (area, ex)
                stop.wait(60 if PAUSE else 0); continue
            n = 0
            for i, b in enumerate(found, 1):
                if stop.is_set(): break
                state["text"] = "%s: reading %d of %d, %s" % (area, i, len(found), b["name"])
                n += save_lead(b)
            if stop.is_set(): break
            done = kv("done", {}); done[area] = "%d leads" % n; put("done", done)
            state["text"] = "%s finished with %d leads. Next area soon." % (area, n)
            stop.wait(PAUSE)
        state["text"] = "Paused"
    except Exception as ex:
        state["text"] = "Stopped: %s" % ex
    finally:
        state["running"] = False

def today(): return time.strftime("%Y-%m-%d")
def sent_today(): return q("SELECT COUNT(*) c FROM sends WHERE day=?", (today(),))[0]["c"]

def api(path, d):
    if path == "start":
        with lock:
            if not state["running"]:
                stop.clear(); state.update(running=True, text="Starting")
                threading.Thread(target=agent, daemon=True).start()
    elif path == "stop":
        stop.set(); state["text"] = "Pausing after this business"
    elif path == "settings":
        s = settings()
        for k in DEFAULTS:
            if k in d: s[k] = d[k]
        s["per_area"] = max(1, min(200, int(s["per_area"]))); s["daily_limit"] = max(1, min(30, int(s["daily_limit"])))
        put("settings", s)
        for l in q("SELECT * FROM leads WHERE status='new'"):     # refresh drafts not yet sent
            msg, head = pitch(l, json.loads(l["audit"]), s)
            q("UPDATE leads SET message=?,headline=? WHERE id=?", (msg, head, l["id"]), True)
    elif path == "reset_areas": put("done", {})
    elif path == "add":
        phone = us_phone(d.get("phone"))
        if not phone: return {"error": "Enter a valid 10-digit US phone number."}
        if not d.get("name", "").strip(): return {"error": "Enter the business name."}
        if not save_lead({"name": d["name"].strip(), "category": d.get("category") or "Other", "area": d.get("area", ""),
                "address": "", "phone": phone, "website": clean_url(d.get("website"))}):
            return {"error": "That phone number is already in your leads."}
    elif path == "edit":
        for k in ("message", "headline", "notes"):
            if k in d: q("UPDATE leads SET %s=? WHERE id=?" % k, (str(d[k]), d["id"]), True)
    elif path == "status":
        if d["status"] not in STATUSES: return {"error": "Unknown status"}
        rows = q("SELECT * FROM leads WHERE id=?", (d["id"],))
        if not rows: return {"error": "Lead not found"}
        if d["status"] == "messaged":
            l = rows[0]
            if l["status"] == "do_not_contact": return {"error": "This business is marked do not contact."}
            q("INSERT INTO sends(lead,day) VALUES(?,?)", (l["id"], today()), True)
            q("UPDATE leads SET status='messaged',followed=?,messaged_at=? WHERE id=?",
              (1 if l["messaged_at"] else 0, time.time(), l["id"]), True)
        else: q("UPDATE leads SET status=? WHERE id=?", (d["status"], d["id"]), True)
    else: return {"error": "Unknown action"}
    return {"ok": True}

def snapshot():
    leads = q("SELECT * FROM leads ORDER BY score DESC, id")
    for l in leads:
        l["audit"] = json.loads(l["audit"])
        l["issues"] = [ISSUES[i][0] for i in l["audit"]["issues"]]
        l["due"] = l["status"] == "messaged" and not l["followed"] and time.time() - (l["messaged_at"] or 0) > 3 * 86400
    return {"version": VERSION, "leads": leads, "agent": state, "settings": settings(), "categories": list(CATEGORIES),
            "done": kv("done", {}), "sent_today": sent_today()}

def export():
    f = io.StringIO(); w = csv.writer(f)
    cols = ["name", "category", "area", "address", "phone", "website", "score", "status", "notes"]
    w.writerow(cols + ["issues"])
    safe = lambda v: "'" + v if isinstance(v, str) and v[:1] in "=+-@" else v
    for l in snapshot()["leads"]: w.writerow([safe(l[c]) for c in cols] + ["; ".join(l["issues"])])
    return ("\ufeff" + f.getvalue()).encode()

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def reply(self, body, kind="application/json", code=200, extra=()):
        self.send_response(code); self.send_header("Content-Type", kind); self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store"); self.send_header("X-Frame-Options", "DENY")
        for k, v in extra: self.send_header(k, v)
        self.end_headers(); self.wfile.write(body)
    def ok_host(self):          # only this computer's own page may talk to the app
        ok = self.headers.get("Host") in ("127.0.0.1:%d" % PORT, "localhost:%d" % PORT)
        if not ok: self.reply(b"{}", code=403)
        return ok
    def do_GET(self):
        if not self.ok_host(): return
        if self.path == "/":
            with open(os.path.join(HERE, "index.html"), "rb") as f: self.reply(f.read(), "text/html; charset=utf-8")
        elif self.path == "/api/state": self.reply(json.dumps(snapshot()).encode())
        elif self.path == "/leads.csv": self.reply(export(), "text/csv; charset=utf-8", extra=[("Content-Disposition", "attachment; filename=leads.csv")])
        else: self.reply(b"{}", code=404)
    def do_POST(self):
        if not self.ok_host(): return
        if self.headers.get("Content-Type") != "application/json": return self.reply(b"{}", code=415)
        try:
            d = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            out = api(self.path.replace("/api/", "", 1), d)
        except Exception as ex: out = {"error": str(ex)}
        self.reply(json.dumps(out).encode())

def need_packages():
    try: import certifi, pyarrow.dataset; return
    except ImportError: pass
    print("First start: installing the free data reader (pyarrow) and certificate list (certifi). This happens once.")
    if subprocess.call([sys.executable, "-m", "pip", "install", "pyarrow", "certifi"]):
        sys.exit("Could not install pyarrow and certifi. Check your internet, then start again.")

class Server(ThreadingHTTPServer):
    # On Windows, address reuse lets two copies share a port, and the old copy keeps answering.
    allow_reuse_address = os.name != "nt"

def running_version(port):
    """None if nothing answers on this port, "" if it is an older copy or another program."""
    try: socket.create_connection(("127.0.0.1", port), 1).close()
    except OSError: return None
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open("http://127.0.0.1:%d/api/state" % port, timeout=5) as r:
            return str(json.loads(r.read()).get("version", ""))
    except Exception: return ""

def start_server():
    """Open the copy that is already running if it is this version, otherwise use the next free port."""
    global PORT
    for port in range(PORT, PORT + 10):
        found = running_version(port)
        if found == VERSION: return port, None
        if found is None:
            try: srv = Server(("127.0.0.1", port), H)
            except OSError: continue
            PORT = port
            return port, srv
        print("An older Lead Agent or another program is using port %d. Close any other Lead Agent window." % port)
    sys.exit("No free port found. Close other Lead Agent windows, then start again.")

if __name__ == "__main__":
    need_packages()
    port, srv = start_server()
    url = "http://127.0.0.1:%d" % port
    if not srv:
        print("Lead Agent is already running. Opening", url); webbrowser.open(url); sys.exit()
    print("Lead Agent", VERSION, "is open at", url, "\nKeep this window open. Press Ctrl+C to stop.")
    if not ALLOW_LOCAL: webbrowser.open(url)
    try: srv.serve_forever()
    except KeyboardInterrupt: pass
