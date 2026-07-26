import argparse
import json
import logging
import os
from datetime import datetime

import requests
from PIL import Image

from cloud_run_scraper import GoogleMapsImageScraper


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger(__name__)

MIN_IMAGE_WIDTH = 280


def now_iso():
    return datetime.utcnow().isoformat()


def load_state(path):
    if not os.path.exists(path):
        return {
            "status": "running",
            "images": [],
            "error": None,
            "queued_at": now_iso(),
            "started_at": now_iso(),
            "completed_at": None,
            "queue_position": None,
        }

    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def save_state(path, state):
    temp_path = f"{path}.tmp"
    with open(temp_path, "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=True)
    os.replace(temp_path, path)


def build_image_obj(location, url, width, height):
    thumb_url = url.replace("=w0-h0-k-no", "=w300-h300-k-no") if "googleusercontent.com" in url else url
    return {
        "url": url,
        "thumbUrl": thumb_url,
        "description": f"Google Maps Photo of {location}",
        "author": "Google Maps User",
        "width": width,
        "height": height,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--job-file", required=True)
    parser.add_argument("--location", required=True)
    parser.add_argument("--max-images", type=int, required=True)
    parser.add_argument("--skip-images", type=int, default=0)
    args = parser.parse_args()

    state = load_state(args.job_file)
    state["status"] = "running"
    state["error"] = None
    state["started_at"] = state.get("started_at") or now_iso()
    state["completed_at"] = None
    save_state(args.job_file, state)

    logger.info("[WORKER - %s] Worker process started.", args.location)

    def on_image_found(url):
        try:
            response = requests.get(url, stream=True, timeout=10)
            if response.status_code != 200:
                logger.warning("[WORKER - %s] Failed image fetch %s for %s", args.location, response.status_code, url[:80])
                return False

            image = Image.open(response.raw)
            width = image.width
            height = image.height
            if width < MIN_IMAGE_WIDTH:
                logger.info("[WORKER - %s] Skipped narrow image (%s < %s): %s", args.location, width, MIN_IMAGE_WIDTH, url[:80])
                return False

            current_state = load_state(args.job_file)
            if any(existing["url"] == url for existing in current_state.get("images", [])):
                return True

            current_state.setdefault("images", []).append(build_image_obj(args.location, url, width, height))
            save_state(args.job_file, current_state)
            logger.info("[WORKER - %s] Accepted image #%s", args.location, len(current_state["images"]))
            return True
        except Exception as exc:
            logger.warning("[WORKER - %s] Error validating image: %s", args.location, exc)
            return False

    scraper = None
    try:
        scraper = GoogleMapsImageScraper(headless=True, timeout=30, save_csv=False)
        scraper.fast_extract_urls(
            args.location,
            max_images=args.max_images,
            callback=on_image_found,
            skip_images=args.skip_images,
        )
        state = load_state(args.job_file)
        state["status"] = "done"
        state["completed_at"] = now_iso()
        save_state(args.job_file, state)
        logger.info("[WORKER - %s] Completed with %s images.", args.location, len(state.get("images", [])))
    except Exception as exc:
        state = load_state(args.job_file)
        state["status"] = "error"
        state["error"] = str(exc)
        state["completed_at"] = now_iso()
        save_state(args.job_file, state)
        logger.exception("[WORKER - %s] Failed.", args.location)
        raise
    finally:
        if scraper:
            try:
                scraper.close()
            except Exception:
                pass


if __name__ == "__main__":
    main()
