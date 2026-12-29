"""Core rack cable audit engine comparing cutsheets against console captures."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from rack_cable_audit.console import UnitCapture, is_bad_serial
from rack_cable_audit.cutsheet import Cutsheet

LENGTH_TOLERANCE_M = 0.05
_FLOAT_EPSILON = 1e-9

_SEVERITY_ORDER: dict[str, int] = {
    "BLOCKED": 0,
    "FAIL": 1,
    "WARN": 2,
}


@dataclass(frozen=True)
class AuditFinding:
    """Single deterministic finding produced by :func:`audit_rack`."""

    severity: str
    code: str
    cable_id: str
    endpoint: str
    detail: str


@dataclass(frozen=True)
class AuditResult:
    """Complete result of auditing a rack cutsheet against console captures."""

    findings: tuple[AuditFinding, ...]
    links_expected: int
    units_expected: int
    units_captured: int

    @property
    def blocked_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "BLOCKED")

    @property
    def fail_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "FAIL")

    @property
    def warn_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "WARN")

    @property
    def exit_code(self) -> int:
        if self.blocked_count > 0:
            return 2
        if self.fail_count > 0 or self.warn_count > 0:
            return 1
        return 0

    @property
    def status(self) -> str:
        if self.blocked_count > 0:
            return "BLOCKED"
        if self.fail_count > 0 or self.warn_count > 0:
            return "FAILED"
        return "CLEAN"


def _fmt_ep(ep: tuple[str, str]) -> str:
    return f"{ep[0]}:{ep[1]}"


def _fmt_len(length_m: float | None, raw: str = "") -> str:
    if length_m is not None:
        return f"{length_m:g}m"
    if raw:
        return raw
    return "missing"


def audit_rack(cutsheet: Cutsheet, captures: dict[str, UnitCapture]) -> AuditResult:
    """Compare a validated :class:`Cutsheet` against parsed :class:`UnitCapture` dumps."""
    findings: list[AuditFinding] = []
    expected_units = set(cutsheet.expected_units())
    blocked_units: set[str] = set()

    for unit in sorted(captures):
        capture = captures[unit]
        if capture.onie_mode:
            blocked_units.add(unit)
            findings.append(
                AuditFinding(
                    severity="BLOCKED",
                    code="SWITCH_IN_ONIE_MODE",
                    cable_id="-",
                    endpoint=unit,
                    detail=(
                        f"unit is in ONIE installer mode ({capture.onie_reason}); "
                        "skipping per-port checks until NOS is installed"
                    ),
                )
            )

    for unit in sorted(expected_units - set(captures)):
        blocked_units.add(unit)
        findings.append(
            AuditFinding(
                severity="BLOCKED",
                code="MISSING_UNIT_CAPTURE",
                cable_id="-",
                endpoint=unit,
                detail="no console capture file found for unit referenced in cutsheet",
            )
        )

    # Index valid (non-bogus) serial numbers across all captured non-ONIE ports
    # so DAC/AOC assemblies sharing a real serial catch crossed cables even without LLDP.
    serial_to_endpoints: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for unit in sorted(captures):
        capture = captures[unit]
        if capture.onie_mode:
            continue
        for port in sorted(capture.ports):
            rec = capture.ports[port]
            if rec.present and not is_bad_serial(rec.serial_number):
                serial_key = rec.serial_number.strip().upper()
                serial_to_endpoints[serial_key].append((unit, port))

    endpoint_index = cutsheet.endpoint_index()

    for link in cutsheet.links:
        for endpoint, expected_peer in ((link.end_a, link.end_b), (link.end_b, link.end_a)):
            unit, port = endpoint
            if unit in blocked_units:
                continue

            capture = captures[unit]
            rec = capture.ports.get(port)
            if rec is None or not rec.present:
                findings.append(
                    AuditFinding(
                        severity="FAIL",
                        code="MISSING_CABLE",
                        cable_id=link.cable_id,
                        endpoint=_fmt_ep(endpoint),
                        detail=(
                            f"port unpopulated; expected {link.expected_pn} "
                            f"({link.expected_length_m:g}m) to {_fmt_ep(expected_peer)}"
                        ),
                    )
                )
                continue

            if is_bad_serial(rec.serial_number):
                raw_sn = rec.serial_number.strip() or "<empty>"
                findings.append(
                    AuditFinding(
                        severity="FAIL",
                        code="BAD_EEPROM_SERIAL",
                        cable_id=link.cable_id,
                        endpoint=_fmt_ep(endpoint),
                        detail=f"transceiver reported bogus EEPROM serial {raw_sn!r}",
                    )
                )

            pn_mismatch = rec.part_number.strip().upper() != link.expected_pn.strip().upper()
            len_mismatch = (
                rec.length_m is None
                or abs(rec.length_m - link.expected_length_m)
                > LENGTH_TOLERANCE_M + _FLOAT_EPSILON
            )
            if pn_mismatch or len_mismatch:
                mismatch_parts: list[str] = []
                if pn_mismatch:
                    obs_pn = rec.part_number.strip() or "<empty>"
                    mismatch_parts.append(f"PN expected {link.expected_pn}, observed {obs_pn}")
                if len_mismatch:
                    mismatch_parts.append(
                        f"length expected {link.expected_length_m:g}m, "
                        f"observed {_fmt_len(rec.length_m, rec.length_raw)}"
                    )
                findings.append(
                    AuditFinding(
                        severity="FAIL",
                        code="WRONG_PART_OR_LENGTH",
                        cable_id=link.cable_id,
                        endpoint=_fmt_ep(endpoint),
                        detail="; ".join(mismatch_parts),
                    )
                )

            swap_reasons: list[str] = []
            observed_peers: list[tuple[str, str]] = []

            nbr = capture.neighbors.get(port)
            if nbr is not None:
                obs_peer = (nbr.remote_unit, nbr.remote_port)
                if obs_peer != expected_peer:
                    observed_peers.append(obs_peer)
                    swap_reasons.append(f"neighbor={_fmt_ep(obs_peer)}")

            if not is_bad_serial(rec.serial_number):
                serial_key = rec.serial_number.strip().upper()
                peers_with_serial = [
                    ep for ep in serial_to_endpoints[serial_key] if ep != endpoint
                ]
                mismatched_serial_peers = [
                    ep for ep in peers_with_serial if ep != expected_peer
                ]
                if mismatched_serial_peers:
                    peer_str = ", ".join(_fmt_ep(ep) for ep in mismatched_serial_peers)
                    for ep in mismatched_serial_peers:
                        if ep not in observed_peers:
                            observed_peers.append(ep)
                    swap_reasons.append(
                        f"shared-serial {rec.serial_number.strip()} on {peer_str}"
                    )

            if swap_reasons:
                findings.append(
                    AuditFinding(
                        severity="FAIL",
                        code="SWAPPED_ENDPOINT",
                        cable_id=link.cable_id,
                        endpoint=_fmt_ep(endpoint),
                        detail=(
                            f"expected peer {_fmt_ep(expected_peer)}, "
                            f"observed {', '.join(_fmt_ep(ep) for ep in observed_peers)} "
                            f"({'; '.join(swap_reasons)})"
                        ),
                    )
                )

    for unit in sorted(captures):
        capture = captures[unit]
        if capture.onie_mode:
            continue
        for port in sorted(capture.ports):
            rec = capture.ports[port]
            if not rec.present:
                continue
            if (unit, port) not in endpoint_index:
                pn_part = rec.part_number.strip() or "<unknown PN>"
                sn_part = rec.serial_number.strip() or "<no serial>"
                findings.append(
                    AuditFinding(
                        severity="WARN",
                        code="UNEXPECTED_EXTRA_CABLE",
                        cable_id="-",
                        endpoint=_fmt_ep((unit, port)),
                        detail=(
                            f"populated port absent from cutsheet "
                            f"(PN={pn_part}, SN={sn_part}, "
                            f"length={_fmt_len(rec.length_m, rec.length_raw)})"
                        ),
                    )
                )

    findings.sort(
        key=lambda f: (
            _SEVERITY_ORDER.get(f.severity, 99),
            f.code,
            f.endpoint,
            f.cable_id,
            f.detail,
        )
    )

    return AuditResult(
        findings=tuple(findings),
        links_expected=len(cutsheet.links),
        units_expected=len(expected_units),
        units_captured=len(captures),
    )
