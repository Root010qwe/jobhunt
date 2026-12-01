import json
import os
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("JOBHUNT_DATA") or ROOT / "data").expanduser()
DATA.mkdir(parents=True, exist_ok=True)
(DATA / "resumes").mkdir(exist_ok=True)
DB_PATH = DATA / "jobhunt.db"

_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS applications (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  company TEXT NOT NULL,
  role TEXT NOT NULL,
  track TEXT DEFAULT '',
  status TEXT DEFAULT 'ready',
  link TEXT DEFAULT '',
  resume TEXT DEFAULT '',
  resume_id INTEGER,
  cover INTEGER DEFAULT 0,
  cover_text TEXT DEFAULT '',
  test TEXT DEFAULT '',
  prep_date TEXT DEFAULT '',
  applied_date TEXT DEFAULT '',
  next TEXT DEFAULT '',
  next_at TEXT DEFAULT '',
  notes TEXT DEFAULT '',
  history TEXT DEFAULT '[]',
  vacancy_id INTEGER,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS vacancies (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT,
  company TEXT,
  title TEXT,
  url TEXT UNIQUE,
  meta TEXT DEFAULT '',
  score INTEGER DEFAULT 0,
  watch INTEGER DEFAULT 0,
  state TEXT DEFAULT 'new',
  description TEXT DEFAULT '',
  found_at TEXT,
  last_seen TEXT
);
CREATE TABLE IF NOT EXISTS resumes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT,
  kind TEXT DEFAULT 'base',
  file TEXT DEFAULT '',
  text TEXT DEFAULT '',
  html TEXT DEFAULT '',
  vacancy_id INTEGER,
  is_main INTEGER DEFAULT 0,
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS drafts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  vacancy_id INTEGER,
  version INTEGER DEFAULT 1,
  request TEXT DEFAULT '',
  resume TEXT DEFAULT '{}',
  letter TEXT DEFAULT '',
  letter_short TEXT DEFAULT '',
  match TEXT DEFAULT '[]',
  changes TEXT DEFAULT '',
  model TEXT DEFAULT '',
  approved INTEGER DEFAULT 0,
  resume_id INTEGER,
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS ai_usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT, task TEXT, model TEXT, input_tokens INTEGER, output_tokens INTEGER, cost_usd REAL
);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  started_at TEXT, finished_at TEXT, found INTEGER DEFAULT 0, new INTEGER DEFAULT 0, log TEXT DEFAULT ''
);
"""


def now():
    return datetime.now().isoformat(timespec="seconds")


def conn():
    c = sqlite3.connect(DB_PATH, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.create_function("ulower", 1, lambda s: s.lower() if isinstance(s, str) else s)  # lower() SQLite не знает кириллицу
    return c


def init():
    with _lock, conn() as c:
        c.executescript(SCHEMA)
        cols = {r[1] for r in c.execute("PRAGMA table_info(applications)")}
        if "queue_pos" not in cols:  # очередь массового отклика: 0 = не в очереди
            c.execute("ALTER TABLE applications ADD COLUMN queue_pos INTEGER DEFAULT 0")
        if "cover_short" not in cols:  # короткая версия письма для полей с лимитом
            c.execute("ALTER TABLE applications ADD COLUMN cover_short TEXT DEFAULT ''")
        vcols = {r[1] for r in c.execute("PRAGMA table_info(vacancies)")}
        if "analysis" not in vcols:  # разбор требований и ответы кандидата на уточнения
            c.execute("ALTER TABLE vacancies ADD COLUMN analysis TEXT DEFAULT ''")
            c.execute("ALTER TABLE vacancies ADD COLUMN answers TEXT DEFAULT ''")
        if "brand" not in vcols:  # название компании для фильтра (без отделов и форм собственности)
            c.execute("ALTER TABLE vacancies ADD COLUMN brand TEXT DEFAULT ''")
        # v2: оценка совпадения, данные вакансии, ссылка на сайт компании
        for col, typ in [("fit", "INTEGER"), ("fit_reason", "TEXT DEFAULT ''"), ("fit_flags", "TEXT DEFAULT ''"),
                         ("role_kind", "TEXT DEFAULT ''"), ("domain", "TEXT DEFAULT ''"), ("bucket", "TEXT DEFAULT ''"),
                         ("rule_reason", "TEXT DEFAULT ''"), ("scored_at", "TEXT DEFAULT ''"), ("scored_with", "TEXT DEFAULT ''"),
                         ("key_skills", "TEXT DEFAULT ''"), ("salary_from", "INTEGER"), ("salary_to", "INTEGER"),
                         ("employer_id", "TEXT DEFAULT ''"), ("industries", "TEXT DEFAULT ''"), ("city", "TEXT DEFAULT ''"),
                         ("apply_url", "TEXT DEFAULT ''"), ("hh_id", "TEXT DEFAULT ''"), ("norm_title", "TEXT DEFAULT ''"),
                         ("experience", "TEXT DEFAULT ''"), ("snippet", "TEXT DEFAULT ''")]:
            if col not in vcols:
                c.execute(f"ALTER TABLE vacancies ADD COLUMN {col} {typ}")
        dcols = {r[1] for r in c.execute("PRAGMA table_info(drafts)")}
        for col in ("plan", "ats", "letter_orig", "kind", "skills"):  # план сборки из банка пунктов, ATS-проверка, письмо до правок
            if col not in dcols:
                c.execute(f"ALTER TABLE drafts ADD COLUMN {col} TEXT DEFAULT '{'full' if col == 'kind' else ''}'")
        if "kind" not in dcols:
            c.execute("UPDATE drafts SET kind='full' WHERE kind=''")
        c.executescript("""
        CREATE TABLE IF NOT EXISTS postings (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          vacancy_id INTEGER NOT NULL,
          source TEXT, url TEXT UNIQUE, ext_id TEXT DEFAULT '', title TEXT DEFAULT '', company TEXT DEFAULT '',
          is_company_site INTEGER DEFAULT 0, found_at TEXT, last_seen TEXT
        );
        CREATE INDEX IF NOT EXISTS postings_vac ON postings(vacancy_id);
        CREATE INDEX IF NOT EXISTS postings_ext ON postings(ext_id);
        CREATE TABLE IF NOT EXISTS feedback (
          id INTEGER PRIMARY KEY AUTOINCREMENT, vacancy_id INTEGER, verdict TEXT, reason TEXT DEFAULT '',
          title TEXT DEFAULT '', company TEXT DEFAULT '', at TEXT
        );
        CREATE TABLE IF NOT EXISTS employers (
          id TEXT PRIMARY KEY, name TEXT, site_url TEXT DEFAULT '', industries TEXT DEFAULT '',
          it_accredited INTEGER, fetched_at TEXT
        );
        """)


def q(sql, args=()):
    with _lock, conn() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def one(sql, args=()):
    r = q(sql, args)
    return r[0] if r else None


def run(sql, args=()):
    with _lock, conn() as c:
        cur = c.execute(sql, args)
        return cur.lastrowid


def kv_get(k, default=None):
    r = one("SELECT v FROM kv WHERE k=?", (k,))
    return json.loads(r["v"]) if r else default


def kv_set(k, v):
    run("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v, ensure_ascii=False)))
