"""Core rack cable audit engine comparing cutsheets against console captures."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from rack_cable_audit.bom import BomCatalog, normalize_pn, pn_matches_candidate, resolve_expected_pn
from rack_cable_audit.console import UnitCapture, is_bad_serial
from rack_cable_audit.cutsheet import Cutsheet, normalize_unit
from rack_cable_audit.solver import (
    SwapStep,
    UnitOffsetSuggestion,
    apply_unit_alignment,
    compute_swap_plan,
    detect_unit_label_offsets,
)

LENGTH_TOLERANCE_M = 0.05
_FLOAT_EPSILON = 1e-9

_SEVERITY_ORDER: dict[str, int] = {
    "BLOCKED": 0,
    "FAIL": 1,
    "WARN": 2,
}

_COLLECTION_BLOCKER_CODES: frozenset[str] = frozenset(
    {
        "SWITCH_IN_ONIE_MODE",
        "CONSOLE_PORT_BUSY",
        "CONSOLE_BAUD_MISMATCH",
        "CONSOLE_UNREACHABLE",
        "MISSING_UNIT_CAPTURE",
        "INCOMPLETE_PORT_CAPTURE",
    }
)

_BLOCKED_VERDICTS: frozenset[str] = frozenset(
    {
        "COMPARISON_FAULT",
        "INCOMPLETE_SCOPE",
        "INCOMPLETE_COLLECTION",
        "LOW_CONFIDENCE_TOPOLOGY_MISMATCH",
    }
)

_FAILED_VERDICTS: frozenset[str] = frozenset(
    {
        "FAIL_HIGH_CONFIDENCE",
        "PN_UNVERIFIED",
    }
)


@dataclass(frozen=True)
class AuditFinding:
    """Single deterministic finding produced by :func:`audit_rack`."""

    severity: str
    code: str
    cable_id: str
    endpoint: str
    detail: str


@dataclass(frozen=True)
class VerdictAssessment:
    """Final audit verdict, confidence tier, move-plan permission, and headline."""

    verdict: str
    confidence: str
    exact_moves_allowed: bool
    headline: str


@dataclass(frozen=True)
class AuditResult:
    """Complete result of auditing a rack cutsheet against console captures."""

    findings: tuple[AuditFinding, ...]
    links_expected: int
    units_expected: int
    units_captured: int
    verdict: str = "PASS"
    confidence: str = "high"
    exact_moves_allowed: bool = False
    headline: str = ""
    swap_plan: tuple[SwapStep, ...] = ()
    unit_offset_suggestions: tuple[UnitOffsetSuggestion, ...] = ()
    applied_unit_remaps: tuple[tuple[str, str], ...] = ()
    scoped_out_links: int = 0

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
        if self.verdict in _BLOCKED_VERDICTS:
            return 2
        if self.verdict in _FAILED_VERDICTS:
            return 1
        if self.blocked_count > 0:
            return 2
        if self.fail_count > 0 or self.warn_count > 0:
            return 1
        return 0

    @property
    def status(self) -> str:
        code = self.exit_code
        if code == 2:
            return "BLOCKED"
        if code == 1:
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


def assess_verdict(
    findings: Sequence[AuditFinding],
    *,
    links_evaluated: int,
    swapped_links: int,
    uncollected_units: set[str],
    incomplete_port_count: int,
    scoped_out_links: int = 0,
) -> VerdictAssessment:
    """Apply the deterministic verdict precedence state machine."""
    has_comparison_fault = any(f.code == "COMPARISON_FAULT" for f in findings)
    if has_comparison_fault:
        return VerdictAssessment(
            verdict="COMPARISON_FAULT",
            confidence="low",
            exact_moves_allowed=False,
            headline=(
                "Comparison fault detected (valid serial observed on >2 endpoints); "
                "point-to-point verification and swap planning are suppressed."
            ),
        )

    if scoped_out_links > 0 or any(f.code == "INCOMPLETE_SCOPE" for f in findings):
        return VerdictAssessment(
            verdict="INCOMPLETE_SCOPE",
            confidence="low",
            exact_moves_allowed=False,
            headline=(
                f"Partial rack scope ({scoped_out_links} link(s) excluded by unit filter); "
                "full-rack certification and swap planning are suppressed."
            ),
        )

    is_storm = (swapped_links >= 12) or (
        links_evaluated >= 6 and swapped_links * 2 >= links_evaluated
    )
    has_collection_blockers = (
        bool(uncollected_units)
        or incomplete_port_count > 0
        or any(f.code in _COLLECTION_BLOCKER_CODES for f in findings)
    )

    if has_collection_blockers:
        blocker_parts: list[str] = []
        if uncollected_units:
            blocker_parts.append(f"{len(uncollected_units)} blocked unit(s)")
        if incomplete_port_count > 0:
            blocker_parts.append(f"{incomplete_port_count} truncated port(s)")
        blocker_summary = ", ".join(blocker_parts) or "collection blockers present"
        if is_storm:
            headline = (
                f"Incomplete collection ({blocker_summary}); WARNING: rack-wide swap storm "
                f"also detected ({swapped_links}/{links_evaluated} evaluated links swapped) "
                "-- exact swap plan suppressed."
            )
        else:
            headline = (
                f"Incomplete collection ({blocker_summary}); resolve console/capture "
                "blockers before certifying rack."
            )
        return VerdictAssessment(
            verdict="INCOMPLETE_COLLECTION",
            confidence="low",
            exact_moves_allowed=False,
            headline=headline,
        )

    if is_storm:
        return VerdictAssessment(
            verdict="LOW_CONFIDENCE_TOPOLOGY_MISMATCH",
            confidence="low",
            exact_moves_allowed=False,
            headline=(
                f"Rack-wide swap storm on complete capture ({swapped_links}/{links_evaluated} "
                "evaluated links swapped); likely systematic cutsheet or switch-numbering "
                "mismatch -- exact swap plan suppressed."
            ),
        )

    fail_count = sum(1 for f in findings if f.severity == "FAIL")
    blocked_count = sum(1 for f in findings if f.severity == "BLOCKED")
    warn_count = sum(1 for f in findings if f.severity == "WARN")
    has_pn_unverified = any(f.code == "PN_UNVERIFIED" for f in findings)

    if fail_count == 0 and blocked_count == 0 and has_pn_unverified:
        return VerdictAssessment(
            verdict="PN_UNVERIFIED",
            confidence="medium",
            exact_moves_allowed=False,
            headline=(
                "Cable routing and lengths verified, but one or more part numbers could not "
                "be confirmed against the BOM alias catalog."
            ),
        )

    has_actionable_warn = any(
        f.code in ("UNEXPECTED_EXTRA_CABLE", "UNIT_LABEL_OFFSET_SUSPECT") for f in findings
    )
    if fail_count > 0 or has_actionable_warn:
        return VerdictAssessment(
            verdict="FAIL_HIGH_CONFIDENCE",
            confidence="high",
            exact_moves_allowed=True,
            headline=(
                f"Complete rack capture with {fail_count} failure(s) and {warn_count} "
                "warning(s); discrepancies are actionable."
            ),
        )

    return VerdictAssessment(
        verdict="PASS",
        confidence="high",
        exact_moves_allowed=False,
        headline="All expected links verified clean across complete rack capture.",
    )


def _console_issue_finding(unit: str, capture: UnitCapture) -> AuditFinding | None:
    issue = capture.collection_issue or ("SWITCH_IN_ONIE_MODE" if capture.onie_mode else None)
    if issue is None:
        return None
    detail_reason = capture.collection_detail or capture.onie_reason or "unknown"
    if issue == "SWITCH_IN_ONIE_MODE":
        detail = (
            f"unit is in ONIE installer mode ({detail_reason}); "
            "skipping per-port checks until NOS is installed"
        )
    elif issue == "CONSOLE_PORT_BUSY":
        detail = (
            f"console port busy ({detail_reason}); "
            "skipping per-port checks until session is free"
        )
    elif issue == "CONSOLE_BAUD_MISMATCH":
        detail = (
            f"console baud mismatch ({detail_reason}); "
            "skipping per-port checks until serial settings match"
        )
    elif issue == "CONSOLE_UNREACHABLE":
        detail = (
            f"console unreachable ({detail_reason}); "
            "skipping per-port checks until unit console responds"
        )
    else:
        detail = f"collection blocked ({detail_reason}); skipping per-port checks"
    return AuditFinding(
        severity="BLOCKED",
        code=issue,
        cable_id="-",
        endpoint=unit,
        detail=detail,
    )


def audit_rack(
    cutsheet: Cutsheet,
    captures: dict[str, UnitCapture],
    *,
    bom: BomCatalog | None = None,
    limit_units: Iterable[str] | None = None,
    align_unit_offsets: bool = False,
) -> AuditResult:
    """Compare a validated :class:`Cutsheet` against parsed :class:`UnitCapture` dumps."""
    findings: list[AuditFinding] = []
    all_expected_units = set(cutsheet.expected_units())

    allowed_units: set[str] | None = None
    if limit_units is not None:
        normalized_limits = {normalize_unit(u) for u in limit_units}
        if normalized_limits:
            allowed_units = normalized_limits

    if allowed_units is not None:
        in_scope_links = tuple(
            link
            for link in cutsheet.links
            if link.end_a[0] in allowed_units or link.end_b[0] in allowed_units
        )
        scoped_out_links = len(cutsheet.links) - len(in_scope_links)
        active_cutsheet = Cutsheet(links=in_scope_links)
        active_expected_units = set(active_cutsheet.expected_units())
        scoped_out_only_units = all_expected_units - active_expected_units - allowed_units
        active_captures = {
            u: cap for u, cap in captures.items() if u not in scoped_out_only_units
        }
        if scoped_out_links > 0:
            unit_list = ", ".join(sorted(allowed_units))
            findings.append(
                AuditFinding(
                    severity="BLOCKED",
                    code="INCOMPLETE_SCOPE",
                    cable_id="-",
                    endpoint="-",
                    detail=(
                        f"{scoped_out_links} of {len(cutsheet.links)} cutsheet links excluded "
                        f"by --limit-unit ({unit_list}); partial audit cannot certify rack"
                    ),
                )
            )
    else:
        scoped_out_links = 0
        active_cutsheet = cutsheet
        active_expected_units = set(all_expected_units)
        active_captures = dict(captures)

    applied_unit_remaps: tuple[tuple[str, str], ...] = ()
    if align_unit_offsets:
        active_captures, applied_unit_remaps = apply_unit_alignment(
            active_cutsheet, active_captures
        )

    offset_suggestions = detect_unit_label_offsets(active_cutsheet, active_captures)
    for suggestion in offset_suggestions:
        findings.append(
            AuditFinding(
                severity="WARN",
                code="UNIT_LABEL_OFFSET_SUSPECT",
                cable_id="-",
                endpoint=suggestion.captured_unit,
                detail=(
                    f"captured unit {suggestion.captured_unit} has 0 port overlap with "
                    f"cutsheet {suggestion.captured_unit} but matches "
                    f"{suggestion.matched_ports}/{suggestion.expected_ports_on_suggested} "
                    f"expected ports on uncaptured {suggestion.suggested_unit} "
                    "(re-run with --align-unit-offsets to remap)"
                ),
            )
        )

    blocked_units: set[str] = set()
    uncollected_units: set[str] = set()

    for unit in sorted(active_captures):
        capture = active_captures[unit]
        issue_finding = _console_issue_finding(unit, capture)
        if issue_finding is not None:
            blocked_units.add(unit)
            uncollected_units.add(unit)
            findings.append(issue_finding)

    for unit in sorted(active_expected_units - set(active_captures)):
        blocked_units.add(unit)
        uncollected_units.add(unit)
        findings.append(
            AuditFinding(
                severity="BLOCKED",
                code="MISSING_UNIT_CAPTURE",
                cable_id="-",
                endpoint=unit,
                detail="no console capture file found for unit referenced in cutsheet",
            )
        )

    endpoint_index = active_cutsheet.endpoint_index()
    incomplete_endpoints: set[tuple[str, str]] = set()
    for unit in sorted(active_captures):
        if unit in blocked_units:
            continue
        capture = active_captures[unit]
        for port in capture.incomplete_ports:
            ep = (unit, port)
            incomplete_endpoints.add(ep)
            cable_id = endpoint_index[ep][0].cable_id if ep in endpoint_index else "-"
            findings.append(
                AuditFinding(
                    severity="BLOCKED",
                    code="INCOMPLETE_PORT_CAPTURE",
                    cable_id=cable_id,
                    endpoint=_fmt_ep(ep),
                    detail=(
                        "port block truncated before any EEPROM fields were parsed; "
                        "skipping port check"
                    ),
                )
            )

    # Index valid (non-bogus) serial numbers across all captured non-blocked ports
    # so DAC/AOC assemblies sharing a real serial catch crossed cables even without LLDP.
    serial_to_endpoints: dict[str, list[tuple[str, str]]] = defaultdict(list)
    serial_display: dict[str, str] = {}
    for unit in sorted(active_captures):
        if unit in blocked_units:
            continue
        capture = active_captures[unit]
        for port in sorted(capture.ports):
            rec = capture.ports[port]
            if rec.present and not is_bad_serial(rec.serial_number):
                raw_sn = rec.serial_number.strip()
                serial_key = raw_sn.upper()
                serial_to_endpoints[serial_key].append((unit, port))
                serial_display.setdefault(serial_key, raw_sn)

    faulty_serials: set[str] = set()
    for serial_key in sorted(serial_to_endpoints):
        eps = serial_to_endpoints[serial_key]
        if len(eps) > 2:
            faulty_serials.add(serial_key)
            ep_list = ", ".join(_fmt_ep(ep) for ep in eps)
            findings.append(
                AuditFinding(
                    severity="BLOCKED",
                    code="COMPARISON_FAULT",
                    cable_id="-",
                    endpoint="-",
                    detail=(
                        f"valid serial {serial_display[serial_key]} observed on "
                        f"{len(eps)} endpoints ({ep_list}); point-to-point comparison "
                        "is invalid"
                    ),
                )
            )

    links_evaluated = 0
    swapped_link_ids: set[str] = set()

    for link in active_cutsheet.links:
        link_had_evaluated_end = False
        for endpoint, expected_peer in ((link.end_a, link.end_b), (link.end_b, link.end_a)):
            unit, port = endpoint
            if unit in blocked_units or endpoint in incomplete_endpoints:
                continue

            link_had_evaluated_end = True
            capture = active_captures[unit]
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

            len_mismatch = (
                rec.length_m is None
                or abs(rec.length_m - link.expected_length_m)
                > LENGTH_TOLERANCE_M + _FLOAT_EPSILON
            )
            pn_mismatch = False
            pn_unverified_detail: str | None = None

            if bom is None:
                pn_mismatch = (
                    rec.part_number.strip().upper() != link.expected_pn.strip().upper()
                )
            else:
                resolution = resolve_expected_pn(link, bom)
                obs_pn = rec.part_number.strip() or "<empty>"
                if resolution.status == "MATCHED" and resolution.candidate is not None:
                    candidate = resolution.candidate
                    if not pn_matches_candidate(rec.part_number, candidate):
                        if candidate.aliases_complete:
                            pn_mismatch = True
                        else:
                            pn_unverified_detail = (
                                f"observed PN {obs_pn} not in incomplete BOM alias list for "
                                f"{candidate.primary_pn} ({link.expected_length_m:g}m)"
                            )
                elif resolution.status == "AMBIGUOUS":
                    cand_pns = ", ".join(c.primary_pn for c in resolution.candidates)
                    pn_unverified_detail = (
                        f"ambiguous BOM bucket for {link.expected_length_m:g}m "
                        f"({len(resolution.candidates)} candidates: {cand_pns}); "
                        f"observed PN {obs_pn} left unverified"
                    )
                else:
                    pn_mismatch = (
                        normalize_pn(rec.part_number) != normalize_pn(link.expected_pn)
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

            if pn_unverified_detail is not None:
                findings.append(
                    AuditFinding(
                        severity="WARN",
                        code="PN_UNVERIFIED",
                        cable_id=link.cable_id,
                        endpoint=_fmt_ep(endpoint),
                        detail=pn_unverified_detail,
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
                if serial_key not in faulty_serials:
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
                swapped_link_ids.add(link.cable_id)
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

        if link_had_evaluated_end:
            links_evaluated += 1

    for unit in sorted(active_captures):
        if unit in blocked_units:
            continue
        capture = active_captures[unit]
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

    assessment = assess_verdict(
        findings,
        links_evaluated=links_evaluated,
        swapped_links=len(swapped_link_ids),
        uncollected_units=uncollected_units,
        incomplete_port_count=len(incomplete_endpoints),
        scoped_out_links=scoped_out_links,
    )

    swap_plan: tuple[SwapStep, ...] = ()
    if assessment.exact_moves_allowed:
        plan = compute_swap_plan(active_cutsheet, active_captures, blocked_units)
        swap_plan = plan.steps

    return AuditResult(
        findings=tuple(findings),
        links_expected=len(cutsheet.links),
        units_expected=len(all_expected_units),
        units_captured=len(captures),
        verdict=assessment.verdict,
        confidence=assessment.confidence,
        exact_moves_allowed=assessment.exact_moves_allowed,
        headline=assessment.headline,
        swap_plan=swap_plan,
        unit_offset_suggestions=offset_suggestions,
        applied_unit_remaps=applied_unit_remaps,
        scoped_out_links=scoped_out_links,
    )
