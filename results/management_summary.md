# Scenario 1 vs Scenario 2 — Management Summary

## Disruption Events
- **Replan start:** Day 3 (tasks completed through Day 2 frozen).
- **E1 (Anil)**: Days 3–5 (Emergency leave)
- **ORD-105** (80 TR Process Chiller, weight 4, due Day 11)

## Freeze Policy Applied
- Non-preemptive policy: completed tasks through end of Day 2 are immutable (1 tasks). In-progress tasks straddling the boundary are retained on their original engineer if available (2 tasks), or released for replanning if overlapping leave (1 tasks). A released task restarts from zero, so partial progress on it is not credited.

## Objective Summary
- **Baseline (`OPTIMAL`):** Weighted tardiness = **12.5 days**.
- **Disruption (`OPTIMAL`):** Weighted tardiness = **28d** (change: **+15.5d**).
- **Slipped orders:** ORD-102, ORD-103

## Order-by-Order Comparison
| Order | Priority | Due Day | Baseline Done | Disruption Done | Slippage | Status |
|---|---:|---:|---:|---:|---:|---|
| ORD-101 | 1 | 10 | 7.5 | 7.5 | +0d | UNCHANGED |
| ORD-102 | 2 | 12 | 12.5 | 13 | +0.5d | SLIPPED |
| ORD-103 | 4 | 16 | 18 | 22 | +4d | SLIPPED |
| ORD-104 | 1 | 15 | 18.5 | 17 | -1.5d | IMPROVED |
| ORD-105 | 4 | 11 | — | 9 | — | NEW_ORDER |

## What Caused the Delay
| Case | Weighted tardiness | Of which existing orders |
|---|---:|---:|
| No disruption | 12.5d | 12.5d |
| Leave only | 25.5d | 25.5d |
| New order only | 16d | 16d |
| Both | 28d | 28d |

## If Interrupted Work Can Be Resumed
The plan above restarts interrupted work from zero. If the same engineer can continue where they stopped, weighted tardiness is **23d** instead of 28d.

| Order | Done (restart) | Done (resume) |
|---|---:|---:|
| ORD-101 | 7.5 | 7.5 |
| ORD-102 | 13 | 13 |
| ORD-103 | 22 | 21 |
| ORD-104 | 17 | 16 |
| ORD-105 | 9 | 9 |

## Structural Single Points of Failure
- **Electrical & PLC**: only E5 (Vikram) can do ORD-101 (50 TR), ORD-102 (200 TR), ORD-103 (500 TR), ORD-104 (100 TR), ORD-105 (80 TR).
- **Thermal Sizing**: only E1 (Anil) can do ORD-103 (500 TR).

## Engineer Utilization
Assigned days divided by the schedule length, without leave days. Work lost to an interruption counts as assigned.

| Engineer | Assigned | Available | Utilization |
|---|---:|---:|---:|
| E1 (Anil) | 7d | 19d | 36.8% |
| E2 (Priya) | 12d | 22d | 54.5% |
| E3 (Rohan) | 15d | 22d | 68.2% |
| E4 (Sneha) | 10.5d | 22d | 47.7% |
| E5 (Vikram) | 9d | 22d | 40.9% |

## Waiting Time
Days that orders were ready for a step but nobody had started it.

| Step | Total waiting | Orders that waited |
|---|---:|---:|
| Thermal Sizing | 12.5d | 3 |
| 3D CAD Modeling | 0.5d | 1 |
| Sheet Metal & Piping | 0d | 0 |
| Electrical & PLC | 0d | 0 |
| 2D Manufacturing Drawings | 0d | 0 |

## Bottleneck Ranking (What If We Had One More?)
| Extra engineer like | Weighted tardiness | Improvement |
|---|---:|---:|
| E1 (Anil) | 19d | 9d |
| E2 (Priya) | 25d | 3d |
| E3 (Rohan) | 25d | 3d |
| E4 (Sneha) | 28d | 0d |
| E5 (Vikram) | 28d | 0d |

## Mitigation Recommendations
1. **Approve +0.5d/day overtime for E3 (Rohan)** (OVERTIME). Weighted tardiness 28d -> 19d (delta -9d). Fatigue risk and overtime premium. The simulation assumes half a day extra every day on all remaining tasks of this engineer, so it is an upper bound.
2. **Add temporary subcontractor / backup for 'Thermal Sizing'** (SUBCONTRACTING). Weighted tardiness 28d -> 19d (delta -9d). Onboarding overhead and external contractor cost.
3. **Negotiate due-date extension on ORD-103 (Day 16 -> Day 18)** (DUE_DATE). Weighted tardiness 28d -> 20d (delta -8d). Requires customer agreement. The order still finishes on the same day; only the measured lateness changes.
4. **Cross-train E4 (Sneha) in 'Thermal Sizing' (secondary skill)** (CROSS_TRAINING). Weighted tardiness 28d -> 24.5d (delta -3.5d). Training takes time; the simulation assumes the skill is usable from the replan day, so treat this as a longer-term measure.
5. **Add temporary subcontractor / backup for 'Electrical & PLC'** (SUBCONTRACTING). Weighted tardiness 28d -> 28d (delta +0d). Onboarding overhead and external contractor cost.
6. **Review reassignment options for ORD-103/3D CAD Modeling** (REASSIGNMENT). Already optimized in the current CP-SAT solve (delta +0d). Using a secondary skill incurs the duration multiplier.
