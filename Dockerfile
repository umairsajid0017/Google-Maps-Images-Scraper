# Use the official Playwright Python image so browser/runtime deps match.
FROM mcr.microsoft.com/playwright/python:v1.61.0-jammy

# Set environment variables
ENV PYTHONUNBUFFERED=1
ENV PORT=5000
ENV HOST=0.0.0.0
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

# Set working directory
WORKDIR /app

# Copy requirements.txt and install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy the rest of the application files
COPY . .

# Expose the default local application port. Cloud Run supplies PORT at runtime.
EXPOSE 5000

# Start Flask with Gunicorn. 
# We run exactly 1 worker process and multiple threads because the app 
# uses in-memory queues and semaphores to manage scraper jobs.
CMD ["sh", "-c", "gunicorn --bind 0.0.0.0:${PORT:-5000} --workers 1 --threads 4 --timeout 300 app:app"]
