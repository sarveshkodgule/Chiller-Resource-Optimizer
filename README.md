# Chiller Design Engineering: Resource Allocation Optimizer

Assigns five engineers to the design tasks of several chiller orders, minimizes priority-weighted lateness, and re-plans when something goes wrong. Built with Python and Google OR-Tools CP-SAT, with an optional web UI.

## Required deliverables

| Deliverable | Location |
|---|---|
| Source code | [`backend/src/chiller_optimizer`](backend/src/chiller_optimizer) |
| Schedule tables (CSV) | [Scenario 1](results/scenario1_schedule.csv), [Scenario 2](results/scenario2_schedule.csv) |
| Gantt charts (PNG and HTML) | Scenario 1: [PNG](results/scenario1_gantt.png), [HTML](results/scenario1_gantt.html). Scenario 2: [PNG](results/scenario2_gantt.png), [HTML](results/scenario2_gantt.html) |
| How to run | [How to run](#how-to-run) |
| Why this algorithm | [Why CP-SAT](#why-cp-sat) |
| Key bottlenecks | [Bottlenecks](#bottlenecks) |
| Management recommendation | [Management recommendation for Scenario 2](#management-recommendation-for-scenario-2) |

In the CSV files, days count elapsed time: `Start_Day` 0 is the morning of Day 1, and `End_Day` 4 is the end of Day 4.

## Results

| | Scenario 1: baseline | Scenario 2: Day 3 disruption |
|---|---:|---:|
| Weighted tardiness | **12.5 days** | **28 days** |
| Solver status | Optimal (proven) | Optimal (proven, given the frozen Day 1–2 work) |
| Schedule table | [CSV](results/scenario1_schedule.csv) | [CSV](results/scenario2_schedule.csv) |

### Scenario 1
![Scenario 1 Gantt chart](results/scenario1_gantt.png)

### Scenario 2
Anil (E1) is on leave on Days 3–5 and the urgent order ORD-105 arrives.

![Scenario 2 Gantt chart](results/scenario2_gantt.png)

| Order | Weight | Due | Scenario 1 done | Scenario 2 done | Change |
|---|---:|---:|---:|---:|---|
| ORD-101 | 1 | 10 | 7.5 | 7.5 | None |
| ORD-102 | 2 | 12 | 12.5 | 13 | **Slips 0.5 d** |
| ORD-103 | 4 | 16 | 18 | 22 | **Slips 4 d** |
| ORD-104 | 1 | 15 | 18.5 | 17 | 1.5 d earlier |
| ORD-105 | 4 | 11 | – | 9 | New, on time |

**If Anil can continue his interrupted work:** he had finished one of the three days of thermal sizing for ORD-103 before his leave. The plan above restarts that task from zero, which is the cautious reading of the brief. If he continues where he stopped, weighted tardiness falls from 28 to **23** ([CSV](results/scenario2_resume_schedule.csv), [chart](results/scenario2_resume_gantt.png)).

### Does the urgent order delay the others?

Yes, but the leave causes most of the delay. Each event was also solved on its own:

| Case | Weighted tardiness |
|---|---:|
| No disruption | 12.5 |
| Urgent order only | 16 |
| Leave only | 25.5 |
| Both | 28 |

ORD-105 itself is on time in every case, so all of the lateness falls on the existing orders. It adds 3.5 when nobody is away, and 2.5 on top of the leave. In the combined plan, ORD-102 and ORD-103 slip.

ORD-103 cannot meet its due date in either scenario: its tasks add up to 17 days and it is due on Day 16.

## How to run

Requires Python 3.11 or newer (tested on 3.12 and 3.14). In PowerShell:

```powershell
git clone https://github.com/sarveshkodgule/Chiller-Resource-Optimizer.git
cd Chiller-Resource-Optimizer
python -m venv .venv
.\.venv\Scripts\Activate.ps1
cd backend
pip install -e ".[dev]"

python -m chiller_optimizer solve --scenario baseline --output-dir ../results
python -m chiller_optimizer solve --scenario disruption --output-dir ../results

# Re-check every rule from the CSV, separately from the solver
python -m chiller_optimizer validate-output --scenario baseline --output-dir ../results
python -m chiller_optimizer validate-output --scenario disruption --output-dir ../results
python -m chiller_optimizer validate-output --scenario disruption-resume --output-dir ../results

pytest
cd ..
```

If PowerShell blocks scripts, first run `Set-ExecutionPolicy -Scope Process RemoteSigned`. It affects only the current window.

## Why CP-SAT

| Option | Why it was or was not chosen |
|---|---|
| **OR-Tools CP-SAT** (chosen) | Handles "one task at a time" and optional assignments directly, and proves the result is optimal in about a second. |
| Greedy heuristic | Fast, but gives no proof of quality and can miss better trade-offs between orders. |
| Genetic algorithm | Needs tuning and gives no proof; more useful for much larger problems. |
| Machine learning / LLM | There is no historical data to learn from, and the rules are already known exactly. |

This is constraint optimization, not a trained model. The optional LLM only turns text into disruption events and words the assistant's answers; it never creates the schedule.

**Model**
- Each task gets exactly one eligible engineer, and phases run in order.
- No engineer has overlapping tasks or works during leave.
- Time is counted in half days, because secondary-skill durations round up to 0.5 day.
- The solver first minimizes `Σ weight × max(0, completion − due)`. A second pass keeps that value, removes avoidable idle gaps, and finishes each order as early as possible.

## Bottlenecks

Utilization alone is misleading: Anil is the least busy engineer, yet orders wait for him. So each engineer is tested directly by adding one identical extra person and solving again.

| Engineer | Utilization S1 | Utilization S2 | Tardiness removed by one extra, S1 | S2 |
|---|---:|---:|---:|---:|
| E1 Anil | 32.4% | 36.8% | **5** | **9** |
| E2 Priya | 62.2% | 54.5% | 4 | 3 |
| E3 Rohan | 67.6% | 68.2% | **5** | 3 |
| E4 Sneha | 45.9% | 47.7% | 0.5 | 0 |
| E5 Vikram | 43.2% | 40.9% | 2.5 | 0 |

- **Scenario 1:** Anil (thermal) and Rohan (CAD and piping) are joint bottlenecks.
- **Scenario 2:** Anil is the clear bottleneck.
- **Single points of failure:** Anil for thermal sizing above 200 TR, and Vikram for all electrical work.

Utilization is assigned days divided by schedule length, excluding leave. The day Anil lost when his ORD-103 task was interrupted counts as assigned.

**Where orders wait** (total days that an order was ready for a step but nobody had started it):

| Step | S1 | S2 |
|---|---:|---:|
| Thermal sizing | 5 | **12.5** |
| 3D CAD | 2.5 | 0.5 |
| Electrical & PLC | 2.5 | 0 |
| Sheet metal & piping | 0 | 0 |
| 2D drawings | 0 | 0 |

The longest queue is at thermal sizing in both scenarios, which agrees with the what-if test.

## Management recommendation for Scenario 2

1. **Bring in a temporary thermal engineer who can size chillers above 200 TR.** Only Anil can size ORD-103, so its thermal work waits until he returns. If the backup is available from Day 3, weighted tardiness falls from 28 to 19.
2. **If no backup is available, use selective overtime for Rohan (E3).** Half a day extra every day also gives 19, but this is an upper bound because it assumes overtime on all his remaining tasks.
3. **Tell the ORD-103 customer now.** Agreeing on Day 18 instead of Day 16 lowers the measured lateness to 20, although the order still finishes on Day 22.
4. **Longer term, train a second person for large-chiller thermal sizing and for Electrical & PLC.** Electrical backup does not help this schedule, but Vikram (E5) is the only person who can do that work.

The figures come from re-solving the schedule with each change. Costs are not included because no rates were given.

## Assumptions

- **Day numbering:** `Start_Day` and `End_Day` count elapsed days. Start 0 is the morning of Day 1, and End 4 is the end of Day 4.
- **Work in progress on Day 3:** Tasks already started stay with the same engineer. The exception is Anil's ORD-103 task, which is interrupted by his leave and restarts from zero. Both options are solved: restart gives 28, resume gives 23. Only the same engineer can resume a task.
- Tasks are not split between engineers, and durations are fixed.
- Overtime shortens tasks that have not started, not tasks already running.
- Rohan's thermal sizing uses the same 1.25x duration as the other secondary skills.

## Using your own data

Nothing is tied to the four sample orders. The plan, charts, bottleneck, and recommendations are recalculated from whatever data is given.

- **Web UI:** add, edit, or delete any order or engineer, or load a sample set. The plan updates automatically.
- **Command line:** edit the JSON files in `backend/data/`.
- **Invalid or impossible data:** wrong values are rejected with a reason. If no engineer can do a task, the program names the task instead of returning a false plan.

`tests/integration/test_random_data.py` solves randomly generated teams and orders and re-checks every rule. Large sets may reach the time limit; the plan is then shown as good but not proven best.

### Web UI (optional)

Needs Node.js. MongoDB is optional: without it, the app works but forgets changes when the server stops.

From the repository root, after the setup above:

```powershell
cd frontend; npm install; cd ..
.\start-dev.ps1
```

If you used "Download ZIP" and Windows blocks the script, run `Unblock-File .\start-dev.ps1` first.

Open http://localhost:5173. The app has three steps:

1. **Team & Orders:** see and change the data.
2. **Plan:** the best schedule, late orders, and the bottleneck. Approve it and download the CSV.
3. **Disruption:** add what happened (leave, urgent order, cancellation, new due date, rework, and more), find a new plan, and compare the actions a manager can take. After you approve a plan, the next disruption can continue from it, so earlier events are not lost.

The approver's name is saved with every approved plan. If the orders or engineers change later, the app marks the approved plan as outdated.

To enable the LLM features, set `GROQ_API_KEY` or `GEMINI_API_KEY` in `backend/.env`; without a key, built-in rules are used.

To require a login, set `APP_PASSWORD` in `backend/.env`. The browser then asks for a user name and this shared password, and the user name is recorded on approvals. Use HTTPS if the app is reachable from other computers.

## Project structure

```text
backend/
  data/                    Input orders, engineers, disruption, and a larger example
  src/chiller_optimizer/
    data_loader.py         Loads and validates JSON
    eligibility.py         Skill and TR-limit rules
    duration.py            1.25x rounding and half-day units
    scheduler.py           CP-SAT model
    disruption.py          Freeze, re-plan, and compare
    replanning.py          Repeated disruptions on top of an approved plan
    bottleneck.py          Utilization, waiting time, and what-if ranking
    visualization.py       Gantt charts (HTML and PNG)
    export.py              CSV export and independent validator
    disruption_engine/     General disruption events and mitigations
    assistant/             Question answering based on solver results
    api.py, db.py          Web API and storage (MongoDB or in memory)
  tests/                   Unit and integration tests
frontend/                  React web UI
results/                   Generated schedules, charts, and management summary
```
