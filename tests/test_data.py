from concurrent.futures import ThreadPoolExecutor
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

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

    def test_api_validation_and_static_boundaries(self):
        with TestClient(app) as client:
            self.assertEqual(client.get("/").status_code, 200)
            self.assertEqual(client.get("/assets/metriczone.png").status_code, 200)
            self.assertEqual(client.get("/static/../.cache/aidev.sqlite3").status_code, 404)
            self.assertEqual(client.get("/api/windows/unknown").status_code, 404)
            for body in [{"revision": "main"}, {"revision": PAPER_SHA, "offset": -1}, {"revision": PAPER_SHA, "limit": 10000}]:
                self.assertEqual(client.post("/api/windows", json=body).status_code, 422)


if __name__ == "__main__":
    unittest.main()
