"""Command-line interface for the chiller engineering resource allocation optimizer."""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence
from dataclasses import asdict, replace
from pathlib import Path

from chiller_optimizer import __version__
from chiller_optimizer.bottleneck import (
    BottleneckRow,
    UtilizationRow,
    WaitingRow,
    compute_utilization,
    compute_waiting,
    describe_single_points,
    find_single_point_tasks,
    primary_bottlenecks,
    rank_bottlenecks,
)
from chiller_optimizer.data_loader import load_disruption, load_engineers, load_orders
from chiller_optimizer.disruption_engine import (
    SUPPORTED_EVENT_TYPES,
    DisruptionReportGenerator,
    EventManager,
    ImpactAnalyzer,
    MitigationRecommendationEngine,
    PlanningDataUpdater,
    PlanningState,
    ReoptimizationResult,
    ScheduleComparator,
    ScheduleReoptimizer,
    load_event_batch,
)
from chiller_optimizer.disruption_engine.reporter import bottleneck_table_lines
from chiller_optimizer.disruption import (
    export_comparison_csv,
    credited_progress_ticks,
    export_management_summary_md,
    partition_baseline_tasks,
    solve_disruption_schedule,
)
from chiller_optimizer.eligibility import get_eligibility_matrix
from chiller_optimizer.export import (
    export_schedule_csv,
    export_schedule_metadata,
    validate_schedule_csv,
)
from chiller_optimizer.models import (
    CANONICAL_SKILLS,
    TICKS_PER_DAY,
    DataValidationError,
    ScheduleResult,
)
from chiller_optimizer.scheduler import (
    DEFAULT_RANDOM_SEED,
    DEFAULT_TIME_LIMIT_SECONDS,
    SolverConfig,
    solve_baseline_schedule,
    what_if_config,
)
from chiller_optimizer.visualization import export_gantt_html, export_gantt_png

logger = logging.getLogger("chiller_optimizer")

DEFAULT_ORDERS_PATH = Path("data/orders.json")
DEFAULT_ENGINEERS_PATH = Path("data/engineers.json")
DEFAULT_DISRUPTION_PATH = Path("data/scenario2_disruption.json")
DEFAULT_EVENTS_PATH = Path("data/events_scenario2.json")
DEFAULT_OUTPUT_DIR = Path("outputs")


def _configure_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        stream=sys.stderr,
        format="%(levelname)s %(name)s: %(message)s",
    )


def _handle_validate_data(args: argparse.Namespace) -> int:
    orders_dataset = load_orders(Path(args.orders))
    engineers_dataset = load_engineers(Path(args.engineers))
    disruption_summary = ""

    if args.disruption:
        disruption_dataset = load_disruption(
            Path(args.disruption),
            existing_order_ids={order.order_id for order in orders_dataset.orders},
            valid_engineer_ids={eng.engineer_id for eng in engineers_dataset.engineers},
        )
        disruption_summary = (
            f", disruption='{disruption_dataset.scenario}' "
            f"(leave_windows={len(disruption_dataset.leave_windows)}, "
            f"added_orders={len(disruption_dataset.added_orders)})"
        )

    logger.info(
        "Validated scenario '%s': %d orders, %d engineers%s.",
        orders_dataset.scenario,
        len(orders_dataset.orders),
        len(engineers_dataset.engineers),
        disruption_summary,
    )
    print(
        f"Data validation passed: scenario='{orders_dataset.scenario}', "
        f"start_day={orders_dataset.start_day}, "
        f"orders={len(orders_dataset.orders)}, "
        f"engineers={len(engineers_dataset.engineers)}, "
        f"secondary_skill_multiplier={engineers_dataset.secondary_skill_multiplier}"
        f"{disruption_summary}."
    )
    return 0


