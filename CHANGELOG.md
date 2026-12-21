# Changelog

All notable changes and phase completions for this project are recorded here.

## [0.2.0] - 2026-12-21 — Phase 1: Domain Rules and Duration/Eligibility Engine

### Added
- Added `Skill(StrEnum)`, `EligibilityReasonCode(StrEnum)`, and `EligibilityDecision` in `backend/src/chiller_optimizer/models.py`.
- Added `backend/src/chiller_optimizer/duration.py` with `TICKS_PER_DAY = 2`, `days_to_ticks`, `ticks_to_days`, and exact `Decimal` secondary-skill rounding (`ceil(2 * primary_duration * multiplier) / 2`).
- Added `backend/src/chiller_optimizer/eligibility.py` as the single authoritative eligibility resolver (`evaluate_eligibility`, `get_eligibility_matrix`, `get_eligible_engineers`).
- Added `diagnose-eligibility` CLI subcommand supporting `--order`, `--skill`, and `--disruption`.
- Added `backend/tests/unit/test_duration.py` and `backend/tests/unit/test_eligibility.py` covering A1-04 through A1-10, E1 non-thermal exclusion, tick round-trips, invalid inputs, and CLI diagnostics (35 total tests passing on Python 3.12.0).

## [0.1.0] - 2026-12-21 — Phase 0: Repository and Requirements Baseline

### Added
- Initialized Git repository on `main` with `.gitignore`, `.editorconfig`, `pyproject.toml`, `README.md`, and `outputs/.gitkeep`.
- Added source data files: `data/orders.json` (4 Scenario 1 baseline orders) and `data/engineers.json` (5 engineers with primary/secondary skills and capacity restrictions).
- Implemented typed domain dataclasses in `src/chiller_optimizer/models.py` (`Order`, `OrdersDataset`, `Engineer`, `EngineersDataset`, `DataValidationError`, `CANONICAL_SKILLS`).
- Implemented strict JSON loader and boundary validator in `src/chiller_optimizer/data_loader.py`.
- Implemented CLI entry point in `src/chiller_optimizer/cli.py` and `__main__.py` supporting `--help`, `--version`, and `validate-data`.
- Added 17 unit tests in `tests/unit/test_data_loader.py` covering A1-01, A1-02, A1-03, unknown skills, missing fields/tasks, booleans as numbers, skill overlap, missing files, invalid JSON, and CLI exit codes.

### Updated (Phase 0 refinement)
- Created `.venv` using local Python **3.12.0** (`C:\Users\Sarvesh Kodgule\AppData\Local\Programs\Python\Python312\python.exe`).
- Added `backend/data/scenario2_disruption.json` with Scenario 2 inputs (`E1` leave Days 3–5, freeze through Day 2, and added order `ORD-105`).
- Added `LeaveWindow`, `DisruptionDataset`, `load_disruption(...)`, and `--disruption` validation support in `validate-data`, plus 5 new unit tests (22 total).
- Separated repository into `backend/` (Python package, JSON data, tests, `pyproject.toml`, outputs) and `frontend/` (placeholder README for future UI).
- Configured Git remote `origin` (`https://github.com/sarveshkodgule/Chiller-Resource-Optimizer.git`) and adopted branch/PR conventions from `Antigravity.md` (`ai/<type>/<task-id>-<short-description>`, never commit/push to `main`, draft PRs, Conventional Commits with `Task: <id>`).
- Confirmed brief reference files (`ASSIGNMENT_1_CHILLER_OPTIMIZER.md`, `COMMON_AGENT_WORKFLOW.md`, `README_FOR_CODING_AGENT.md`, `Antigravity.md`, PDF guide) stay untracked in Git.

### Notes & Decisions
- Environment uses Python **3.12.0** inside `.venv` (matching the spec's 3.11/3.12 recommendation for OR-Tools).
- `ortools`, `pandas`, and `plotly` are declared under `[project.optional-dependencies].optimizer` and will be installed/pinned in Phase 2 when CP-SAT optimization starts.
