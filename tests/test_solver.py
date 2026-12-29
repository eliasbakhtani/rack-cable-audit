"""Unit tests for the minimal swap solver and +/-1U unit-label alignment scorer."""

from __future__ import annotations

import unittest

from rack_cable_audit.console import parse_capture_text
from rack_cable_audit.cutsheet import CableLink, Cutsheet
from rack_cable_audit.solver import (
    apply_unit_alignment,
    compute_swap_plan,
    count_route_errors,
    detect_unit_label_offsets,
)


def _make_link(cable_id: str, end_a: tuple[str, str], end_b: tuple[str, str]) -> CableLink:
    return CableLink(
        cable_id=cable_id,
        end_a=end_a,
        end_b=end_b,
        expected_pn="CAB-400G-DAC-2M",
        expected_length_m=2.0,
        media="DAC",
        speed_gbps=400,
    )


class TestSwapSolver(unittest.TestCase):
    def test_count_route_errors_clean_and_crossed(self) -> None:
        links = (
            _make_link("C001", ("U41", "P01"), ("U01", "P01")),
            _make_link("C002", ("U41", "P02"), ("U02", "P01")),
        )
        clean_map = {
            ("U41", "P01"): "SN1",
            ("U01", "P01"): "SN1",
            ("U41", "P02"): "SN2",
            ("U02", "P01"): "SN2",
        }
        self.assertEqual(count_route_errors(links, clean_map), 0)

        crossed_map = {
            ("U41", "P01"): "SN1",
            ("U02", "P01"): "SN1",
            ("U41", "P02"): "SN2",
            ("U01", "P01"): "SN2",
        }
        # 2 mismatched links + 2 wrong-route serial pairs = 4
        self.assertEqual(count_route_errors(links, crossed_map), 4)

    def test_same_switch_swap_wins_over_cross_rack_repull(self) -> None:
        sheet = Cutsheet(
            links=(
                _make_link("C001", ("U41", "P03"), ("U02", "P01")),
                _make_link("C002", ("U41", "P04"), ("U03", "P01")),
            )
        )
        captures = {
            "U41": parse_capture_text(
                "# unit: U41\n"
                "Port 3:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN3\n  Length: 2.0m\n"
                "Port 4:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN4\n  Length: 2.0m\n"
            ),
            "U02": parse_capture_text(
                "# unit: U02\n"
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN4\n  Length: 2.0m\n"
            ),
            "U03": parse_capture_text(
                "# unit: U03\n"
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN3\n  Length: 2.0m\n"
            ),
        }
        plan = compute_swap_plan(sheet, captures, blocked_units=set())
        self.assertEqual(plan.initial_route_errors, 4)
        self.assertEqual(plan.remaining_route_errors, 0)
        self.assertEqual(len(plan.steps), 1)
        step = plan.steps[0]
        self.assertEqual((step.endpoint_a, step.endpoint_b), ("U41:P03", "U41:P04"))
        self.assertEqual((step.serial_a, step.serial_b), ("SN3", "SN4"))
        self.assertEqual(step.leave_endpoints, ("U02:P01", "U03:P01"))
        self.assertEqual(step.remaining_route_issues, 0)

    def test_three_cycle_solved_in_two_same_switch_swaps(self) -> None:
        sheet = Cutsheet(
            links=(
                _make_link("C001", ("U41", "P01"), ("U01", "P01")),
                _make_link("C002", ("U41", "P02"), ("U02", "P01")),
                _make_link("C003", ("U41", "P03"), ("U03", "P01")),
            )
        )
        captures = {
            "U41": parse_capture_text(
                "# unit: U41\n"
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN1\n  Length: 2.0m\n"
                "Port 2:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN2\n  Length: 2.0m\n"
                "Port 3:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN3\n  Length: 2.0m\n"
            ),
            "U01": parse_capture_text(
                "# unit: U01\n"
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN3\n  Length: 2.0m\n"
            ),
            "U02": parse_capture_text(
                "# unit: U02\n"
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN1\n  Length: 2.0m\n"
            ),
            "U03": parse_capture_text(
                "# unit: U03\n"
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN2\n  Length: 2.0m\n"
            ),
        }
        plan = compute_swap_plan(sheet, captures, blocked_units=set())
        self.assertEqual(plan.initial_route_errors, 6)
        self.assertEqual(plan.remaining_route_errors, 0)
        self.assertEqual(len(plan.steps), 2)
        for step in plan.steps:
            self.assertTrue(step.endpoint_a.startswith("U41:"))
            self.assertTrue(step.endpoint_b.startswith("U41:"))

    def test_excludes_triple_serial_and_optical_singletons(self) -> None:
        sheet = Cutsheet(
            links=(
                _make_link("C001", ("U41", "P01"), ("U01", "P01")),
                _make_link("C002", ("U41", "P02"), ("U02", "P01")),
            )
        )
        captures = {
            "U41": parse_capture_text(
                "# unit: U41\n"
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: DUP1\n  Length: 2.0m\n"
                "Port 2:\n  Part Number: OPT-800G\n  Serial Number: OPTA\n  Length: 10.0m\n"
            ),
            "U01": parse_capture_text(
                "# unit: U01\n"
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: DUP1\n  Length: 2.0m\n"
            ),
            "U02": parse_capture_text(
                "# unit: U02\n"
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: DUP1\n  Length: 2.0m\n"
                "Port 2:\n  Part Number: OPT-800G\n  Serial Number: OPTB\n  Length: 10.0m\n"
            ),
        }
        plan = compute_swap_plan(sheet, captures, blocked_units=set())
        self.assertEqual(plan.steps, ())
        self.assertEqual(plan.initial_route_errors, 0)
        self.assertEqual(plan.remaining_route_errors, 0)

    def test_max_steps_bounds_iterations(self) -> None:
        sheet = Cutsheet(
            links=(
                _make_link("C001", ("U41", "P01"), ("U01", "P01")),
                _make_link("C002", ("U41", "P02"), ("U02", "P01")),
                _make_link("C003", ("U41", "P03"), ("U03", "P01")),
            )
        )
        captures = {
            "U41": parse_capture_text(
                "# unit: U41\n"
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN1\n  Length: 2.0m\n"
                "Port 2:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN2\n  Length: 2.0m\n"
                "Port 3:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN3\n  Length: 2.0m\n"
            ),
            "U01": parse_capture_text(
                "# unit: U01\nPort 1:\n  Serial Number: SN3\n  Length: 2.0m\n"
            ),
            "U02": parse_capture_text(
                "# unit: U02\nPort 1:\n  Serial Number: SN1\n  Length: 2.0m\n"
            ),
            "U03": parse_capture_text(
                "# unit: U03\nPort 1:\n  Serial Number: SN2\n  Length: 2.0m\n"
            ),
        }
        plan = compute_swap_plan(sheet, captures, blocked_units=set(), max_steps=1)
        self.assertEqual(len(plan.steps), 1)
        self.assertGreater(plan.remaining_route_errors, 0)