def _handle_diagnose_eligibility(args: argparse.Namespace) -> int:
    orders_dataset = load_orders(Path(args.orders))
    engineers_dataset = load_engineers(Path(args.engineers))
    all_orders = list(orders_dataset.orders)

    if args.disruption and Path(args.disruption).exists():
        disruption_dataset = load_disruption(
            Path(args.disruption),
            existing_order_ids={order.order_id for order in orders_dataset.orders},
            valid_engineer_ids={eng.engineer_id for eng in engineers_dataset.engineers},
        )
        all_orders.extend(disruption_dataset.added_orders)

    if args.order:
        matched = [order for order in all_orders if order.order_id == args.order]
        if not matched:
            available = ", ".join(order.order_id for order in all_orders)
            raise DataValidationError(
                f"Unknown order '{args.order}'. Available orders: {available}."
            )
        selected_orders = matched
    else:
        selected_orders = all_orders

    if args.skill:
        if args.skill not in CANONICAL_SKILLS:
            raise DataValidationError(
                f"Unknown skill '{args.skill}'. Valid skills: {', '.join(CANONICAL_SKILLS)}."
            )
        selected_skills = (args.skill,)
    else:
        selected_skills = CANONICAL_SKILLS

    for order in selected_orders:
        for skill in selected_skills:
            print(
                f"Order {order.order_id} ({order.chiller_type}, {order.capacity_tr} TR) "
                f"| Task: {skill} (primary={order.task_durations_days[skill]:g}d)"
            )
            decisions = get_eligibility_matrix(order, skill, engineers_dataset)
            for decision in decisions:
                status = "ELIGIBLE" if decision.eligible else "INELIGIBLE"
                dur_text = (
                    f"{decision.duration_days:g}d ({decision.duration_ticks}t)"
                    if decision.eligible
                    else "-"
                )
                print(
                    f"  {decision.engineer_id} {decision.engineer_name:<7} | "
                    f"{status:<10} | {dur_text:<11} | {decision.reason_code.value} | "
                    f"{decision.reason}"
                )
    return 0


def _print_analytics(
    utilization: tuple[UtilizationRow, ...],
    waiting: tuple[WaitingRow, ...],
    ranking: tuple[BottleneckRow, ...],
    single_point_lines: list[str],
) -> None:
    print("Engineer utilization:")
    for row in utilization:
        print(
            f"  {row.engineer_id} {row.name:<7} | {row.assigned_days:g}d of "
            f"{row.available_days:g}d | {row.utilization_pct:.1f}%"
        )
    print("Waiting time before each step:")
    for wait in waiting:
        print(f"  {wait.skill:<26} | {wait.waiting_days:g}d | orders waiting: {wait.waiting_orders}")
    print("Bottleneck ranking (effect of one extra engineer):")
    for row in ranking:
        print(
            f"  {row.engineer_id} {row.name:<7} | weighted tardiness "
            f"{row.weighted_tardiness_with_extra:g}d | improvement {row.improvement_days:g}d"
        )
    top = ", ".join(f"{r.engineer_id} ({r.name})" for r in primary_bottlenecks(ranking))
    print(f"Primary bottleneck: {top or 'none'}")
    for line in single_point_lines:
        print(f"Single point of failure: {line.replace('**', '')}")


def _usage_table_lines(
    utilization: tuple[UtilizationRow, ...], waiting: tuple[WaitingRow, ...]
) -> list[str]:
    return [
        "## Engineer Utilization",
        "Assigned days divided by the schedule length, without leave days. Work lost to an "
        "interruption counts as assigned.",
        "",
        "| Engineer | Assigned | Available | Utilization |",
        "|---|---:|---:|---:|",
        *(
            f"| {r.engineer_id} ({r.name}) | {r.assigned_days:g}d | {r.available_days:g}d | "
            f"{r.utilization_pct:g}% |"
            for r in utilization
        ),
        "",
        "## Waiting Time",
        "Days that orders were ready for a step but nobody had started it.",
        "",
        "| Step | Total waiting | Orders that waited |",
        "|---|---:|---:|",
        *(f"| {r.skill} | {r.waiting_days:g}d | {r.waiting_orders} |" for r in waiting),
        "",
    ]


def _cause_lines(
    baseline: ScheduleResult,
    both: ScheduleResult,
    leave_only: ScheduleResult,
    order_only: ScheduleResult,
) -> list[str]:
    def score(result: ScheduleResult) -> str:
        days = result.objective_weighted_tardiness_days
        return f"{days:g}d" if days is not None else "no plan"

    def existing_orders(result: ScheduleResult) -> float:
        known = {s.order_id for s in baseline.order_summaries}
        return sum(s.weighted_tardiness_days for s in result.order_summaries if s.order_id in known)

    return [
        "## What Caused the Delay",
        "| Case | Weighted tardiness | Of which existing orders |",
        "|---|---:|---:|",
        *(
            f"| {name} | {score(result)} | {existing_orders(result):g}d |"
            for name, result in (
                ("No disruption", baseline),
                ("Leave only", leave_only),
                ("New order only", order_only),
                ("Both", both),
            )
        ),
        "",
    ]


