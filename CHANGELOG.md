# Changelog

All notable changes and phase completions for this project are recorded here.

## [0.1.0] - 2026-12-21 — Phase 0: Repository and Requirements Baseline

### Added
- Initialized Git repository on `main` with `.gitignore`, `.editorconfig`, `pyproject.toml`, `README.md`, and `outputs/.gitkeep`.
- Added source data files: `data/orders.json` (4 Scenario 1 baseline orders) and `data/engineers.json` (5 engineers with primary/secondary skills and capacity restrictions).
- Implemented typed domain dataclasses in `src/chiller_optimizer/models.py` (`Order`, `OrdersDataset`, `Engineer`, `EngineersDataset`, `DataValidationError`, `CANONICAL_SKILLS`).
- Implemented strict JSON loader and boundary validator in `src/chiller_optimizer/data_loader.py`.
- Implemented CLI entry point in `src/chiller_optimizer/cli.py` and `__main__.py` supporting `--help`, `--version`, and `validate-data`.
- Added 17 unit tests in `tests/unit/test_data_loader.py` covering A1-01, A1-02, A1-03, unknown skills, missing fields/tasks, booleans as numbers, skill overlap, missing files, invalid JSON, and CLI exit codes.

### Notes & Decisions
- Environment currently has Python 3.14.2 (`ortools` wheels typically target Python 3.11/3.12). Phase 0 uses Python standard library only so baseline validation works cleanly without external packages.
- `ortools`, `pandas`, and `plotly` are declared under `[project.optional-dependencies].optimizer` and will be installed/pinned in Phase 2 when CP-SAT optimization starts.
