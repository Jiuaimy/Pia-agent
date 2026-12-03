import json
import os
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
DATA = Path(os.getenv("PIA_DATA_DIR") or ROOT / ".data").resolve()


@contextmanager
def database():
    conn = sqlite3.connect(DATA / "library.sqlite", timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def initialize():
    DATA.mkdir(parents=True, exist_ok=True)
    with database() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS writing_projects (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, paper_ids TEXT NOT NULL,
                content TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0,
                updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS writing_latex (
                project_id TEXT PRIMARY KEY REFERENCES writing_projects(id),
                content TEXT NOT NULL, revision INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS writing_revisions (
                project_id TEXT NOT NULL REFERENCES writing_projects(id), revision INTEGER NOT NULL,
                content TEXT NOT NULL, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(project_id,revision)
            );
            CREATE TABLE IF NOT EXISTS reading_chats (
                id INTEGER PRIMARY KEY,
                paper_id TEXT NOT NULL REFERENCES papers(id),
                question TEXT NOT NULL,
                result TEXT NOT NULL,
                created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS reading_chats_paper ON reading_chats(paper_id,id);
            CREATE TABLE IF NOT EXISTS model_settings (
                id INTEGER PRIMARY KEY CHECK(id=1),
                base_url TEXT NOT NULL,
                model TEXT NOT NULL,
                secret TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS papers (
                id TEXT PRIMARY KEY,
                fingerprint TEXT UNIQUE NOT NULL,
                metadata TEXT NOT NULL,
                pdf BLOB NOT NULL,
                created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS evidence (
                id INTEGER PRIMARY KEY,
                paper_id TEXT NOT NULL REFERENCES papers(id),
                page INTEGER NOT NULL,
                section TEXT NOT NULL,
                text TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS reading_notes (
                paper_id TEXT PRIMARY KEY REFERENCES papers(id),
                text TEXT NOT NULL,
                page INTEGER,
                updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS annotations (
                id TEXT PRIMARY KEY,
                paper_id TEXT NOT NULL REFERENCES papers(id),
                data TEXT NOT NULL,
                created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS annotations_paper ON annotations(paper_id);
            CREATE INDEX IF NOT EXISTS evidence_paper ON evidence(paper_id, page);
            CREATE VIRTUAL TABLE IF NOT EXISTS passages USING fts5(terms, tokenize='unicode61');
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY,
                request TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued',
                error TEXT,
                result TEXT,
                created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY,
                job_id TEXT NOT NULL REFERENCES jobs(id),
                stage TEXT NOT NULL,
                status TEXT NOT NULL,
                message TEXT NOT NULL,
                created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS events_job ON events(job_id, id);
            CREATE TABLE IF NOT EXISTS easy_scholar_cache (
                cache_key TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                rankings TEXT NOT NULL,
                expires_at REAL NOT NULL
            );
            UPDATE jobs SET status = 'interrupted',
                error = '服务曾中断，可以从最近的检查点继续。'
            WHERE status IN ('queued', 'running');
        """)


def paper_keys(paper):
    doi = (paper.get("doi") or "").strip().casefold()
    doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", doi)
    identifier = (paper.get("arxiv_id") or "").strip().casefold()
    if not identifier and doi.startswith("10.48550/arxiv."):
        identifier = doi.removeprefix("10.48550/arxiv.")
    keys = [f"doi:{doi}"] if doi else []
    if re.fullmatch(r"\d{4}\.\d{4,5}(?:v[1-9]\d*)?", identifier):
        keys.append(f"arxiv:{identifier.split('v')[0]}")
    return keys or [f"file:{paper['id']}"]


def list_papers():
    with database() as conn:
        rows = conn.execute("SELECT id, metadata FROM papers ORDER BY created DESC, rowid DESC")
        files = [{"id": row["id"], **json.loads(row["metadata"])} for row in rows]
    groups, indexed = [], {}
    for paper in files:
        keys = paper_keys(paper)
        matching = {indexed[key] for key in keys if key in indexed}
        if matching:
            group_id = min(matching)
            for other_id in matching - {group_id}:
                groups[group_id].extend(groups[other_id])
                groups[other_id] = []
                indexed = {key: group_id if value == other_id else value for key, value in indexed.items()}
        else:
            group_id = len(groups)
            groups.append([])
        groups[group_id].append(paper)
        indexed.update({key: group_id for key in keys})
    result = []
    for versions in groups:
        if not versions:
            continue
        # Preserve each file ID for evidence links, and default to the highest known arXiv revision.
        versions.sort(key=lambda paper: int(
            re.search(r"v(\d+)$", paper.get("arxiv_id") or "")[1]
        ) if re.search(r"v(\d+)$", paper.get("arxiv_id") or "") else 0, reverse=True)
        result.append({**versions[0], "versions": versions})
    return result


def distinct_paper_ids(paper_ids):
    families = {version["id"]: paper["id"] for paper in list_papers() for version in paper["versions"]}
    seen = set()
    result = []
    for paper_id in paper_ids:
        family = families.get(paper_id, paper_id)
        if family not in seen:
            seen.add(family)
            result.append(paper_id)
    return result


def get_paper(paper_id):
    with database() as conn:
        row = conn.execute("SELECT metadata FROM papers WHERE id = ?", (paper_id,)).fetchone()
    return {"id": paper_id, **json.loads(row["metadata"])} if row else None


def get_job(job_id):
    with database() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            return None
        job = dict(row)
        job["request"] = json.loads(job["request"])
        job["result"] = json.loads(job["result"]) if job["result"] else None
        job["events"] = [
            dict(event) for event in conn.execute(
                "SELECT stage, status, message, created FROM events WHERE job_id=? ORDER BY id", (job_id,)
            )
        ]
    return job


def list_jobs():
    with database() as conn:
        rows = conn.execute("SELECT id, request, status, created FROM jobs ORDER BY rowid DESC LIMIT 25")
        return [
            {"id": row["id"], "topic": json.loads(row["request"])["topic"],
             "status": row["status"], "created": row["created"]}
            for row in rows
        ]


def log_event(job_id, stage, status, message):
    with database() as conn:
        conn.execute(
            "INSERT INTO events(job_id, stage, status, message) VALUES (?, ?, ?, ?)",
            (job_id, stage, status, message),
        )