def _handle_solve(args: argparse.Namespace) -> int:
    orders_dataset = load_orders(Path(args.orders))
    engineers_dataset = load_engineers(Path(args.engineers))
    config = SolverConfig(
        horizon_days=args.horizon_days,
        time_limit_seconds=args.time_limit,
        random_seed=args.seed,
    )
    output_dir = Path(args.output_dir)

    baseline_result = solve_baseline_schedule(orders_dataset, engineers_dataset, config)

    if args.scenario == "baseline":
        csv_path = output_dir / "scenario1_schedule.csv"
        metadata_path = output_dir / "scenario1_metadata.json"
        gantt_path = output_dir / "scenario1_gantt.html"
        png_path = output_dir / "scenario1_gantt.png"

        if not baseline_result.has_solution:
            export_schedule_metadata(baseline_result, metadata_path)
            print(
                f"ERROR: Solver returned status '{baseline_result.status.value}': "
                f"{baseline_result.message}",
                file=sys.stderr,
            )
            print(f"Metadata written to {metadata_path} (no schedule CSV generated).")
            return 2

        fast_config = what_if_config(config)
        utilization = compute_utilization(baseline_result.tasks, engineers_dataset)
        waiting = compute_waiting(baseline_result.tasks)
        ranking = rank_bottlenecks(
            engineers_dataset,
            float(baseline_result.objective_weighted_tardiness_days or 0.0),
            lambda team: solve_baseline_schedule(orders_dataset, team, fast_config),
        )
        single_points = find_single_point_tasks(orders_dataset, engineers_dataset)

        export_schedule_metadata(
            baseline_result,
            metadata_path,
            analytics={
                "engineer_utilization": [asdict(r) for r in utilization],
                "waiting": [asdict(r) for r in waiting],
                "bottleneck_ranking": [asdict(r) for r in ranking],
                "single_point_of_failure_tasks": [asdict(p) for p in single_points],
            },
        )
        export_schedule_csv(baseline_result, csv_path)
        export_gantt_html(baseline_result, orders_dataset, engineers_dataset, gantt_path)
        export_gantt_png(
            baseline_result,
            orders_dataset,
            engineers_dataset,
            png_path,
            title="Scenario 1: baseline schedule",
        )

        print(
            f"Solved scenario='baseline' | status={baseline_result.status.value} | "
            f"horizon={baseline_result.horizon_days}d | "
            f"weighted_tardiness_days={baseline_result.objective_weighted_tardiness_days:g} | "
            f"wall_time={baseline_result.wall_time_seconds:.3f}s"
        )
        print(f"  Schedule CSV : {csv_path}")
        print(f"  Metadata JSON: {metadata_path}")
        print(f"  Gantt HTML   : {gantt_path}")
        print(f"  Gantt PNG    : {png_path}")
        for summary in baseline_result.order_summaries:
            print(
                f"  {summary.order_id} | due={summary.due_day} | "
                f"completion={summary.completion_day:g} | "
                f"tardiness={summary.tardiness_days:g}d | "
                f"weighted={summary.weighted_tardiness_days:g}d"
            )
        _print_analytics(utilization, waiting, ranking, describe_single_points(single_points))
        return 0

    if not baseline_result.has_solution:
        metadata_path = output_dir / "scenario2_metadata.json"
        export_schedule_metadata(baseline_result, metadata_path)
        print(
            f"ERROR: Baseline solve failed with status '{baseline_result.status.value}': "
            f"{baseline_result.message}",
            file=sys.stderr,
        )
        print(f"Metadata written to {metadata_path} (no schedule CSV generated).")
        return 2

    disruption_dataset = load_disruption(
        Path(args.disruption),
        existing_order_ids={order.order_id for order in orders_dataset.orders},
        valid_engineer_ids={eng.engineer_id for eng in engineers_dataset.engineers},
    )
    plan = solve_disruption_schedule(
        baseline_result,
        orders_dataset,
        engineers_dataset,
        disruption_dataset,
        config,
    )

    resume_plan = (
        solve_disruption_schedule(
            baseline_result,
            orders_dataset,
            engineers_dataset,
            disruption_dataset,
            config,
            resume_interrupted=True,
        )
        if plan.freeze_partition.released_in_progress
        else None
    )
    interrupted = plan.freeze_partition.interrupted

    csv_path = output_dir / "scenario2_schedule.csv"
    metadata_path = output_dir / "scenario2_metadata.json"
    gantt_path = output_dir / "scenario2_gantt.html"
    comparison_path = output_dir / "scenario_comparison.csv"
    summary_path = output_dir / "management_summary.md"

    png_path = output_dir / "scenario2_gantt.png"

    if not plan.result.has_solution:
        export_schedule_metadata(plan.result, metadata_path)
        print(
            f"ERROR: Disruption solver returned status '{plan.result.status.value}': "
            f"{plan.result.message}",
            file=sys.stderr,
        )
        print(f"Metadata written to {metadata_path} (no schedule CSV generated).")
        return 2

    fast_config = what_if_config(config)
    leave_windows = disruption_dataset.leave_windows
    utilization = compute_utilization(
        (*plan.result.tasks, *interrupted), engineers_dataset, leave_windows
    )
    waiting = compute_waiting(
        plan.result.tasks,
        release_day_by_order={
            o.order_id: float(disruption_dataset.replan_start_day - 1)
            for o in disruption_dataset.added_orders
        },
        interrupted=interrupted,
    )
    ranking = rank_bottlenecks(
        engineers_dataset,
        float(plan.result.objective_weighted_tardiness_days or 0.0),
        lambda team: solve_disruption_schedule(
            baseline_result, orders_dataset, team, disruption_dataset, fast_config
        ).result,
    )
    single_points = find_single_point_tasks(plan.merged_orders, engineers_dataset)

    def solve_only(**without: tuple) -> ScheduleResult:
        """Replan with one of the two events left out, to see what each one costs."""
        return solve_disruption_schedule(
            baseline_result,
            orders_dataset,
            engineers_dataset,
            replace(disruption_dataset, **without),
            fast_config,
        ).result

    reopt = ReoptimizationResult(
        scenario_id=disruption_dataset.scenario,
        state=PlanningState(
            scenario_id=disruption_dataset.scenario,
            cutoff_day=disruption_dataset.replan_start_day,
            freeze_completed_through_day=disruption_dataset.freeze_completed_through_day,
            orders_dataset=plan.merged_orders,
            engineers_dataset=engineers_dataset,
            leave_windows=leave_windows,
            applied_events=(),
        ),
        freeze_partition=plan.freeze_partition,
        result=plan.result,
        comparisons=plan.comparisons,
        audit_history=(),
    )
    recommendations = MitigationRecommendationEngine().evaluate(
        baseline_result,
        reopt,
        ScheduleComparator().compare(baseline_result, reopt),
        config,
    )

    export_schedule_metadata(
        plan.result,
        metadata_path,
        analytics={
            "engineer_utilization": [asdict(r) for r in utilization],
                "waiting": [asdict(r) for r in waiting],
            "bottleneck_ranking": [asdict(r) for r in ranking],
            "single_point_of_failure_tasks": [asdict(p) for p in single_points],
        },
    )
    export_schedule_csv(plan.result, csv_path)
    export_comparison_csv(plan.comparisons, comparison_path)
    export_management_summary_md(
        baseline_result,
        plan,
        engineers_dataset,
        disruption_dataset,
        summary_path,
        cause_lines=_cause_lines(
            baseline_result,
            plan.result,
            solve_only(added_orders=()),
            solve_only(leave_windows=()),
        ),
        bottleneck_lines=[
            *_usage_table_lines(utilization, waiting),
            *bottleneck_table_lines(ranking),
        ],
        recommendation_lines=[
            f"{i}. **{rec.proposed_action}** ({rec.category}). {rec.expected_benefit} "
            f"{rec.potential_downside}"
            for i, rec in enumerate(recommendations, start=1)
        ],
        resume_plan=resume_plan,
    )
    export_gantt_png(
        plan.result,
        plan.merged_orders,
        engineers_dataset,
        png_path,
        title="Scenario 2: Day 3 replan",
        leave_windows=leave_windows,
        replan_boundary_day=float(disruption_dataset.replan_start_day - 1),
        interrupted=interrupted,
    )
    if resume_plan is not None and resume_plan.result.has_solution:
        export_schedule_csv(resume_plan.result, output_dir / "scenario2_resume_schedule.csv")
        export_gantt_png(
            resume_plan.result,
            resume_plan.merged_orders,
            engineers_dataset,
            output_dir / "scenario2_resume_gantt.png",
            title="Scenario 2, interrupted work resumed",
            leave_windows=leave_windows,
            replan_boundary_day=float(disruption_dataset.replan_start_day - 1),
            interrupted=interrupted,
        )
    export_gantt_html(
        plan.result,
        plan.merged_orders,
        engineers_dataset,
        gantt_path,
        leave_windows=disruption_dataset.leave_windows,
        replan_boundary_day=float(disruption_dataset.replan_start_day - 1),
    )

    print(
        f"Solved scenario='disruption' | status={plan.result.status.value} | "
        f"horizon={plan.result.horizon_days}d | "
        f"weighted_tardiness_days={plan.result.objective_weighted_tardiness_days:g} | "
        f"frozen_tasks={len(plan.freeze_partition.all_frozen)} | "
        f"wall_time={plan.result.wall_time_seconds:.3f}s"
    )
    print(f"  Schedule CSV   : {csv_path}")
    print(f"  Metadata JSON  : {metadata_path}")
    print(f"  Comparison CSV : {comparison_path}")
    print(f"  Summary MD     : {summary_path}")
    print(f"  Gantt HTML     : {gantt_path}")
    print(f"  Gantt PNG      : {png_path}")
    if resume_plan is not None and resume_plan.result.has_solution:
        print(
            "  If interrupted work can be resumed: weighted_tardiness_days="
            f"{resume_plan.result.objective_weighted_tardiness_days:g} "
            f"({output_dir / 'scenario2_resume_schedule.csv'})"
        )
    for comp in plan.comparisons:
        slip_txt = f"{comp.slippage_days:+g}d" if comp.slippage_days is not None else "NEW"
        print(
            f"  {comp.order_id} | due={comp.due_day} | "
            f"completion={comp.disruption_completion_day:g} | "
            f"slippage={slip_txt} | status={comp.status}"
        )
    _print_analytics(utilization, waiting, ranking, describe_single_points(single_points))
    return 0


