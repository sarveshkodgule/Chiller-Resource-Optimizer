# Frontend — Chiller Resource Optimizer

This folder is reserved for the web UI / interactive dashboard (e.g., Gantt schedule viewer, bottleneck/utilization charts, and Scenario 1 vs Scenario 2 comparison views).

## Scope
- **Phase 0–3:** Backend optimization engine, domain rules, CP-SAT solver, and disruption replanning are built and tested independently under `../backend/`.
- **UI integration:** Any frontend built here will consume validated JSON/CSV/HTML outputs or an API exposed by `backend/` — business rules and scheduling optimization stay strictly in the backend.
