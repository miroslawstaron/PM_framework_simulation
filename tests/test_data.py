from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import sqlite3
from unittest.mock import MagicMock, patch

import duckdb
import requests
from fastapi.testclient import TestClient

from server.app import app
from server.data import DataStore, PAPER_SHA


class DataTests(unittest.TestCase):
    def source_bytes(self, folder):
        path = str(Path(folder) / "source.parquet")
        with duckdb.connect() as db:
            db.execute("""COPY (SELECT i AS id, 'PR' AS title, '' AS body, 'Codex' AS agent,
                '2025-01-01T00:00:00Z' AS created_at, 'open' AS state,
                NULL::VARCHAR AS merged_at, NULL::VARCHAR AS closed_at,
                'https://api.github.com/repos/owner/repo' AS repo_url
                FROM range(4) AS records(i)) TO ? (FORMAT PARQUET)""", [path])
        return Path(path).read_bytes()

    def response(self, content, status=200, offset=0):
        response = MagicMock()
        response.__enter__.return_value = response
        response.status_code = status
        response.headers = {"Content-Length": str(len(content) - offset)}
        if status == 206:
            response.headers["Content-Range"] = f"bytes {offset}-{len(content) - 1}/{len(content)}"
        if status == 416:
            response.headers["Content-Range"] = f"bytes */{len(content)}"
        response.iter_content.return_value = [content[offset:]]
        return response

    def test_full_download_and_local_offline_queries(self):
        with TemporaryDirectory() as folder:
            store = DataStore(folder)
            content = self.source_bytes(folder)
            client = MagicMock()
            client.__enter__.return_value = client
            client.get.return_value = self.response(content)
            progress = []
            with patch("server.data.session", return_value=client):
                result = store.download_dataset(PAPER_SHA, lambda done, total: progress.append((done, total)))
            self.assertEqual(result["total"], 4)
            self.assertEqual(progress[-1], (len(content), len(content)))
            self.assertEqual(store.dataset_path(PAPER_SHA).read_bytes(), content)
            with patch("server.data.session", side_effect=RuntimeError("offline")):
                self.assertTrue(store.download_dataset(PAPER_SHA)["cached"])
                page = store.load(PAPER_SHA, 1, 2)
                self.assertTrue(page["dataset_cached"])
                self.assertTrue(page["url"].startswith("https://huggingface.co/datasets/"))
                self.assertEqual([row["id"] for row in page["rows"]], [1, 2])
                self.assertEqual(store.repositories(PAPER_SHA)["repositories"], [{"name": "owner/repo", "pr_count": 4}])
            with patch("server.app.store", store), TestClient(app) as http:
                response = http.get(f"/api/datasets/{PAPER_SHA}/file", headers={"Range": "bytes=0-3"})
                self.assertEqual(response.status_code, 206)
                self.assertEqual(response.content, b"PAR1")

    def test_full_download_resume_and_ignored_range(self):
        for status in [200, 206, 416]:
            with self.subTest(status=status), TemporaryDirectory() as folder:
                store = DataStore(folder)
                content = self.source_bytes(folder)
                offset = len(content) if status == 416 else 100
                partial = store.dataset_path(PAPER_SHA).with_suffix(".parquet.part")
                partial.parent.mkdir(parents=True)
                partial.write_bytes(content[:offset])
                client = MagicMock()
                client.__enter__.return_value = client
                client.get.return_value = self.response(content, status, offset if status != 200 else 0)
                with patch("server.data.session", return_value=client):
                    store.download_dataset(PAPER_SHA)
                self.assertEqual(client.get.call_args.kwargs["headers"], {"Range": f"bytes={offset}-"})
                self.assertEqual(store.dataset_path(PAPER_SHA).read_bytes(), content)
                self.assertFalse(partial.exists())

    def test_interrupted_stream_retries_from_the_written_offset(self):
        with TemporaryDirectory() as folder:
            store = DataStore(folder)
            content = self.source_bytes(folder)
            interrupted = self.response(content)
            def chunks(chunk_size):
                yield content[:100]
                raise requests.ConnectionError("interrupted")
            interrupted.iter_content.side_effect = chunks
            client = MagicMock()
            client.__enter__.return_value = client
            client.get.side_effect = [interrupted, self.response(content, 206, 100)]
            with patch("server.data.session", return_value=client), patch("server.data.time.sleep"):
                store.download_dataset(PAPER_SHA)
            self.assertEqual(client.get.call_args_list[1].kwargs["headers"], {"Range": "bytes=100-"})
            self.assertEqual(store.dataset_path(PAPER_SHA).read_bytes(), content)

    def test_invalid_full_download_is_not_published(self):
        with TemporaryDirectory() as folder:
            store = DataStore(folder)
            client = MagicMock()
            client.__enter__.return_value = client
            client.get.return_value = self.response(b"invalid parquet")
            with patch("server.data.session", return_value=client):
                with self.assertRaises(duckdb.Error):
                    store.download_dataset(PAPER_SHA)
            self.assertFalse(store.dataset_path(PAPER_SHA).exists())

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
            with patch.object(store, "download_repositories", return_value=[("beta/Two", 2), ("Alpha/One", 5), ("other/Three", 1)]) as download:
                self.assertEqual(store.repositories(PAPER_SHA, limit=2, sort="name")["repositories"], [{"name": "Alpha/One", "pr_count": 5}, {"name": "beta/Two", "pr_count": 2}])
                self.assertEqual(store.repositories(PAPER_SHA, offset=2, limit=2, sort="name")["repositories"], [{"name": "other/Three", "pr_count": 1}])
                self.assertEqual(store.repositories(PAPER_SHA, "ALPHA")["total"], 1)
                self.assertEqual(store.repositories(PAPER_SHA, "%")["total"], 0)
                download.assert_called_once()
            offline = DataStore(folder)
            with patch.object(offline, "download_repositories", side_effect=RuntimeError("offline")):
                self.assertEqual(offline.repositories(PAPER_SHA, "one")["repositories"], [{"name": "Alpha/One", "pr_count": 5}])

    def test_repository_count_sorting_uses_names_to_break_ties(self):
        with TemporaryDirectory() as folder:
            store = DataStore(folder)
            counts = [("zebra/repo", 20), ("Beta/repo", 20), ("Alpha/repo", 2)]
            with patch.object(store, "download_repositories", return_value=counts):
                descending = store.repositories(PAPER_SHA)["repositories"]
                self.assertEqual([row["name"] for row in descending], ["Beta/repo", "zebra/repo", "Alpha/repo"])
                ascending = store.repositories(PAPER_SHA, sort="prs_asc")["repositories"]
                self.assertEqual([row["pr_count"] for row in ascending], [2, 20, 20])
                self.assertEqual(store.repositories(PAPER_SHA, offset=1, limit=1)["repositories"], [descending[1]])
                self.assertEqual(store.repositories(PAPER_SHA, "beta")["repositories"], [descending[0]])

    def test_name_only_repository_cache_is_upgraded_without_losing_windows(self):
        with TemporaryDirectory() as folder:
            with closing(sqlite3.connect(Path(folder) / "aidev.sqlite3")) as db:
                db.execute("CREATE TABLE repositories (revision TEXT, name TEXT COLLATE NOCASE, PRIMARY KEY (revision, name))")
                db.execute("INSERT INTO repositories VALUES (?, ?)", [PAPER_SHA, "old/repo"])
                db.commit()
            store = DataStore(folder)
            with patch.object(store, "download", return_value={"rows": [{"id": 1}]}):
                store.load(PAPER_SHA, 0, 200)
            with patch.object(store, "download_repositories", return_value=[("new/repo", 8)]):
                self.assertEqual(store.repositories(PAPER_SHA)["repositories"], [{"name": "new/repo", "pr_count": 8}])
            with patch.object(store, "download", side_effect=RuntimeError("offline")):
                self.assertEqual(store.load(PAPER_SHA, 0, 200)["rows"], [{"id": 1}])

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
                self.assertEqual(sorted(store.download_repositories(PAPER_SHA)), [("Target/Repo", 2), ("other/repo", 2)])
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
            with patch.object(store, "download_repositories", return_value=[("owner/repo", 3)]):
                self.assertEqual(store.repositories(PAPER_SHA)["total"], 1)

    def test_api_validation_and_static_boundaries(self):
        with TestClient(app) as client:
            self.assertEqual(client.get("/").status_code, 200)
            self.assertEqual(client.get("/assets/metriczone.png").status_code, 200)
            self.assertEqual(client.get("/static/../.cache/aidev.sqlite3").status_code, 404)
            self.assertEqual(client.get("/api/windows/unknown").status_code, 404)
            self.assertEqual(client.post("/api/datasets", json={"revision": "main"}).status_code, 422)
            self.assertEqual(client.get(f"/api/datasets/{'0' * 40}/file").status_code, 404)
            self.assertEqual(client.get("/api/repositories", params={"revision": "main"}).status_code, 422)
            self.assertEqual(client.get("/api/repositories", params={"revision": PAPER_SHA, "sort": "bad-order"}).status_code, 422)
            for body in [{"revision": "main"}, {"revision": PAPER_SHA, "offset": -1}, {"revision": PAPER_SHA, "limit": 10000}, {"revision": PAPER_SHA, "repository": "../bad/path"}]:
                self.assertEqual(client.post("/api/windows", json=body).status_code, 422)


if __name__ == "__main__":
    unittest.main()
