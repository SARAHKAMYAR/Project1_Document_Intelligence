# Contract Intelligence API (Step 12). Build:  docker build -t docintel .
# Run:  docker run --rm -p 127.0.0.1:8000:8000 -e GEMINI_API_KEY -e DOCINTEL_API_KEYS docintel
#       (127.0.0.1 keeps it off your network; DOCINTEL_API_KEYS: 16+ random characters)
# Secrets come only from the environment at run time: .env is excluded from the image (.dockerignore).
FROM python:3.14-slim

# tesseract: local OCR fallback for pages without a text layer (Apple Vision is macOS only)
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt pyproject.toml ./
COPY src ./src
COPY schema ./schema
# runtime packages only, at the versions pinned in requirements.txt
RUN pip install --no-cache-dir -c requirements.txt ".[api]"

RUN useradd --create-home --uid 10001 app
USER app
ENV PYTHONUNBUFFERED=1 DOCINTEL_MAX_PARALLEL=2
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"
CMD ["uvicorn", "docintel.api:app", "--host", "0.0.0.0", "--port", "8000", "--log-level", "info"]