class TestUnitLabelOffsetAlignment(unittest.TestCase):
    def test_detects_and_applies_1u_offset(self) -> None:
        sheet = Cutsheet(
            links=(
                _make_link("C001", ("U41", "P01"), ("U01", "P01")),
                _make_link("C002", ("U41", "P02"), ("U01", "P02")),
                _make_link("C003", ("U41", "P03"), ("U02", "P01")),
            )
        )
        captures = {
            "U40": parse_capture_text(
                "# unit: U40\n"
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN1\n  Length: 2.0m\n"
                "Port 2:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN2\n  Length: 2.0m\n"
                "Port 3:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN3\n  Length: 2.0m\n"
            ),
            "U01": parse_capture_text(
                "# unit: U01\n"
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN1\n  Length: 2.0m\n"
                "Port 2:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN2\n  Length: 2.0m\n"
                "# section: lldp\n"
                "P01 U40 P01\n"
                "P02 U40 P02\n"
            ),
            "U02": parse_capture_text(
                "# unit: U02\n"
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN3\n  Length: 2.0m\n"
            ),
        }
        suggestions = detect_unit_label_offsets(sheet, captures)
        self.assertEqual(len(suggestions), 1)
        self.assertEqual(suggestions[0].captured_unit, "U40")
        self.assertEqual(suggestions[0].suggested_unit, "U41")
        self.assertEqual(suggestions[0].matched_ports, 3)
        self.assertEqual(suggestions[0].expected_ports_on_suggested, 3)

        aligned, remaps = apply_unit_alignment(sheet, captures)
        self.assertEqual(remaps, (("U40", "U41"),))
        self.assertIn("U41", aligned)
        self.assertNotIn("U40", aligned)
        self.assertEqual(aligned["U41"].unit, "U41")
        self.assertEqual(aligned["U01"].neighbors["P01"].remote_unit, "U41")

    def test_ambiguous_conflicting_target_not_auto_remapped(self) -> None:
        sheet = Cutsheet(
            links=(
                _make_link("C001", ("U41", "P01"), ("U01", "P01")),
                _make_link("C002", ("U41", "P02"), ("U01", "P02")),
            )
        )
        # Both U40 and U42 match U41 -> conflict, must not silently remap either.
        captures = {
            "U40": parse_capture_text(
                "# unit: U40\nPort 1:\n  Serial Number: S1\nPort 2:\n  Serial Number: S2\n"
            ),
            "U42": parse_capture_text(
                "# unit: U42\nPort 1:\n  Serial Number: S3\nPort 2:\n  Serial Number: S4\n"
            ),
            "U01": parse_capture_text(
                "# unit: U01\nPort 1:\n  Serial Number: S1\nPort 2:\n  Serial Number: S2\n"
            ),
        }
        suggestions = detect_unit_label_offsets(sheet, captures)
        self.assertEqual(len(suggestions), 2)
        aligned, remaps = apply_unit_alignment(sheet, captures)
        self.assertEqual(remaps, ())
        self.assertIn("U40", aligned)
        self.assertIn("U42", aligned)
        self.assertNotIn("U41", aligned)

    def test_ignores_units_with_single_port_or_existing_overlap(self) -> None:
        sheet = Cutsheet(
            links=(
                _make_link("C001", ("U41", "P01"), ("U01", "P01")),
                _make_link("C002", ("U41", "P02"), ("U01", "P02")),
            )
        )
        captures = {
            "U40": parse_capture_text("# unit: U40\nPort 1:\n  Serial Number: S1\n"),
            "U01": parse_capture_text(
                "# unit: U01\nPort 1:\n  Serial Number: S1\nPort 2:\n  Serial Number: S2\n"
            ),
        }
        self.assertEqual(detect_unit_label_offsets(sheet, captures), ())


if __name__ == "__main__":
    unittest.main()
