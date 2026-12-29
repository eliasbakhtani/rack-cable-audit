"""Parser for switch and host transceiver EEPROM and neighbor console captures."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from rack_cable_audit.cutsheet import (
    CutsheetError,
    normalize_port,
    normalize_unit,
    parse_length_m,
)

MAX_CAPTURE_BYTES = 10 * 1024 * 1024

BAD_SERIALS: frozenset[str] = frozenset(
    {
        "",
        "N/A",
        "NA",
        "NONE",
        "NULL",
        "UNKNOWN",
        "NOTPRESENT",
        "NOT-PRESENT",
        "NOT_PRESENT",
        "ABSENT",
        "NO",
        "NO-CABLE",
        "NO_CABLE",
        "UNAVAILABLE",
    }
)

_ONIE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("ONIE:/ #", re.compile(r"ONIE:\s*[/~]?\s*#")),
    ("ONIE started in NOS install mode", re.compile(r"ONIE started in NOS install mode", re.I)),
    ("Installer Mode Enabled", re.compile(r"Installer Mode Enabled", re.I)),
    ("/var/log/onie.log", re.compile(r"/var/log/onie\.log", re.I)),
)

_BUSY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("port already in use", re.compile(r"port\s+(?:is\s+)?already\s+in\s+use", re.I)),
    ("line is busy", re.compile(r"line\s+(?:is\s+)?busy", re.I)),
    ("console busy", re.compile(r"console\s+(?:is\s+)?busy", re.I)),
    ("session held by", re.compile(r"session\s+held\s+by", re.I)),
    ("resource busy", re.compile(r"(?:device\s+or\s+)?resource\s+busy", re.I)),
)

_UNREACHABLE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("no route to host", re.compile(r"no\s+route\s+to\s+host", re.I)),
    ("connection timed out", re.compile(r"connection\s+timed\s+out", re.I)),
    ("connection refused", re.compile(r"connection\s+refused", re.I)),
    ("network is unreachable", re.compile(r"network\s+is\s+unreachable", re.I)),
)

_BAUD_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("baud mismatch", re.compile(r"\bbaud(?:\s+rate)?\s+mismatch\b", re.I)),
    ("wrong baud rate", re.compile(r"\bwrong\s+baud(?:\s+rate)?\b", re.I)),
    (
        "9600/115200 baud mismatch",
        re.compile(r"\b(?:9600\b[^\n]*\b115200|115200\b[^\n]*\b9600)\b", re.I),
    ),
)

_TRUNCATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\[TRUNCATED\]", re.I),
    re.compile(r"\bCOMMAND\s+TIMED\s+OUT\b", re.I),
    re.compile(r"connection\s+closed\s+by\s+foreign\s+host", re.I),
)

_UNIT_HEADER_RE = re.compile(r"^#?\s*unit\s*:\s*(\S+)", re.I)
_SECTION_HEADER_RE = re.compile(r"^#\s*section\s*:\s*(\S+)", re.I)
_PORT_BLOCK_RE = re.compile(r"^Port\s+([A-Za-z0-9/._-]+)\s*:\s*$", re.I)
_PORT_KV_RE = re.compile(r"^(?:Port|Interface)\s*:\s*([A-Za-z0-9/._-]+)\s*$", re.I)
_IFACE_BLOCK_RE = re.compile(r"^Interface\s+([A-Za-z0-9/._-]+)\s*:\s*$", re.I)
_LLDP_HEADER_RE = re.compile(r"^Local\s*Port\s+Remote\s*Device\s+Remote\s*Port\b", re.I)
_SEPARATOR_RE = re.compile(r"^[-=_\s]+$")

_ABSENT_STATES: frozenset[str] = frozenset(
    {"ABSENT", "EMPTY", "FALSE", "NO", "NOT PRESENT", "NOT_PRESENT", "NOT-PRESENT", "UNPLUGGED"}
)


class CaptureError(ValueError):
    """Raised when a capture file or directory cannot be read or parsed."""


def is_bad_serial(serial: str | None) -> bool:
    """Return True if a transceiver serial string is missing or a known bogus placeholder."""
    if serial is None:
        return True
    return serial.strip().upper() in BAD_SERIALS


@dataclass(frozen=True)
class PortRecord:
    """Parsed transceiver EEPROM state for one port on a unit."""

    port: str
    present: bool = True
    vendor: str = ""
    part_number: str = ""
    serial_number: str = ""
    length_m: float | None = None
    length_raw: str = ""
    medium_type: str = ""


@dataclass(frozen=True)
class NeighborEntry:
    """Parsed LLDP or IB neighbor observation for one local port."""

    local_port: str
    remote_unit: str
    remote_port: str


@dataclass(frozen=True)
class UnitCapture:
    """Parsed console capture for a single switch or host unit."""

    unit: str
    source_path: Path | None
    onie_mode: bool
    onie_reason: str | None
    ports: dict[str, PortRecord]
    neighbors: dict[str, NeighborEntry]
    collection_issue: str | None = None
    collection_detail: str | None = None
    incomplete_ports: tuple[str, ...] = ()


def _match_first_pattern(
    text: str, patterns: tuple[tuple[str, re.Pattern[str]], ...]
) -> str | None:
    for label, pattern in patterns:
        if pattern.search(text):
            return label
    return None


def _detect_onie(text: str) -> str | None:
    return _match_first_pattern(text, _ONIE_PATTERNS)


def _detect_busy(text: str) -> str | None:
    return _match_first_pattern(text, _BUSY_PATTERNS)


def _detect_unreachable(text: str) -> str | None:
    return _match_first_pattern(text, _UNREACHABLE_PATTERNS)


def _is_framing_garbage_char(ch: str) -> bool:
    code = ord(ch)
    if ch == "\ufffd":
        return True
    if code < 32 and ch not in ("\t", "\n", "\r"):
        return True
    return code == 127 or 0x80 <= code <= 0x9F


def _has_valid_port_header(lines: list[str]) -> bool:
    for line in lines:
        stripped = line.strip()
        for regex in (_PORT_BLOCK_RE, _PORT_KV_RE, _IFACE_BLOCK_RE):
            match = regex.match(stripped)
            if match:
                try:
                    normalize_port(match.group(1))
                    return True
                except CutsheetError:
                    continue
    return False


def _detect_baud_mismatch(text: str) -> str | None:
    banner = _match_first_pattern(text, _BAUD_PATTERNS)
    if banner is not None:
        return banner

    body_lines: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.rstrip("\r\n")
        if not line or not line.strip(" \t"):
            continue
        leading = line.lstrip(" \t")
        if leading.startswith("#") or _UNIT_HEADER_RE.match(leading):
            continue
        body_lines.append(line)

    if len(body_lines) < 3 or _has_valid_port_header(body_lines):
        return None

    total_chars = sum(len(line) for line in body_lines)
    if total_chars == 0:
        return None
    garbage_chars = sum(
        1 for line in body_lines for ch in line if _is_framing_garbage_char(ch)
    )
    if garbage_chars * 4 >= total_chars:
        pct = (garbage_chars * 100) // total_chars
        return f"framing garbage ({garbage_chars}/{total_chars} chars, {pct}% unreadable)"
    return None


def _is_truncation_marker(stripped: str) -> bool:
    return any(pattern.search(stripped) for pattern in _TRUNCATION_PATTERNS)


def _extract_unit_from_filename(path: Path) -> str:
    stem = path.stem.strip()
    if not stem:
        raise CaptureError(f"Cannot infer unit identity from empty filename: {path}")
    prefix = stem.split("_", 1)[0]
    try:
        return normalize_unit(prefix)
    except CutsheetError as exc:
        raise CaptureError(f"Cannot infer valid unit identity from {path.name}: {exc}") from exc


def _extract_unit(text: str, source_path: Path | None) -> str:
    for line in text.splitlines():
        match = _UNIT_HEADER_RE.match(line.strip())
        if match:
            try:
                return normalize_unit(match.group(1))
            except CutsheetError as exc:
                raise CaptureError(f"Invalid unit header {match.group(1)!r}: {exc}") from exc
    if source_path is not None:
        return _extract_unit_from_filename(source_path)
    raise CaptureError("Capture text has no 'Unit:' header and no source filename")


def _match_port_header(stripped: str) -> str | None:
    for regex in (_PORT_BLOCK_RE, _PORT_KV_RE, _IFACE_BLOCK_RE):
        match = regex.match(stripped)
        if match:
            try:
                return normalize_port(match.group(1))
            except CutsheetError as exc:
                raise CaptureError(f"Invalid port header {stripped!r}: {exc}") from exc
    return None


def _flush_port(
    ports: dict[str, PortRecord],
    incomplete_ports: set[str],
    port_name: str | None,
    fields: dict[str, str],
) -> None:
    if port_name is None:
        return
    if not fields:
        incomplete_ports.add(port_name)
        return

    present = True
    for state_key in ("present", "state", "status"):
        if state_key in fields and fields[state_key].strip().upper() in _ABSENT_STATES:
            present = False

    length_raw = fields.get("length", "")
    length_m: float | None = None
    if length_raw and length_raw.strip().upper() not in BAD_SERIALS:
        try:
            length_m = parse_length_m(length_raw)
        except CutsheetError:
            length_m = None

    ports[port_name] = PortRecord(
        port=port_name,
        present=present,
        vendor=fields.get("vendor", ""),
        part_number=fields.get("part_number", ""),
        serial_number=fields.get("serial_number", ""),
        length_m=length_m,
        length_raw=length_raw,
        medium_type=fields.get("medium_type", ""),
    )


def parse_capture_text(text: str, source_path: Path | None = None) -> UnitCapture:
    """Parse console capture text into a :class:`UnitCapture`."""
    unit = _extract_unit(text, source_path)

    onie_reason = _detect_onie(text)
    if onie_reason is not None:
        return UnitCapture(
            unit=unit,
            source_path=source_path,
            onie_mode=True,
            onie_reason=onie_reason,
            ports={},
            neighbors={},
            collection_issue="SWITCH_IN_ONIE_MODE",
            collection_detail=onie_reason,
        )

    busy_reason = _detect_busy(text)
    if busy_reason is not None:
        return UnitCapture(
            unit=unit,
            source_path=source_path,
            onie_mode=False,
            onie_reason=None,
            ports={},
            neighbors={},
            collection_issue="CONSOLE_PORT_BUSY",
            collection_detail=busy_reason,
        )

    unreachable_reason = _detect_unreachable(text)
    if unreachable_reason is not None:
        return UnitCapture(
            unit=unit,
            source_path=source_path,
            onie_mode=False,
            onie_reason=None,
            ports={},
            neighbors={},
            collection_issue="CONSOLE_UNREACHABLE",
            collection_detail=unreachable_reason,
        )

    baud_reason = _detect_baud_mismatch(text)
    if baud_reason is not None:
        return UnitCapture(
            unit=unit,
            source_path=source_path,
            onie_mode=False,
            onie_reason=None,
            ports={},
            neighbors={},
            collection_issue="CONSOLE_BAUD_MISMATCH",
            collection_detail=baud_reason,
        )

    ports: dict[str, PortRecord] = {}
    neighbors: dict[str, NeighborEntry] = {}
    incomplete_ports: set[str] = set()

    section = "transceivers"
    current_port: str | None = None
    current_fields: dict[str, str] = {}

    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue

        if _is_truncation_marker(stripped):
            _flush_port(ports, incomplete_ports, current_port, current_fields)
            current_port = None
            current_fields = {}
            continue

        sec_match = _SECTION_HEADER_RE.match(stripped)
        if sec_match:
            _flush_port(ports, incomplete_ports, current_port, current_fields)
            current_port = None
            current_fields = {}
            sec_name = sec_match.group(1).lower()
            section = "lldp" if sec_name in ("lldp", "ib", "neighbors", "neighbor") else sec_name
            continue

        if stripped.startswith("#"):
            continue

        if _LLDP_HEADER_RE.match(stripped):
            _flush_port(ports, incomplete_ports, current_port, current_fields)
            current_port = None
            current_fields = {}
            section = "lldp"
            continue

        if section == "lldp":
            if _SEPARATOR_RE.match(stripped):
                continue
            cols = stripped.split()
            if len(cols) < 3:
                continue
            try:
                local_port = normalize_port(cols[0])
                remote_unit = normalize_unit(cols[1])
                remote_port = normalize_port(cols[2])
            except CutsheetError:
                continue
            neighbors[local_port] = NeighborEntry(
                local_port=local_port,
                remote_unit=remote_unit,
                remote_port=remote_port,
            )
            continue

        if _UNIT_HEADER_RE.match(stripped):
            continue

        port_header = _match_port_header(stripped)
        if port_header is not None:
            _flush_port(ports, incomplete_ports, current_port, current_fields)
            current_port = port_header
            current_fields = {}
            continue

        if current_port is not None and ":" in stripped:
            raw_key, raw_val = stripped.split(":", 1)
            key = raw_key.strip().lower()
            val = raw_val.strip()
            if key in ("vendor", "vendor name"):
                current_fields["vendor"] = val
            elif key in ("part number", "vendor pn", "pn"):
                current_fields["part_number"] = val
            elif key in ("serial number", "vendor sn", "sn"):
                current_fields["serial_number"] = val
            elif key in ("length", "cable length"):
                current_fields["length"] = val
            elif key in ("medium type", "media", "medium", "connector"):
                current_fields["medium_type"] = val
            elif key in ("present", "state", "status"):
                current_fields[key] = val

    _flush_port(ports, incomplete_ports, current_port, current_fields)

    return UnitCapture(
        unit=unit,
        source_path=source_path,
        onie_mode=False,
        onie_reason=None,
        ports=ports,
        neighbors=neighbors,
        collection_issue=None,
        collection_detail=None,
        incomplete_ports=tuple(sorted(incomplete_ports)),
    )


def parse_capture_file(path: Path | str) -> UnitCapture:
    """Read and parse a single console capture file with size and UTF-8 guards."""
    capture_path = Path(path)
    if not capture_path.is_file():
        raise CaptureError(f"Capture file not found: {capture_path}")
    size = capture_path.stat().st_size
    if size > MAX_CAPTURE_BYTES:
        raise CaptureError(
            f"Capture file exceeds {MAX_CAPTURE_BYTES} byte safety limit: {capture_path}"
        )
    try:
        raw_bytes = capture_path.read_bytes()
    except OSError as exc:
        raise CaptureError(f"Failed to read capture file {capture_path}: {exc}") from exc
    if len(raw_bytes) > MAX_CAPTURE_BYTES:
        raise CaptureError(
            f"Capture file exceeds {MAX_CAPTURE_BYTES} byte safety limit: {capture_path}"
        )
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CaptureError(f"Capture file is not valid UTF-8: {capture_path}") from exc
    return parse_capture_text(text, source_path=capture_path)


def load_captures_dir(captures_dir: Path | str) -> dict[str, UnitCapture]:
    """Load all ``.txt`` and ``.log`` capture files from a directory."""
    directory = Path(captures_dir)
    if not directory.is_dir():
        raise CaptureError(f"Captures directory not found: {directory}")

    captures: dict[str, UnitCapture] = {}
    files = sorted(
        p
        for p in directory.iterdir()
        if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in (".txt", ".log")
    )
    for path in files:
        capture = parse_capture_file(path)
        if capture.unit in captures:
            prev = captures[capture.unit].source_path
            raise CaptureError(
                f"Duplicate capture for unit {capture.unit}: {prev} and {capture.source_path}"
            )
        captures[capture.unit] = capture
    return captures
