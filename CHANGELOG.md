# Changelog

All notable changes and phase completions for this project are recorded here.

## [1.5.0] - 2026-12-23 — Reliable Re-planning, Approvals & Waiting Time

### Added
- A second disruption can continue from the approved plan and keeps its earlier events.
- Waiting time per step in the bottleneck analysis.
- "What caused the delay": leave and the new order are also solved separately.
- Approver name on every approval, and optional login with `APP_PASSWORD`.
- Approved plans are marked as outdated when orders or engineers change.
- Rework can be added in the web UI.

### Changed
- Utilization counts work lost to an interruption (Anil in Scenario 2: 31.6% to 36.8%).
- Only plans calculated by the server can be approved, by `plan_id`.
- The clean-up pass finishes orders as early as possible. ORD-105 now finishes on Day 9 instead of 9.5; the score is still 28.

### Fixed
- Overlapping leave, or leave that began before the re-plan day, no longer blocks planning.
- Changes to running tasks are applied, and changes to finished tasks are rejected with a reason.
- Long delays no longer run past the planning horizon.
- Overtime applies only on its dates.
- A cancelled order's running task stops using the engineer's time.
- The question box follows the restart or continue choice.
- Order IDs containing `/` can be edited and deleted; blank IDs are rejected.
- An unreachable database returns a clear error.

## [1.4.0] - 2026-12-23 — Editable Data & Simpler Web UI

### Added
- Edit and delete orders and engineers in the web UI and API; load the assignment data or a larger example.
- The web app runs without MongoDB by keeping data in memory.
- Disruption events can be added with a form, not only as text.
- Test that solves random teams and orders and validates every schedule.

### Changed
- Web UI rebuilt as three steps: Team & Orders, Plan, Disruption. The assistant is now a question box on the Plan and Disruption pages.
- What-if solves have shorter time limits so larger data sets respond quickly.

## [1.3.0] - 2026-12-23 — Resume Interrupted Work

### Added
- Option for the same engineer to continue a task interrupted by leave instead of restarting it. Scenario 2 is 28 with restart (default) and 23 with resume. Both are shown in the CLI, management summary, `results/`, and web UI.
- Gantt charts show work done before an interruption.

## [1.2.0] - 2026-12-23 — Idle-Gap Removal, Bottleneck Analysis & Published Results

### Added
- Second CP-SAT pass that keeps the optimal weighted tardiness and removes avoidable idle gaps. Scenario 1 stays at 12.5; Scenario 2 improves from 30 to 28.
- `bottleneck.py`: utilization, order-aware single points of failure, and a what-if bottleneck ranking, used by the CLI, API, reports, assistant, and web UI.
- PNG Gantt charts and a tracked `results/` folder.
- Web UI: approved schedules (including disruption plans) are now shown on the Schedule tab.
- GitHub Actions workflow for tests, both scenarios, and the frontend build.

### Changed
- Mitigations try every engineer and skill and list the most effective option first.
- Utilization is measured over each schedule's own makespan everywhere.

### Fixed
- Reassignment advice was labelled as simulated when simulations were turned off.

## [1.1.0-fullstack] - 2026-12-21 — React + Vite Frontend, FastAPI Backend & MongoDB

### Added
- Added `backend/src/chiller_optimizer/db.py` (`MongoRepository` configured via `MONGODB_URI` and `MONGODB_DB` env vars, zero hardcoded credentials, graceful offline fallback).
- Added `backend/src/chiller_optimizer/api.py` (FastAPI REST API: `/api/health`, `/api/skills`, `/api/event-types`, `/api/presets/scenario2-events`, `/api/orders`, `/api/engineers`, `/api/solve/baseline`, `/api/disrupt`, `/api/runs`, `/api/audit-logs`).
- Pinned `fastapi==0.168.3`, `uvicorn==0.58.0`, `pymongo==4.20.3`, and `httpx==0.29.0` in `backend/pyproject.toml`.
- Added `backend/tests/integration/test_api.py` (4 FastAPI integration tests).
- Built React + Vite frontend under `frontend/` (`package.json`, `vite.config.js`, `index.html`, `.env.example`, `src/api.js`, `src/components/GanttChart.jsx`, `src/App.jsx`, `src/styles.css`).
- Updated `.gitignore` for `frontend/node_modules/`, `frontend/dist/`, and `frontend/.env`.

