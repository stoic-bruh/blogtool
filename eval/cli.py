"""CLI entrypoint for `eval run --n 10`."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from app.db.session import create_db_engine, create_session_factory, get_database_url
from eval.runner import EvalRunReport, run_evaluation


def build_parser() -> argparse.ArgumentParser:
    """Create the argument parser for the `eval` CLI."""
    parser = argparse.ArgumentParser(
        prog="eval",
        description="Run quality evaluation harness for clinic blog generation.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_parser = subparsers.add_parser(
        "run",
        help="Generate evaluation articles, baseline comparisons, HTML previews, and blind CSV.",
    )
    run_parser.add_argument(
        "--n",
        "--count",
        type=int,
        default=10,
        dest="count",
        help="Number of articles to generate and evaluate (default: 10).",
    )
    run_parser.add_argument(
        "--offline",
        action="store_true",
        default=False,
        help="Use deterministic offline providers instead of live external LLM/embedding APIs.",
    )
    run_parser.add_argument(
        "--out",
        "--output-dir",
        type=Path,
        default=None,
        dest="output_dir",
        help="Output report folder path (default: eval_reports/run_<timestamp>).",
    )
    run_parser.add_argument(
        "--config",
        type=Path,
        default=Path("config/models.yaml"),
        dest="config_path",
        help="Path to models configuration YAML (default: config/models.yaml).",
    )
    return parser


def _execute_run(args: argparse.Namespace) -> EvalRunReport:
    """Execute the `eval run` subcommand against the configured database."""
    database_url = get_database_url()
    engine = create_db_engine(database_url)
    session_factory = create_session_factory(engine)
    try:
        with session_factory() as session:
            report = run_evaluation(
                session=session,
                count=args.count,
                output_dir=args.output_dir,
                offline=args.offline,
                config_path=args.config_path,
            )
            session.commit()
            return report
    finally:
        engine.dispose()


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point returning process exit code."""
    parser = build_parser()
    parsed = parser.parse_args(list(argv) if argv is not None else None)

    if parsed.command == "run":
        try:
            report = _execute_run(parsed)
        except (ValueError, RuntimeError, OSError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        print(f"Evaluation report written to: {report.output_dir}")
        print(f"Items generated: {len(report.items)}")
        print(f"Blind review CSV: {report.review_csv_path}")
        print(f"Blind key manifest: {report.blind_key_path}")
        return 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
