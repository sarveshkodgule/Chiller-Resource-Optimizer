"""Command-line interface for the chiller engineering resource allocation optimizer."""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from chiller_optimizer import __version__
from chiller_optimizer.data_loader import load_disruption, load_engineers, load_orders
from chiller_optimizer.eligibility import get_eligibility_matrix
from chiller_optimizer.models import CANONICAL_SKILLS, DataValidationError

logger = logging.getLogger("chiller_optimizer")

DEFAULT_ORDERS_PATH = Path("data/orders.json")
DEFAULT_ENGINEERS_PATH = Path("data/engineers.json")
DEFAULT_DISRUPTION_PATH = Path("data/scenario2_disruption.json")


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
