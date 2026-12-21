"""Command-line interface for the chiller engineering resource allocation optimizer."""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from chiller_optimizer import __version__
from chiller_optimizer.data_loader import load_engineers, load_orders
from chiller_optimizer.models import DataValidationError

logger = logging.getLogger("chiller_optimizer")

DEFAULT_ORDERS_PATH = Path("data/orders.json")
DEFAULT_ENGINEERS_PATH = Path("data/engineers.json")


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

    logger.info(
        "Validated scenario '%s': %d orders, %d engineers.",
        orders_dataset.scenario,
        len(orders_dataset.orders),
        len(engineers_dataset.engineers),
    )
    print(
        f"Data validation passed: scenario='{orders_dataset.scenario}', "
        f"start_day={orders_dataset.start_day}, "
        f"orders={len(orders_dataset.orders)}, "
        f"engineers={len(engineers_dataset.engineers)}, "
        f"secondary_skill_multiplier={engineers_dataset.secondary_skill_multiplier}."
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
    validate_parser.set_defaults(handler=_handle_validate_data)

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
