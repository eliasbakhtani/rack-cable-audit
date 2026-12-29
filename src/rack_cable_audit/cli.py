"""Command-line interface and report formatters for rack-cable-audit."""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from rack_cable_audit.auditor import AuditResult, audit_rack
from rack_cable_audit.console import CaptureError, load_captures_dir
from rack_cable_audit.cutsheet import CutsheetError, load_cutsheet


def format_table(result: AuditResult) -> str:
    """Render an :class:`AuditResult` as an aligned plain-ASCII table."""
    lines = [
        (
            f"Rack Cable Audit: {result.status} "
            f"(links={result.links_expected}, units_expected={result.units_expected}, "
            f"units_captured={result.units_captured}, blocked={result.blocked_count}, "
            f"fail={result.fail_count}, warn={result.warn_count})"
        )
    ]
    if not result.findings:
        lines.append("No cable discrepancies found.")
        return "\n".join(lines)

    headers = ("SEVERITY", "CODE", "CABLE_ID", "ENDPOINT", "DETAIL")
    rows = [
        (f.severity, f.code, f.cable_id, f.endpoint, f.detail)
        for f in result.findings
    ]
    widths = [
        max(len(headers[i]), *(len(row[i]) for row in rows))
        for i in range(len(headers))
    ]
    header_line = "  ".join(
        headers[i].ljust(widths[i]) if i < len(headers) - 1 else headers[i]
        for i in range(len(headers))
    )
    sep_line = "  ".join("-" * widths[i] for i in range(len(headers)))
    lines.append("")
    lines.append(header_line)
    lines.append(sep_line)
    for row in rows:
        lines.append(
            "  ".join(
                row[i].ljust(widths[i]) if i < len(headers) - 1 else row[i]
                for i in range(len(headers))
            )
        )
    return "\n".join(lines)


def format_json(result: AuditResult) -> str:
    """Render an :class:`AuditResult` as strict JSON (``allow_nan=False``)."""
    payload = {
        "status": result.status,
        "exit_code": result.exit_code,
        "summary": {
            "links_expected": result.links_expected,
            "units_expected": result.units_expected,
            "units_captured": result.units_captured,
            "blocked": result.blocked_count,
            "fail": result.fail_count,
            "warn": result.warn_count,
        },
        "findings": [
            {
                "severity": f.severity,
                "code": f.code,
                "cable_id": f.cable_id,
                "endpoint": f.endpoint,
                "detail": f.detail,
            }
            for f in result.findings
        ],
    }
    return json.dumps(payload, indent=2, allow_nan=False)


def format_csv(result: AuditResult) -> str:
    """Render an :class:`AuditResult` as RFC 4180 CSV."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["severity", "code", "cable_id", "endpoint", "detail"])
    for finding in result.findings:
        writer.writerow(
            [finding.severity, finding.code, finding.cable_id, finding.endpoint, finding.detail]
        )
    return buf.getvalue().rstrip("\n")


def render_result(result: AuditResult, fmt: str) -> str:
    """Format an :class:`AuditResult` in ``table``, ``json``, or ``csv``."""
    if fmt == "table":
        return format_table(result)
    if fmt == "json":
        return format_json(result)
    if fmt == "csv":
        return format_csv(result)
    raise ValueError(f"Unsupported output format: {fmt!r}")


def _resolve_demo_dir() -> Path:
    candidates = (
        Path(__file__).resolve().parents[2] / "fixtures" / "demo_rack",
        Path.cwd() / "fixtures" / "demo_rack",
    )
    for candidate in candidates:
        if (candidate / "cutsheet.csv").is_file() and (candidate / "captures").is_dir():
            return candidate
    raise CaptureError(
        "Bundled demo fixtures not found at fixtures/demo_rack; "
        "run from the repository root or pass --cutsheet and --captures to 'audit'."
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rack-cable-audit",
        description=(
            "Audit rack cable cutsheets against switch/host transceiver EEPROM "
            "and neighbor console captures."
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    audit_parser = subparsers.add_parser(
        "audit",
        help="Audit a cutsheet CSV/YAML against a directory of console capture files.",
    )
    audit_parser.add_argument(
        "--cutsheet",
        required=True,
        type=Path,
        help="Path to the rack cutsheet (.csv, .yaml, or .yml).",
    )
    audit_parser.add_argument(
        "--captures",
        required=True,
        type=Path,
        help="Directory containing per-unit console capture files (.txt or .log).",
    )
    audit_parser.add_argument(
        "--format",
        choices=("table", "json", "csv"),
        default="table",
        help="Output report format (default: table).",
    )

    demo_parser = subparsers.add_parser(
        "demo",
        help="Run the auditor on the bundled synthetic rack fixtures.",
    )
    demo_parser.add_argument(
        "--format",
        choices=("table", "json", "csv"),
        default="table",
        help="Output report format (default: table).",
    )

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point returning process exit code (0=clean, 1=discrepancies, 2=blocked/error)."""
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "demo":
            demo_dir = _resolve_demo_dir()
            cutsheet_path = demo_dir / "cutsheet.csv"
            captures_dir = demo_dir / "captures"
        else:
            cutsheet_path = args.cutsheet
            captures_dir = args.captures

        cutsheet = load_cutsheet(cutsheet_path)
        captures = load_captures_dir(captures_dir)
        result = audit_rack(cutsheet, captures)
    except (CutsheetError, CaptureError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    print(render_result(result, args.format))
    return result.exit_code
