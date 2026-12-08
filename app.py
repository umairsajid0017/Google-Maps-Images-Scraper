import utils.net
import utils.clients
import utils.http_session
import utils.transport
import utils.session
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
from collections import deque
from datetime import datetime
from hashlib import sha1

from flask import Flask, jsonify, request


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)

app = Flask(__name__)
app.logger.setLevel("INFO")

script_dir = os.path.dirname(os.path.abspath(__file__))
if script_dir not in sys.path:
    sys.path.insert(0, script_dir)

MAX_CONCURRENT_SCRAPERS = 3
JOB_STATE_DIR = os.path.join(tempfile.gettempdir(), "google-maps-scraper-jobs")

jobs = {}
jobs_lock = threading.Lock()
pending_queue = deque()
running_processes = {}


def _ensure_job_dir():
    os.makedirs(JOB_STATE_DIR, exist_ok=True)


def _now():
    return datetime.utcnow()


def _job_file_path(location):
    digest = sha1(location.encode("utf-8")).hexdigest()
    return os.path.join(JOB_STATE_DIR, f"{digest}.json")


def _serialize_dt(value):
    return value.isoformat() if value else None


def _parse_dt(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _write_job_file(location, payload):
    _ensure_job_dir()
    path = _job_file_path(location)
    temp_path = f"{path}.tmp"
    with open(temp_path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=True)
    os.replace(temp_path, path)


def _read_job_file(location):
    path = _job_file_path(location)
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except Exception as exc:
        app.logger.warning("[JOB - %s] Failed reading job file: %s", location, exc)
        return None


def _sync_job_from_file(location):
    payload = _read_job_file(location)
    if not payload:
        return jobs.get(location)

    job = jobs.setdefault(
        location,
        {
            "status": payload.get("status", "queued"),
            "images": payload.get("images", []),
            "error": payload.get("error"),
            "queued_at": _parse_dt(payload.get("queued_at")) or _now(),
            "started_at": _parse_dt(payload.get("started_at")),
            "completed_at": _parse_dt(payload.get("completed_at")),
            "queue_position": payload.get("queue_position"),
        },
    )
    job["status"] = payload.get("status", job["status"])
    job["images"] = payload.get("images", job.get("images", []))
    job["error"] = payload.get("error")
    job["queued_at"] = _parse_dt(payload.get("queued_at")) or job.get("queued_at")
    job["started_at"] = _parse_dt(payload.get("started_at"))
    job["completed_at"] = _parse_dt(payload.get("completed_at"))
    job["queue_position"] = payload.get("queue_position")
    return job


def _queue_position_for(location):
    for index, queued in enumerate(pending_queue, start=1):
        if queued["location"] == location:
            return index
    return None


def _stop_running_job(location):
    process = running_processes.pop(location, None)
    if not process:
        return

    try:
        process.terminate()
        process.wait(timeout=5)
        app.logger.info("[JOB - %s] Terminated existing worker process.", location)
    except Exception:
        try:
            process.kill()
        except Exception:
            pass


def _build_job_payload(job):
    return {
        "status": job["status"],
        "images": job["images"],
        "error": job.get("error"),
        "queued_at": _serialize_dt(job.get("queued_at")),
        "started_at": _serialize_dt(job.get("started_at")),
        "completed_at": _serialize_dt(job.get("completed_at")),
        "queue_position": job.get("queue_position"),
    }


def _launch_worker(location, max_images, skip_images):
    job = jobs[location]
    job["status"] = "running"
    job["started_at"] = _now()
    job["completed_at"] = None
    job["error"] = None
    job["queue_position"] = None
    _write_job_file(location, _build_job_payload(job))

    worker_args = [
        sys.executable,
        os.path.join(script_dir, "scrape_worker.py"),
        "--job-file",
        _job_file_path(location),
        "--location",
        location,
        "--max-images",
        str(max_images),
        "--skip-images",
        str(skip_images),
    ]

    app.logger.info("[JOB - %s] Spawning worker process.", location)
    process = subprocess.Popen(worker_args, cwd=script_dir)
    running_processes[location] = process


def _start_next_queued_jobs():
    while pending_queue and len(running_processes) < MAX_CONCURRENT_SCRAPERS:
        queued = pending_queue.popleft()
        location = queued["location"]
        if location not in jobs or jobs[location]["status"] != "queued":
            continue
        app.logger.info("[QUEUE] Dequeued '%s' (skip_images=%s), starting now.", location, queued["skip_images"])
        _launch_worker(location, queued["max_images"], queued["skip_images"])

    for queued in pending_queue:
        location = queued["location"]
        if location in jobs:
            jobs[location]["queue_position"] = _queue_position_for(location)
            _write_job_file(location, _build_job_payload(jobs[location]))


def _reap_finished_processes():
    finished_locations = []

    for location, process in list(running_processes.items()):
        return_code = process.poll()
        if return_code is None:
            _sync_job_from_file(location)
            continue

        _sync_job_from_file(location)
        job = jobs.get(location)
        if job and job["status"] == "running":
            if return_code == 0:
                job["status"] = "done"
                job["completed_at"] = _now()
            else:
                job["status"] = "error"
                job["error"] = f"Worker exited with code {return_code}"
                job["completed_at"] = _now()
            _write_job_file(location, _build_job_payload(job))

        finished_locations.append(location)

    for location in finished_locations:
        running_processes.pop(location, None)

    _start_next_queued_jobs()


@app.route("/scrape", methods=["GET"])
def scrape():
    location = request.args.get("location")
    if not location:
        return jsonify({"success": False, "error": "Location parameter is required"}), 400

    try:
        max_images = int(request.args.get("max_images", "20"))
    except ValueError:
        max_images = 20

    try:
        skip_images = int(request.args.get("skip_images", "0"))
    except ValueError:
        skip_images = 0

    force_refresh = request.args.get("refresh", "0") == "1"

    with jobs_lock:
        _reap_finished_processes()
        job = jobs.get(location)
        if job:
            _sync_job_from_file(location)
            job = jobs.get(location)

        should_start = not job or force_refresh or job["status"] == "error"

        if should_start:
            if force_refresh:
                pending_queue_copy = deque()
                for queued in pending_queue:
                    if queued["location"] != location:
                        pending_queue_copy.append(queued)
                pending_queue.clear()
                pending_queue.extend(pending_queue_copy)
                _stop_running_job(location)

            existing_images = []
            if skip_images > 0 and job:
                existing_images = job.get("images", [])

            jobs[location] = {
                "status": "queued",
                "images": existing_images,
                "error": None,
                "queued_at": _now(),
                "started_at": None,
                "completed_at": None,
                "queue_position": None,
            }

            if len(running_processes) < MAX_CONCURRENT_SCRAPERS:
                app.logger.info("[SCRAPE] Slot available, starting '%s' immediately (skip_images=%s).", location, skip_images)
                _launch_worker(location, max_images, skip_images)
            else:
                pending_queue.append(
                    {
                        "location": location,
                        "max_images": max_images,
                        "skip_images": skip_images,
                    }
                )
                jobs[location]["status"] = "queued"
                jobs[location]["queue_position"] = _queue_position_for(location)
                _write_job_file(location, _build_job_payload(jobs[location]))
                app.logger.info(
                    "[SCRAPE] All %s slots busy. Queuing '%s' at position #%s (skip_images=%s).",
                    MAX_CONCURRENT_SCRAPERS,
                    location,
                    jobs[location]["queue_position"],
                    skip_images,
                )

        else:
            app.logger.info(
                "[SCRAPE] Poll for '%s' (status=%s, images=%s)",
                location,
                job["status"],
                len(job["images"]),
            )

        _sync_job_from_file(location)
        job = jobs[location]

        return jsonify(
            {
                "success": True,
                "status": job["status"],
                "images": job["images"],
                "error": job.get("error"),
                "queue_position": job.get("queue_position"),
                "max_concurrent": MAX_CONCURRENT_SCRAPERS,
            }
        )


@app.route("/status", methods=["GET"])
def status():
    with jobs_lock:
        _reap_finished_processes()
        for location in list(jobs.keys()):
            _sync_job_from_file(location)

        summary = {
            "max_concurrent": MAX_CONCURRENT_SCRAPERS,
            "active_slots_used": len(running_processes),
            "queued_count": len(pending_queue),
            "jobs": {
                location: {
                    "status": job["status"],
                    "images_found": len(job["images"]),
                    "queue_position": job.get("queue_position"),
                    "started_at": _serialize_dt(job.get("started_at")),
                    "completed_at": _serialize_dt(job.get("completed_at")),
                }
                for location, job in jobs.items()
            },
        }
    return jsonify(summary)


if __name__ == "__main__":
    app.logger.info("Starting scraper service, max concurrent jobs: %s", MAX_CONCURRENT_SCRAPERS)
    _ensure_job_dir()
    port = int(os.environ.get("PORT", 5000))
    host = os.environ.get("HOST", "0.0.0.0")
    app.run(host=host, port=port, threaded=True)
