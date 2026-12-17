import sqlite3, os, re, sys, json, threading, time, html as htmllib
import urllib.request, urllib.parse
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from collections import Counter
from datetime import datetime, date, timedelta
from flask import Flask, render_template, request, redirect, url_for, g, abort, jsonify, Response, send_from_directory, send_file
from werkzeug.utils import secure_filename

import importlib.util
# icalendar is only imported the first time a calendar subscription is used (saves ~4 MB otherwise)
ICS_SUPPORTED = importlib.util.find_spec("icalendar") is not None and \
    importlib.util.find_spec("recurring_ical_events") is not None

try:
    import mistune
    from functools import lru_cache
    _md = mistune.create_markdown(plugins=['strikethrough', 'table'])
    # Rendering markdown was ~90% of dashboard/search time; text rarely changes, so remember the results.
    md = lru_cache(maxsize=256)(lambda text: _md(text))
except ImportError:
    def md(text):
        return f"<pre>{text}</pre>" if text else ""

app = Flask(__name__)
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 60 * 60 * 24 * 30   # static files (fonts) cached a month
app.config["TEMPLATES_AUTO_RELOAD"] = True   # template edits still show up without debug mode

@app.context_processor
def _asset_version():
    """Cache-busting version for static/app.* (cached for a month by the browser)."""
    d = os.path.join(os.path.dirname(__file__), "static")
    v = max(int(os.path.getmtime(os.path.join(d, f))) for f in ("app.css", "app-head.js", "app.js"))
    return {"asset_v": v}
# Where the data lives. Default: next to app.py. Settings > Data folder can point it elsewhere;
# that choice is kept in local_config.json (per computer, never part of the download).
APP_DIR = os.path.dirname(os.path.abspath(__file__))
LOCAL_CONFIG = os.path.join(APP_DIR, "local_config.json")

def _local_config():
    try:
        with open(LOCAL_CONFIG, encoding="utf-8") as f:
            c = json.load(f)
            return c if isinstance(c, dict) else {}
    except Exception:
        return {}

def _data_dir():
    d = _local_config().get("data_dir") or ""
    return d if d and os.path.isdir(d) else APP_DIR

