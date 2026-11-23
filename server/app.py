from concurrent.futures import ThreadPoolExecutor
import logging
import threading
import time
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from server.data import DataStore, ROOT, REPOSITORY_PATTERN

app = FastAPI(title="P(M) Framework Simulator")
store = DataStore()
executor = ThreadPoolExecutor(max_workers=2)
jobs = {}
jobs_lock = threading.Lock()


class WindowRequest(BaseModel):
    revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    offset: int = Field(default=0, ge=0, le=100_000_000)
    limit: int = Field(default=200, ge=1, le=2000)
    repository: str | None = Field(default=None, pattern=f"^{REPOSITORY_PATTERN}$")


@app.get("/api/catalog")
def catalog(refresh: bool = False):
    try:
        return store.catalog(refresh)
    except Exception as error:
        logging.exception("AIDev catalog refresh failed")
        raise HTTPException(502, "Could not refresh Hugging Face releases. Saved releases are still available.") from error


@app.get("/api/repositories")
def repositories(revision: str = Query(pattern=r"^[0-9a-f]{40}$"),
                 query: str = Query(default="", max_length=200),
                 offset: int = Query(default=0, ge=0, le=10_000_000)):
    try:
        return store.repositories(revision, query, offset)
    except Exception as error:
        logging.exception("AIDev repository index failed")
        raise HTTPException(502, "Could not load the repository list. Check your connection and try again.") from error


def load_window(job_id, request):
    try:
        payload = store.load(request.revision, request.offset, request.limit, request.repository)
        result = {"status": "ready", "data": payload}
    except Exception:
        logging.exception("AIDev window download failed")
        result = {"status": "error", "message": "Download failed. Check your connection to Hugging Face and retry. Previously cached windows remain available offline."}
    with jobs_lock:
        jobs[job_id] = {**result, "updated": time.monotonic()}


@app.post("/api/windows", status_code=202)
def start_window(request: WindowRequest):
    with jobs_lock:
        # Bound completed-job memory while allowing long Parquet requests to finish.
        expired = [key for key, job in jobs.items() if job["status"] != "loading" and time.monotonic() - job["updated"] > 600]
        for key in expired:
            del jobs[key]
        for key, job in jobs.items():
            if job.get("request") == request.model_dump() and job["status"] == "loading":
                return {"job_id": key}
        if sum(job["status"] == "loading" for job in jobs.values()) >= 4:
            raise HTTPException(429, "Dataset downloads are busy. Try again shortly.")
        job_id = uuid4().hex
        jobs[job_id] = {"status": "loading", "updated": time.monotonic(), "request": request.model_dump()}
    executor.submit(load_window, job_id, request)
    return {"job_id": job_id}


@app.get("/api/windows/{job_id}")
def window_status(job_id: str):
    with jobs_lock:
        job = jobs.get(job_id)
        if not job:
            raise HTTPException(404, "Download job expired. Load the window again.")
        return {key: value for key, value in job.items() if key not in {"updated", "request"}}


@app.get("/assets/metriczone.png")
def logo():
    return FileResponse(ROOT / "Metriczone measurement ecosystem logo.png")


@app.get("/")
def index():
    return FileResponse(ROOT / "web" / "index.html")


app.mount("/static", StaticFiles(directory=ROOT / "web"), name="static")
