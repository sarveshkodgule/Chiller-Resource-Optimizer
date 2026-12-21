# Chiller Engineering Resource Allocation Optimizer

Constraint-optimization scheduling engine for a chiller design engineering department.
Each customer order moves sequentially through five phases:
1. Thermal Sizing
2. 3D CAD Modeling
3. Sheet Metal & Piping
4. Electrical & PLC
5. 2D Manufacturing Drawings

> **AI Approach:** The planned core optimizer uses **Google OR-Tools CP-SAT** (constraint programming / operations research), not supervised machine learning or an LLM. Because task durations, skill rules, and capacities are explicitly specified, deterministic optimization is the right fit for finding conflict-free minimum-tardiness schedules.

## Current Status

**Backend Complete (Phases 0–3 & D0–D8)** — ready for PR #8 merge and frontend development.

- [x] Phase 0: Repository skeleton (`backend/` + `frontend/`), JSON source data (Scenario 1 + Scenario 2), typed models, strict input validation, CLI `--help` / `validate-data`, automated tests.
- [x] Phase 1: Canonical `Skill` enum, exact `Decimal` duration rounding (`1.25x` rounded up to `0.5` day) + half-day ticks, capacity-aware eligibility resolver with reason codes, `diagnose-eligibility` CLI command, and unit tests.
- [x] Phase 2: Google OR-Tools CP-SAT optimizer (`solve --scenario baseline`), independent CSV validator (`validate-output --scenario baseline`), Plotly Gantt HTML export, metadata JSON, and integration tests A1-11..A1-15 & A1-21.
- [x] Phase 3: Audit cleanup fixes + Scenario 2 disruption replanning (`disruption.py`, Days 1–2 freeze, E1 leave Days 3–5, `ORD-105`, comparison CSV, management summary MD, leave/replan Gantt overlays, tests A1-16..A1-18).
- [x] Phases D0–D8: Generalized event-driven disruption engine (`disruption_engine/`) supporting all **30 atomic event types**, fail-closed validation, immutable audit log, `ImpactAnalyzer`, `ScheduleComparator`, simulation-backed `MitigationRecommendationEngine`, and `DisruptionReportGenerator` (**108/108 automated tests passing**).
- [ ] Frontend: Interactive web dashboard under `frontend/` (next phase).
- [ ] Phase 4: Reporting, hardening, final documentation, and delivery.

## Project Structure

```text
.
├── backend/
│   ├── data/
│   │   ├── orders.json                # Scenario 1 baseline orders (ORD-101..ORD-104)
│   │   ├── engineers.json             # Engineering team skills & capacity limits (E1..E5)
│   │   └── scenario2_disruption.json  # Scenario 2 disruption (E1 leave Days 3–5, ORD-105)
│   ├── outputs/                       # Generated schedules/charts (ignored by Git)
│   ├── src/chiller_optimizer/
│   │   ├── __init__.py
│   │   ├── __main__.py                # Supports `python -m chiller_optimizer`
│   │   ├── models.py                  # Typed dataclasses, Skill, ReasonCode & SolverStatus
│   │   ├── data_loader.py             # Strict JSON loading and schema validation
│   │   ├── duration.py                # Primary/secondary rounding & half-day ticks
│   │   ├── eligibility.py             # Skill/capacity eligibility resolver
│   │   ├── scheduler.py               # CP-SAT optimizer (auto-horizon, leave & freeze)
│   │   ├── disruption.py              # Freeze, replan, comparison & management summary
│   │   ├── export.py                  # CSV/JSON export & independent schedule validator
│   │   ├── visualization.py           # Plotly HTML Gantt chart generator
│   │   └── cli.py                     # CLI (`validate-data`, `diagnose-eligibility`, `solve`, `validate-output`)
│   ├── tests/
│   │   ├── unit/                      # Phase 0, Phase 1 & dynamic-data unit tests
│   │   └── integration/               # Phase 2 & Phase 3 solver/disruption tests
│   ├── pyproject.toml
│   └── README.md
├── frontend/
│   └── README.md                      # Placeholder for future web UI / Gantt dashboard
├── CHANGELOG.md
├── README.md
├── .editorconfig
└── .gitignore
```

## Quick Start (Phase 0)

This repository uses a Python **3.12.0** virtual environment (`.venv`) at the repo root. From the repository root (PowerShell):

```powershell
# Activate the Python 3.12 virtual environment
.\.venv\Scripts\Activate.ps1

# Run CLI commands inside backend/
Push-Location backend
$env:PYTHONPATH = "src"
python -m chiller_optimizer --help
python -m chiller_optimizer validate-data

# Run Phase 0 unit tests
python -m unittest discover -s tests -v
Pop-Location
```

When dev/optimizer extras are installed into `.venv`:

```powershell
Push-Location backend
python -m chiller_optimizer --help
python -m chiller_optimizer validate-data
pytest -q
ruff check .
ruff format --check .
Pop-Location
```

## Input Data Notes

- `backend/data/orders.json`: Scenario 1 orders (`ORD-101` to `ORD-104`), starting Day 1, sequential task durations in working days (0.5-day increments).
- `backend/data/engineers.json`: Engineers `E1` to `E5`, primary/secondary skills, secondary skill multiplier (`1.25`), and capacity restrictions (`E3` Rohan restricted to `<= 200 TR` for `Thermal Sizing`).
- `backend/data/scenario2_disruption.json`: Scenario 2 disruption inputs starting Day 3 (`E1` emergency leave Days 3–5, freeze completed work through Day 2, and added order `ORD-105`).

## Git & GitHub Workflow

- Remote `origin`: `https://github.com/sarveshkodgule/Chiller-Resource-Optimizer.git`
- Never commit or push directly to `main`.
- Use branches named `ai/<type>/<task-id>-<short-description>`.
- Use Conventional Commits with `Task: <id>` in the commit body.
- Open PRs as drafts for human review; never self-merge or weaken tests.
- Never commit secrets or local environment files.
