# Use the official Python slim image
FROM python:3.10-slim

# Base packages needed during Playwright install/runtime.
RUN apt-get update && apt-get install -y \
    curl \
    ca-certificates \
    --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

# Set environment variables
ENV PYTHONUNBUFFERED=1
ENV PORT=5000
ENV HOST=0.0.0.0
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

# Set working directory
WORKDIR /app

# Copy requirements.txt and install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && python -m playwright install --with-deps chromium

# Copy the rest of the application files
COPY . .

# Expose the default local application port. Cloud Run supplies PORT at runtime.
EXPOSE 5000

# Start Flask with Gunicorn. 
# We run exactly 1 worker process and multiple threads because the app 
# uses in-memory queues and semaphores to manage scraper jobs.
CMD ["sh", "-c", "gunicorn --bind 0.0.0.0:${PORT:-5000} --workers 1 --threads 4 --timeout 300 app:app"]