DB_PATH = os.environ.get("PHD_DB") or os.path.join(_data_dir(), "research.db")   # always a file on this computer
UPLOAD_DIR = os.path.join(os.path.dirname(__file__), "static", "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)

ENTRY_TYPES = ["paper", "idea", "note", "text", "meeting", "book", "update"]
PAPER_STATUSES = ["to-read", "reading", "done"]

# ── DB ──────────────────────────────────────────────────────────────────────

def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db

@app.teardown_appcontext
def close_db(e=None):
    db = g.pop("db", None)
    if db:
        db.close()

def init_db():
    db = sqlite3.connect(DB_PATH)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS entries (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            type             TEXT NOT NULL DEFAULT 'note',
            title            TEXT NOT NULL,
            tags             TEXT DEFAULT '',
            notes            TEXT DEFAULT '',
            created_at       TEXT DEFAULT (datetime('now', 'localtime')),
            updated_at       TEXT DEFAULT (datetime('now', 'localtime')),

            -- Paper
            authors          TEXT DEFAULT '',
            venue            TEXT DEFAULT '',
            year             INTEGER,
            url              TEXT DEFAULT '',
            abstract         TEXT DEFAULT '',
            key_contributions TEXT DEFAULT '',
            limitations      TEXT DEFAULT '',
            rating           INTEGER,
            status           TEXT DEFAULT 'to-read',

            -- Idea
            related_papers   TEXT DEFAULT '',

            -- Meeting
            meeting_date     TEXT DEFAULT '',
            attendees        TEXT DEFAULT '',
            agenda           TEXT DEFAULT '',
            action_items     TEXT DEFAULT ''
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5(
            title, tags, notes, authors, venue, abstract,
            key_contributions, agenda, action_items, related_papers,
            content='entries', content_rowid='id'
        );
        CREATE TRIGGER IF NOT EXISTS entries_ai AFTER INSERT ON entries BEGIN
            INSERT INTO entries_fts(rowid, title, tags, notes, authors, venue,
                abstract, key_contributions, agenda, action_items, related_papers)
            VALUES (new.id, new.title, new.tags, new.notes, new.authors, new.venue,
                new.abstract, new.key_contributions, new.agenda, new.action_items,
                new.related_papers);
        END;
        CREATE TRIGGER IF NOT EXISTS entries_au AFTER UPDATE ON entries BEGIN
            INSERT INTO entries_fts(entries_fts, rowid, title, tags, notes, authors,
                venue, abstract, key_contributions, agenda, action_items, related_papers)
            VALUES ('delete', old.id, old.title, old.tags, old.notes, old.authors,
                old.venue, old.abstract, old.key_contributions, old.agenda,
                old.action_items, old.related_papers);
            INSERT INTO entries_fts(rowid, title, tags, notes, authors, venue,
                abstract, key_contributions, agenda, action_items, related_papers)
            VALUES (new.id, new.title, new.tags, new.notes, new.authors, new.venue,
                new.abstract, new.key_contributions, new.agenda, new.action_items,
                new.related_papers);
        END;
        CREATE TRIGGER IF NOT EXISTS entries_ad AFTER DELETE ON entries BEGIN
            INSERT INTO entries_fts(entries_fts, rowid, title, tags, notes, authors,
                venue, abstract, key_contributions, agenda, action_items, related_papers)
            VALUES ('delete', old.id, old.title, old.tags, old.notes, old.authors,
                old.venue, old.abstract, old.key_contributions, old.agenda,
                old.action_items, old.related_papers);
        END;
        CREATE TABLE IF NOT EXISTS images (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            entry_id    INTEGER,
            filename    TEXT,
            uploaded_at TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS focus_sessions (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            entry_id     INTEGER,
            duration_min INTEGER,
            completed_at TEXT,
            created_at   TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS todos (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            entry_id   INTEGER,
            title      TEXT NOT NULL,
            due_date   TEXT DEFAULT '',
            priority   TEXT DEFAULT 'medium',
            done       INTEGER DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now','localtime')),
            updated_at TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS plan_tasks (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            title      TEXT NOT NULL,
            sprint     TEXT DEFAULT '',
            start_date TEXT NOT NULL,
            end_date   TEXT NOT NULL,
            progress   INTEGER DEFAULT 0,
            color      TEXT DEFAULT 'blue',
            created_at TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS feature_requests (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            text       TEXT NOT NULL,
            status     TEXT DEFAULT 'open',
            created_at TEXT DEFAULT (datetime('now','localtime')),
            updated_at TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS settings (
            key   TEXT PRIMARY KEY,
            value TEXT DEFAULT ''
        );
        -- Shared with the co-author (the only data that ever leaves this machine)
        CREATE TABLE IF NOT EXISTS shared_items (
            uid        TEXT PRIMARY KEY,
            kind       TEXT NOT NULL DEFAULT 'todo',      -- 'todo' | 'note'
            title      TEXT NOT NULL DEFAULT '',
            body       TEXT DEFAULT '',
            done       INTEGER DEFAULT 0,
            author     TEXT DEFAULT '',
            edited_by  TEXT DEFAULT '',
            created_at TEXT NOT NULL,                      -- UTC ISO
            updated_at TEXT NOT NULL,                      -- UTC ISO; newest edit wins when syncing
            deleted    INTEGER DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_entries_created ON entries(created_at);
        CREATE INDEX IF NOT EXISTS idx_todos_due ON todos(due_date, done);
        CREATE INDEX IF NOT EXISTS idx_images_entry ON images(entry_id);
    """)
    db.execute("PRAGMA journal_mode=WAL")
    db.commit()
    # Migrations: add new columns if they don't exist
    cols = {row[1] for row in db.execute("PRAGMA table_info(entries)").fetchall()}
    migrations = [
        ("book_genre",             "ALTER TABLE entries ADD COLUMN book_genre TEXT DEFAULT ''"),
        ("book_chapters",          "ALTER TABLE entries ADD COLUMN book_chapters TEXT DEFAULT ''"),
        ("book_quotes",            "ALTER TABLE entries ADD COLUMN book_quotes TEXT DEFAULT ''"),
        ("book_research_connection","ALTER TABLE entries ADD COLUMN book_research_connection TEXT DEFAULT ''"),
        ("deadline",               "ALTER TABLE entries ADD COLUMN deadline TEXT DEFAULT ''"),
    ]
    for col, sql in migrations:
        if col not in cols:
            db.execute(sql)
    for table in ("todos", "plan_tasks"):
        tcols = {row[1] for row in db.execute(f"PRAGMA table_info({table})").fetchall()}
        if "sort_order" not in tcols:
            db.execute(f"ALTER TABLE {table} ADD COLUMN sort_order INTEGER DEFAULT 0")
        if table == "todos" and "carried_from" not in tcols:
            db.execute("ALTER TABLE todos ADD COLUMN carried_from TEXT DEFAULT ''")
        if table == "todos" and "starred" not in tcols:
            db.execute("ALTER TABLE todos ADD COLUMN starred INTEGER DEFAULT 0")
        if table == "todos" and "category" not in tcols:
            db.execute("ALTER TABLE todos ADD COLUMN category TEXT DEFAULT 'work'")
        if table == "todos" and "notes" not in tcols:
            db.execute("ALTER TABLE todos ADD COLUMN notes TEXT DEFAULT ''")
        if table == "todos" and "client_key" not in tcols:
            db.execute("ALTER TABLE todos ADD COLUMN client_key TEXT")
    ecols = {row[1] for row in db.execute("PRAGMA table_info(entries)").fetchall()}
    if "client_key" not in ecols:
        db.execute("ALTER TABLE entries ADD COLUMN client_key TEXT")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_todos_ck ON todos(client_key) WHERE client_key IS NOT NULL AND client_key != ''")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_entries_ck ON entries(client_key) WHERE client_key IS NOT NULL AND client_key != ''")
    fcols = {row[1] for row in db.execute("PRAGMA table_info(focus_sessions)").fetchall()}
    if "todo_id" not in fcols:
        db.execute("ALTER TABLE focus_sessions ADD COLUMN todo_id INTEGER")
    db.commit()
    db.close()

# ── Helpers ──────────────────────────────────────────────────────────────────

def parse_tags(raw):
    if not raw:
        return []
    return [t.strip().lower() for t in re.split(r"[,;]+", raw) if t.strip()]

def row_to_dict(row):
    d = dict(row)
    d["tags_list"] = parse_tags(d.get("tags", ""))
    return d

def render_entry_html(e):
    if e.get("type") == "text":                 # plain text: shown exactly as typed, no markdown
        from markupsafe import escape
        e["notes_html"] = '<pre class="plain-text">%s</pre>' % escape(e["notes"]) if e.get("notes") else ""
    else:
        e["notes_html"] = md(e["notes"]) if e.get("notes") else ""
    e["abstract_html"] = md(e["abstract"]) if e.get("abstract") else ""
    e["key_contributions_html"] = md(e["key_contributions"]) if e.get("key_contributions") else ""
    e["limitations_html"] = md(e["limitations"]) if e.get("limitations") else ""
    e["agenda_html"] = md(e["agenda"]) if e.get("agenda") else ""
    e["action_items_html"] = md(e["action_items"]) if e.get("action_items") else ""
    e["book_quotes_html"] = md(e.get("book_quotes","")) if e.get("book_quotes") else ""
    e["book_research_connection_html"] = md(e.get("book_research_connection","")) if e.get("book_research_connection") else ""
    return e

def neighbours(db, entry_id):
    """Older / newer entry by creation time (ties broken by id) for ←/→ navigation."""
    cur = db.execute("SELECT created_at FROM entries WHERE id=?", (entry_id,)).fetchone()
    if not cur:
        return None, None
    c = cur["created_at"]
    older = db.execute("SELECT id, title FROM entries WHERE created_at < ? OR (created_at = ? AND id < ?) "
                       "ORDER BY created_at DESC, id DESC LIMIT 1", (c, c, entry_id)).fetchone()
    newer = db.execute("SELECT id, title FROM entries WHERE created_at > ? OR (created_at = ? AND id > ?) "
                       "ORDER BY created_at ASC, id ASC LIMIT 1", (c, c, entry_id)).fetchone()
    return older, newer

def summary_html(e):
    """Markdown-rendered summary for list views: first non-empty content field."""
    for f in ("notes", "abstract", "key_contributions", "agenda", "book_research_connection"):
        if e.get(f):
            return md(e[f]).replace("<img ", '<img loading="lazy" ')
    return ""

def fts_query(q):
    """Turn free text into a safe FTS5 prefix query."""
    toks = re.findall(r"[\w\-\.]+", q, flags=re.UNICODE)
    toks = [t.replace('"', '') for t in toks if t.strip('-.')]
    return " ".join(f'"{t}"*' for t in toks)

def save_uploaded_images(db, entry_id, files):
    saved = []
    ts = datetime.now().strftime("%Y%m%d%H%M%S%f")
    for i, f in enumerate(files):
        if f and f.filename:
            orig = secure_filename(f.filename) or "image.png"
            fname = f"{entry_id}_{ts}_{i}_{orig}"
            f.save(os.path.join(UPLOAD_DIR, fname))
            cur = db.execute("INSERT INTO images (entry_id, filename) VALUES (?,?)", (entry_id, fname))
            saved.append({"id": cur.lastrowid, "filename": fname, "url": f"/static/uploads/{fname}"})
    db.commit()
    return saved

def sentence_case(text):
    """Capitalise the first letter of each sentence; leaves everything else as typed."""
    text = text or ""
    def cap(m):
        before = text[:m.start()].lower()
        if re.search(r"\b(e\.g|i\.e|etc|vs|cf|al|approx|fig|eq)$", before):
            return m.group(0)                       # abbreviation, not a sentence end
        return m.group(1) + m.group(2).upper()
    # skip mixed-case words like iPhone / macOS
    return re.sub(r"(^\s*|[.!?]\s+)([a-z])(?!\w*[A-Z])", cap, text)

def carry_over(db):
    """Unfinished dated to-dos roll forward to today; carried_from keeps the original day."""
    t = date.today().isoformat()
    db.execute("UPDATE todos SET carried_from = CASE WHEN carried_from = '' THEN due_date ELSE carried_from END, "
               "due_date = ? WHERE done = 0 AND due_date != '' AND due_date < ?", (t, t))
    db.commit()

# ── Keep linked images: download remote images in entries into static/uploads ──

IMG_MD_RE = re.compile(r'(!\[[^\]]*\]\()\s*(https?://[^)\s]+)([^)]*\))')
IMG_HTML_RE = re.compile(r'(<img\b[^>]*?\bsrc=["\'])(https?://[^"\']+)(["\'])', re.I)
IMG_FIELDS = ("notes", "abstract", "key_contributions", "limitations", "agenda", "action_items",
              "book_quotes", "book_research_connection")
IMG_EXT = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp", "image/svg+xml": "svg"}

def _download_image(url, entry_id):
    import hashlib
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "image/*"})
    with urllib.request.urlopen(req, timeout=15) as r:
        ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if not ctype.startswith("image/"):
            return None
        data = r.read(25_000_000)
    ext = IMG_EXT.get(ctype, ctype.split("/")[-1][:5] or "img")
    fname = f"{entry_id}_web_{hashlib.sha1(url.encode()).hexdigest()[:12]}.{ext}"
    with open(os.path.join(UPLOAD_DIR, fname), "wb") as f:
        f.write(data)
    return f"/static/uploads/{fname}"

def localize_images(entry_id):
    """Background job: replace remote image links in an entry with local copies (links can expire)."""
    def work():
        db = sqlite3.connect(DB_PATH)
        db.row_factory = sqlite3.Row
        try:
            row = db.execute("SELECT * FROM entries WHERE id=?", (entry_id,)).fetchone()
            if not row:
                return
            done, changes = {}, {}
            def swap(m):
                url = m.group(2)
                if url not in done:
                    try:
                        done[url] = _download_image(url, entry_id)
                    except Exception as ex:
                        app.logger.info("image download failed %s: %s", url[:80], ex)
                        done[url] = None
                return m.group(1) + done[url] + m.group(3) if done[url] else m.group(0)
            for f in IMG_FIELDS:
                text = row[f] if f in row.keys() else None
                if text and "http" in text:
                    new = IMG_HTML_RE.sub(swap, IMG_MD_RE.sub(swap, text))
                    if new != text:
                        changes[f] = new
            if changes:
                sets = ", ".join(f"{k}=?" for k in changes)
                db.execute(f"UPDATE entries SET {sets} WHERE id=?", (*changes.values(), entry_id))
                db.commit()
        finally:
            db.close()
    threading.Thread(target=work, daemon=True).start()

def get_setting(key, default=""):
    row = get_db().execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default

def set_setting(key, value):
    db = get_db()
    db.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
    db.commit()

# ── Paper metadata extraction (Safari clipper + log auto-fill) ───────────────

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"

def http_get(url, timeout=8, limit=3_000_000, accept="text/html,application/xhtml+xml,*/*"):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        ctype = r.headers.get("Content-Type", "")
        data = r.read(limit)
        charset = r.headers.get_content_charset() or "utf-8"
        return data.decode(charset, errors="replace"), ctype, r.geturl()

class _MetaParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta, self.title, self._in_title = {}, "", False
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta":
            k = (a.get("name") or a.get("property") or "").strip().lower()
            if k and a.get("content") is not None:
                self.meta.setdefault(k, []).append(a["content"].strip())
        elif tag == "title":
            self._in_title = True
    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
    def handle_data(self, d):
        if self._in_title:
            self.title += d

def _first(meta, *keys):
    for k in keys:
        v = meta.get(k)
        if v:
            v = v[0] if isinstance(v, list) else v
            if v and v.strip():
                return v.strip()
    return ""

def _fmt_author(a):
    a = a.strip()
    if "," in a:
        last, first = [x.strip() for x in a.split(",", 1)]
        return f"{first} {last}".strip()
    return a

def _clean_text(s):
    s = re.sub(r"<[^>]+>", " ", s or "")
    return re.sub(r"\s+", " ", htmllib.unescape(s)).strip()

ARXIV_RE = re.compile(r"arxiv\.org/(?:abs|pdf|html)/([\w.\-/]+?\d)(?:v\d+)?(?:\.pdf)?(?:[?#/]|$)", re.I)
DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"'<>?#]+)", re.I)

def _arxiv(aid):
    xml, _, _ = http_get(f"https://export.arxiv.org/api/query?id_list={urllib.parse.quote(aid)}", accept="application/atom+xml")
    ns = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
    e = ET.fromstring(xml).find("a:entry", ns)
    if e is None or e.find("a:title", ns) is None:
        return {}
    pub = (e.findtext("a:published", "", ns) or "")[:4]
    jref = e.findtext("arxiv:journal_ref", "", ns)
    return {
        "title": _clean_text(e.findtext("a:title", "", ns)),
        "authors": ", ".join(_clean_text(a.findtext("a:name", "", ns)) for a in e.findall("a:author", ns)),
        "abstract": _clean_text(e.findtext("a:summary", "", ns)),
        "year": int(pub) if pub.isdigit() else None,
        "venue": jref.strip() if jref else "arXiv",
        "url": f"https://arxiv.org/abs/{aid}",
    }

def _crossref(doi):
    txt, _, _ = http_get(f"https://api.crossref.org/works/{urllib.parse.quote(doi)}", accept="application/json")
    m = json.loads(txt).get("message", {})
    year = None
    for k in ("published-print", "published-online", "issued"):
        parts = (m.get(k) or {}).get("date-parts") or [[None]]
        if parts[0] and parts[0][0]:
            year = parts[0][0]; break
    authors = ", ".join(f"{a.get('given','')} {a.get('family','')}".strip() for a in m.get("author", []))
    return {
        "title": _clean_text(": ".join(x for x in [(m.get("title") or [""])[0], (m.get("subtitle") or [""])[0]] if x)),
        "authors": authors,
        "venue": _clean_text((m.get("container-title") or [""])[0]) or m.get("publisher", ""),
        "year": year,
        "abstract": _clean_text(m.get("abstract", "")),
        "url": f"https://doi.org/{doi}",
    }

def _from_meta(meta, page_title="", url=""):
    authors = meta.get("citation_author") or meta.get("dc.creator") or []
    date_s = _first(meta, "citation_publication_date", "citation_date", "citation_online_date",
                    "dc.date", "prism.publicationdate", "article:published_time")
    m = re.search(r"(19|20)\d{2}", date_s)
    return {
        "title": _clean_text(_first(meta, "citation_title", "dc.title", "og:title") or page_title),
        "authors": ", ".join(_fmt_author(a) for a in authors if a.strip()),
        "venue": _clean_text(_first(meta, "citation_journal_title", "citation_conference_title",
                                    "citation_inbook_title", "prism.publicationname", "citation_publisher",
                                    "og:site_name")),
        "year": int(m.group(0)) if m else None,
        "abstract": _clean_text(_first(meta, "citation_abstract", "dc.description", "description", "og:description")),
        "doi": _first(meta, "citation_doi", "dc.identifier", "prism.doi"),
        "url": url,
    }

def extract_paper(url, client_meta=None, page_title=""):
    """Best-effort metadata for a paper URL. client_meta: meta tags scraped by the bookmarklet."""
    url = (url or "").strip()
    out = {"title": "", "authors": "", "venue": "", "year": None, "abstract": "", "url": url}
    def merge(d):
        for k, v in (d or {}).items():
            if k in out and v and not out[k]:
                out[k] = v
    try:
        am = ARXIV_RE.search(url)
        if am:
            merge(_arxiv(am.group(1)))
    except Exception:
        pass
    doi = ""
    if client_meta:
        cm = _from_meta(client_meta, page_title, url)
        doi = cm.pop("doi", "")
        merge(cm)
    if not out["title"] or not out["authors"]:
        try:
            body, ctype, final = http_get(url)
            if "html" in ctype:
                p = _MetaParser(); p.feed(body)
                sm = _from_meta(p.meta, p.title, url)
                doi = doi or sm.pop("doi", "")
                merge(sm)
        except Exception:
            pass
    doi = doi or (DOI_RE.search(url).group(1) if DOI_RE.search(url) else "")
    doi = re.sub(r"^(doi:|https?://(dx\.)?doi\.org/)", "", doi, flags=re.I)
    if doi and (not out["authors"] or not out["abstract"] or not out["venue"]):
        try:
            merge(_crossref(doi))
        except Exception:
            pass
    if not out["title"]:
        out["title"] = page_title.strip() or url
    if len(out["abstract"]) > 4000:
        out["abstract"] = out["abstract"][:4000] + "…"
    return out

# ── External calendars (Apple / iCloud .ics subscriptions) ───────────────────

_ics_cache = {}          # url -> (fetched_at, Calendar | None)
_ics_lock = threading.Lock()
ICS_TTL = 600

def _fetch_ics(url):
    try:
        u = re.sub(r"^webcal://", "https://", url.strip(), flags=re.I)
        txt, _, _ = http_get(u, timeout=10, limit=20_000_000, accept="text/calendar,*/*")
        import icalendar
        cal = icalendar.Calendar.from_ical(txt)
    except Exception as ex:
        app.logger.warning("ICS fetch failed for %s: %s", url, ex)
        cal = None
    with _ics_lock:
        _ics_cache[url] = (time.time(), cal)

def external_events(urls, start, end):
    """Events between start/end (dates) from subscribed calendars; stale-while-revalidate."""
    if not ICS_SUPPORTED or not urls:
        return {}
    import recurring_ical_events
    out = {}
    for url in urls:
        with _ics_lock:
            hit = _ics_cache.get(url)
        if hit is None:
            _fetch_ics(url)
            with _ics_lock:
                hit = _ics_cache.get(url)
        elif time.time() - hit[0] > ICS_TTL:
            with _ics_lock:
                _ics_cache[url] = (time.time(), hit[1])   # avoid stampede
            threading.Thread(target=_fetch_ics, args=(url,), daemon=True).start()
        cal = hit[1] if hit else None
        if cal is None:
            continue
        try:
            evs = recurring_ical_events.of(cal).between(start, end + timedelta(days=1))
        except Exception:
            continue
        for ev in evs:
            ds = ev.get("DTSTART").dt if ev.get("DTSTART") else None
            if ds is None:
                continue
            de = ev.get("DTEND").dt if ev.get("DTEND") else ds
            all_day = not isinstance(ds, datetime)
            if not all_day and ds.tzinfo:
                ds = ds.astimezone().replace(tzinfo=None)
                de = de.astimezone().replace(tzinfo=None) if isinstance(de, datetime) and de.tzinfo else de
            d0 = ds if all_day else ds.date()
            d1 = (de - timedelta(days=1)) if all_day and de > ds else (de.date() if isinstance(de, datetime) else de)
            d = d0
            while d <= d1 and d <= end:
                if d >= start:
                    out.setdefault(d.isoformat(), []).append({
                        "title": str(ev.get("SUMMARY", "(no title)")),
                        "time": "" if all_day else ds.strftime("%H:%M"),
                        "sort": "" if all_day else ds.strftime("%H:%M"),
                    })
                d += timedelta(days=1)
    for v in out.values():
        v.sort(key=lambda x: x["sort"])
    return out

def ics_urls():
    return [u.strip() for u in get_setting("ics_urls").splitlines() if u.strip()]

# ── Routes ───────────────────────────────────────────────────────────────────

@app.route("/manifest.webmanifest")
def web_manifest():
    """Lets Edge/Chrome install the dashboard as its own app window (Windows, Mac, Linux)."""
    resp = jsonify(name="Research Log", short_name="Research Log", start_url="/dashboard", scope="/", display="standalone",
                   background_color="#0f0e12", theme_color="#0f0e12",
                   icons=[{"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png"},
                          {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}])
    resp.headers["Content-Type"] = "application/manifest+json"
    return resp

@app.route("/")
def index():
    return redirect(url_for("entries"))


def dash_context(db):
    """To-dos, plan and events shown beside the timer on both Home and Search."""
    today = date.today()
    t = today.isoformat()
    carry_over(db)
    agenda_todos = [dict(r) for r in db.execute(
        "SELECT t.*, e.title AS entry_title, COALESCE(f.mins, 0) AS focus_min FROM todos t "
        "LEFT JOIN entries e ON e.id=t.entry_id "
        "LEFT JOIN (SELECT todo_id, SUM(duration_min) AS mins FROM focus_sessions GROUP BY todo_id) f ON f.todo_id=t.id "
        "WHERE t.done=0 AND t.due_date != '' AND t.due_date <= ? "
        "ORDER BY t.sort_order, t.due_date, CASE t.priority WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END, t.created_at",
        (t,)).fetchall()]
    later_todos = [dict(r) for r in db.execute(
        "SELECT t.*, COALESCE(f.mins, 0) AS focus_min FROM todos t "
        "LEFT JOIN (SELECT todo_id, SUM(duration_min) AS mins FROM focus_sessions GROUP BY todo_id) f ON f.todo_id=t.id "
        "WHERE t.done=0 AND (t.due_date = '' OR t.due_date IS NULL OR (t.due_date > ? AND t.due_date <= ?)) "
        "ORDER BY t.due_date = '', t.due_date, t.sort_order", (t, (today + timedelta(days=14)).isoformat())).fetchall()]
    upcoming = [dict(r) for r in db.execute(
        "SELECT id, title, type, deadline FROM entries WHERE deadline != '' AND deadline >= ? AND deadline <= ? ORDER BY deadline LIMIT 5",
        (t, (today + timedelta(days=14)).isoformat())).fetchall()]
    plan_now = [dict(r) for r in db.execute(
        "SELECT * FROM plan_tasks WHERE start_date <= ? AND end_date >= ? ORDER BY end_date LIMIT 5", (t, t)).fetchall()]
    events_today = external_events(ics_urls(), today, today).get(t, [])
    return dict(today=t, now=datetime.now(), agenda_todos=agenda_todos, later_todos=later_todos,
                upcoming=upcoming, plan_now=plan_now, events_today=events_today)


@app.route("/dashboard")
def dashboard():
    """Home: bento grid of timer, to-dos, stats, week, activity and recent items."""
    db = get_db()
    ctx = dash_context(db)
    return render_template("index.html", **ctx, **home_data(db, date.today()))


MD_NOISE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)|<[^>]+>|[#*_`>|]+|\[([^\]]*)\]\([^)]*\)")

def snippet(row, n=150):
    """One plain-text line from an entry's first non-empty content field."""
    for f in ("notes", "abstract", "key_contributions", "agenda", "book_research_connection"):
        text = row[f] if f in row.keys() else ""
        if text:
            text = re.sub(r"\s+", " ", MD_NOISE_RE.sub(lambda m: m.group(1) or " ", text)).strip(" -")
            return text[:n] + ("…" if len(text) > n else "")
    return ""


def home_data(db, today):
    t = today.isoformat()
    week0 = today - timedelta(days=today.weekday())
    out = {"stats": dashboard_stats(db, today)}

    # Recent items with a one-line preview
    out["recent"] = []
    for r in db.execute("SELECT * FROM entries ORDER BY updated_at DESC, created_at DESC LIMIT 14"):
        out["recent"].append({"id": r["id"], "type": r["type"], "title": r["title"], "status": r["status"],
                              "day": (r["updated_at"] or r["created_at"] or "")[:10], "snip": snippet(r)})

    # This week, day by day: to-dos due (done/total) and entries logged
    w1 = week0 + timedelta(days=6)
    due = {r[0]: (r[1], r[2] or 0) for r in db.execute(
        "SELECT due_date, COUNT(*), SUM(done) FROM todos WHERE due_date BETWEEN ? AND ? GROUP BY 1", (week0.isoformat(), w1.isoformat()))}
    logged = {r[0]: r[1] for r in db.execute(
        "SELECT substr(created_at,1,10), COUNT(*) FROM entries WHERE substr(created_at,1,10) BETWEEN ? AND ? GROUP BY 1",
        (week0.isoformat(), w1.isoformat()))}
    out["week"] = []
    for i in range(7):
        d = week0 + timedelta(days=i); k = d.isoformat(); tot, dn = due.get(k, (0, 0))
        out["week"].append({"dow": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"][i], "day": d.day, "date": k,
                            "total": tot, "done": dn, "entries": logged.get(k, 0), "today": k == t, "past": k < t})

    # Activity heat map: to-dos finished + entries logged + focus sessions per day, last 20 weeks
    weeks = 26
    h0 = week0 - timedelta(days=7 * (weeks - 1))
    act = Counter()
    for sql in ("SELECT substr(updated_at,1,10), COUNT(*) FROM todos WHERE done=1 AND substr(updated_at,1,10) >= ? GROUP BY 1",
                "SELECT substr(created_at,1,10), COUNT(*) FROM entries WHERE substr(created_at,1,10) >= ? GROUP BY 1",
                "SELECT substr(created_at,1,10), COUNT(*) FROM focus_sessions WHERE substr(created_at,1,10) >= ? GROUP BY 1"):
        for day, n in db.execute(sql, (h0.isoformat(),)):
            act[day] += n
    peak = max(act.values(), default=0)
    out["heat"] = []
    for w in range(weeks):
        col = []
        for i in range(7):
            d = h0 + timedelta(days=7 * w + i); n = act.get(d.isoformat(), 0)
            lvl = 0 if not n else min(4, 1 + (3 * n) // max(peak, 1))
            col.append({"date": d.isoformat(), "n": n, "lvl": lvl, "future": d > today})
        out["heat"].append({"days": col, "month": (h0 + timedelta(days=7 * w)).strftime("%b") if (h0 + timedelta(days=7 * w)).day <= 7 else ""})
    out["heat_total"] = sum(act.values())
    out["heat_days"] = len(act)

    # Entries by type, top tags, reading list, last weekly update, recently finished to-dos
    types = [dict(r) for r in db.execute("SELECT type, COUNT(*) AS n FROM entries GROUP BY type ORDER BY n DESC")]
    tmax = max([x["n"] for x in types] + [1])
    for x in types:
        x["pct"] = round(100 * x["n"] / tmax)
    out["types"] = types
    tags = Counter()
    for r in db.execute("SELECT tags FROM entries WHERE tags != ''"):
        tags.update(parse_tags(r["tags"]))
    out["tags"] = tags.most_common(16)
    out["papers"] = [dict(r) for r in db.execute(
        "SELECT id, title, status, type FROM entries WHERE type IN ('paper','book') "
        "ORDER BY CASE status WHEN 'reading' THEN 0 WHEN 'to-read' THEN 1 ELSE 2 END, updated_at DESC LIMIT 5")]
    last = db.execute("SELECT id, title, substr(created_at,1,10) AS day FROM entries WHERE type='update' ORDER BY created_at DESC LIMIT 1").fetchone()
    if last:
        out["last_update"] = dict(last, days=(today - date.fromisoformat(last["day"])).days)
    else:
        out["last_update"] = None
    newest = db.execute("SELECT * FROM entries ORDER BY updated_at DESC, created_at DESC LIMIT 1").fetchone()
    out["latest"] = None
    if newest:
        e = row_to_dict(newest)
        out["latest"] = {"id": e["id"], "title": e["title"], "type": e["type"],
                         "day": (e.get("updated_at") or e.get("created_at") or "")[:10], "html": summary_html(e)}
    out["meetings"] = []
    for r in db.execute("SELECT id, title, meeting_date, created_at, action_items FROM entries WHERE type='meeting' "
                        "ORDER BY COALESCE(NULLIF(meeting_date,''), created_at) DESC LIMIT 4"):
        items = r["action_items"] or ""
        out["meetings"].append({"id": r["id"], "title": r["title"], "day": (r["meeting_date"] or r["created_at"] or "")[:10],
                                "open": len(re.findall(r"- \[ \]", items)), "closed": len(re.findall(r"- \[[xX]\]", items))})
    out["done_recent"] = [dict(r) for r in db.execute(
        "SELECT id, title, substr(updated_at,6,5) AS day, category FROM todos WHERE done=1 ORDER BY updated_at DESC LIMIT 30")]
    return out


def dashboard_stats(db, today):
    """Numbers for the dashboard stat tiles (a handful of small indexed/aggregate queries)."""
    t = today.isoformat()
    week0 = (today - timedelta(days=today.weekday())).isoformat()          # Monday
    d0 = today - timedelta(days=6)
    by_day = {r[0]: r[1] or 0 for r in db.execute(
        "SELECT substr(created_at,1,10), SUM(duration_min) FROM focus_sessions "
        "WHERE substr(created_at,1,10) >= ? GROUP BY 1", (d0.isoformat(),))}
    days = [{"label": "MTWTFSS"[(d0 + timedelta(days=i)).weekday()], "date": (d0 + timedelta(days=i)).isoformat(),
             "min": by_day.get((d0 + timedelta(days=i)).isoformat(), 0)} for i in range(7)]
    peak = max([d["min"] for d in days] + [1])
    for d in days:
        d["pct"] = round(100 * d["min"] / peak)
    focus_days = {r[0] for r in db.execute(
        "SELECT DISTINCT substr(created_at,1,10) FROM focus_sessions WHERE substr(created_at,1,10) >= ?",
        ((today - timedelta(days=120)).isoformat(),))}
    streak, d = 0, today if t in focus_days else today - timedelta(days=1)
    while d.isoformat() in focus_days:
        streak += 1; d -= timedelta(days=1)
    one = lambda sql, *a: db.execute(sql, a).fetchone()[0] or 0
    return {
        "focus_today": days[-1]["min"], "focus_week": sum(x["min"] for x in days), "days": days, "streak": streak,
        "done_today": one("SELECT COUNT(*) FROM todos WHERE done=1 AND substr(updated_at,1,10)=?", t),
        "done_week": one("SELECT COUNT(*) FROM todos WHERE done=1 AND substr(updated_at,1,10)>=?", week0),
        "open": one("SELECT COUNT(*) FROM todos WHERE done=0 AND due_date != '' AND due_date <= ?", t),
        "entries": one("SELECT COUNT(*) FROM entries"),
        "entries_week": one("SELECT COUNT(*) FROM entries WHERE substr(created_at,1,10)>=?", week0),
    }


def search_entries(db, q, limit=12):
    if q:
        fq = fts_query(q)
        rows = []
        if fq:
            try:
                rows = db.execute(
                    "SELECT e.* FROM entries_fts f JOIN entries e ON e.id=f.rowid "
                    "WHERE entries_fts MATCH ? ORDER BY rank LIMIT ?", (fq, limit)).fetchall()
            except sqlite3.OperationalError:
                rows = []
        if not rows:
            like = f"%{q}%"
            rows = db.execute("SELECT * FROM entries WHERE title LIKE ? OR tags LIKE ? OR authors LIKE ? "
                              "ORDER BY created_at DESC LIMIT ?", (like, like, like, limit)).fetchall()
    else:
        rows = db.execute("SELECT * FROM entries ORDER BY updated_at DESC, created_at DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for r in rows:
        e = row_to_dict(r)
        e["summary_html"] = summary_html(e)
        out.append(e)
    return out


@app.route("/api/search")
def api_search():
    q = request.args.get("q", "").strip()
    return render_template("_results.html", results=search_entries(get_db(), q, limit=12), q=q)


@app.route("/log", methods=["GET", "POST"])
def log():
    if request.method == "POST":
        t = request.form.get("type", "note")
        db = get_db()
        db.execute("""
            INSERT INTO entries
                (type, title, tags, notes,
                 authors, venue, year, url, abstract,
                 key_contributions, limitations, rating, status,
                 related_papers,
                 meeting_date, attendees, agenda, action_items,
                 book_genre, book_chapters, book_quotes, book_research_connection,
                 deadline)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (
            t,
            request.form.get("title", "").strip() or "Untitled " + datetime.now().strftime("%Y-%m-%d %H:%M"),
            ",".join(parse_tags(request.form.get("tags", ""))),
            request.form.get("notes", "").strip(),
            request.form.get("authors", "").strip(),
            request.form.get("venue", "").strip(),
            request.form.get("year") or None,
            request.form.get("url", "").strip(),
            request.form.get("abstract", "").strip(),
            request.form.get("key_contributions", "").strip(),
            request.form.get("limitations", "").strip(),
            request.form.get("rating") or None,
            request.form.get("status", "to-read"),
            request.form.get("related_papers", "").strip(),
            request.form.get("meeting_date", "").strip(),
            request.form.get("attendees", "").strip(),
            request.form.get("agenda", "").strip(),
            request.form.get("action_items", "").strip(),
            request.form.get("book_genre", "").strip(),
            request.form.get("book_chapters", "").strip(),
            request.form.get("book_quotes", "").strip(),
            request.form.get("book_research_connection", "").strip(),
            request.form.get("deadline", "").strip(),
        ))
        db.commit()
        entry_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        save_uploaded_images(db, entry_id, request.files.getlist("images"))
        localize_images(entry_id)
        if request.args.get("partial") == "1":
            return redirect(url_for("entry", entry_id=entry_id, partial=1))
        return redirect(url_for("entry", entry_id=entry_id))

    prefill_type = request.args.get("type", "paper")
    prefill_url = request.args.get("url", "")
    return render_template("log.html", types=ENTRY_TYPES,
        statuses=PAPER_STATUSES, prefill_type=prefill_type, prefill_url=prefill_url,
        partial=request.args.get("partial") == "1")


SORTS = {"new": "created_at DESC", "updated": "updated_at DESC, created_at DESC", "old": "created_at ASC", "title": "title COLLATE NOCASE"}

def plain_text(row):
    """All of an entry's body text as one plain line (markdown stripped)."""
    parts = [row[f] for f in ("notes", "abstract", "key_contributions", "limitations", "agenda", "action_items",
                              "book_quotes", "book_research_connection") if f in row.keys() and row[f]]
    return re.sub(r"\s+", " ", MD_NOISE_RE.sub(lambda m: m.group(1) or " ", " ".join(parts))).strip(" -")

def body_preview(row, tokens, n=230):
    """A little of the body for list rows: around the first search hit (hits marked), else the opening lines."""
    from markupsafe import Markup, escape
    text = plain_text(row)
    if not text:
        return ""
    start = 0
    pat = re.compile("(" + "|".join(re.escape(t) for t in tokens) + ")", re.I) if tokens else None
    if pat:
        m = pat.search(text)
        if m and m.start() > 70:
            start = text.rfind(" ", 0, m.start() - 60) + 1
    cut = text[start:start + n]
    out = ("…" if start else "") + cut + ("…" if start + n < len(text) else "")
    if not pat:
        return escape(out)
    return Markup("".join(Markup("<mark>%s</mark>") % part if i % 2 else escape(part) for i, part in enumerate(pat.split(out))))


@app.route("/search")
def search_page():
    """Old search page: now part of Entries."""
    return redirect(url_for("entries", q=request.args.get("q", "").strip() or None))


@app.route("/entries")
def entries():
    """Entries and search in one: big search box, filters, detailed rows; reader on the right."""
    db = get_db()
    filter_type = request.args.get("type", "")
    filter_tag  = request.args.get("tag", "")
    filter_status = request.args.get("status", "")
    q = request.args.get("q", "").strip()
    sort = request.args.get("sort", "")
    if sort not in SORTS and sort != "best":
        sort = "best" if q else "new"

    where, params = "1=1", []
    if filter_type:
        where += " AND e.type = ?"; params.append(filter_type)
    if filter_tag:
        where += " AND (',' || replace(lower(e.tags), ', ', ',') || ',') LIKE ?"; params.append(f"%,{filter_tag.lower()},%")
    if filter_status:
        where += " AND e.status = ?"; params.append(filter_status)

    tokens = [t.replace('"', '') for t in re.findall(r"[\w\-\.]+", q, flags=re.UNICODE) if t.strip('-.')]
    rows = None
    if q:
        fq = fts_query(q)
        if fq:
            order = "f.rank" if sort == "best" else "e." + SORTS[sort].replace(", ", ", e.")
            try:
                rows = db.execute(f"SELECT e.* FROM entries_fts f JOIN entries e ON e.id=f.rowid "
                                  f"WHERE entries_fts MATCH ? AND {where} ORDER BY {order}", [fq] + params).fetchall()
            except sqlite3.OperationalError:
                rows = None
        if not rows:                                   # fall back to a plain substring match
            like = f"%{q}%"
            rows = db.execute(f"SELECT e.* FROM entries e WHERE {where} AND (e.title LIKE ? OR e.tags LIKE ? OR e.authors LIKE ? OR e.notes LIKE ?) "
                              f"ORDER BY e.created_at DESC", params + [like] * 4).fetchall()
    else:
        order = "e." + SORTS[sort if sort in SORTS else "new"].replace(", ", ", e.")
        rows = db.execute(f"SELECT e.* FROM entries e WHERE {where} ORDER BY {order}", params).fetchall()

    items = []
    for r in rows:
        e = row_to_dict(r)
        text_len = len(plain_text(r))
        e["preview"] = body_preview(r, tokens)
        e["words"] = len(plain_text(r).split()) if text_len else 0
        e["day"] = (e.get("created_at") or "")[:10]
        e["edited"] = (e.get("updated_at") or "")[:10]
        items.append(e)

    ctx = dict(entries=items, types=ENTRY_TYPES, statuses=PAPER_STATUSES, filter_type=filter_type, filter_tag=filter_tag,
               filter_status=filter_status, q=q, sort=sort)
    if request.args.get("partial") == "list":
        return render_template("_entry_list.html", **ctx)

    tag_counts = Counter()
    for row in db.execute("SELECT tags FROM entries WHERE tags != ''"):
        tag_counts.update(parse_tags(row["tags"]))
    counts = {t: 0 for t in ENTRY_TYPES}
    for row in db.execute("SELECT type, COUNT(*) as n FROM entries GROUP BY type"):
        if row["type"] in counts:
            counts[row["type"]] = row["n"]
    return render_template("entries.html", all_tags=sorted(tag_counts.items(), key=lambda kv: (-kv[1], kv[0])),
                           counts=counts, total=sum(counts.values()), **ctx)


@app.route("/entry/<int:entry_id>")
def entry(entry_id):
    db = get_db()
    row = db.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()
    if not row:
        abort(404)
    e = render_entry_html(row_to_dict(row))

    # Images
    images = [dict(r) for r in db.execute(
        "SELECT * FROM images WHERE entry_id = ? ORDER BY uploaded_at", (entry_id,)
    ).fetchall()]
    for img in images:
        img["url"] = f"/static/uploads/{img['filename']}"

    # Todos linked to this entry
    todos = [dict(r) for r in db.execute(
        "SELECT * FROM todos WHERE entry_id = ? ORDER BY done, due_date, priority", (entry_id,)
    ).fetchall()]

    # prev / next
    prev_e, next_e = neighbours(db, entry_id)

    template = "entry_partial.html" if request.args.get("partial") == "1" else "entry.html"
    return render_template(template, e=e, prev_e=prev_e, next_e=next_e,
        statuses=PAPER_STATUSES, images=images, todos=todos)


@app.route("/entry/<int:entry_id>/edit", methods=["GET", "POST"])
def edit_entry(entry_id):
    db = get_db()
    row = db.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()
    if not row:
        abort(404)
    e = row_to_dict(row)

    partial = request.args.get("partial") == "1"

    if request.method == "POST":
        db.execute("""
            UPDATE entries SET
                title=?, tags=?, notes=?,
                authors=?, venue=?, year=?, url=?, abstract=?,
                key_contributions=?, limitations=?, rating=?, status=?,
                related_papers=?,
                meeting_date=?, attendees=?, agenda=?, action_items=?,
                book_genre=?, book_chapters=?, book_quotes=?, book_research_connection=?,
                deadline=?,
                updated_at=datetime('now','localtime')
            WHERE id=?
        """, (
            request.form.get("title", "").strip(),
            ",".join(parse_tags(request.form.get("tags", ""))),
            request.form.get("notes", "").strip(),
            request.form.get("authors", "").strip(),
            request.form.get("venue", "").strip(),
            request.form.get("year") or None,
            request.form.get("url", "").strip(),
            request.form.get("abstract", "").strip(),
            request.form.get("key_contributions", "").strip(),
            request.form.get("limitations", "").strip(),
            request.form.get("rating") or None,
            request.form.get("status", "to-read"),
            request.form.get("related_papers", "").strip(),
            request.form.get("meeting_date", "").strip(),
            request.form.get("attendees", "").strip(),
            request.form.get("agenda", "").strip(),
            request.form.get("action_items", "").strip(),
            request.form.get("book_genre", "").strip(),
            request.form.get("book_chapters", "").strip(),
            request.form.get("book_quotes", "").strip(),
            request.form.get("book_research_connection", "").strip(),
            request.form.get("deadline", "").strip(),
            entry_id,
        ))
        db.commit()
        save_uploaded_images(db, entry_id, request.files.getlist("images"))
        localize_images(entry_id)
        if partial:
            row = db.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()
            updated = render_entry_html(row_to_dict(row))
            prev_e, next_e = neighbours(db, entry_id)
            images = [dict(r) for r in db.execute(
                "SELECT * FROM images WHERE entry_id = ? ORDER BY uploaded_at", (entry_id,)
            ).fetchall()]
            for img in images:
                img["url"] = f"/static/uploads/{img['filename']}"
            todos = [dict(r) for r in db.execute(
                "SELECT * FROM todos WHERE entry_id = ? ORDER BY done, due_date, priority", (entry_id,)
            ).fetchall()]
            return render_template("entry_partial.html", e=updated, prev_e=prev_e, next_e=next_e,
                statuses=PAPER_STATUSES, images=images, todos=todos)
        return redirect(url_for("entry", entry_id=entry_id))

    if partial:
        images = [dict(r) for r in db.execute(
            "SELECT * FROM images WHERE entry_id = ? ORDER BY uploaded_at", (entry_id,)
        ).fetchall()]
        for img in images:
            img["url"] = f"/static/uploads/{img['filename']}"
        return render_template("log_partial.html", statuses=PAPER_STATUSES, edit=e, images=images)
    return render_template("log.html", types=ENTRY_TYPES, statuses=PAPER_STATUSES,
        prefill_type=e["type"], edit=e)


@app.route("/entry/<int:entry_id>/delete", methods=["POST"])
def delete_entry(entry_id):
    db = get_db()
    # Delete associated images from disk
    for img in db.execute("SELECT filename FROM images WHERE entry_id=?", (entry_id,)).fetchall():
        fpath = os.path.join(UPLOAD_DIR, img["filename"])
        if os.path.exists(fpath):
            os.remove(fpath)
    import glob as _glob
    for fpath in _glob.glob(os.path.join(UPLOAD_DIR, f"{entry_id}_web_*")):
        os.remove(fpath)
    db.execute("DELETE FROM images WHERE entry_id=?", (entry_id,))
    db.execute("DELETE FROM entries WHERE id = ?", (entry_id,))
    db.commit()
    return redirect(url_for("entries"))


# ── Image upload ──────────────────────────────────────────────────────────────

@app.route("/entry/<int:entry_id>/images", methods=["POST"])
def upload_images(entry_id):
    db = get_db()
    row = db.execute("SELECT id FROM entries WHERE id=?", (entry_id,)).fetchone()
    if not row:
        abort(404)
    saved = save_uploaded_images(db, entry_id, request.files.getlist("images"))
    return jsonify({"ok": True, "images": saved})


@app.route("/entry/<int:entry_id>/images/<int:image_id>", methods=["DELETE"])
def delete_image(entry_id, image_id):
    db = get_db()
    row = db.execute("SELECT * FROM images WHERE id=? AND entry_id=?", (image_id, entry_id)).fetchone()
    if not row:
        abort(404)
    fpath = os.path.join(UPLOAD_DIR, row["filename"])
    if os.path.exists(fpath):
        os.remove(fpath)
    db.execute("DELETE FROM images WHERE id=?", (image_id,))
    db.commit()
    return jsonify({"ok": True})


# ── Calendar ──────────────────────────────────────────────────────────────────

PLAN_COLORS = ["blue", "green", "orange", "purple", "pink", "teal", "red", "grey2"]

# ── Export to plain text (.txt opens in Notepad) ─────────────────────────────

TXT_FIELDS = [("authors", "Authors"), ("venue", "Venue"), ("year", "Year"), ("url", "Link"), ("status", "Status"),
              ("meeting_date", "Meeting date"), ("attendees", "Attendees"), ("deadline", "Due")]
TXT_BODIES = [("abstract", "Abstract"), ("key_contributions", "Key contributions"), ("limitations", "Limitations"),
              ("agenda", "Agenda"), ("action_items", "Action items"), ("book_quotes", "Quotes"),
              ("book_research_connection", "Research connection"), ("notes", "Notes")]

def entry_txt(e):
    lines = [e["title"] or "Untitled", "=" * min(70, max(8, len(e["title"] or ""))),
             "Type: %s    Created: %s    Edited: %s" % (e["type"], (e["created_at"] or "")[:16], (e["updated_at"] or "")[:16])]
    if e["tags"]:
        lines.append("Tags: " + ", ".join(parse_tags(e["tags"])))
    for key, label in TXT_FIELDS:
        if e[key] and not (key == "status" and e["type"] not in ("paper", "book")):
            lines.append("%s: %s" % (label, e[key]))
    for key, label in TXT_BODIES:
        if e[key]:
            lines += ["", label.upper() if e["type"] != "text" else "", str(e[key]).strip()]
    return "\n".join(lines).strip() + "\n"

def txt_response(text, filename):
    """UTF-8 with a BOM and Windows line endings, so Notepad shows it correctly."""
    body = "﻿" + text.replace("\r\n", "\n").replace("\n", "\r\n")
    safe = re.sub(r"[^\w\-. ]+", "", filename).strip()[:80] or "export"
    return Response(body.encode("utf-8"), content_type="text/plain; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="%s.txt"' % safe})

@app.route("/entry/<int:entry_id>/export.txt")
def export_entry_txt(entry_id):
    row = get_db().execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()
    if not row:
        abort(404)
    return txt_response(entry_txt(row), row["title"] or "entry-%d" % entry_id)

@app.route("/export.txt")
def export_all_txt():
    """Everything in one file: entries (optionally one type), then personal to-dos."""
    db = get_db()
    t = request.args.get("type", "")
    rows = db.execute("SELECT * FROM entries" + (" WHERE type = ?" if t else "") + " ORDER BY created_at DESC", ([t] if t else [])).fetchall()
    parts = ["RESEARCH LOG EXPORT  %s  (%d entries)" % (datetime.now().strftime("%Y-%m-%d %H:%M"), len(rows))]
    parts += [entry_txt(r) for r in rows]
    if not t:
        todos = db.execute("SELECT * FROM todos ORDER BY done, due_date, id").fetchall()
        parts.append("TO-DOS\n======\n" + "\n".join("[%s] %s%s" % ("x" if r["done"] else " ", r["title"], "  (due %s)" % r["due_date"] if r["due_date"] else "") for r in todos))
    return txt_response(("\n\n" + "-" * 70 + "\n\n").join(parts), "research-log-" + date.today().isoformat())

@app.route("/shared/export.txt")
def export_shared_txt():
    items = shared_list(get_db())
    out = ["SHARED  %s" % datetime.now().strftime("%Y-%m-%d %H:%M"), "", "TO-DOS", "------"]
    out += ["[%s] %s  (%s)" % ("x" if i["done"] else " ", i["title"], i["author"] or "?") for i in items if i["kind"] == "todo"] or ["(none)"]
    out += ["", "DOCUMENTS", "---------"] + (["%s  (%s)" % (i["title"], i["author"] or "?") for i in items if i["kind"] == "doc"] or ["(none)"])
    out += ["", "NOTES", "-----"]
    for i in items:
        if i["kind"] == "note":
            out += ["", "%s  (%s, edited %s)" % (i["title"] or "Untitled", i["edited_by"] or i["author"] or "?", i["updated_at"][:10]), (i["body"] or "").strip()]
    return txt_response("\n".join(out), "shared-" + date.today().isoformat())


# ── Shared to-dos and notes (two people, synced through a hub) ────────────────
# Everything else in this database stays on this machine. Only rows of shared_items are ever sent,
# and only to the hub address set in Settings. Each row has a random id and a UTC edit time;
# when both sides changed the same row, the newest edit wins. Deletes travel as a "deleted" mark.

import uuid, hmac
from datetime import timezone

SHARED_COLS = ("uid", "kind", "title", "body", "done", "author", "edited_by", "created_at", "updated_at", "deleted")

def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

def shared_list(db):
    return [dict(r) for r in db.execute("SELECT * FROM shared_items WHERE deleted = 0 ORDER BY done, created_at")]

def shared_merge(db, items):
    """Take rows from the other side; keep whichever copy was edited last. Returns how many changed here."""
    changed = 0
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict) or not re.fullmatch(r"[0-9a-f\-]{8,40}", str(it.get("uid", ""))) or it.get("kind") not in ("todo", "note", "doc"):
            continue
        row = {"uid": it["uid"], "kind": it["kind"], "title": str(it.get("title") or "")[:500], "body": str(it.get("body") or "")[:200000],
               "done": 1 if it.get("done") else 0, "author": str(it.get("author") or "")[:60], "edited_by": str(it.get("edited_by") or "")[:60],
               "created_at": str(it.get("created_at") or utc_now())[:30], "updated_at": str(it.get("updated_at") or "")[:30], "deleted": 1 if it.get("deleted") else 0}
        if not row["updated_at"]:
            continue
        mine = db.execute("SELECT updated_at FROM shared_items WHERE uid = ?", (row["uid"],)).fetchone()
        if mine and mine["updated_at"] >= row["updated_at"]:
            continue
        db.execute("INSERT OR REPLACE INTO shared_items (%s) VALUES (%s)" % (",".join(SHARED_COLS), ",".join("?" * len(SHARED_COLS))),
                   [row[c] for c in SHARED_COLS])
        changed += 1
    db.commit()
    return changed

# Shared documents: the row (name, size) syncs like any shared item; the file itself is copied
# to the hub and fetched from it in the background, so nobody waits on an upload.
SHARED_DIR = os.path.join(os.path.dirname(os.path.abspath(DB_PATH)), "shared_files")
MAX_DOC = 50 * 1024 * 1024

def doc_path(uid):
    if not re.fullmatch(r"[0-9a-f\-]{8,40}", uid or ""):
        abort(404)
    return os.path.join(SHARED_DIR, uid + ".bin")

def docs_transfer(db, hub, token, hub_has):
    """Upload files the hub lacks, download files we lack, drop files whose row was deleted."""
    moved = 0
    os.makedirs(SHARED_DIR, exist_ok=True)
    for r in db.execute("SELECT uid, deleted FROM shared_items WHERE kind = 'doc'").fetchall():
        path = os.path.join(SHARED_DIR, r["uid"] + ".bin")
        url = hub + "/api/shared/file/" + r["uid"]
        try:
            if r["deleted"]:
                if os.path.exists(path):
                    os.remove(path)
            elif os.path.exists(path) and r["uid"] not in hub_has:
                with open(path, "rb") as f:
                    req = urllib.request.Request(url, data=f.read(), method="PUT",
                                                 headers={"Content-Type": "application/octet-stream", "X-Hub-Token": token})
                urllib.request.urlopen(req, timeout=120).read()
                moved += 1
            elif not os.path.exists(path) and r["uid"] in hub_has:
                req = urllib.request.Request(url, headers={"X-Hub-Token": token})
                with urllib.request.urlopen(req, timeout=120) as resp, open(path + ".part", "wb") as out:
                    while True:
                        chunk = resp.read(1 << 16)
                        if not chunk:
                            break
                        out.write(chunk)
                os.replace(path + ".part", path)
                moved += 1
        except Exception:
            continue            # try again on the next sync
    return moved

_sync_lock = threading.Lock()
_sync_state = {"at": 0.0, "ok": None, "msg": "Not synced yet", "when": ""}

def shared_sync():
    """Send our shared rows to the hub and merge what it has. Safe to call often; never raises."""
    db = sqlite3.connect(DB_PATH); db.row_factory = sqlite3.Row
    try:
        get = lambda k: (db.execute("SELECT value FROM settings WHERE key=?", (k,)).fetchone() or {"value": ""})["value"]
        hub, token = get("hub_url").strip().rstrip("/"), get("hub_token").strip()
        if not hub:
            _sync_state.update(ok=None, msg="No hub set. Shared items are kept on this computer only.")
            return _sync_state
        if not re.match(r"https?://", hub):
            hub = "http://" + hub
        with _sync_lock:
            mine = [dict(r) for r in db.execute("SELECT * FROM shared_items")]
            req = urllib.request.Request(hub + "/api/shared/sync", data=json.dumps({"items": mine}).encode(),
                                         headers={"Content-Type": "application/json", "X-Hub-Token": token})
            with urllib.request.urlopen(req, timeout=6) as r:
                theirs = json.loads(r.read(5_000_000).decode())
            n = shared_merge(db, theirs.get("items", []))
            n += docs_transfer(db, hub, token, set(theirs.get("files", [])))
        _sync_state.update(ok=True, msg="Synced" + (" (%d updated)" % n if n else ""), when=datetime.now().strftime("%H:%M:%S"), at=time.time())
    except urllib.error.HTTPError as e:
        _sync_state.update(ok=False, msg="Hub refused (%d). Check the shared key." % e.code if e.code in (401, 403) else "Hub error %d" % e.code, at=time.time())
    except Exception as e:
        _sync_state.update(ok=False, msg="Can't reach the hub. Changes are saved here and will sync later.", at=time.time())
    finally:
        db.close()
    return _sync_state

def sync_soon(min_gap=0):
    """Sync in the background so the page never waits on the network."""
    if min_gap and time.time() - _sync_state["at"] < min_gap:
        return
    _sync_state["at"] = time.time()
    threading.Thread(target=shared_sync, daemon=True).start()

def is_local_request():
    return request.remote_addr in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

@app.before_request
def _private_by_default():
    """Other computers can reach exactly one address (the shared sync), and only with the shared key.
    Notes, entries, personal to-dos and every page answer to this computer alone."""
    if is_local_request():
        return None
    sync_call = request.path == "/api/shared/sync" and request.method == "POST"
    file_call = request.path.startswith("/api/shared/file/") and request.method in ("GET", "PUT")
    if not (sync_call or file_call):
        abort(403)
    want = os.environ.get("PHD_HUB_TOKEN") or get_setting("hub_token")
    if not want or len(want) < 8 or not hmac.compare_digest(want, request.headers.get("X-Hub-Token", "")):
        abort(401)

@app.route("/api/shared/sync", methods=["POST"])
def api_shared_sync():
    """The hub side: merge what the caller sent, give back everything we hold."""
    db = get_db()
    shared_merge(db, (request.get_json(silent=True) or {}).get("items", []))
    for r in db.execute("SELECT uid FROM shared_items WHERE kind = 'doc' AND deleted = 1").fetchall():
        if os.path.exists(doc_path(r["uid"])):
            os.remove(doc_path(r["uid"]))
    files = [f[:-4] for f in os.listdir(SHARED_DIR) if f.endswith(".bin")] if os.path.isdir(SHARED_DIR) else []
    return jsonify(items=[dict(r) for r in db.execute("SELECT * FROM shared_items")], files=files)

@app.route("/api/shared/file/<uid>", methods=["GET", "PUT"])
def api_shared_file(uid):
    """Hub side of shared documents: store a file, or hand it out."""
    path = doc_path(uid)
    if request.method == "GET":
        if not os.path.exists(path):
            abort(404)
        return send_file(path, mimetype="application/octet-stream")
    if not get_db().execute("SELECT 1 FROM shared_items WHERE uid = ? AND kind = 'doc' AND deleted = 0", (uid,)).fetchone():
        abort(404)
    if (request.content_length or 0) > MAX_DOC:
        abort(413)
    os.makedirs(SHARED_DIR, exist_ok=True)
    with open(path + ".part", "wb") as f:
        f.write(request.get_data(cache=False)[:MAX_DOC])
    os.replace(path + ".part", path)
    return jsonify(ok=True)

@app.route("/api/shared/doc", methods=["POST"])
def api_shared_doc_add():
    """Share a document from this computer."""
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify(error="No file"), 400
    data = f.read(MAX_DOC + 1)
    if len(data) > MAX_DOC:
        return jsonify(error="Too big. The limit is 50 MB."), 413
    name = os.path.basename(f.filename.replace("\\", "/"))[:200]
    uid, now, me = str(uuid.uuid4()), utc_now(), get_setting("my_name")
    os.makedirs(SHARED_DIR, exist_ok=True)
    with open(doc_path(uid), "wb") as out:
        out.write(data)
    db = get_db()
    db.execute("INSERT INTO shared_items (uid, kind, title, body, done, author, edited_by, created_at, updated_at) VALUES (?,?,?,?,0,?,?,?,?)",
               (uid, "doc", name, str(len(data)), me, me, now, now))
    db.commit(); sync_soon()
    return jsonify(ok=True, uid=uid)

@app.route("/shared/file/<uid>")
def shared_file_open(uid):
    row = get_db().execute("SELECT title FROM shared_items WHERE uid = ? AND kind = 'doc' AND deleted = 0", (uid,)).fetchone()
    path = doc_path(uid)
    if not row or not os.path.exists(path):
        abort(404)
    return send_file(path, as_attachment=True, download_name=row["title"] or "document")

@app.route("/api/shared", methods=["GET"])
def api_shared():
    if request.args.get("sync") == "1":
        shared_sync()
    items = shared_list(get_db())
    for i in items:
        if i["kind"] == "doc":
            i["local"] = os.path.exists(os.path.join(SHARED_DIR, i["uid"] + ".bin"))
    return jsonify(items=items, me=get_setting("my_name"), sync=_sync_state, hub=bool(get_setting("hub_url").strip()))

@app.route("/api/shared", methods=["POST"])
def api_shared_add():
    d = request.get_json(silent=True) or request.form
    kind = "note" if d.get("kind") == "note" else "todo"
    title = sentence_case((d.get("title") or "").strip()) if kind == "todo" else (d.get("title") or "").strip()
    if not title and not (d.get("body") or "").strip():
        return jsonify(error="Empty"), 400
    now, me = utc_now(), get_setting("my_name")
    db = get_db()
    uid = str(uuid.uuid4())
    db.execute("INSERT INTO shared_items (uid, kind, title, body, done, author, edited_by, created_at, updated_at) VALUES (?,?,?,?,0,?,?,?,?)",
               (uid, kind, title[:500], (d.get("body") or "")[:200000], me, me, now, now))
    db.commit(); sync_soon()
    return jsonify(ok=True, uid=uid)

@app.route("/api/shared/<uid>", methods=["POST", "PATCH", "DELETE"])
def api_shared_edit(uid):
    db = get_db()
    row = db.execute("SELECT * FROM shared_items WHERE uid = ?", (uid,)).fetchone()
    if not row:
        return jsonify(error="Not found"), 404
    now, me = utc_now(), get_setting("my_name")
    if request.method == "DELETE":
        db.execute("UPDATE shared_items SET deleted = 1, updated_at = ?, edited_by = ? WHERE uid = ?", (now, me, uid))
        if row["kind"] == "doc" and os.path.exists(doc_path(uid)):
            os.remove(doc_path(uid))
    else:
        d = request.get_json(silent=True) or request.form
        title = d.get("title", row["title"]); body = d.get("body", row["body"])
        done = (1 if d.get("done") in (True, 1, "1", "true") else 0) if "done" in d else row["done"]
        db.execute("UPDATE shared_items SET title = ?, body = ?, done = ?, updated_at = ?, edited_by = ? WHERE uid = ?",
                   (str(title).strip()[:500], str(body)[:200000], done, now, me, uid))
    db.commit(); sync_soon()
    return jsonify(ok=True)

@app.route("/settings/data-folder", methods=["GET", "POST"])
def settings_data_folder():
    """Choose the folder the data is read from and written to.
    A folder that already holds research.db is opened as it is. An empty one gets a copy of the
    current data first. Nothing is ever deleted or overwritten; the old folder keeps its files."""
    global DB_PATH, SHARED_DIR
    cur = os.path.dirname(os.path.abspath(DB_PATH))
    info = lambda **kw: jsonify(path=cur, default=APP_DIR, locked=bool(os.environ.get("PHD_DB")), **kw)
    if request.method == "GET":
        return info()
    if os.environ.get("PHD_DB"):
        return info(error="The data location is fixed by PHD_DB for this run."), 400
    raw = str((request.get_json(silent=True) or request.form).get("path") or "").strip().strip('"')
    new = os.path.abspath(os.path.expanduser(os.path.expandvars(raw))) if raw else APP_DIR
    if new == cur:
        return info(msg="Already using this folder.")
    try:
        os.makedirs(new, exist_ok=True)
        probe = os.path.join(new, ".researchlog-write-test")
        open(probe, "w").close(); os.remove(probe)
    except Exception as e:
        return info(error="Can't write to that folder: %s" % e), 400
    target = os.path.join(new, "research.db")
    if os.path.exists(target):
        try:                                           # must be a real database before we switch to it
            chk = sqlite3.connect(target); chk.execute("SELECT count(*) FROM sqlite_master").fetchone(); chk.close()
        except Exception:
            return info(error="That folder has a research.db that can't be opened. Nothing was changed."), 400
        msg = "Now using the data already in that folder."
    else:
        src = sqlite3.connect(DB_PATH); dst = sqlite3.connect(target)
        with dst:
            src.backup(dst)                            # consistent copy, even while in use
        src.close(); dst.close()
        old_shared = os.path.join(cur, "shared_files")
        if os.path.isdir(old_shared) and not os.path.exists(os.path.join(new, "shared_files")):
            import shutil
            shutil.copytree(old_shared, os.path.join(new, "shared_files"))
        msg = "Copied your data into that folder and switched to it. The old copy is still in %s." % cur
    cfg = _local_config(); cfg["data_dir"] = "" if new == APP_DIR else new
    with open(LOCAL_CONFIG, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    old = g.pop("db", None)
    if old:
        old.close()
    DB_PATH = target
    SHARED_DIR = os.path.join(new, "shared_files")
    init_db()
    md.cache_clear()
    cur = new
    return info(msg=msg)

@app.route("/settings/sharing", methods=["GET", "POST"])
def settings_sharing():
    if request.method == "POST":
        d = request.get_json(silent=True) or request.form
        for k in ("my_name", "hub_url", "hub_token"):
            if k in d:
                set_setting(k, str(d.get(k) or "").strip()[:300])
        shared_sync()
    return jsonify(my_name=get_setting("my_name"), hub_url=get_setting("hub_url"), hub_token=get_setting("hub_token"), sync=_sync_state)



@app.route("/calendar")
def calendar():
    import calendar as cal
    db = get_db()
    view = request.args.get("view", "week")
    if view not in ("week", "month", "plan"):
        view = "week"
    today = date.today()

    try:
        anchor = date.fromisoformat(request.args.get("d", ""))
    except ValueError:
        anchor = today
    if request.args.get("year") and request.args.get("month"):
        anchor = date(int(request.args["year"]), int(request.args["month"]), 1)

    if view == "week":
        start = anchor - timedelta(days=anchor.weekday())          # Monday
        end = start + timedelta(days=6)
        days = [start + timedelta(days=i) for i in range(7)]
        prev_d, next_d = start - timedelta(days=7), start + timedelta(days=7)
        title = (f"{start.strftime('%b %-d')} – {end.strftime('%b %-d, %Y')}" if start.month != end.month
                 else f"{start.strftime('%B %-d')} – {end.strftime('%-d, %Y')}")
        weeks = []
    elif view == "month":
        weeks = cal.Calendar(firstweekday=0).monthdatescalendar(anchor.year, anchor.month)
        start, end = weeks[0][0], weeks[-1][-1]
        days = []
        first = anchor.replace(day=1)
        prev_d = (first - timedelta(days=1)).replace(day=1)
        next_d = (first + timedelta(days=32)).replace(day=1)
        title = first.strftime("%B %Y")
    else:  # plan
        start = anchor - timedelta(days=anchor.weekday())
        end = start + timedelta(days=7 * 8 - 1)                     # 8 weeks
        days = [start + timedelta(days=i) for i in range(56)]
        weeks = []
        prev_d, next_d = start - timedelta(days=14), start + timedelta(days=14)
        title = f"{start.strftime('%b %-d')} – {end.strftime('%b %-d, %Y')}"

    carry_over(db)
    s0, s1 = start.isoformat(), end.isoformat()
    entries_by_date, deadlines_by_date = {}, {}
    for r in db.execute(
        "SELECT id, type, title, created_at, meeting_date, deadline FROM entries "
        "WHERE substr(created_at,1,10) BETWEEN ? AND ? OR meeting_date BETWEEN ? AND ? OR deadline BETWEEN ? AND ?",
        (s0, s1, s0, s1, s0, s1)):
        e = dict(r)
        d = e["meeting_date"] if e["type"] == "meeting" and e["meeting_date"] else e["created_at"][:10]
        if s0 <= d <= s1:
            entries_by_date.setdefault(d, []).append(e)
        if e["deadline"] and s0 <= e["deadline"] <= s1:
            deadlines_by_date.setdefault(e["deadline"], []).append(e)

    todos_by_date = {}
    for r in db.execute("SELECT * FROM todos WHERE due_date BETWEEN ? AND ? "
                        "ORDER BY sort_order, CASE priority WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END, created_at",
                        (s0, s1)):
        todos_by_date.setdefault(r["due_date"], []).append(dict(r))

    tasks = [dict(r) for r in db.execute(
        "SELECT * FROM plan_tasks WHERE end_date >= ? AND start_date <= ? ORDER BY sprint, sort_order, start_date, id"
        if view != "plan" else
        "SELECT * FROM plan_tasks WHERE end_date >= ? AND start_date <= ? ORDER BY sprint='' , sprint, sort_order, start_date, id",
        (s0, s1))]
    tasks_by_date = {}
    if view == "plan":
        for t in tasks:
            sd, ed = date.fromisoformat(t["start_date"]), date.fromisoformat(t["end_date"])
            t["c0"] = max(0, (sd - start).days) + 1
            t["c1"] = min(len(days) - 1, (ed - start).days) + 2
            t["cut_l"], t["cut_r"] = sd < start, ed > end
            t["days"] = (ed - sd).days + 1
    else:
        for t in tasks:
            d = max(date.fromisoformat(t["start_date"]), start)
            while d <= min(date.fromisoformat(t["end_date"]), end):
                tasks_by_date.setdefault(d.isoformat(), []).append(t)
                d += timedelta(days=1)

    urls = ics_urls()
    events_by_date = external_events(urls, start, end) if view != "plan" else {}
    sprints = sorted({t["sprint"] for t in tasks if t["sprint"]})

    return render_template("calendar.html",
        view=view, title=title, today=today, anchor=anchor, start=start, end=end,
        days=days, weeks=weeks, prev_d=prev_d.isoformat(), next_d=next_d.isoformat(),
        entries_by_date=entries_by_date, deadlines_by_date=deadlines_by_date,
        todos_by_date=todos_by_date, events_by_date=events_by_date,
        tasks=tasks, tasks_by_date=tasks_by_date, sprints=sprints, colors=PLAN_COLORS,
        ics_urls="\n".join(urls), ics_supported=ICS_SUPPORTED,
        feed_url=request.host_url.rstrip("/") + "/calendar.ics")


# ── Plan (Gantt) tasks ───────────────────────────────────────────────────────

def _valid_date(s):
    try:
        return date.fromisoformat(s).isoformat()
    except Exception:
        return None

@app.route("/plan/tasks", methods=["POST"])
def plan_create():
    d = request.get_json(force=True)
    s, e = _valid_date(d.get("start_date", "")), _valid_date(d.get("end_date", ""))
    title = (d.get("title") or "").strip()
    if not (title and s and e):
        return jsonify({"ok": False, "error": "title, start and end are required"}), 400
    if e < s:
        s, e = e, s
    color = d.get("color") if d.get("color") in PLAN_COLORS else "blue"
    db = get_db()
    cur = db.execute("INSERT INTO plan_tasks (title, sprint, start_date, end_date, progress, color, sort_order) "
                     "VALUES (?,?,?,?,?,?,(SELECT COALESCE(MAX(sort_order),0)+1 FROM plan_tasks))",
                     (title, (d.get("sprint") or "").strip(), s, e, int(d.get("progress") or 0), color))
    db.commit()
    return jsonify({"ok": True, "id": cur.lastrowid})

@app.route("/plan/tasks/<int:task_id>", methods=["POST"])
def plan_update(task_id):
    d = request.get_json(force=True)
    db = get_db()
    row = db.execute("SELECT * FROM plan_tasks WHERE id=?", (task_id,)).fetchone()
    if not row:
        abort(404)
    t = dict(row)
    for k in ("title", "sprint"):
        if k in d:
            t[k] = (d[k] or "").strip() or (t[k] if k == "title" else "")
    for k in ("start_date", "end_date"):
        if k in d and _valid_date(d[k]):
            t[k] = _valid_date(d[k])
    if "progress" in d:
        t["progress"] = max(0, min(100, int(d["progress"] or 0)))
    if d.get("color") in PLAN_COLORS:
        t["color"] = d["color"]
    if t["end_date"] < t["start_date"]:
        t["end_date"] = t["start_date"]
    db.execute("UPDATE plan_tasks SET title=?, sprint=?, start_date=?, end_date=?, progress=?, color=? WHERE id=?",
               (t["title"], t["sprint"], t["start_date"], t["end_date"], t["progress"], t["color"], task_id))
    db.commit()
    return jsonify({"ok": True, "task": t})

@app.route("/plan/tasks/reorder", methods=["POST"])
def plan_reorder():
    """Body: {"rows": [{"id": 3, "sprint": "Sprint 1"}, ...]} in display order."""
    rows = request.get_json(force=True).get("rows", [])
    db = get_db()
    for i, r in enumerate(rows):
        db.execute("UPDATE plan_tasks SET sort_order=?, sprint=? WHERE id=?",
                   (i, (r.get("sprint") or "").strip(), int(r["id"])))
    db.commit()
    return jsonify({"ok": True})

@app.route("/plan/tasks/<int:task_id>/delete", methods=["POST"])
def plan_delete(task_id):
    db = get_db()
    db.execute("DELETE FROM plan_tasks WHERE id=?", (task_id,))
    db.commit()
    return jsonify({"ok": True})


# ── Apple Calendar sync ──────────────────────────────────────────────────────

@app.route("/settings/calendars", methods=["POST"])
def settings_calendars():
    raw = request.form.get("ics_urls", "")
    urls = [u.strip() for u in raw.splitlines() if re.match(r"^(https?|webcal)://", u.strip(), re.I)]
    set_setting("ics_urls", "\n".join(urls))
    with _ics_lock:
        _ics_cache.clear()
    return redirect(request.referrer or url_for("calendar"))

def _ics_escape(s):
    return (s or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")

@app.route("/calendar.ics")
def calendar_feed():
    """Subscribe to this in Apple Calendar (File → New Calendar Subscription)."""
    db = get_db()
    host = request.host.split(":")[0]
    stamp = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//PhD Research Log//EN", "CALSCALE:GREGORIAN",
             "X-WR-CALNAME:PhD Research", "REFRESH-INTERVAL;VALUE=DURATION:PT15M", "X-PUBLISHED-TTL:PT15M"]
    def allday(uid, d0, d1, summary, desc="", url=""):
        try:
            a = date.fromisoformat(d0); b = date.fromisoformat(d1) + timedelta(days=1)
        except Exception:
            return
        lines.extend(["BEGIN:VEVENT", f"UID:{uid}@{host}", f"DTSTAMP:{stamp}",
                      f"DTSTART;VALUE=DATE:{a.strftime('%Y%m%d')}", f"DTEND;VALUE=DATE:{b.strftime('%Y%m%d')}",
                      f"SUMMARY:{_ics_escape(summary)}", "TRANSP:TRANSPARENT"])
        if desc: lines.append(f"DESCRIPTION:{_ics_escape(desc)}")
        if url: lines.append(f"URL:{url}")
        lines.append("END:VEVENT")
    base = request.host_url.rstrip("/")
    for r in db.execute("SELECT id, title, deadline, type, meeting_date FROM entries WHERE deadline != '' OR (type='meeting' AND meeting_date != '')"):
        if r["deadline"]:
            allday(f"due-{r['id']}", r["deadline"], r["deadline"], f"DUE: {r['title']}", url=f"{base}/entry/{r['id']}")
        if r["type"] == "meeting" and r["meeting_date"]:
            allday(f"meeting-{r['id']}", r["meeting_date"], r["meeting_date"], f"Meeting: {r['title']}", url=f"{base}/entry/{r['id']}")
    for r in db.execute("SELECT id, title, due_date, done, priority FROM todos WHERE due_date != ''"):
        allday(f"todo-{r['id']}", r["due_date"], r["due_date"], ("✓ " if r["done"] else "☐ ") + r["title"])
    for r in db.execute("SELECT * FROM plan_tasks"):
        allday(f"plan-{r['id']}", r["start_date"], r["end_date"],
               (f"[{r['sprint']}] " if r["sprint"] else "") + r["title"], desc=f"Progress {r['progress']}%")
    lines.append("END:VCALENDAR")
    # fold long lines per RFC 5545
    out = []
    for ln in lines:
        while len(ln.encode()) > 74:
            cut = 73
            while len(ln[:cut].encode()) > 73: cut -= 1
            out.append(ln[:cut]); ln = " " + ln[cut:]
        out.append(ln)
    return Response("\r\n".join(out) + "\r\n", mimetype="text/calendar",
                    headers={"Content-Disposition": "inline; filename=phd-research.ics"})


# ── Paper clipper ────────────────────────────────────────────────────────────

def _ordinal(n):
    return f"{n}{'th' if 11 <= n % 100 <= 13 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"

def weekly_draft(db, anchor=None):
    """Markdown draft of a weekly update from the week's activity (Mon → anchor day)."""
    today = anchor or date.today()
    mon = today - timedelta(days=today.weekday())
    s0, s1 = mon.isoformat(), (today + timedelta(days=1)).isoformat()
    def rows(sql, *a):
        return [dict(r) for r in db.execute(sql, a).fetchall()]
    # Only work to-dos (blue) go into weekly updates; personal ones (orange) stay out
    done = rows("SELECT title, notes FROM todos WHERE done=1 AND category='work' AND updated_at >= ? AND updated_at < ? "
                "ORDER BY updated_at", s0, s1)
    plan = rows("SELECT title, sprint, progress, end_date FROM plan_tasks WHERE start_date < ? AND end_date >= ? "
                "ORDER BY sprint, sort_order", s1, s0)
    papers = rows("SELECT title, status, authors, year FROM entries WHERE type IN ('paper','book') "
                  "AND (created_at >= ? OR updated_at >= ?) ORDER BY created_at", s0, s0)
    meetings = rows("SELECT title, meeting_date FROM entries WHERE type='meeting' AND "
                    "((meeting_date >= ? AND meeting_date < ?) OR created_at >= ?) ORDER BY meeting_date", s0, s1, s0)
    ideas = rows("SELECT title, type FROM entries WHERE type IN ('idea','note') AND created_at >= ? ORDER BY created_at", s0)
    focus = rows("SELECT COALESCE(t.title, e.title, 'Unassigned') AS what, SUM(f.duration_min) AS mins, COUNT(*) AS n "
                 "FROM focus_sessions f LEFT JOIN todos t ON t.id=f.todo_id LEFT JOIN entries e ON e.id=f.entry_id "
                 "WHERE substr(f.completed_at,1,10) >= ? AND COALESCE(t.category, 'work') = 'work' "
                 "GROUP BY what ORDER BY mins DESC", s0)
    open_todos = rows("SELECT title, notes, due_date, starred FROM todos WHERE done=0 AND category='work' "
                      "ORDER BY starred DESC, sort_order, due_date")
    deadlines = rows("SELECT title, deadline FROM entries WHERE deadline >= ? AND deadline <= ? ORDER BY deadline",
                     today.isoformat(), (today + timedelta(days=21)).isoformat())

    def hm(m):
        return (f"{m // 60}h {m % 60:02d}m" if m >= 60 else f"{m}m")
    L = ["### Current Progress overview", ""]
    def with_notes(line, notes, indent="    "):
        out = [line]
        for ln in (notes or "").splitlines():
            ln = ln.strip().lstrip("-*• ").strip()
            if ln:
                out.append(f"{indent}- {ln}")
        return out
    L += [x for r in done for x in with_notes(f"- ✓ {r['title']}", r["notes"])] or ["- "]
    if plan:
        L += ["", "**Plan**", ""]
        L += [f"- {('[' + r['sprint'] + '] ') if r['sprint'] else ''}{r['title']} — {r['progress']}%" for r in plan]
    L += ["", "### Literature Review", ""]
    L += [f"- {r['title']}" + (f" ({r['authors'].split(',')[0]}{' et al.' if ',' in (r['authors'] or '') else ''}"
          f"{', ' + str(r['year']) if r['year'] else ''})" if r['authors'] else "") + f" — {r['status'] or 'to-read'}"
          for r in papers] or ["- "]
    L += ["", "### Discussions & Meetings", ""]
    L += [f"- {r['title']}" + (f" ({r['meeting_date']})" if r['meeting_date'] else "") for r in meetings] or ["- "]
    if ideas:
        L += ["", "### Ideas & Notes", ""] + [f"- {r['title']}" for r in ideas]
    total = sum(r["mins"] or 0 for r in focus)
    if total:
        L += ["", "### Focus", "", f"- Total: **{hm(total)}** across {sum(r['n'] for r in focus)} sessions"]
        L += [f"- {r['what']}: {hm(r['mins'] or 0)}" for r in focus[:5]]
    L += ["", "## Action Items", "", "### Project Work", ""]
    L += [x for i, r in enumerate(open_todos, 1) for x in with_notes(f"{i}. {r['title']}", r["notes"])] or ["1. "]
    if deadlines:
        L += ["", "### Upcoming deadlines", ""] + [f"- {r['deadline']}: {r['title']}" for r in deadlines]
    title = f"Weekly Update — {_ordinal(today.day)} {today.strftime('%B %Y')}"
    return title, "\n".join(L)

@app.route("/api/weekly-draft")
def api_weekly_draft():
    try:
        anchor = date.fromisoformat(request.args.get("d", ""))
    except ValueError:
        anchor = None
    title, notes = weekly_draft(get_db(), anchor)
    return jsonify({"ok": True, "title": title, "notes": notes})

@app.route("/api/extract")
def api_extract():
    url = request.args.get("url", "").strip()
    if not re.match(r"^https?://", url, re.I):
        return jsonify({"ok": False, "error": "Enter a full http(s) link"}), 400
    data = extract_paper(url)
    return jsonify({"ok": True, **data})

@app.route("/clip")
def clip():
    """Target of the Safari bookmarklet: extracts metadata and logs the paper in one go."""
    url = request.args.get("url", "").strip()
    if not re.match(r"^https?://", url, re.I):
        return render_template("clip.html", error="No page link received."), 400
    db = get_db()
    canon = re.sub(r"(v\d+)?(\.pdf)?$", "", url.split("#")[0])
    cols = "id, title, authors, year, venue"
    am = ARXIV_RE.search(url)
    if am:
        existing = db.execute(f"SELECT {cols} FROM entries WHERE url LIKE ?", (f"%{am.group(1)}%",)).fetchone()
    else:
        existing = db.execute(f"SELECT {cols} FROM entries WHERE url = ? OR url = ? OR url = ?",
                              (url, canon, canon + ".pdf")).fetchone()
    if existing:
        return render_template("clip.html", entry=dict(existing), duplicate=True)
    try:
        meta = json.loads(request.args.get("m", "") or "{}")
        meta = {k.lower(): (v if isinstance(v, list) else [v]) for k, v in meta.items()}
    except Exception:
        meta = {}
    d = extract_paper(url, meta, request.args.get("title", ""))
    sel = request.args.get("sel", "").strip()
    notes = "\n".join("> " + ln for ln in sel.splitlines()) if sel else ""
    cur = db.execute(
        "INSERT INTO entries (type, title, authors, venue, year, url, abstract, status, notes, tags) "
        "VALUES ('paper',?,?,?,?,?,?,'to-read',?,'')",
        (d["title"], d["authors"], d["venue"], d["year"], d["url"] or url, d["abstract"], notes))
    db.commit()
    return render_template("clip.html", entry={"id": cur.lastrowid, **d}, duplicate=False)


# ── Focus Timer ──────────────────────────────────────────────────────────────

@app.route("/focus/log", methods=["POST"])
def focus_log():
    db = get_db()
    data = request.get_json(force=True)
    entry_id = data.get("entry_id") or None
    todo_id = data.get("todo_id") or None
    duration_min = int(data.get("duration_min", 0))
    completed_at = data.get("completed_at", datetime.now().isoformat())
    db.execute(
        "INSERT INTO focus_sessions (entry_id, todo_id, duration_min, completed_at) VALUES (?,?,?,?)",
        (entry_id, todo_id, duration_min, completed_at)
    )
    db.commit()
    return jsonify({"ok": True})


@app.route("/focus/sessions")
def focus_sessions():
    db = get_db()
    rows = db.execute(
        "SELECT fs.*, e.title as entry_title FROM focus_sessions fs "
        "LEFT JOIN entries e ON e.id=fs.entry_id "
        "ORDER BY fs.created_at DESC LIMIT 50"
    ).fetchall()
    return jsonify([dict(r) for r in rows])


# ── API ──────────────────────────────────────────────────────────────────────

# ── Gallery: images in static/uploads plus any extra local folders ───────────

IMG_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".heif", ".tif", ".tiff", ".bmp", ".svg"}
THUMB_DIR = os.path.join(os.path.dirname(__file__), "static", ".thumbs")

def gallery_roots():
    """Root 0 is the app's uploads; then folders saved in settings (one per line)."""
    extra = [os.path.expanduser(p.strip()) for p in get_setting("gallery_folders").splitlines() if p.strip()]
    return [UPLOAD_DIR] + [p for p in extra if os.path.isdir(p)]

def _safe_path(root_idx, rel):
    roots = gallery_roots()
    if root_idx < 0 or root_idx >= len(roots):
        abort(404)
    root = os.path.realpath(roots[root_idx])
    path = os.path.realpath(os.path.join(root, rel))
    if not path.startswith(root + os.sep) or os.path.splitext(path)[1].lower() not in IMG_EXTS or not os.path.isfile(path):
        abort(404)
    return root, path

@app.route("/gallery")
def gallery():
    db = get_db()
    titles = {r["id"]: r["title"] for r in db.execute("SELECT id, title FROM entries")}
    items = []
    for ri, root in enumerate(gallery_roots()):
        for dirpath, dirnames, files in os.walk(root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            if dirpath.count(os.sep) - root.count(os.sep) > 2:      # at most 2 levels deep
                dirnames[:] = []
            for f in files:
                if f.startswith(".") or os.path.splitext(f)[1].lower() not in IMG_EXTS:
                    continue
                full = os.path.join(dirpath, f)
                rel = os.path.relpath(full, root)
                eid = None
                if ri == 0:
                    m = re.match(r"^(\d+)_", f)
                    eid = int(m.group(1)) if m and int(m.group(1)) in titles else None
                items.append({"root": ri, "rel": rel, "name": f, "mtime": os.path.getmtime(full),
                              "entry_id": eid, "entry_title": titles.get(eid, "") if eid else "",
                              "folder": "Uploads" if ri == 0 else os.path.basename(root.rstrip(os.sep))})
        if len(items) > 3000:
            break
    items.sort(key=lambda x: -x["mtime"])
    return render_template("gallery.html", items=items[:3000], folders=get_setting("gallery_folders"),
                           total=len(items))

@app.route("/gallery/folders", methods=["POST"])
def gallery_folders():
    lines = [l.strip() for l in request.form.get("folders", "").splitlines() if l.strip()]
    set_setting("gallery_folders", "\n".join(lines))
    return redirect(url_for("gallery"))

@app.route("/gallery/img/<int:root_idx>/<path:rel>")
def gallery_img(root_idx, rel):
    root, path = _safe_path(root_idx, rel)
    resp = send_file(path, conditional=True)
    resp.headers["Cache-Control"] = "private, max-age=86400"
    return resp

@app.route("/gallery/thumb/<int:root_idx>/<path:rel>")
def gallery_thumb(root_idx, rel):
    """480px JPEG thumbnail via macOS `sips` (handles HEIC); cached in static/.thumbs."""
    import hashlib, subprocess
    root, path = _safe_path(root_idx, rel)
    if path.lower().endswith(".svg") or path.lower().endswith(".gif"):
        return gallery_img(root_idx, rel)
    st = os.stat(path)
    size = max(120, min(2400, request.args.get("s", 480, type=int)))
    key = hashlib.sha1(f"{path}|{st.st_mtime}|{st.st_size}|{size}".encode()).hexdigest()
    os.makedirs(THUMB_DIR, exist_ok=True)
    thumb = os.path.join(THUMB_DIR, key + ".jpg")
    if not os.path.exists(thumb):
        try:
            subprocess.run(["/usr/bin/sips", "-Z", str(size), "-s", "format", "jpeg", "-s", "formatOptions", "70",
                            path, "--out", thumb], check=True, capture_output=True, timeout=20)
        except Exception:
            return gallery_img(root_idx, rel)
    resp = send_file(thumb, mimetype="image/jpeg", conditional=True)
    resp.headers["Cache-Control"] = "private, max-age=604800"
    return resp


# ── JSON API for agents (no browser needed) ─────────────────────────────────

@app.errorhandler(404)
@app.errorhandler(405)
@app.errorhandler(500)
def _api_errors(e):
    code = getattr(e, "code", 500) or 500
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": getattr(e, "description", str(e)) if code != 500 else "server error"}), code
    return e if code != 500 else ("Internal Server Error", 500)

ENTRY_FIELDS = ["type", "title", "tags", "notes", "authors", "venue", "year", "url", "abstract",
                "key_contributions", "limitations", "rating", "status", "related_papers",
                "meeting_date", "attendees", "agenda", "action_items",
                "book_genre", "book_chapters", "book_quotes", "book_research_connection", "deadline"]

def _clean_entry(d, partial=False):
    out = {}
    for k in ENTRY_FIELDS:
        if k not in d:
            continue
        v = d[k]
        if k == "tags":
            v = ",".join(parse_tags(",".join(v) if isinstance(v, list) else (v or "")))
        elif k in ("year", "rating"):
            v = int(v) if str(v or "").strip().isdigit() else None
        else:
            v = (v if isinstance(v, str) else ("" if v is None else str(v))).strip()
        out[k] = v
    if not partial:
        out.setdefault("type", "note")
    return out

def api_error(msg, status=400, **extra):
    return jsonify({"ok": False, "error": msg, **extra}), status

def _json_body():
    try:
        return request.get_json(force=True)
    except Exception:
        return None

@app.route("/api/entries", methods=["GET"])
def api_entries():
    """List entries: ?q=search &type=paper &tag=wifi &limit=50 (compact: id, type, title, tags, date)."""
    db = get_db()
    q, t, tag = (request.args.get(k, "").strip() for k in ("q", "type", "tag"))
    limit = min(request.args.get("limit", 500, type=int), 2000)
    if q:
        rows = search_entries(db, q, limit=2000 if (t or tag) else limit)
    else:
        sql, args = "SELECT * FROM entries WHERE 1=1", []
        if t:
            sql += " AND type=?"; args.append(t)
        if tag:
            sql += " AND (',' || tags || ',') LIKE ?"; args.append(f"%,{tag.lower()},%")
        rows = [dict(r) for r in db.execute(sql + " ORDER BY created_at DESC LIMIT ?", (*args, limit))]
    out = []
    for r in rows:
        tags = parse_tags(r.get("tags", ""))
        if (t and r["type"] != t) or (tag and tag.lower() not in tags):
            continue
        out.append({"id": r["id"], "type": r["type"], "title": r["title"], "tags": tags, "created_at": r["created_at"]})
    return jsonify(out[:limit])

def _create_entry(db, body):
    """Returns (status, payload). Idempotent when body has client_key."""
    if not isinstance(body, dict):
        return 400, {"ok": False, "error": "each item must be a JSON object"}
    ck = (body.get("client_key") or "").strip() or None
    if ck:
        ex = db.execute("SELECT id FROM entries WHERE client_key=?", (ck,)).fetchone()
        if ex:
            return 200, {"ok": True, "id": ex["id"], "existing": True}
    d = _clean_entry(body)
    if d.get("type") not in ENTRY_TYPES:
        return 400, {"ok": False, "error": f"type must be one of {ENTRY_TYPES}"}
    if not d.get("title"):
        return 400, {"ok": False, "error": "title is required"}
    if d["type"] in ("paper", "book"):
        d.setdefault("status", "to-read")
    if ck:
        d["client_key"] = ck
    cols = list(d.keys())
    cur = db.execute(f"INSERT INTO entries ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", [d[c] for c in cols])
    return 201, {"ok": True, "id": cur.lastrowid, "url": f"{request.host_url}entries?selected={cur.lastrowid}"}

@app.route("/api/entries", methods=["POST"])
def api_create_entry():
    """Create one entry (JSON object) or many (JSON array). Optional client_key makes retries safe."""
    body = _json_body()
    if body is None:
        return api_error("body must be JSON")
    db = get_db()
    items = body if isinstance(body, list) else [body]
    results = [_create_entry(db, it) for it in items]
    if any(st >= 400 for st, _ in results):
        db.rollback()
        return api_error("nothing was created", 400,
                         results=[p if st >= 400 else {"ok": True, "skipped": True} for st, p in results])
    db.commit()
    for st, p in results:
        if st == 201:
            localize_images(p["id"])
    if isinstance(body, list):
        return jsonify({"ok": True, "results": [p for _, p in results]}), 201
    st, p = results[0]
    return jsonify(p), st

@app.route("/api/entries/<int:entry_id>", methods=["GET"])
def api_get_entry(entry_id):
    row = get_db().execute("SELECT * FROM entries WHERE id=?", (entry_id,)).fetchone()
    if not row:
        return jsonify({"ok": False, "error": "not found"}), 404
    return jsonify(dict(row))

@app.route("/api/entries/<int:entry_id>", methods=["POST", "PATCH"])
def api_update_entry(entry_id):
    """Update only the fields given. Add "append_notes": "..." to append to notes instead of replacing."""
    body = _json_body()
    if not isinstance(body, dict):
        return api_error("body must be a JSON object")
    d = _clean_entry(body, partial=True)
    db = get_db()
    row = db.execute("SELECT notes, tags FROM entries WHERE id=?", (entry_id,)).fetchone()
    if not row:
        return api_error("not found", 404)
    if body.get("add_tags") or body.get("remove_tags"):
        def as_list(v):
            return parse_tags(",".join(v) if isinstance(v, list) else (v or ""))
        tags = parse_tags(d.get("tags", row["tags"]) or "")
        tags += [t for t in as_list(body.get("add_tags")) if t not in tags]
        rm = set(as_list(body.get("remove_tags")))
        d["tags"] = ",".join(t for t in tags if t not in rm)
    if body.get("append_notes"):
        d["notes"] = ((row["notes"] or "").rstrip() + "\n\n" + str(body["append_notes"]).strip()).strip()
    if "type" in d and d["type"] not in ENTRY_TYPES:
        return jsonify({"ok": False, "error": f"type must be one of {ENTRY_TYPES}"}), 400
    if d:
        sets = ", ".join(f"{k}=?" for k in d)
        db.execute(f"UPDATE entries SET {sets}, updated_at=datetime('now','localtime') WHERE id=?", (*d.values(), entry_id))
        db.commit()
        localize_images(entry_id)
    return jsonify({"ok": True, "id": entry_id, "updated": list(d.keys())})

@app.route("/api/todos/<int:todo_id>", methods=["GET"])
def api_get_todo(todo_id):
    row = get_db().execute("SELECT * FROM todos WHERE id=?", (todo_id,)).fetchone()
    return (jsonify(dict(row)) if row else (jsonify({"ok": False, "error": "not found"}), 404))

@app.route("/api/todos/<int:todo_id>", methods=["POST", "PATCH", "DELETE"])
def api_update_todo(todo_id):
    """Update only the fields given: title, due_date, done, category, notes, append_notes, starred, priority."""
    db = get_db()
    row = db.execute("SELECT * FROM todos WHERE id=?", (todo_id,)).fetchone()
    if not row:
        return api_error("not found", 404)
    if request.method == "DELETE":
        db.execute("DELETE FROM todos WHERE id=?", (todo_id,))
        db.commit()
        return jsonify({"ok": True, "deleted": todo_id})
    d = _json_body()
    if not isinstance(d, dict):
        return api_error("body must be a JSON object")
    upd = {}
    if "entry_id" in d:
        if d["entry_id"] is not None and not db.execute("SELECT 1 FROM entries WHERE id=?", (d["entry_id"],)).fetchone():
            return api_error(f"entry_id {d['entry_id']} does not exist")
        upd["entry_id"] = d["entry_id"]
    if "category" in d and d["category"] not in ("work", "personal"):
        return api_error("category must be work or personal")
    if "priority" in d and d["priority"] not in ("high", "medium", "low"):
        return api_error("priority must be high, medium or low")
    if "due_date" in d and d["due_date"] and not _valid_date(d["due_date"]):
        return api_error("due_date must be YYYY-MM-DD")
    if d.get("title"):
        upd["title"] = sentence_case(str(d["title"]).strip())
    if "due_date" in d:
        upd["due_date"] = _valid_date(d["due_date"] or "") or ""
    if "done" in d:
        upd["done"] = 1 if d["done"] else 0
    if d.get("category") in ("work", "personal"):
        upd["category"] = d["category"]
    if d.get("priority") in ("high", "medium", "low"):
        upd["priority"] = d["priority"]
    if "notes" in d:
        upd["notes"] = (d["notes"] or "").strip()
    if d.get("append_notes"):
        upd["notes"] = ((upd.get("notes", row["notes"]) or "").rstrip() + "\n" + str(d["append_notes"]).strip()).strip()
    if "starred" in d:
        if d["starred"] and not row["starred"]:
            n = db.execute("SELECT COUNT(*) FROM todos WHERE starred=1 AND done=0").fetchone()[0]
            if n >= 3:
                return jsonify({"ok": False, "error": "Top 3 is full. Unstar one first."}), 409
        upd["starred"] = 1 if d["starred"] else 0
    if upd:
        sets = ", ".join(f"{k}=?" for k in upd)
        db.execute(f"UPDATE todos SET {sets}, updated_at=datetime('now','localtime') WHERE id=?", (*upd.values(), todo_id))
        db.commit()
    return jsonify({"ok": True, "id": todo_id, "updated": list(upd.keys())})

@app.route("/api/requests", methods=["GET"])
def api_requests():
    """Feature requests from the in-app help popup. ?status=open"""
    sql, args = "SELECT * FROM feature_requests", []
    if request.args.get("status"):
        sql += " WHERE status=?"; args.append(request.args["status"])
    return jsonify([dict(r) for r in get_db().execute(sql + " ORDER BY status='done', id DESC", args)])

@app.route("/api/requests", methods=["POST"])
def api_add_request():
    text = ((request.get_json(force=True) or {}).get("text") or "").strip()
    if not text:
        return jsonify({"ok": False, "error": "text is required"}), 400
    db = get_db()
    cur = db.execute("INSERT INTO feature_requests (text) VALUES (?)", (text,))
    db.commit()
    return jsonify({"ok": True, "id": cur.lastrowid}), 201

@app.route("/api/requests/<int:req_id>", methods=["POST", "PATCH", "DELETE"])
def api_update_request(req_id):
    db = get_db()
    if request.method == "DELETE":
        db.execute("DELETE FROM feature_requests WHERE id=?", (req_id,))
    else:
        d = request.get_json(force=True) or {}
        if d.get("status") in ("open", "in-progress", "done"):
            db.execute("UPDATE feature_requests SET status=?, updated_at=datetime('now','localtime') WHERE id=?",
                       (d["status"], req_id))
    db.commit()
    return jsonify({"ok": True})

TODO_COLS = "id, title, due_date, done, category, priority, starred, notes, entry_id, carried_from, client_key, sort_order"

@app.route("/api/todos", methods=["GET"])
def api_list_todos():
    """?open=1 unfinished only · ?category=work|personal · ?due=YYYY-MM-DD"""
    sql, args = f"SELECT {TODO_COLS} FROM todos WHERE 1=1", []
    if request.args.get("open"):
        sql += " AND done=0"
    if request.args.get("category") in ("work", "personal"):
        sql += " AND category=?"; args.append(request.args["category"])
    if request.args.get("due"):
        sql += " AND due_date=?"; args.append(request.args["due"])
    return jsonify([dict(r) for r in get_db().execute(sql + " ORDER BY done, due_date, sort_order", args)])

def _create_todo(db, d):
    if not isinstance(d, dict):
        return 400, {"ok": False, "error": "each item must be a JSON object"}
    ck = (d.get("client_key") or "").strip() or None
    if ck:
        ex = db.execute("SELECT id, title FROM todos WHERE client_key=?", (ck,)).fetchone()
        if ex:
            return 200, {"ok": True, "id": ex["id"], "title": ex["title"], "existing": True}
    title = sentence_case((d.get("title") or "").strip())
    if not title:
        return 400, {"ok": False, "error": "title is required"}
    if d.get("due_date") and not _valid_date(d["due_date"]):
        return 400, {"ok": False, "error": "due_date must be YYYY-MM-DD"}
    if d.get("priority") and d["priority"] not in ("high", "medium", "low"):
        return 400, {"ok": False, "error": "priority must be high, medium or low"}
    if d.get("category") and d["category"] not in ("work", "personal"):
        return 400, {"ok": False, "error": "category must be work or personal"}
    eid = d.get("entry_id")
    if eid is not None and not db.execute("SELECT 1 FROM entries WHERE id=?", (eid,)).fetchone():
        return 400, {"ok": False, "error": f"entry_id {eid} does not exist"}
    cur = db.execute(
        "INSERT INTO todos (title, due_date, priority, category, notes, entry_id, client_key, sort_order) "
        "VALUES (?,?,?,?,?,?,?,(SELECT COALESCE(MAX(sort_order),0)+1 FROM todos))",
        (title, _valid_date(d.get("due_date") or "") or date.today().isoformat(), d.get("priority") or "medium",
         d.get("category") or "work", (d.get("notes") or "").strip(), eid, ck))
    return 201, {"ok": True, "id": cur.lastrowid, "title": title}

@app.route("/api/todos", methods=["POST"])
def api_create_todo():
    """One to-do (object) or many (array). Fields: title, due_date, priority, category, notes, entry_id, client_key."""
    body = _json_body()
    if body is None:
        return api_error("body must be JSON")
    db = get_db()
    items = body if isinstance(body, list) else [body]
    results = [_create_todo(db, it) for it in items]
    if any(st >= 400 for st, _ in results):
        db.rollback()
        return api_error("nothing was created", 400,
                         results=[p if st >= 400 else {"ok": True, "skipped": True} for st, p in results])
    db.commit()
    if isinstance(body, list):
        return jsonify({"ok": True, "results": [p for _, p in results]}), 201
    st, p = results[0]
    return jsonify(p), st


# ── Todos ─────────────────────────────────────────────────────────────────────

@app.route("/todos", methods=["GET"])
def todos():
    db = get_db()
    filter_by = request.args.get("filter", "all")
    today_str = date.today().isoformat()

    sql = "SELECT t.*, e.title as entry_title FROM todos t LEFT JOIN entries e ON e.id=t.entry_id WHERE 1=1"
    params = []
    if filter_by == "today":
        sql += " AND t.due_date = ? AND t.done=0"; params.append(today_str)
    elif filter_by == "high":
        sql += " AND t.priority='high' AND t.done=0"
    elif filter_by == "medium":
        sql += " AND t.priority='medium' AND t.done=0"
    elif filter_by == "low":
        sql += " AND t.priority='low' AND t.done=0"
    elif filter_by == "done":
        sql += " AND t.done=1"
    else:
        sql += " AND t.done=0"
    sql += " ORDER BY t.due_date, CASE t.priority WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END, t.created_at"

    todo_list = [dict(r) for r in db.execute(sql, params).fetchall()]
    entries_list = [dict(r) for r in db.execute("SELECT id, title FROM entries ORDER BY title").fetchall()]
    counts_all   = db.execute("SELECT COUNT(*) FROM todos WHERE done=0").fetchone()[0]
    counts_today = db.execute("SELECT COUNT(*) FROM todos WHERE done=0 AND due_date=?", (today_str,)).fetchone()[0]
    counts_done  = db.execute("SELECT COUNT(*) FROM todos WHERE done=1").fetchone()[0]

    return render_template("todos.html",
        todos=todo_list, filter_by=filter_by,
        entries_list=entries_list,
        counts_all=counts_all, counts_today=counts_today, counts_done=counts_done,
        today=today_str)


@app.route("/todos", methods=["POST"])
def create_todo():
    db = get_db()
    title = sentence_case(request.form.get("title", "").strip())
    if not title:
        return redirect(url_for("todos"))
    due_date  = request.form.get("due_date", "").strip()
    priority  = request.form.get("priority", "medium")
    entry_id  = request.form.get("entry_id") or None
    category  = "personal" if request.form.get("category") == "personal" else "work"
    m = re.match(r"^\s*p:\s*(.+)$", title, re.I | re.S)     # "p: renew passport" → personal
    if m:
        category, title = "personal", sentence_case(m.group(1).strip())
    db.execute(
        "INSERT INTO todos (entry_id, title, due_date, priority, category, sort_order) "
        "VALUES (?,?,?,?,?,(SELECT COALESCE(MAX(sort_order),0)+1 FROM todos))",
        (entry_id, title, due_date, priority, category)
    )
    db.commit()
    # If called with JSON or AJAX, return JSON
    if request.headers.get("Accept", "").startswith("application/json"):
        todo_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        return jsonify({"ok": True, "id": todo_id, "title": title, "category": category})
    return redirect(request.referrer or url_for("todos"))


@app.route("/todos/reorder", methods=["POST"])
def reorder_todos():
    """Body: {"ids": [...], "due_date": "YYYY-MM-DD" (optional: move them to this day)}."""
    d = request.get_json(force=True)
    ids = [int(i) for i in d.get("ids", [])]
    due = _valid_date(d.get("due_date", "")) if d.get("due_date") else None
    db = get_db()
    for i, tid in enumerate(ids):
        if due:
            db.execute("UPDATE todos SET sort_order=?, due_date=?, updated_at=datetime('now','localtime') WHERE id=?", (i, due, tid))
        else:
            db.execute("UPDATE todos SET sort_order=? WHERE id=?", (i, tid))
    db.commit()
    return jsonify({"ok": True})


@app.route("/todos/<int:todo_id>/notes", methods=["POST"])
def todo_notes(todo_id):
    """Per-task notes; they feed that task's line in the weekly update draft."""
    notes = (request.get_json(force=True).get("notes") or "").strip()
    db = get_db()
    db.execute("UPDATE todos SET notes=? WHERE id=?", (notes, todo_id))
    db.commit()
    return jsonify({"ok": True})


@app.route("/todos/<int:todo_id>/category", methods=["POST"])
def todo_category(todo_id):
    """Toggle work (blue) / personal (orange)."""
    db = get_db()
    row = db.execute("SELECT category FROM todos WHERE id=?", (todo_id,)).fetchone()
    if not row:
        abort(404)
    want = ((request.get_json(force=True, silent=True) or {}).get("category") or request.form.get("category") or "").strip()
    new = want if want in ("work", "personal") else ("work" if row["category"] == "personal" else "personal")
    db.execute("UPDATE todos SET category=? WHERE id=?", (new, todo_id))
    db.commit()
    return jsonify({"ok": True, "category": new})


@app.route("/todos/<int:todo_id>/star", methods=["POST"])
def star_todo(todo_id):
    """Toggle 'top 3 for today'. At most 3 open to-dos can be starred."""
    db = get_db()
    row = db.execute("SELECT starred FROM todos WHERE id=?", (todo_id,)).fetchone()
    if not row:
        abort(404)
    if not row["starred"]:
        n = db.execute("SELECT COUNT(*) FROM todos WHERE starred=1 AND done=0").fetchone()[0]
        if n >= 3:
            return jsonify({"ok": False, "error": "You already have 3. Unstar one first."}), 409
    db.execute("UPDATE todos SET starred=? WHERE id=?", (0 if row["starred"] else 1, todo_id))
    db.commit()
    return jsonify({"ok": True, "starred": 0 if row["starred"] else 1})


@app.route("/todos/<int:todo_id>/toggle", methods=["POST"])
def toggle_todo(todo_id):
    db = get_db()
    row = db.execute("SELECT done FROM todos WHERE id=?", (todo_id,)).fetchone()
    if not row:
        abort(404)
    want = (request.get_json(force=True, silent=True) or {}).get("done", request.form.get("done"))
    if want is None:
        new_done = 0 if row["done"] else 1                      # UI checkbox: toggle
    else:
        new_done = 1 if str(want).lower() in ("1", "true", "yes") else 0   # API: set (safe to retry)
    db.execute(
        "UPDATE todos SET done=?, updated_at=datetime('now','localtime') WHERE id=?",
        (new_done, todo_id)
    )
    db.commit()
    return jsonify({"ok": True, "done": new_done})


@app.route("/todos/<int:todo_id>/delete", methods=["POST"])
def delete_todo(todo_id):
    db = get_db()
    db.execute("DELETE FROM todos WHERE id=?", (todo_id,))
    db.commit()
    return jsonify({"ok": True})


@app.route("/todos/<int:todo_id>/edit", methods=["POST"])
def edit_todo(todo_id):
    db = get_db()
    title    = sentence_case(request.form.get("title", "").strip())
    due_date = request.form.get("due_date", "").strip()
    priority = request.form.get("priority", "medium")
    entry_id = request.form.get("entry_id") or None
    if title:
        db.execute(
            "UPDATE todos SET title=?, due_date=?, priority=?, entry_id=?, updated_at=datetime('now','localtime') WHERE id=?",
            (title, due_date, priority, entry_id, todo_id)
        )
        db.commit()
    return jsonify({"ok": True})


if __name__ == "__main__":
    if sys.stdout is None or sys.stderr is None:      # started hidden on Windows (pythonw): log to a file instead
        sys.stdout = sys.stderr = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "researchlog.log"), "a", buffering=1, encoding="utf-8")
    init_db()
    # Debug mode runs a second watcher process that polls every file each second (~40 MB + steady CPU).
    # Run with PHD_DEBUG=1 to get it back while developing.
    debug = os.environ.get("PHD_DEBUG") == "1"
    # Listens on this computer only. On the hub machine set PHD_HOST=0.0.0.0 (and PHD_HUB_TOKEN):
    # other computers can then reach the shared sync address and nothing else (see _private_by_default).
    app.run(debug=debug, use_reloader=debug, host=os.environ.get("PHD_HOST", "127.0.0.1"),
            port=int(os.environ.get("PHD_PORT", "5051")), threaded=True)