def _handle_validate_output(args: argparse.Namespace) -> int:
    orders_dataset = load_orders(Path(args.orders))
    engineers_dataset = load_engineers(Path(args.engineers))
    output_dir = Path(args.output_dir)

    if args.scenario == "baseline":
        csv_path = output_dir / "scenario1_schedule.csv"
        report = validate_schedule_csv(csv_path, orders_dataset, engineers_dataset)
    else:
        disruption_dataset = load_disruption(
            Path(args.disruption),
            existing_order_ids={order.order_id for order in orders_dataset.orders},
            valid_engineer_ids={eng.engineer_id for eng in engineers_dataset.engineers},
        )
        baseline_result = solve_baseline_schedule(
            orders_dataset,
            engineers_dataset,
            SolverConfig(
                horizon_days=args.horizon_days,
                time_limit_seconds=DEFAULT_TIME_LIMIT_SECONDS,
                random_seed=args.seed,
            ),
        )
        if not baseline_result.has_solution:
            print(
                f"ERROR: Could not rebuild baseline freeze set "
                f"(status='{baseline_result.status.value}').",
                file=sys.stderr,
            )
            return 2
        partition = partition_baseline_tasks(baseline_result, disruption_dataset)
        merged_orders = type(orders_dataset)(
            scenario=disruption_dataset.scenario,
            start_day=orders_dataset.start_day,
            orders=orders_dataset.orders + disruption_dataset.added_orders,
        )
        resume = args.scenario == "disruption-resume"
        csv_path = output_dir / (
            "scenario2_resume_schedule.csv" if resume else "scenario2_schedule.csv"
        )
        report = validate_schedule_csv(
            csv_path,
            merged_orders,
            engineers_dataset,
            leave_windows=disruption_dataset.leave_windows,
            frozen_tasks=partition.all_frozen,
            credited_ticks=(
                credited_progress_ticks(partition) if resume else None
            ),
        )

    if not report.valid:
        print(f"ERROR: Schedule validation failed for {csv_path}:", file=sys.stderr)
        for error in report.errors:
            print(f"  - {error}", file=sys.stderr)
        return 1

    print(
        f"Output validation passed: {csv_path} | rows={report.row_count} | "
        f"recomputed_weighted_tardiness_days={report.recomputed_weighted_tardiness_days:g}"
        + (f" | ticks_per_day={TICKS_PER_DAY}" if args.verbose else "")
    )
    return 0


