# Browser Skills

Browser Skills is a local browser automation workbench for recording Playwright sessions, generating scripts, and running saved automations through a FastAPI backend.

The repository is intentionally environment-neutral. Deployment endpoints, cloud account details, browser session traces, and runtime secrets should stay outside version control.

## What It Includes

- FastAPI backend with versioned `/api/v1/*` routes
- Local React/Vite frontend for recording and script operations
- Playwright-based browser recording flow
- Script listing, download, and execution endpoints
- Optional Gemini-backed code generation
- Docker and Compose support for API/headless validation
- API-key protection through the `X-API-Key` header

## Runtime Shape

- Backend API: `http://127.0.0.1:8000/api/v1/*`
- Local operator UI: `http://127.0.0.1:8000/` after building the frontend
- Frontend dev server: `http://127.0.0.1:5173`
- Generated recordings: `backend/recordings/`
- Generated scripts: `backend/scripts/`

Generated recordings are ignored because they can contain request payloads, cookies, CSRF tokens, session identifiers, and personal browser data.

## Backend Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt
cp backend/.env.example backend/.env
playwright install chromium
uvicorn backend.main:app --host 0.0.0.0 --port 8000
```

Set real values only in `backend/.env`:

```env
APP_ENV=development
API_HOST=0.0.0.0
API_PORT=8000
BACKEND_API_KEY=replace_with_a_local_secret
PLAYWRIGHT_HEADLESS=false
FRONTEND_DIST_DIR=frontend/dist
SERVE_LOCAL_FRONTEND=true
GEMINI_API_KEY=replace_with_a_local_secret
```

## Frontend Setup

```bash
cd frontend
cp .env.example .env
npm install
npm run dev
```

For a production-style local build:

```bash
cd frontend
npm install
npm run build
```

The backend can serve `frontend/dist` when `SERVE_LOCAL_FRONTEND=true`.

## Docker Compose

```bash
cp backend/.env.example backend/.env
cd frontend && npm install && npm run build && cd ..
docker compose up --build
```

Compose is best for API validation and headless flows. For visible recording, run the backend directly on a machine with an active desktop session.

## API Surface

- `POST /api/v1/recording/start`
- `POST /api/v1/recording/stop`
- `POST /api/v1/recording/snapshot`
- `POST /api/v1/recording/generate`
- `GET /api/v1/scripts`
- `GET /api/v1/scripts/{script_name}`
- `POST /api/v1/scripts/{script_name}/run`
- `GET /api/v1/healthz`

Legacy routes under `/api/*` still work.

## Example Script Execution

List scripts:

```bash
curl -H "X-API-Key: your_key" \
  http://127.0.0.1:8000/api/v1/scripts
```

Run a saved script:

```bash
curl -X POST \
  -H "Content-Type: application/json" \
  -H "X-API-Key: your_key" \
  http://127.0.0.1:8000/api/v1/scripts/test_103.py/run \
  -d '{
    "stdin": "https://www.githubstatus.com/\n",
    "timeout_seconds": 60
  }'
```

## Environment Variables

Backend:

- `APP_ENV`
- `API_HOST`
- `API_PORT`
- `BACKEND_API_KEY`
- `ALLOWED_ORIGINS`
- `RECORDINGS_DIR`
- `SCRIPTS_DIR`
- `FRONTEND_DIST_DIR`
- `SERVE_LOCAL_FRONTEND`
- `GEMINI_MODEL`
- `PLAYWRIGHT_HEADLESS`
- `PLAYWRIGHT_LAUNCH_ARGS`
- `SCRIPT_PYTHON_BIN`
- `SCRIPT_TIMEOUT_SECONDS`
- `MAX_SCRIPT_TIMEOUT_SECONDS`
- `SCRIPT_OUTPUT_MAX_CHARS`
- `GEMINI_API_KEY`

Frontend:

- `VITE_API_BASE_URL`
- `VITE_API_KEY`
- `VITE_DEV_PROXY_TARGET`

## Repository Hygiene

- Do not commit `.env` files.
- Do not commit browser recordings, storage state files, HAR files, or trace archives.
- Do not commit deployment endpoints, cloud account identifiers, or customer/company-specific infrastructure details.
- Rotate any credential that was previously committed or captured in a browser recording.
