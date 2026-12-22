FROM python:3.12-slim

# Tesseract for scanned pages
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr libgl1 \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md ./
COPY manualrag ./manualrag
COPY ui ./ui
RUN pip install --no-cache-dir ".[azure]"

# build the demo index at image build time so the container starts ready
RUN python -m manualrag.cli generate --include-legacy \
 && python -m manualrag.cli ingest \
 && python -m manualrag.cli index

RUN useradd --create-home app && chown -R app /app
USER app
EXPOSE 8000 8501
HEALTHCHECK CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')" || exit 1
CMD ["uvicorn", "manualrag.api:app", "--host", "0.0.0.0", "--port", "8000"]
