# Frontend — Chiller Resource Optimizer (React + Vite)

Interactive dashboard consuming the FastAPI backend (`../backend/src/chiller_optimizer/api.py`) and MongoDB persistence layer.

## Features
- **Schedule:** Gantt chart, utilization, bottleneck ranking, order summary, approval, and CSV export. Switch between the baseline draft and the approved schedule.
- **Disruptions:** Describe events in plain English or JSON, re-optimize, then compare orders and simulated mitigations.
- **Assistant:** Ask about delays, bottlenecks, workload, or mitigations. Answers come from solver results.
- **Data & History:** View and add orders and engineers; see past runs and the audit log.

## Run Locally (PowerShell)
```powershell
npm install
npm run dev
```
Open `http://localhost:5173`. Vite proxies `/api/*` requests to `http://localhost:8000` (configure `VITE_API_URL` via `.env.example` for production builds).
