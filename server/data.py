"""Revision-pinned AIDev windows with an atomic, persistent offline cache."""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import threading

import duckdb
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

ROOT = Path(__file__).resolve().parent.parent
PAPER_SHA = "3ca0045773097b138b064550dfd6e72229f40bee"
DATASET = "hao-li/AIDev"
API = f"https://huggingface.co/api/datasets/{DATASET}"
KNOWN_LATEST = "b8dc67df93e7c11f6f20c84129db7232eb1ec253"
REPOSITORY_PATTERN = r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"


def session():
    client = requests.Session()
    client.mount("https://", HTTPAdapter(max_retries=Retry(
        total=3, backoff_factor=0.6, status_forcelist=[429, 500, 502, 503, 504]
    )))
    return client


class DataStore:
    def __init__(self, cache_dir=None):
        self.cache = Path(cache_dir or ROOT / ".cache")
        self.cache.mkdir(parents=True, exist_ok=True)
        self.download_lock = threading.Lock()
        self.repository_lock = threading.Lock()
        with self.connection() as db:
            db.execute("CREATE TABLE IF NOT EXISTS windows (key TEXT PRIMARY KEY, payload TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, payload TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS repositories (revision TEXT, name TEXT COLLATE NOCASE, PRIMARY KEY (revision, name))")

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.cache / "aidev.sqlite3", timeout=30)) as db:
            with db:
                yield db

    def get(self, table, key):
        # Table names are internal constants, never request input.
        with self.connection() as db:
            row = db.execute(f"SELECT payload FROM {table} WHERE key = ?", [key]).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, table, key, value):
        with self.connection() as db:
            db.execute(f"INSERT OR REPLACE INTO {table} VALUES (?, ?)", [key, json.dumps(value)])

    def catalog(self, refresh=False):
        catalog = self.get("metadata", "catalog")
        if catalog and not refresh:
            return catalog
        if not refresh:
            return {"checked_at": None, "sources": [
                {"id": "paper", "label": "Paper release · v3", "revision": PAPER_SHA, "total": 932791},
                {"id": "latest", "label": "Latest AIDev · main", "revision": KNOWN_LATEST, "total": None},
            ]}
        with session() as client:
            meta = client.get(API, timeout=40)
            meta.raise_for_status()
            refs = client.get(f"{API}/refs", timeout=40)
            refs.raise_for_status()
        sources = [
            {"id": "paper", "label": "Paper release · v3", "revision": PAPER_SHA, "total": 932791},
            {"id": "latest", "label": "Latest AIDev · main", "revision": meta.json()["sha"], "total": None},
        ]
        for tag in refs.json().get("tags", []):
            if tag["name"] != "v3":
                sources.append({"id": tag["name"], "label": f"AIDev · {tag['name']}",
                                "revision": tag["targetCommit"], "total": None})
        catalog = {"checked_at": datetime.now(timezone.utc).isoformat(), "sources": sources}
        self.put("metadata", "catalog", catalog)
        return catalog

    def repositories(self, revision, query="", offset=0, limit=50):
        if not re.fullmatch(r"[0-9a-f]{40}", revision):
            raise ValueError("Select a pinned release from the dataset catalog.")
        marker = f"repositories:{revision}"
        with self.repository_lock:
            if not self.get("metadata", marker):
                names = self.download_repositories(revision)
                # Commit the complete index and completion marker together so an
                # interrupted download can be retried without a partial catalog.
                with self.connection() as db:
                    db.executemany("INSERT OR IGNORE INTO repositories VALUES (?, ?)",
                                   [(revision, name) for name in names])
                    db.execute("INSERT OR REPLACE INTO metadata VALUES (?, ?)", [marker, "true"])
        with self.connection() as db:
            parameters = [revision, query.strip().lower()]
            where = "revision = ? AND instr(lower(name), ?) > 0"
            total = db.execute(f"SELECT count(*) FROM repositories WHERE {where}", parameters).fetchone()[0]
            rows = db.execute(f"SELECT name FROM repositories WHERE {where} ORDER BY name LIMIT ? OFFSET ?",
                              [*parameters, limit, offset]).fetchall()
        return {"repositories": [row[0] for row in rows], "total": total,
                "offset": offset, "limit": limit, "revision": revision}

    def download_repositories(self, revision):
        url = f"https://huggingface.co/datasets/{DATASET}/resolve/{revision}/all_repository.parquet"
        with self.remote_connection() as db:
            rows = db.execute("SELECT DISTINCT full_name FROM read_parquet(?) WHERE full_name IS NOT NULL", [url]).fetchall()
        return [row[0] for row in rows if re.fullmatch(REPOSITORY_PATTERN, row[0])]

    def load(self, revision, offset, limit, repository=None):
        if not re.fullmatch(r"[0-9a-f]{40}", revision):
            raise ValueError("Select a pinned release from the dataset catalog.")
        if repository is not None:
            if not re.fullmatch(REPOSITORY_PATTERN, repository):
                raise ValueError("Choose a repository in owner/name format.")
            repository = repository.lower()
        identity = f"{revision}:{offset}:{limit}"
        if repository:
            identity += f":{repository}"
        key = hashlib.sha256(identity.encode()).hexdigest()
        cached = self.get("windows", key)
        if cached:
            return {**cached, "cached": True}
        # Serialize remote reads so identical concurrent loads share the completed cache.
        with self.download_lock:
            cached = self.get("windows", key)
            if cached:
                return {**cached, "cached": True}
            payload = self.download(revision, offset, limit, repository)
            self.put("windows", key, payload)
            return {**payload, "cached": False}

    @contextmanager
    def remote_connection(self):
        extension_dir = (self.cache / "duckdb").as_posix().replace("'", "''")
        with duckdb.connect() as db:
            db.execute(f"SET extension_directory = '{extension_dir}'")
            db.execute("INSTALL httpfs")
            db.execute("LOAD httpfs")
            db.execute("SET http_timeout = 60")
            db.execute("SET threads = 2")
            yield db

    def download(self, revision, offset, limit, repository=None):
        url = f"https://huggingface.co/datasets/{DATASET}/resolve/{revision}/all_pull_request.parquet"
        with self.remote_connection() as db:
            total = db.execute("SELECT num_rows FROM parquet_file_metadata(?)", [url]).fetchone()[0]
            where = " WHERE lower(repo_url) = ?" if repository else ""
            parameters = [url]
            if repository:
                parameters.append(f"https://api.github.com/repos/{repository}")
            matched_total = total
            if repository:
                matched_total = db.execute(f"SELECT count(*) FROM read_parquet(?){where}", parameters).fetchone()[0]
            # Slice storage order before sorting in the browser. LIMIT pushdown keeps
            # the multi-million-row release practical for a classroom demonstration.
            result = db.execute(f"SELECT * FROM read_parquet(?){where} LIMIT ? OFFSET ?", [*parameters, limit, offset])
            names = [column[0] for column in result.description]
            rows = [dict(zip(names, row)) for row in result.fetchall()]
        required = {"id", "title", "body", "agent", "created_at", "state", "merged_at", "closed_at"}
        if rows and not required.issubset(rows[0]):
            raise ValueError("This release has an unsupported PR schema.")
        # Retain the original metadata. Dataset text is rendered as text in the UI.
        fields = required | {"number", "html_url", "repo_url"}
        records = [{key: value for key, value in row.items() if key in fields} for row in rows]
        return {"revision": revision, "offset": offset, "limit": limit, "total": total,
                "repository": repository, "matched_total": matched_total,
                "rows": records, "dataset": DATASET, "url": url, "license": "CC-BY-4.0",
                "downloaded_at": datetime.now(timezone.utc).isoformat()}
