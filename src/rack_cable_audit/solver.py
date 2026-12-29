"""Minimal physical swap-fix solver and +/-1U unit-label alignment scorer."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from rack_cable_audit.console import NeighborEntry, UnitCapture, is_bad_serial
from rack_cable_audit.cutsheet import CableLink, Cutsheet

_NUMERIC_UNIT_RE = re.compile(r"^U(\d+)$")


@dataclass(frozen=True)
class SwapStep:
    """One physical endpoint swap step reducing observed cable route errors."""

    endpoint_a: str
    endpoint_b: str
    serial_a: str
    serial_b: str
    leave_endpoints: tuple[str, ...]
    remaining_route_issues: int


@dataclass(frozen=True)
class SwapPlan:
    """Minimal swap plan computed from shared-serial cable observations."""

    steps: tuple[SwapStep, ...]
    initial_route_errors: int
    remaining_route_errors: int


@dataclass(frozen=True)
class UnitOffsetSuggestion:
    """Diagnostic suggestion when a captured rack unit appears offset by +/- 1U."""

    captured_unit: str
    suggested_unit: str
    matched_ports: int
    expected_ports_on_suggested: int


def _fmt_ep(ep: tuple[str, str]) -> str:
    return f"{ep[0]}:{ep[1]}"


def count_route_errors(
    links: Iterable[CableLink],
    serial_map: dict[tuple[str, str], str],
) -> int:
    """Count links with mismatched endpoint serials plus wrong-route serial pairs."""
    link_list = list(links)
    expected_pairs = {frozenset((link.end_a, link.end_b)) for link in link_list}

    errors = 0
    for link in link_list:
        if (
            link.end_a in serial_map
            and link.end_b in serial_map
            and serial_map[link.end_a] != serial_map[link.end_b]
        ):
            errors += 1

    by_serial: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for ep, serial in serial_map.items():
        by_serial[serial].append(ep)

    for eps in by_serial.values():
        if len(eps) == 2:
            if frozenset(eps) not in expected_pairs:
                errors += 1
        elif len(eps) > 2:
            errors += 1

    return errors


def _route_error_endpoints(
    links: tuple[CableLink, ...],
    serial_map: dict[tuple[str, str], str],
) -> list[tuple[str, str]]:
    expected_pairs = {frozenset((link.end_a, link.end_b)) for link in links}
    involved: set[tuple[str, str]] = set()

    for link in links:
        if (
            link.end_a in serial_map
            and link.end_b in serial_map
            and serial_map[link.end_a] != serial_map[link.end_b]
        ):
            involved.add(link.end_a)
            involved.add(link.end_b)

    by_serial: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for ep, serial in serial_map.items():
        by_serial[serial].append(ep)

    for eps in by_serial.values():
        if (len(eps) == 2 and frozenset(eps) not in expected_pairs) or len(eps) > 2:
            involved.update(eps)

    return sorted(involved)


def _build_valid_serial_map(
    captures: dict[str, UnitCapture],
    blocked_units: set[str],
) -> tuple[dict[tuple[str, str], str], dict[str, str]]:
    """Build ``(unit, port) -> normalized_serial`` for valid 2-endpoint shared cables."""
    raw_by_serial: dict[str, list[tuple[str, str]]] = defaultdict(list)
    display_by_serial: dict[str, str] = {}

    for unit in sorted(captures):
        if unit in blocked_units:
            continue
        capture = captures[unit]
        if capture.onie_mode or capture.collection_issue is not None:
            continue
        for port in sorted(capture.ports):
            rec = capture.ports[port]
            if not rec.present or is_bad_serial(rec.serial_number):
                continue
            raw_sn = rec.serial_number.strip()
            serial_key = raw_sn.upper()
            raw_by_serial[serial_key].append((unit, port))
            display_by_serial.setdefault(serial_key, raw_sn)

    serial_map: dict[tuple[str, str], str] = {}
    for serial_key, endpoints in raw_by_serial.items():
        # Only shared-serial point-to-point cables (exactly 2 distinct endpoints)
        # participate in serial-based swap planning; 1-endpoint optical transceivers
        # and >2-endpoint comparison faults are excluded.
        if len(endpoints) != 2 or endpoints[0] == endpoints[1]:
            continue
        for ep in endpoints:
            serial_map[ep] = serial_key

    return serial_map, display_by_serial


def compute_swap_plan(
    cutsheet: Cutsheet,
    captures: dict[str, UnitCapture],
    blocked_units: set[str],
    max_steps: int = 6,
) -> SwapPlan:
    """Compute a minimal sequence of physical endpoint swaps to resolve route errors.

    Tie-breaks swaps by ``(remaining_errors, same_unit_penalty, ep_a, ep_b)`` so
    same-switch swaps always win over cross-rack re-pulls.
    """
    serial_map, display_by_serial = _build_valid_serial_map(captures, blocked_units)
    links = cutsheet.links

    initial_errors = count_route_errors(links, serial_map)
    current_errors = initial_errors
    steps: list[SwapStep] = []

    if initial_errors == 0 or max_steps <= 0:
        return SwapPlan(
            steps=(),
            initial_route_errors=initial_errors,
            remaining_route_errors=current_errors,
        )

    working = dict(serial_map)
    for _ in range(max_steps):
        if current_errors == 0:
            break
        candidates = _route_error_endpoints(links, working)
        if len(candidates) < 2:
            break

        best_key: tuple[int, int, tuple[str, str], tuple[str, str]] | None = None
        best_pair: tuple[tuple[str, str], tuple[str, str]] | None = None

        for i in range(len(candidates)):
            ep_a = candidates[i]
            sn_a = working[ep_a]
            for j in range(i + 1, len(candidates)):
                ep_b = candidates[j]
                sn_b = working[ep_b]
                if sn_a == sn_b:
                    continue

                working[ep_a], working[ep_b] = sn_b, sn_a
                trial_errors = count_route_errors(links, working)
                working[ep_a], working[ep_b] = sn_a, sn_b

                if trial_errors >= current_errors:
                    continue

                same_unit_penalty = 0 if ep_a[0] == ep_b[0] else 1
                rank = (trial_errors, same_unit_penalty, ep_a, ep_b)
                if best_key is None or rank < best_key:
                    best_key = rank
                    best_pair = (ep_a, ep_b)

        if best_pair is None or best_key is None:
            break

        ep_a, ep_b = best_pair
        sn_a = working[ep_a]
        sn_b = working[ep_b]
        leave_eps = sorted(
            _fmt_ep(ep)
            for ep, sn in working.items()
            if sn in (sn_a, sn_b) and ep not in (ep_a, ep_b)
        )

        working[ep_a], working[ep_b] = sn_b, sn_a
        current_errors = best_key[0]

        steps.append(
            SwapStep(
                endpoint_a=_fmt_ep(ep_a),
                endpoint_b=_fmt_ep(ep_b),
                serial_a=display_by_serial.get(sn_a, sn_a),
                serial_b=display_by_serial.get(sn_b, sn_b),
                leave_endpoints=tuple(leave_eps),
                remaining_route_issues=current_errors,
            )
        )

    return SwapPlan(
        steps=tuple(steps),
        initial_route_errors=initial_errors,
        remaining_route_errors=current_errors,
    )


def detect_unit_label_offsets(
    cutsheet: Cutsheet,
    captures: dict[str, UnitCapture],
) -> tuple[UnitOffsetSuggestion, ...]:
    """Detect captured numeric rack units ``Uxx`` likely shifted by +/- 1U."""
    expected_ports: dict[str, set[str]] = defaultdict(set)
    for link in cutsheet.links:
        expected_ports[link.end_a[0]].add(link.end_a[1])
        expected_ports[link.end_b[0]].add(link.end_b[1])

    suggestions: list[UnitOffsetSuggestion] = []
    for unit in sorted(captures):
        match = _NUMERIC_UNIT_RE.match(unit)
        if not match:
            continue
        capture = captures[unit]
        if capture.onie_mode or capture.collection_issue is not None:
            continue

        cap_ports = {port for port, rec in capture.ports.items() if rec.present}
        if len(cap_ports) < 2:
            continue
        if cap_ports & expected_ports.get(unit, set()):
            continue

        unit_num = int(match.group(1))
        scored: list[tuple[int, str, int]] = []
        for delta in (-1, 1):
            adj_num = unit_num + delta
            if adj_num <= 0:
                continue
            adj_unit = f"U{adj_num:02d}"
            if adj_unit in captures or adj_unit not in expected_ports:
                continue
            adj_expected = expected_ports[adj_unit]
            overlap = len(cap_ports & adj_expected)
            if overlap >= 2:
                scored.append((overlap, adj_unit, len(adj_expected)))

        if not scored:
            continue
        best_overlap = max(item[0] for item in scored)
        for overlap, adj_unit, expected_count in sorted(scored, key=lambda x: x[1]):
            if overlap == best_overlap:
                suggestions.append(
                    UnitOffsetSuggestion(
                        captured_unit=unit,
                        suggested_unit=adj_unit,
                        matched_ports=overlap,
                        expected_ports_on_suggested=expected_count,
                    )
                )

    return tuple(suggestions)


def apply_unit_alignment(
    cutsheet: Cutsheet,
    captures: dict[str, UnitCapture],
) -> tuple[dict[str, UnitCapture], tuple[tuple[str, str], ...]]:
    """Remap uniquely matched non-conflicting +/- 1U rack-unit captures before auditing."""
    suggestions = detect_unit_label_offsets(cutsheet, captures)
    if not suggestions:
        return dict(captures), ()

    by_source: dict[str, list[UnitOffsetSuggestion]] = defaultdict(list)
    by_target: dict[str, list[UnitOffsetSuggestion]] = defaultdict(list)
    for suggestion in suggestions:
        by_source[suggestion.captured_unit].append(suggestion)
        by_target[suggestion.suggested_unit].append(suggestion)

    remap: dict[str, str] = {}
    for suggestion in suggestions:
        src = suggestion.captured_unit
        dst = suggestion.suggested_unit
        if len(by_source[src]) == 1 and len(by_target[dst]) == 1 and dst not in captures:
            remap[src] = dst

    if not remap:
        return dict(captures), ()

    aligned: dict[str, UnitCapture] = {}
    for unit, capture in captures.items():
        new_unit = remap.get(unit, unit)
        new_neighbors = {
            local_port: NeighborEntry(
                local_port=nbr.local_port,
                remote_unit=remap.get(nbr.remote_unit, nbr.remote_unit),
                remote_port=nbr.remote_port,
            )
            for local_port, nbr in capture.neighbors.items()
        }
        aligned[new_unit] = UnitCapture(
            unit=new_unit,
            source_path=capture.source_path,
            onie_mode=capture.onie_mode,
            onie_reason=capture.onie_reason,
            ports=dict(capture.ports),
            neighbors=new_neighbors,
            collection_issue=capture.collection_issue,
            collection_detail=capture.collection_detail,
            incomplete_ports=capture.incomplete_ports,
        )

    applied = tuple(sorted(remap.items()))
    return aligned, applied
