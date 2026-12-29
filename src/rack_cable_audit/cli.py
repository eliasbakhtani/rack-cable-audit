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
from rack_cable_audit.bom import BomError, load_bom
from rack_cable_audit.console import CaptureError, load_captures_dir
from rack_cable_audit.cutsheet import CutsheetError, load_cutsheet


def format_table(result: AuditResult) -> str:
    """Render an :class:`AuditResult` as an aligned plain-ASCII table."""
    lines = [
        (
            f"Rack Cable Audit: {result.status} "
            f"(verdict={result.verdict}, confidence={result.confidence}, "
            f"links={result.links_expected}, units_expected={result.units_expected}, "
            f"units_captured={result.units_captured}, blocked={result.blocked_count}, "
            f"fail={result.fail_count}, warn={result.warn_count})"
        )
    ]
    if result.headline:
        lines.append(f"Headline: {result.headline}")
    if result.applied_unit_remaps:
        remaps_str = ", ".join(f"{src} -> {dst}" for src, dst in result.applied_unit_remaps)
        lines.append(f"Applied Unit Remaps: {remaps_str}")
    if result.unit_offset_suggestions:
        hints = ", ".join(
            f"{s.captured_unit} -> {s.suggested_unit} "
            f"({s.matched_ports}/{s.expected_ports_on_suggested} ports)"
            for s in result.unit_offset_suggestions
        )
        lines.append(f"Unit Offset Hints: {hints}")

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

    if result.exact_moves_allowed and result.swap_plan:
        lines.append("")
        lines.append("Minimal Physical Swap Plan:")
        for idx, step in enumerate(result.swap_plan, start=1):
            leave_str = ", ".join(step.leave_endpoints) if step.leave_endpoints else "none"
            lines.append(
                f"  {idx}. Swap {step.endpoint_a} ({step.serial_a}) <-> "
                f"{step.endpoint_b} ({step.serial_b}) | "
                f"leave plugged in: {leave_str} "
                f"(remaining route issues: {step.remaining_route_issues})"
            )

    return "\n".join(lines)


def format_json(result: AuditResult) -> str:
    """Render an :class:`AuditResult` as strict JSON (``allow_nan=False``)."""
    payload = {
        "status": result.status,
        "verdict": result.verdict,
        "confidence": result.confidence,
        "exact_moves_allowed": result.exact_moves_allowed,
        "headline": result.headline,
        "exit_code": result.exit_code,
        "summary": {
            "links_expected": result.links_expected,
            "units_expected": result.units_expected,
            "units_captured": result.units_captured,
            "scoped_out_links": result.scoped_out_links,
            "blocked": result.blocked_count,
            "fail": result.fail_count,
            "warn": result.warn_count,
        },
        "applied_unit_remaps": [
            {"from": src, "to": dst} for src, dst in result.applied_unit_remaps
        ],
        "unit_offset_suggestions": [
            {
                "captured_unit": s.captured_unit,
                "suggested_unit": s.suggested_unit,
                "matched_ports": s.matched_ports,
                "expected_ports_on_suggested": s.expected_ports_on_suggested,
            }
            for s in result.unit_offset_suggestions
        ],
        "swap_plan": [
            {
                "endpoint_a": step.endpoint_a,
                "endpoint_b": step.endpoint_b,
                "serial_a": step.serial_a,
                "serial_b": step.serial_b,
                "leave_endpoints": list(step.leave_endpoints),
                "remaining_route_issues": step.remaining_route_issues,
            }
            for step in result.swap_plan
        ],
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
        "--bom",
        default=None,
        type=Path,
        help="Optional JSON BOM length-bucket PN alias catalog.",
    )
    audit_parser.add_argument(
        "--limit-unit",
        action="append",
        default=None,
        dest="limit_units",
        help=(
            "Restrict audit scope to links touching this unit "
            "(repeatable; marks INCOMPLETE_SCOPE)."
        ),
    )
    audit_parser.add_argument(
        "--align-unit-offsets",
        action="store_true",
        default=False,
        help="Automatically remap uniquely matched +/-1U rack-unit label offsets before auditing.",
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
            bom = None
            limit_units = None
            align_unit_offsets = False
        else:
            cutsheet_path = args.cutsheet
            captures_dir = args.captures
            bom = load_bom(args.bom) if args.bom is not None else None
            limit_units = args.limit_units
            align_unit_offsets = bool(args.align_unit_offsets)

        cutsheet = load_cutsheet(cutsheet_path)
        captures = load_captures_dir(captures_dir)
        result = audit_rack(
            cutsheet,
            captures,
            bom=bom,
            limit_units=limit_units,
            align_unit_offsets=align_unit_offsets,
        )
    except (CutsheetError, CaptureError, BomError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    print(render_result(result, args.format))
    return result.exit_code
