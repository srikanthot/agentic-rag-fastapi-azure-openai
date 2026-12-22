.PHONY: setup demo ingest index api ui test lint fmt docker clean

PY ?= python

setup:            ## install the package with Azure and dev extras
	$(PY) -m pip install -e ".[azure,dev]"

demo:             ## generate sample manuals, ingest, index and evaluate (offline)
	$(PY) -m manualrag.cli demo

ingest:
	$(PY) -m manualrag.cli ingest

index:
	$(PY) -m manualrag.cli index

api:              ## FastAPI on http://localhost:8000 (docs at /docs)
	uvicorn manualrag.api:app --reload --port 8000

ui:               ## Streamlit on http://localhost:8501
	streamlit run ui/streamlit_app.py

test:
	$(PY) -m pytest -q --cov=manualrag --cov-report=term-missing

lint:
	ruff check . && ruff format --check .

fmt:
	ruff check --fix . && ruff format .

docker:
	docker build -t manualrag:latest .

clean:
	rm -rf data/processed data/index .pytest_cache .coverage
