# Frontend: Chiller Design Planner

React + Vite app for the FastAPI backend in `../backend`.

| File | Purpose |
|---|---|
| `src/App.jsx` | Loads data and switches between the three steps |
| `src/components/DataView.jsx` | Step 1: add, edit, and delete orders and engineers |
| `src/components/PlanView.jsx` | Step 2: schedule, late orders, bottleneck, approval |
| `src/components/DisruptionView.jsx` | Step 3: events, new plan, and manager actions |
| `src/components/GanttChart.jsx` | Schedule chart |
| `src/components/AskBox.jsx` | Questions about the plan |
| `src/api.js` | All backend calls |

```powershell
npm install
npm run dev
```

Open http://localhost:5173. Requests to `/api` go to `http://localhost:8000`. See `.env.example` for the optional settings.