def _handle_validate_events(args: argparse.Namespace) -> int:
    orders_dataset = load_orders(Path(args.orders))
    engineers_dataset = load_engineers(Path(args.engineers))
    batch = load_event_batch(
        Path(args.events),
        existing_order_ids={order.order_id for order in orders_dataset.orders},
        valid_engineer_ids={eng.engineer_id for eng in engineers_dataset.engineers},
    )
    manager = EventManager()
    manager.record_batch(batch, status="VALIDATED")

    audit_path = Path(args.audit_out) if args.audit_out else None
    if audit_path is not None:
        manager.export_audit_log_json(audit_path)

    print(
        f"Event batch validation passed: scenario_id='{batch.scenario_id}', "
        f"cutoff_day={batch.cutoff_day}, events={len(batch.events)}."
    )
    for event in batch.events:
        print(f"  {event.event_id} | {event.event_type.value} | {event.reason}")
    if audit_path is not None:
        print(f"  Audit log JSON: {audit_path}")
    return 0


def _handle_disrupt(args: argparse.Namespace) -> int:
    orders_dataset = load_orders(Path(args.orders))
    engineers_dataset = load_engineers(Path(args.engineers))
    batch = load_event_batch(
        Path(args.events),
        existing_order_ids={order.order_id for order in orders_dataset.orders},
        valid_engineer_ids={eng.engineer_id for eng in engineers_dataset.engineers},
        supported_event_types=SUPPORTED_EVENT_TYPES,
    )

    config = SolverConfig(
        horizon_days=args.horizon_days,
        time_limit_seconds=args.time_limit,
        random_seed=args.seed,
    )
    baseline_result = solve_baseline_schedule(orders_dataset, engineers_dataset, config)
    output_dir = Path(args.output_dir)
    prefix = batch.scenario_id
    metadata_path = output_dir / f"{prefix}_metadata.json"
    audit_path = output_dir / f"{prefix}_audit.json"

    event_manager = EventManager()
    if not baseline_result.has_solution:
        export_schedule_metadata(baseline_result, metadata_path)
        print(
            f"ERROR: Baseline solve failed with status '{baseline_result.status.value}': "
            f"{baseline_result.message}",
            file=sys.stderr,
        )
        return 2

    state = PlanningDataUpdater().apply_batch(
        orders_dataset,
        engineers_dataset,
        batch,
        event_manager=event_manager,
    )
    reopt = ScheduleReoptimizer().reoptimize(
        baseline_result,
        state,
        config,
        event_manager=event_manager,
    )

    event_manager.export_audit_log_json(audit_path)
    export_schedule_metadata(reopt.result, metadata_path)

    if not reopt.result.has_solution:
        print(
            f"ERROR: Re-optimization returned status '{reopt.result.status.value}': "
            f"{reopt.result.message}",
            file=sys.stderr,
        )
        print(f"Metadata written to {metadata_path} (no schedule CSV generated).")
        return 2

    csv_path = output_dir / f"{prefix}_schedule.csv"
    comparison_path = output_dir / f"{prefix}_comparison.csv"
    gantt_path = output_dir / f"{prefix}_gantt.html"
    impact_path = output_dir / f"{prefix}_impact_report.md"
    recs_path = output_dir / f"{prefix}_recommendations.md"

    impact = ImpactAnalyzer().analyze(baseline_result, state, reopt.freeze_partition)
    comparison_report = ScheduleComparator().compare(baseline_result, reopt)
    recommendations = MitigationRecommendationEngine().evaluate(
        baseline_result,
        reopt,
        comparison_report,
        config,
        run_simulations=not args.skip_mitigation_sims,
    )
    ranking: tuple[BottleneckRow, ...] = ()
    if not args.skip_mitigation_sims:
        fast_config = what_if_config(config)
        ranking = rank_bottlenecks(
            state.engineers_dataset,
            float(reopt.result.objective_weighted_tardiness_days or 0.0),
            lambda team: ScheduleReoptimizer()
            .reoptimize(baseline_result, replace(state, engineers_dataset=team), fast_config)
            .result,
        )
    reporter = DisruptionReportGenerator()

    export_schedule_csv(reopt.result, csv_path)
    export_comparison_csv(reopt.comparisons, comparison_path)
    reporter.export_impact_report_md(impact, comparison_report, reopt, impact_path, bottleneck_ranking=ranking)
    reporter.export_recommendations_md(prefix, recommendations, recs_path)
    export_gantt_html(
        reopt.result,
        state.orders_dataset,
        state.engineers_dataset,
        gantt_path,
        leave_windows=state.leave_windows,
        replan_boundary_day=float(state.cutoff_day - 1),
    )

    print(
        f"Disruption solved: scenario_id='{prefix}' | status={reopt.result.status.value} | "
        f"horizon={reopt.result.horizon_days}d | "
        f"weighted_tardiness_days={reopt.result.objective_weighted_tardiness_days:g} | "
        f"frozen_tasks={len(reopt.freeze_partition.all_frozen)} | "
        f"wall_time={reopt.result.wall_time_seconds:.3f}s"
    )
    print(f"  Schedule CSV       : {csv_path}")
    print(f"  Metadata JSON      : {metadata_path}")
    print(f"  Comparison CSV     : {comparison_path}")
    print(f"  Impact Report MD   : {impact_path}")
    print(f"  Recommendations MD : {recs_path}")
    print(f"  Audit Log JSON     : {audit_path}")
    print(f"  Gantt HTML         : {gantt_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="chiller_optimizer",
        description=(
            "Chiller Design Engineering Resource Allocation Optimizer "
            "(Google OR-Tools CP-SAT)."
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging to stderr.",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    validate_parser = subparsers.add_parser(
        "validate-data",
        help="Load and validate orders and engineers JSON input files.",
    )
    validate_parser.add_argument(
        "--orders",
        default=str(DEFAULT_ORDERS_PATH),
        help=f"Path to orders JSON file (default: {DEFAULT_ORDERS_PATH}).",
    )
    validate_parser.add_argument(
        "--engineers",
        default=str(DEFAULT_ENGINEERS_PATH),
        help=f"Path to engineers JSON file (default: {DEFAULT_ENGINEERS_PATH}).",
    )
    validate_parser.add_argument(
        "--disruption",
        default=str(DEFAULT_DISRUPTION_PATH),
        help=f"Optional path to Scenario 2 disruption JSON file (default: {DEFAULT_DISRUPTION_PATH}).",
    )
    validate_parser.set_defaults(handler=_handle_validate_data)

    diagnose_parser = subparsers.add_parser(
        "diagnose-eligibility",
        help="Show eligible and ineligible engineers with reason codes for order tasks.",
    )
    diagnose_parser.add_argument(
        "--orders",
        default=str(DEFAULT_ORDERS_PATH),
        help=f"Path to orders JSON file (default: {DEFAULT_ORDERS_PATH}).",
    )
    diagnose_parser.add_argument(
        "--engineers",
        default=str(DEFAULT_ENGINEERS_PATH),
        help=f"Path to engineers JSON file (default: {DEFAULT_ENGINEERS_PATH}).",
    )
    diagnose_parser.add_argument(
        "--disruption",
        default=str(DEFAULT_DISRUPTION_PATH),
        help=f"Optional Scenario 2 disruption JSON file (default: {DEFAULT_DISRUPTION_PATH}).",
    )
    diagnose_parser.add_argument(
        "--order",
        default=None,
        help="Filter to a single order ID (e.g. ORD-103).",
    )
    diagnose_parser.add_argument(
        "--skill",
        default=None,
        help="Filter to a single canonical skill name (e.g. 'Thermal Sizing').",
    )
    diagnose_parser.set_defaults(handler=_handle_diagnose_eligibility)

    solve_parser = subparsers.add_parser(
        "solve",
        help="Solve a scheduling scenario with Google OR-Tools CP-SAT.",
    )
    solve_parser.add_argument(
        "--scenario",
        choices=("baseline", "disruption"),
        required=True,
        help="Scenario to solve: baseline or disruption.",
    )
    solve_parser.add_argument(
        "--orders",
        default=str(DEFAULT_ORDERS_PATH),
        help=f"Path to orders JSON file (default: {DEFAULT_ORDERS_PATH}).",
    )
    solve_parser.add_argument(
        "--engineers",
        default=str(DEFAULT_ENGINEERS_PATH),
        help=f"Path to engineers JSON file (default: {DEFAULT_ENGINEERS_PATH}).",
    )
    solve_parser.add_argument(
        "--disruption",
        default=str(DEFAULT_DISRUPTION_PATH),
        help=f"Path to Scenario 2 disruption JSON file (default: {DEFAULT_DISRUPTION_PATH}).",
    )
    solve_parser.add_argument(
        "--output-dir",
        default=str(DEFAULT_OUTPUT_DIR),
        help=f"Directory for generated outputs (default: {DEFAULT_OUTPUT_DIR}).",
    )
    solve_parser.add_argument(
        "--horizon-days",
        type=int,
        default=None,
        help="Planning horizon in working days (default: auto-estimated from workload).",
    )
    solve_parser.add_argument(
        "--time-limit",
        type=float,
        default=DEFAULT_TIME_LIMIT_SECONDS,
        help=f"Solver time limit in seconds (default: {DEFAULT_TIME_LIMIT_SECONDS}).",
    )
    solve_parser.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_RANDOM_SEED,
        help=f"Solver random seed (default: {DEFAULT_RANDOM_SEED}).",
    )
    solve_parser.set_defaults(handler=_handle_solve)

    validate_out_parser = subparsers.add_parser(
        "validate-output",
        help="Independently validate an exported schedule CSV.",
    )
    validate_out_parser.add_argument(
        "--scenario",
        choices=("baseline", "disruption", "disruption-resume"),
        required=True,
        help="Scenario output to validate.",
    )
    validate_out_parser.add_argument(
        "--orders",
        default=str(DEFAULT_ORDERS_PATH),
        help=f"Path to orders JSON file (default: {DEFAULT_ORDERS_PATH}).",
    )
    validate_out_parser.add_argument(
        "--engineers",
        default=str(DEFAULT_ENGINEERS_PATH),
        help=f"Path to engineers JSON file (default: {DEFAULT_ENGINEERS_PATH}).",
    )
    validate_out_parser.add_argument(
        "--disruption",
        default=str(DEFAULT_DISRUPTION_PATH),
        help=f"Path to Scenario 2 disruption JSON file (default: {DEFAULT_DISRUPTION_PATH}).",
    )
    validate_out_parser.add_argument(
        "--output-dir",
        default=str(DEFAULT_OUTPUT_DIR),
        help=f"Directory containing generated outputs (default: {DEFAULT_OUTPUT_DIR}).",
    )
    validate_out_parser.add_argument(
        "--horizon-days",
        type=int,
        default=None,
        help="Planning horizon used when rebuilding baseline freeze set.",
    )
    validate_out_parser.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_RANDOM_SEED,
        help=f"Solver random seed used when rebuilding baseline freeze set (default: {DEFAULT_RANDOM_SEED}).",
    )
    validate_out_parser.set_defaults(handler=_handle_validate_output)

    validate_events_parser = subparsers.add_parser(
        "validate-events",
        help="Validate a generalized disruption event batch JSON file.",
    )
    validate_events_parser.add_argument(
        "--events",
        default=str(DEFAULT_EVENTS_PATH),
        help=f"Path to disruption event batch JSON file (default: {DEFAULT_EVENTS_PATH}).",
    )
    validate_events_parser.add_argument(
        "--orders",
        default=str(DEFAULT_ORDERS_PATH),
        help=f"Path to orders JSON file (default: {DEFAULT_ORDERS_PATH}).",
    )
    validate_events_parser.add_argument(
        "--engineers",
        default=str(DEFAULT_ENGINEERS_PATH),
        help=f"Path to engineers JSON file (default: {DEFAULT_ENGINEERS_PATH}).",
    )
    validate_events_parser.add_argument(
        "--audit-out",
        default=None,
        help="Optional path to export the validated event audit log JSON.",
    )
    validate_events_parser.set_defaults(handler=_handle_validate_events)

    disrupt_parser = subparsers.add_parser(
        "disrupt",
        help="Apply a generalized disruption event batch and re-optimize with CP-SAT.",
    )
    disrupt_parser.add_argument(
        "--events",
        default=str(DEFAULT_EVENTS_PATH),
        help=f"Path to disruption event batch JSON file (default: {DEFAULT_EVENTS_PATH}).",
    )
    disrupt_parser.add_argument(
        "--orders",
        default=str(DEFAULT_ORDERS_PATH),
        help=f"Path to orders JSON file (default: {DEFAULT_ORDERS_PATH}).",
    )
    disrupt_parser.add_argument(
        "--engineers",
        default=str(DEFAULT_ENGINEERS_PATH),
        help=f"Path to engineers JSON file (default: {DEFAULT_ENGINEERS_PATH}).",
    )
    disrupt_parser.add_argument(
        "--output-dir",
        default=str(DEFAULT_OUTPUT_DIR),
        help=f"Directory for generated outputs (default: {DEFAULT_OUTPUT_DIR}).",
    )
    disrupt_parser.add_argument(
        "--horizon-days",
        type=int,
        default=None,
        help="Planning horizon in working days (default: auto-estimated).",
    )
    disrupt_parser.add_argument(
        "--time-limit",
        type=float,
        default=DEFAULT_TIME_LIMIT_SECONDS,
        help=f"Solver time limit in seconds (default: {DEFAULT_TIME_LIMIT_SECONDS}).",
    )
    disrupt_parser.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_RANDOM_SEED,
        help=f"Solver random seed (default: {DEFAULT_RANDOM_SEED}).",
    )
    disrupt_parser.add_argument(
        "--skip-mitigation-sims",
        action="store_true",
        help="Skip running separate CP-SAT simulations for mitigation recommendations.",
    )
    disrupt_parser.set_defaults(handler=_handle_disrupt)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point returning process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging(args.verbose)

    try:
        return int(args.handler(args))
    except DataValidationError as exc:
        logger.error("Validation failed: %s", exc)
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
