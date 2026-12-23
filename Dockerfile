# Use official Python runtime
FROM python:3.11-slim

# Set environment variables
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000

# Set working directory
WORKDIR /app

# Install minimal runtime dependencies (curl for health checks; drop ffmpeg/git if unused)
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Copy requirements and install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code and optional Malayalam EPUB font
COPY main.py .
COPY static/ ./static/

# Expose the port Flask runs on
EXPOSE 8000

# Run with gunicorn (single worker keeps the guarded feed thread safe and binds 8000 quickly)
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "1", "--threads", "4", "--timeout", "120", "main:app"]
