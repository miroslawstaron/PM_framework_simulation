"""Revision-pinned AIDev windows with an atomic, persistent offline cache."""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import threading
import time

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
        self.dataset_lock = threading.Lock()
        with self.connection() as db:
            db.execute("CREATE TABLE IF NOT EXISTS windows (key TEXT PRIMARY KEY, payload TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, payload TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS repositories (revision TEXT, name TEXT COLLATE NOCASE, pr_count INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (revision, name))")
            # Older caches stored repository names alone. Keep their PR windows
            # while upgrading the catalog schema before downloading exact counts.
            columns = {column[1] for column in db.execute("PRAGMA table_info(repositories)")}
            if "pr_count" not in columns:
                db.execute("ALTER TABLE repositories ADD COLUMN pr_count INTEGER NOT NULL DEFAULT 0")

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

    def repositories(self, revision, query="", offset=0, limit=50, sort="prs_desc"):
        """Search a release's cached catalog with exact PR counts and stable ordering."""
        if not re.fullmatch(r"[0-9a-f]{40}", revision):
            raise ValueError("Select a pinned release from the dataset catalog.")
        order = {"name": "name", "prs_desc": "pr_count DESC, name", "prs_asc": "pr_count ASC, name"}[sort]
        # Version the completion marker so name-only catalogs are rebuilt once.
        marker = f"repositories-with-counts:{revision}"
        with self.repository_lock:
            if not self.get("metadata", marker):
                repositories = self.download_repositories(revision)
                # Commit the complete index and completion marker together so an
                # interrupted download can be retried without a partial catalog.
                with self.connection() as db:
                    db.execute("DELETE FROM repositories WHERE revision = ?", [revision])
                    db.executemany("INSERT INTO repositories (revision, name, pr_count) VALUES (?, ?, ?)",
                                   [(revision, name, count) for name, count in repositories])
                    db.execute("INSERT OR REPLACE INTO metadata VALUES (?, ?)", [marker, "true"])
        with self.connection() as db:
            parameters = [revision, query.strip().lower()]
            where = "revision = ? AND instr(lower(name), ?) > 0"
            total = db.execute(f"SELECT count(*) FROM repositories WHERE {where}", parameters).fetchone()[0]
            # Only whitelisted SQL ordering is interpolated. Search values and
            # pagination are bound parameters, including literal '%' searches.
            rows = db.execute(f"SELECT name, pr_count FROM repositories WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?",
                              [*parameters, limit, offset]).fetchall()
        return {"repositories": [{"name": name, "pr_count": count} for name, count in rows], "total": total,
                "offset": offset, "limit": limit, "revision": revision, "sort": sort}

    def download_repositories(self, revision):
        """Count the same PR table used by replay so availability stays consistent."""
        url = self.parquet_source(revision)
        with self.remote_connection(url) as db:
            # Read the narrow repo_url column rather than PR titles or bodies.
            # Group case-insensitively and retain a source spelling for display.
            rows = db.execute("""
                SELECT regexp_replace(min(repo_url), '^https://api.github.com/repos/', '') AS name,
                       count(*) AS pr_count
                FROM read_parquet(?) WHERE repo_url IS NOT NULL
                GROUP BY lower(repo_url)
            """, [url]).fetchall()
        return [(name, count) for name, count in rows if re.fullmatch(REPOSITORY_PATTERN, name)]

    def load(self, revision, offset, limit, repository=None):
        """Return an exact cached window, or atomically cache a complete download."""
        if not re.fullmatch(r"[0-9a-f]{40}", revision):
            raise ValueError("Select a pinned release from the dataset catalog.")
        source_url = f"https://huggingface.co/datasets/{DATASET}/resolve/{revision}/all_pull_request.parquet"
        if repository is not None:
            if not re.fullmatch(REPOSITORY_PATTERN, repository):
                raise ValueError("Choose a repository in owner/name format.")
            repository = repository.lower()
        identity = f"{revision}:{offset}:{limit}"
        # Preserve old all-repository cache keys while isolating each repo's rows.
        if repository:
            identity += f":{repository}"
        key = hashlib.sha256(identity.encode()).hexdigest()
        cached = self.get("windows", key)
        if cached:
            return {**cached, "url": source_url, "cached": True, "dataset_cached": self.dataset_path(revision).is_file()}
        # Serialize remote reads so identical concurrent loads share the completed cache.
        with self.download_lock:
            cached = self.get("windows", key)
            if cached:
                return {**cached, "url": source_url, "cached": True, "dataset_cached": self.dataset_path(revision).is_file()}
            payload = self.download(revision, offset, limit, repository)
            self.put("windows", key, payload)
            return {**payload, "url": source_url, "cached": False, "dataset_cached": self.dataset_path(revision).is_file()}

    def dataset_path(self, revision):
        return self.cache / "datasets" / revision / "all_pull_request.parquet"

    def parquet_source(self, revision):
        """Use a complete local release for every subsequent query when available."""
        path = self.dataset_path(revision)
        if path.is_file():
            return str(path)
        return f"https://huggingface.co/datasets/{DATASET}/resolve/{revision}/all_pull_request.parquet"

    def dataset_info(self, revision):
        path = self.dataset_path(revision)
        with duckdb.connect() as db:
            total = db.execute("SELECT num_rows FROM parquet_file_metadata(?)", [str(path)]).fetchone()[0]
        return {"revision": revision, "total": total, "bytes": path.stat().st_size,
                "file_url": f"/api/datasets/{revision}/file"}

    def download_dataset(self, revision, progress=lambda downloaded, total: None):
        """Stream an entire immutable PR release to disk, resuming partial downloads."""
        if not re.fullmatch(r"[0-9a-f]{40}", revision):
            raise ValueError("Select a pinned release from the dataset catalog.")
        with self.dataset_lock:
            destination = self.dataset_path(revision)
            if destination.is_file():
                return {**self.dataset_info(revision), "cached": True}
            destination.parent.mkdir(parents=True, exist_ok=True)
            partial = destination.with_suffix(".parquet.part")
            url = f"https://huggingface.co/datasets/{DATASET}/resolve/{revision}/all_pull_request.parquet?download=true"
            with session() as client:
                for attempt in range(3):
                    offset = partial.stat().st_size if partial.exists() else 0
                    headers = {"Range": f"bytes={offset}-"} if offset else {}
                    try:
                        with client.get(url, headers=headers, stream=True, timeout=(20, 90)) as response:
                            # A previous attempt may have written the last byte
                            # before it was interrupted during final validation.
                            if response.status_code == 416 and response.headers.get("Content-Range") == f"bytes */{offset}":
                                break
                            response.raise_for_status()
                            if response.status_code == 206:
                                content_range = response.headers.get("Content-Range", "")
                                if not content_range.startswith(f"bytes {offset}-"):
                                    raise ValueError("The server returned an unexpected byte range.")
                                total = int(content_range.split("/")[-1])
                            else:
                                # Servers may ignore Range. Restart the staging
                                # file instead of appending duplicated bytes.
                                offset = 0
                                total = int(response.headers.get("Content-Length", 0))
                            progress(offset, total)
                            with partial.open("ab" if offset else "wb") as output:
                                for chunk in response.iter_content(chunk_size=1024 * 1024):
                                    output.write(chunk)
                                    offset += len(chunk)
                                    progress(offset, total)
                            if total and offset != total:
                                raise OSError("The source download is incomplete.")
                        break
                    except (requests.RequestException, OSError):
                        if attempt == 2:
                            raise
                        time.sleep(1)
            # A partial file is never a query source. Validate its Parquet footer
            # before atomically publishing it as the complete cached release.
            try:
                with duckdb.connect() as db:
                    db.execute("SELECT num_rows FROM parquet_file_metadata(?)", [str(partial)]).fetchone()
            except duckdb.Error:
                partial.unlink(missing_ok=True)
                raise
            partial.replace(destination)
            return {**self.dataset_info(revision), "cached": False}

    @contextmanager
    def remote_connection(self, source=None):
        extension_dir = (self.cache / "duckdb").as_posix().replace("'", "''")
        with duckdb.connect() as db:
            if source is None or source.startswith("https://"):
                db.execute(f"SET extension_directory = '{extension_dir}'")
                db.execute("INSTALL httpfs")
                db.execute("LOAD httpfs")
                db.execute("SET http_timeout = 60")
            db.execute("SET threads = 2")
            yield db

    def download(self, revision, offset, limit, repository=None):
        url = self.parquet_source(revision)
        with self.remote_connection(url) as db:
            total = db.execute("SELECT num_rows FROM parquet_file_metadata(?)", [url]).fetchone()[0]
            where = " WHERE lower(repo_url) = ?" if repository else ""
            parameters = [url]
            if repository:
                parameters.append(f"https://api.github.com/repos/{repository}")
            matched_total = total
            if repository:
                matched_total = db.execute(f"SELECT count(*) FROM read_parquet(?){where}", parameters).fetchone()[0]
            # Filter before LIMIT/OFFSET so a repository selection reaches PRs
            # throughout the release. The browser then sorts this window by time.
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
