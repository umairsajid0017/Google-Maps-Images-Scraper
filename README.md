# Google Maps Images Scraper

This repository contains the deployed Google Maps image scraper service used by Discover Baku.

It runs as a Cloud Run service and acts as a temporary image-discovery API:

- accepts a location query
- scrapes candidate Google Maps image URLs remotely
- returns partial results while a job is still running
- does not store production-selected images permanently

## Runtime layout

- `app.py`: Flask coordinator, in-memory queue, job status endpoints
- `scrape_worker.py`: per-job worker process that validates and appends images
- `cloud_run_scraper.py`: Playwright-based Google Maps extractor
- `Dockerfile`: production container used for Cloud Run

## API

### `GET /scrape`

Query params:

- `location` required
- `max_images` optional, default `20`
- `skip_images` optional, default `0`
- `refresh` optional, `1` restarts the job

Example:

```bash
curl "http://127.0.0.1:5000/scrape?location=Baku%20Old%20City&max_images=5&refresh=1"
```

Response shape:

```json
{
  "success": true,
  "status": "running",
  "images": [],
  "error": null,
  "queue_position": null,
  "max_concurrent": 3
}
```

### `GET /status`

Returns active slot usage, queue size, and per-job summaries.

## Local run

Install dependencies:

```bash
pip install -r requirements.txt
playwright install chromium
```

Start the service:

```bash
gunicorn --bind 0.0.0.0:5000 --workers 1 --threads 4 --timeout 300 app:app
```

## Deploy

The production service is deployed to Google Cloud Run in `us-central1`.

Typical deploy flow:

```bash
gcloud builds submit --tag us-central1-docker.pkg.dev/PROJECT_ID/cloud-run-source-deploy/google-maps-images-scraper:latest
gcloud run deploy google-maps-images-scraper ^
  --image us-central1-docker.pkg.dev/PROJECT_ID/cloud-run-source-deploy/google-maps-images-scraper:latest ^
  --region us-central1 ^
  --allow-unauthenticated ^
  --cpu 2 ^
  --memory 2Gi ^
  --concurrency 4 ^
  --min-instances 1 ^
  --max-instances 1 ^
  --no-cpu-throttling
```

## Notes

- The scraper is intentionally an image discovery service, not durable media storage.
- Production-selected images should be downloaded and stored by the backend that consumes this service.
- Build context excludes old local test artifacts and legacy scripts that are not part of the Cloud Run runtime.
