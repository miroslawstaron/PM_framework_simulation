from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import duckdb
from fastapi.testclient import TestClient

from server.app import app
from server.data import DataStore, PAPER_SHA


class DataTests(unittest.TestCase):
    def test_cache_reopens_offline_and_isolates_windows(self):
        with TemporaryDirectory() as folder:
            store = DataStore(folder)
            with patch.object(store, "download", return_value={"rows": [{"id": 7}]}) as download:
                self.assertFalse(store.load(PAPER_SHA, 0, 200)["cached"])
                self.assertTrue(store.load(PAPER_SHA, 0, 200)["cached"])
                self.assertFalse(store.load(PAPER_SHA, 200, 200)["cached"])
                self.assertEqual(download.call_count, 2)
            offline = DataStore(folder)
            with patch.object(offline, "download", side_effect=RuntimeError("offline")):
                self.assertEqual(offline.load(PAPER_SHA, 0, 200)["rows"], [{"id": 7}])

    def test_concurrent_loads_share_one_cache_write(self):
        with TemporaryDirectory() as folder:
            store = DataStore(folder)
            with patch.object(store, "download", return_value={"rows": []}) as download:
                with ThreadPoolExecutor(max_workers=4) as executor:
                    results = list(executor.map(lambda _: store.load(PAPER_SHA, 0, 200), range(4)))
                self.assertEqual(download.call_count, 1)
                self.assertEqual(sum(not result["cached"] for result in results), 1)

    def test_failed_download_leaves_no_partial_cache(self):
        with TemporaryDirectory() as folder:
            store = DataStore(folder)
            with patch.object(store, "download", side_effect=RuntimeError("interrupted")):
                with self.assertRaises(RuntimeError):
                    store.load(PAPER_SHA, 0, 200)
            with patch.object(store, "download", return_value={"rows": []}) as download:
                self.assertFalse(store.load(PAPER_SHA, 0, 200)["cached"])
                download.assert_called_once()

    def test_revision_validation(self):
        with TemporaryDirectory() as folder:
            with self.assertRaises(ValueError):
                DataStore(folder).load("../../secrets", 0, 200)
            with self.assertRaises(ValueError):
                DataStore(folder).load(PAPER_SHA, 0, 200, "../../secrets")

    def test_repository_index_search_pagination_and_offline_reopen(self):
        with TemporaryDirectory() as folder:
            store = DataStore(folder)
            with patch.object(store, "download_repositories", return_value=["beta/Two", "Alpha/One", "other/Three"]) as download:
                self.assertEqual(store.repositories(PAPER_SHA, limit=2)["repositories"], ["Alpha/One", "beta/Two"])
                self.assertEqual(store.repositories(PAPER_SHA, offset=2, limit=2)["repositories"], ["other/Three"])
                self.assertEqual(store.repositories(PAPER_SHA, "ALPHA")["total"], 1)
                self.assertEqual(store.repositories(PAPER_SHA, "%")["total"], 0)
                download.assert_called_once()
            offline = DataStore(folder)
            with patch.object(offline, "download_repositories", side_effect=RuntimeError("offline")):
                self.assertEqual(offline.repositories(PAPER_SHA, "one")["repositories"], ["Alpha/One"])

    def test_repository_windows_are_isolated_and_case_insensitive(self):
        with TemporaryDirectory() as folder:
            store = DataStore(folder)
            with patch.object(store, "download", return_value={"rows": []}) as download:
                self.assertFalse(store.load(PAPER_SHA, 0, 200)["cached"])
                self.assertFalse(store.load(PAPER_SHA, 0, 200, "owner/Repo")["cached"])
                self.assertTrue(store.load(PAPER_SHA, 0, 200, "OWNER/repo")["cached"])
                self.assertFalse(store.load(PAPER_SHA, 0, 200, "other/repo")["cached"])
                self.assertEqual(download.call_count, 3)

    def test_repository_filter_precedes_window_pagination(self):
        with TemporaryDirectory() as folder, duckdb.connect() as db:
            path = str(Path(folder) / "pull_requests.parquet")
            db.execute("CREATE TABLE prs (id INT, title VARCHAR, body VARCHAR, agent VARCHAR, created_at VARCHAR, state VARCHAR, merged_at VARCHAR, closed_at VARCHAR, repo_url VARCHAR)")
            records = [(i, "PR", "", "Codex", "2025-01-01T00:00:00Z", "open", None, None,
                        f"https://api.github.com/repos/{name}") for i, name in enumerate(["other/repo", "Target/Repo", "other/repo", "target/repo"])]
            db.executemany("INSERT INTO prs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", records)
            db.execute("COPY prs TO ? (FORMAT PARQUET)", [path])
            store = DataStore(folder)
            with patch.object(store, "remote_connection") as remote:
                connection = remote.return_value.__enter__.return_value
                connection.execute.side_effect = lambda query, parameters: db.execute(query, [path, *parameters[1:]])
                result = store.download(PAPER_SHA, 1, 1, "target/repo")
                self.assertEqual(result["total"], 4)
                self.assertEqual(result["matched_total"], 2)
                self.assertEqual([row["id"] for row in result["rows"]], [3])
                empty = store.download(PAPER_SHA, 0, 200, "missing/repo")
                self.assertEqual(empty["matched_total"], 0)
                self.assertEqual(empty["rows"], [])

    def test_failed_repository_index_can_be_retried(self):
        with TemporaryDirectory() as folder:
            store = DataStore(folder)
            with patch.object(store, "download_repositories", side_effect=RuntimeError("interrupted")):
                with self.assertRaises(RuntimeError):
                    store.repositories(PAPER_SHA)
            with patch.object(store, "download_repositories", return_value=["owner/repo"]):
                self.assertEqual(store.repositories(PAPER_SHA)["total"], 1)

    def test_api_validation_and_static_boundaries(self):
        with TestClient(app) as client:
            self.assertEqual(client.get("/").status_code, 200)
            self.assertEqual(client.get("/assets/metriczone.png").status_code, 200)
            self.assertEqual(client.get("/static/../.cache/aidev.sqlite3").status_code, 404)
            self.assertEqual(client.get("/api/windows/unknown").status_code, 404)
            self.assertEqual(client.get("/api/repositories", params={"revision": "main"}).status_code, 422)
            for body in [{"revision": "main"}, {"revision": PAPER_SHA, "offset": -1}, {"revision": PAPER_SHA, "limit": 10000}, {"revision": PAPER_SHA, "repository": "../bad/path"}]:
                self.assertEqual(client.post("/api/windows", json=body).status_code, 422)


if __name__ == "__main__":
    unittest.main()
