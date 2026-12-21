# Frontend — Chiller Resource Optimizer (React + Vite)

Interactive dashboard consuming the FastAPI backend (`../backend/src/chiller_optimizer/api.py`) and MongoDB persistence layer.

## Features
- **Overview & Baseline:** KPI cards, solver status, order completion table, and interactive engineer-by-day Gantt chart (half-open `[Start_Day, End_Day)` bars with hover details).
- **Orders & Engineers:** Dynamic tables loaded from FastAPI + forms to add new orders and engineers (persisted in MongoDB).
- **Disruption Simulator:** JSON event editor covering all 30 atomic event types, quick-load Scenario 2 preset, optional CP-SAT mitigation simulation toggle, leave-shaded Gantt chart, order comparison, utilization table, simulation-backed mitigation cards, and event audit log.
- **Run History (MongoDB):** Lists persisted schedule runs and event audit logs.

## Run Locally (PowerShell)
```powershell
npm install
npm run dev
```
Open `http://localhost:5173`. Vite proxies `/api/*` requests to `http://localhost:8000` (configure `VITE_API_URL` via `.env.example` for production builds).
