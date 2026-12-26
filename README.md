# Starr Health Claims Copilot

An initial project scaffold for an AI-assisted health insurance claims adjudication platform. This iteration contains a FastAPI health endpoint and a React dashboard shell only; it does not ingest claims, make coverage decisions, or calculate payable amounts.

## Prerequisites

- Python 3.11 or newer
- Node.js 20 or newer and npm

## Run locally

From the repository root, install and start the backend:

```powershell
.\venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m uvicorn backend.app.main:app --reload --port 8000
```

If you do not use the existing virtual environment, create and activate one with your Python installation before installing requirements.

In a second terminal, install and start the frontend:

```powershell
Set-Location frontend
npm install
npm run dev
```

Open the Vite URL printed in the terminal (normally `http://localhost:5173`). The development server proxies `/health` to the backend at `http://localhost:8000`.

The backend health check is available at `http://localhost:8000/health` and returns `{"status":"ok"}`.

## Validate

From the repository root:

```powershell
python -m pytest
```

From `frontend/`:

```powershell
npm run build
```

## Configuration

Copy `.env.example` to `.env` for local configuration. Never commit `.env` or real API credentials. The current health-only scaffold does not yet load environment settings; the example records intended configuration names for subsequent modules.

## Current scope

The backend package layout reserves independent modules for document ingestion, OCR/classification, structured extraction, policy retrieval, deterministic rules, LLM interpretation, fraud detection, adjudication, officer workbench APIs, SOAP integration, audit logging, and evaluation. These packages are architectural boundaries only and contain no placeholder business logic.

The dashboard currently presents no claim or adjudication data. All claim workflows, the M7 evaluation hook, Docker/deployment configuration, and public hosting are future work and require implementation and validation before deployment.
