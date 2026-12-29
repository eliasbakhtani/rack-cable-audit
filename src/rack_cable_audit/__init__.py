"""Offline rack cable cutsheet auditor."""

from rack_cable_audit.auditor import AuditFinding, AuditResult, audit_rack
from rack_cable_audit.console import (
    BAD_SERIALS,
    CaptureError,
    NeighborEntry,
    PortRecord,
    UnitCapture,
    is_bad_serial,
    load_captures_dir,
    parse_capture_file,
    parse_capture_text,
)
from rack_cable_audit.cutsheet import (
    CableLink,
    Cutsheet,
    CutsheetError,
    load_cutsheet,
    normalize_endpoint,
    normalize_port,
    normalize_unit,
    parse_length_m,
)

__version__ = "0.1.0"

__all__ = [
    "AuditFinding",
    "AuditResult",
    "BAD_SERIALS",
    "CableLink",
    "CaptureError",
    "Cutsheet",
    "CutsheetError",
    "NeighborEntry",
    "PortRecord",
    "UnitCapture",
    "__version__",
    "audit_rack",
    "is_bad_serial",
    "load_captures_dir",
    "load_cutsheet",
    "normalize_endpoint",
    "normalize_port",
    "normalize_unit",
    "parse_capture_file",
    "parse_capture_text",
    "parse_length_m",
]