## [1.0.0-backend] - 2026-12-21 — Phase D8: Simulation-Backed Mitigations, Reports & Backend Completion

### Added
- Added `backend/src/chiller_optimizer/disruption_engine/mitigations.py` (`MitigationRecommendation`, `MitigationRecommendationEngine`) evaluating overtime, backup/subcontractor capacity, and due-date negotiation via **actual CP-SAT re-optimization runs** (zero fabricated savings; unevaluated options labeled `NOT_SIMULATED`).
- Added `backend/src/chiller_optimizer/disruption_engine/reporter.py` (`DisruptionReportGenerator`) generating `<scenario_id>_impact_report.md` and `<scenario_id>_recommendations.md`.
- Integrated `ImpactAnalyzer`, `ScheduleComparator`, `MitigationRecommendationEngine`, and `DisruptionReportGenerator` into `cli.py` `disrupt --events <path>` (with optional `--skip-mitigation-sims`), producing all 7 outputs dynamically.
- Added `backend/tests/integration/test_event_d8_reports.py` (**108 total tests passing**).
- Verified all previous phase PRs (#1–#7) cleanly merged on `main`.

## [0.5.0-d6-d7] - 2026-12-21 — Phases D6 & D7: Management Mitigations, ImpactAnalyzer & ScheduleComparator

### Added
- Extended `scheduler.py` `solve_schedule(...)` with optional `skill_effective_start_ticks`, `engineer_earliest_start_ticks`, `engineer_latest_end_ticks`, and `overtime_extra_by_engineer` (exact `Decimal` ceiling scaling).
- Extended `PlanningDataUpdater` (`D6_SUPPORTED_EVENT_TYPES == ALL_EVENT_TYPES` — **all 30 atomic event types now supported**) and `ScheduleReoptimizer`:
  - `ENGINEER_SKILL_UPDATED` (**D04**) & `CROSS_TRAINING_COMPLETED` (**D24**) with effective-date gating
  - `TEMPORARY_ENGINEER_ADDED` & `SUBCONTRACTOR_ADDED` (**D23**, optional `cost_per_day`) / `SUBCONTRACTOR_REMOVED`
  - `OVERTIME_APPROVED` (**D21**) & `OVERTIME_REJECTED` (**D22**)
- Added `backend/src/chiller_optimizer/disruption_engine/impact.py` (`ImpactAnalyzer`, `ImpactReport`).
- Added `backend/src/chiller_optimizer/disruption_engine/comparator.py` (`ScheduleComparator`, `ComparisonReport`, `EngineerUtilizationRow`).
- Added `test_event_reoptimization_d6.py` and `test_event_impact_d7.py` (8 new integration tests; **105 total tests passing**).

## [0.5.0-d5] - 2026-12-21 — Phase D5: Operational & Resource Disruptions

### Added
- Extended `scheduler.py` `solve_schedule(...)` with optional `skill_blackout_windows` using `AddNoOverlap` directly on constant-size optional interval variables (blocks only the affected skill without idling multi-skilled engineers on other skills).
- Extended `PlanningDataUpdater` (`D5_SUPPORTED_EVENT_TYPES` / `SUPPORTED_EVENT_TYPES`) and `ScheduleReoptimizer` to support:
  - `WORKING_DAY_CANCELLED` (**D17**) & `WORKING_DAY_ADDED`
  - `WORKSTATION_UNAVAILABLE`, `EQUIPMENT_UNAVAILABLE` (**D18**), & `SOFTWARE_UNAVAILABLE` (**D19**)
  - `SUPPLIER_INFORMATION_DELAYED` (**D20**)
  - `SYSTEM_OUTAGE`
- Added `backend/tests/integration/test_event_reoptimization_d5.py` (6 new integration tests; **97 total tests passing**).

## [0.5.0-d4] - 2026-12-21 — Phase D4: Cancellation, Blocking, Early Completion, Rework & Availability

### Added
- Extended `scheduler.py` `solve_schedule(...)` with optional `task_earliest_start_ticks`, `cancelled_order_ids`, and `rework_duration_ticks` (backwards-compatible).
- Extended `PlanningDataUpdater` (`D4_SUPPORTED_EVENT_TYPES` / `SUPPORTED_EVENT_TYPES`) and `ScheduleReoptimizer` to support:
  - `ENGINEER_UNAVAILABLE` (**D03**) and `ENGINEER_RETURNED`
  - `ORDER_CANCELLED` (**D10** — preserves frozen history, drops unfinished tasks)
  - `TASK_BLOCKED` (**D13**) and `TASK_UNBLOCKED` (**D14**)
  - `TASK_COMPLETED_EARLY` (**D15** — pins earlier completion end tick to free downstream capacity)
  - `REWORK_TASK_ADDED` (**D16** — appends rework duration ticks cleanly)
- Added `backend/tests/integration/test_event_reoptimization_d4.py` (7 new integration tests; **91 total tests passing**).

## [0.5.0-d3] - 2026-12-21 — Phase D3: Order & Task Change Events

### Added
- Extended `PlanningDataUpdater` (`D3_SUPPORTED_EVENT_TYPES` / `SUPPORTED_EVENT_TYPES`) to support:
  - `ORDER_PRIORITY_CHANGED` (**D06**, **D07**)
  - `MANAGEMENT_PRIORITY_OVERRIDE`
  - `ORDER_DUE_DATE_CHANGED` (**D08**)
  - `ORDER_SPECIFICATION_CHANGED` (**D09** — including optional `task_durations_days` / `task_durations` overrides)
  - `TASK_DURATION_INCREASED` (**D11**)
  - `TASK_DURATION_DECREASED` (**D12** — rejects resulting duration `<= 0` and records `REJECTED` audit entry)
- Updated `validator.py` to validate optional duration overrides in `ORDER_SPECIFICATION_CHANGED`.
- Updated `cli.py` `disrupt` command to accept `SUPPORTED_EVENT_TYPES`.
- Added `backend/tests/integration/test_event_reoptimization_d3.py` (8 new integration tests; **84 total tests passing**).

## [0.5.0-d2] - 2026-12-21 — Phase D2: Core Event-Driven Disruption Workflow

### Added
- Added `WORKSTATION_UNAVAILABLE` and `SYSTEM_OUTAGE` to `EventType` (30 total atomic event types).
- Added `backend/src/chiller_optimizer/disruption_engine/updater.py` (`PlanningState`, `PlanningDataUpdater`, `D2_SUPPORTED_EVENT_TYPES`) supporting immutable application of `ENGINEER_LEAVE`, `MULTIPLE_ENGINEER_LEAVE`, and `NEW_ORDER` with fail-closed rejection of unsupported event types.
- Added `backend/src/chiller_optimizer/disruption_engine/reoptimizer.py` (`ReoptimizationResult`, `ScheduleReoptimizer`) reusing `partition_baseline_tasks`, `solve_schedule`, and `compare_schedules`.
- Added `disrupt --events <path>` CLI command outputting dynamically named CSV, metadata JSON, comparison CSV, audit log JSON, and Plotly Gantt HTML.
- Added `backend/tests/integration/test_event_reoptimization_d2.py` (covering `D01`, `D02`, `D05`, `D26–D31`, `D34`, unsupported-event rejection, CLI end-to-end outputs, and exact Scenario 2 equivalence; **76 total tests passing**).

## [0.5.0-d1] - 2026-12-21 — Phase D1: Disruption Event Models, Validation & Audit Log

### Added
- Created `backend/src/chiller_optimizer/disruption_engine/` package with:
  - `events.py`: typed `EventType` (all 28 atomic event types), `DisruptionEvent`, `DisruptionEventBatch`, `EventAuditEntry`, and `EventValidationError`.
  - `validator.py`: strict fail-closed `EventValidator` and `load_event_batch(...)` supporting unknown/unsupported event rejection and multi-event combined batches.
  - `manager.py`: immutable append-only `EventManager` audit log with JSON export (`export_audit_log_json`).
- Added `backend/data/events_scenario2.json` expressing original Scenario 2 in the generalized event format.
- Added `validate-events` CLI command with optional `--audit-out`.
- Added `backend/tests/unit/test_event_engine.py` (9 new tests including **D33** audit history; 67 total tests passing).

## [0.4.0] - 2026-12-21 — Audit Cleanup & Phase 3: Scenario 2 Disruption Replanning

### Fixed / Refactored (from Phase 0 Audit)
- Replaced hardcoded `"Secondary (1.25x)"` hover label in `visualization.py` with dynamic `engineers_dataset.secondary_skill_multiplier`.
- Centralized `TICKS_PER_DAY = 2` in `models.py` and reused it in `models.py`, `duration.py`, `scheduler.py`, `disruption.py`, and `export.py`.
- Added `coordinate_to_ticks(day)` accepting `>= 0` in `duration.py` and reused it in `export.py` (removing `start_day == 0` workaround).
- Reused `Decimal`-based `days_to_ticks` inside `data_loader.py` instead of float modulo `(duration * 2) % 1 != 0`.
- Added `estimate_horizon_days(...)` auto-horizon estimator in `scheduler.py` (`SolverConfig.horizon_days=None` default).

### Added (Phase 3)
- Extended `scheduler.py` with fixed non-movable `leave_windows` intervals, immutable `frozen_tasks`, and `min_unfrozen_start_tick`.
- Extended `export.py` `validate_schedule_csv` to independently verify leave non-overlap and exact frozen-task equality.
- Extended `visualization.py` with red leave-window overlays and dashed replan-boundary vertical marker.
- Added `backend/src/chiller_optimizer/disruption.py` (`partition_baseline_tasks`, `solve_disruption_schedule`, `compare_schedules`, `export_comparison_csv`, `export_management_summary_md`).
- Enabled `solve --scenario disruption` and `validate-output --scenario disruption` in `cli.py`, exporting metadata JSON even on infeasible baseline/disruption solves.
- Added `backend/tests/unit/test_dynamic_data.py` and `backend/tests/integration/test_disruption.py` (58 total tests passing).

### Verified Scenario 2 Result
- Baseline (`OPTIMAL`, auto-horizon `57d`): weighted tardiness **`12.5` days**.
- Disruption (`OPTIMAL`, auto-horizon `70d`, `frozen_tasks=2`): weighted tardiness **`30.0` days** (`ORD-101`: +0.5d, `ORD-102`: +1.5d, `ORD-103`: +4d, `ORD-104`: -1.5d, `ORD-105`: completed Day `10.5` vs due `11`).

## [0.3.0] - 2026-12-21 — Phase 2: Scenario 1 CP-SAT Optimizer

### Added
- Installed and pinned `ortools==9.15.6755`, `pandas==3.1.2`, and `plotly==7.2.0` in `backend/pyproject.toml` (Python 3.12.0 `.venv`).
- Added `SolverStatus(StrEnum)`, `ScheduledTask`, `OrderSummary`, and `ScheduleResult` in `backend/src/chiller_optimizer/models.py`.
- Added `backend/src/chiller_optimizer/scheduler.py` (Google OR-Tools CP-SAT model using half-open `[start_tick, end_tick)` intervals, `TICKS_PER_DAY = 2`, reusing `eligibility.get_eligible_engineers`).
- Added `backend/src/chiller_optimizer/export.py` (exact CSV schema export, metadata JSON, and independent `validate_schedule_csv` checker).
- Added `backend/src/chiller_optimizer/visualization.py` (interactive Plotly HTML Gantt chart).
- Added `solve --scenario baseline` and `validate-output --scenario baseline` CLI commands.
- Added `backend/tests/integration/test_scheduler.py` covering A1-11..A1-15, A1-21, due-date compliance, Gantt output, and CLI round-trip (45 total tests passing).

### Verified Baseline Result
- Solver status: **`OPTIMAL`** in `0.257s` (seed `42`, horizon `40` days).
- Weighted tardiness: **`12.5` working days** (`ORD-101`: 0d, `ORD-102`: 0.5d/w=1d, `ORD-103`: 2d/w=8d, `ORD-104`: 3.5d/w=3.5d).
- Day coordinate convention: Tick `0` = `0.0` elapsed working days (start of Day 1); Tick `2*d` = `d.0` (end of Day `d`).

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
