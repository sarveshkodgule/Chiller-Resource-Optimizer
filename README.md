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

**Phase 0 — Repository and Requirements Baseline** (complete, awaiting manual confirmation).

- [x] Phase 0: Repository skeleton, JSON source data, typed models, strict input validation, CLI `--help` / `validate-data`, automated tests.
- [ ] Phase 1: Domain rules, duration rounding (`1.25x` rounded up to `0.5` day), and eligibility engine.
- [ ] Phase 2: Scenario 1 CP-SAT optimizer, schedule export, Gantt chart.
- [ ] Phase 3: Scenario 2 disruption replanning (freeze Days 1–2, E1 leave Days 3–5, add ORD-105).
- [ ] Phase 4: Reporting, hardening, final documentation, and delivery.

## Project Structure

```text
.
├── data/
│   ├── orders.json          # Scenario 1 baseline orders (ORD-101..ORD-104)
│   └── engineers.json       # Engineering team skills & capacity limits (E1..E5)
├── outputs/                 # Generated schedules/charts (ignored by Git)
├── src/chiller_optimizer/
│   ├── __init__.py
│   ├── __main__.py          # Supports `python -m chiller_optimizer`
│   ├── models.py            # Typed domain dataclasses and canonical skill names
│   ├── data_loader.py       # Strict JSON loading and schema validation
│   └── cli.py               # CLI entry point (`--help`, `validate-data`)
├── tests/unit/
│   └── test_data_loader.py  # Phase 0 automated tests
├── CHANGELOG.md
├── pyproject.toml
├── .editorconfig
└── .gitignore
```

## Quick Start (Phase 0)

Phase 0 uses the Python standard library only. From the repository root (PowerShell):

```powershell
# Run CLI without editable install (using src/ on PYTHONPATH)
$env:PYTHONPATH = "src"
python -m chiller_optimizer --help
python -m chiller_optimizer validate-data

# Run Phase 0 unit tests
python -m unittest discover -s tests -v
```

When using a virtual environment with `pip install -e ".[dev]"` (recommended once Python 3.11/3.12 and dependencies are installed):

```powershell
python -m chiller_optimizer --help
python -m chiller_optimizer validate-data
pytest -q
ruff check .
ruff format --check .
```

## Input Data Notes

- `data/orders.json`: Contains Scenario 1 orders (`ORD-101` to `ORD-104`), starting Day 1, with sequential task durations in working days (0.5-day increments allowed).
- `data/engineers.json`: Contains engineers `E1` to `E5`, primary/secondary skills, secondary skill multiplier (`1.25`), and capacity restrictions (`E3` Rohan restricted to `<= 200 TR` for `Thermal Sizing`).
- Scenario 2 disruption data (`E1` leave Days 3–5, `ORD-105`) will be added in Phase 3.
