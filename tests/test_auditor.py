"""Unit tests for the core rack cable audit engine and verdict precedence."""

from __future__ import annotations

import unittest
from pathlib import Path

from rack_cable_audit.auditor import AuditFinding, assess_verdict, audit_rack
from rack_cable_audit.bom import BomCandidate, BomCatalog, load_bom
from rack_cable_audit.console import load_captures_dir, parse_capture_text
from rack_cable_audit.cutsheet import CableLink, Cutsheet, load_cutsheet

SCENARIOS_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "scenarios"


def _make_link(
    cable_id: str,
    end_a: tuple[str, str],
    end_b: tuple[str, str],
    pn: str = "CAB-400G-DAC-2M",
    length_m: float = 2.0,
    media: str = "DAC",
    speed_gbps: int = 400,
) -> CableLink:
    return CableLink(
        cable_id=cable_id,
        end_a=end_a,
        end_b=end_b,
        expected_pn=pn,
        expected_length_m=length_m,
        media=media,
        speed_gbps=speed_gbps,
    )


class TestAuditor(unittest.TestCase):
    def test_clean_rack_returns_zero_findings_and_exit_0(self) -> None:
        sheet = Cutsheet(
            links=(_make_link("C001", ("U41", "P01"), ("U01", "P01")),)
        )
        captures = {
            "U41": parse_capture_text(
                "# unit: U41\n"
                "Port 1:\n"
                "  Part Number: CAB-400G-DAC-2M\n"
                "  Serial Number: SYN26010001\n"
                "  Length: 2.0m\n"
                "# section: lldp\n"
                "P01 U01 P01\n"
            ),
            "U01": parse_capture_text(
                "# unit: U01\n"
                "Port 1:\n"
                "  Part Number: CAB-400G-DAC-2M\n"
                "  Serial Number: SYN26010001\n"
                "  Length: 2.0m\n"
                "# section: lldp\n"
                "P01 U41 P01\n"
            ),
        }
        result = audit_rack(sheet, captures)
        self.assertEqual(result.findings, ())
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.status, "CLEAN")
        self.assertEqual(result.verdict, "PASS")
        self.assertEqual(result.confidence, "high")
        self.assertFalse(result.exact_moves_allowed)

    def test_onie_switch_emits_single_blocker_without_port_spam(self) -> None:
        sheet = Cutsheet(
            links=(
                _make_link("C001", ("U42", "P01"), ("U01", "P01")),
                _make_link("C002", ("U42", "P02"), ("U01", "P02")),
                _make_link("C003", ("U42", "P03"), ("U01", "P03")),
            )
        )
        captures = {
            "U42": parse_capture_text("# unit: U42\nONIE:/ #\n"),
            "U01": parse_capture_text(
                "# unit: U01\n"
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN1\n  Length: 2.0m\n"
                "Port 2:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN2\n  Length: 2.0m\n"
                "Port 3:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN3\n  Length: 2.0m\n"
            ),
        }
        result = audit_rack(sheet, captures)
        self.assertEqual(result.exit_code, 2)
        self.assertEqual(result.verdict, "INCOMPLETE_COLLECTION")
        self.assertFalse(result.exact_moves_allowed)
        self.assertEqual(len(result.findings), 1)
        self.assertEqual(result.findings[0].severity, "BLOCKED")
        self.assertEqual(result.findings[0].code, "SWITCH_IN_ONIE_MODE")
        self.assertEqual(result.findings[0].endpoint, "U42")

    def test_missing_unit_capture_emits_blocker_without_port_spam(self) -> None:
        sheet = Cutsheet(
            links=(
                _make_link("C001", ("U41", "P01"), ("U01", "P01")),
                _make_link("C002", ("U41", "P02"), ("U01", "P02")),
            )
        )
        captures = {
            "U01": parse_capture_text(
                "# unit: U01\n"
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN1\n  Length: 2.0m\n"
                "Port 2:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN2\n  Length: 2.0m\n"
            ),
        }
        result = audit_rack(sheet, captures)
        self.assertEqual(result.exit_code, 2)
        self.assertEqual(result.verdict, "INCOMPLETE_COLLECTION")
        self.assertEqual(len(result.findings), 1)
        self.assertEqual(result.findings[0].severity, "BLOCKED")
        self.assertEqual(result.findings[0].code, "MISSING_UNIT_CAPTURE")
        self.assertEqual(result.findings[0].endpoint, "U41")

    def test_swapped_endpoint_via_lldp_only(self) -> None:
        sheet = Cutsheet(
            links=(
                _make_link("C001", ("U41", "P01"), ("U01", "P01"), pn="OPT-800G", length_m=10.0),
                _make_link("C002", ("U41", "P02"), ("U01", "P02"), pn="OPT-800G", length_m=10.0),
            )
        )
        captures = {
            "U41": parse_capture_text(
                "# unit: U41\n"
                "Port 1:\n  Part Number: OPT-800G\n  Serial Number: OPTA1\n  Length: 10.0m\n"
                "Port 2:\n  Part Number: OPT-800G\n  Serial Number: OPTA2\n  Length: 10.0m\n"
                "# section: lldp\n"
                "P01 U01 P02\n"
                "P02 U01 P01\n"
            ),
            "U01": parse_capture_text(
                "# unit: U01\n"
                "Port 1:\n  Part Number: OPT-800G\n  Serial Number: OPTB1\n  Length: 10.0m\n"
                "Port 2:\n  Part Number: OPT-800G\n  Serial Number: OPTB2\n  Length: 10.0m\n"
            ),
        }
        result = audit_rack(sheet, captures)
        self.assertEqual(result.exit_code, 1)
        self.assertEqual(result.verdict, "FAIL_HIGH_CONFIDENCE")
        codes = [(f.code, f.endpoint) for f in result.findings]
        self.assertEqual(
            codes,
            [("SWAPPED_ENDPOINT", "U41:P01"), ("SWAPPED_ENDPOINT", "U41:P02")],
        )

    def test_swapped_endpoint_via_shared_dac_serial_without_lldp(self) -> None:
        sheet = Cutsheet(
            links=(
                _make_link("C001", ("U41", "P01"), ("U01", "P01")),
                _make_link("C002", ("U41", "P02"), ("U01", "P02")),
            )
        )
        captures = {
            "U41": parse_capture_text(
                "# unit: U41\n"
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SYN26010099\n"
                "  Length: 2.0m\n"
                "Port 2:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SYN26010100\n"
                "  Length: 2.0m\n"
            ),
            "U01": parse_capture_text(
                "# unit: U01\n"
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SYN26010100\n"
                "  Length: 2.0m\n"
                "Port 2:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SYN26010099\n"
                "  Length: 2.0m\n"
            ),
        }
        result = audit_rack(sheet, captures)
        self.assertEqual(result.exit_code, 1)
        self.assertEqual(result.verdict, "FAIL_HIGH_CONFIDENCE")
        self.assertTrue(result.exact_moves_allowed)
        self.assertEqual(len(result.swap_plan), 1)
        self.assertEqual(len(result.findings), 4)
        self.assertTrue(all(f.code == "SWAPPED_ENDPOINT" for f in result.findings))
        self.assertTrue(all("shared-serial" in f.detail for f in result.findings))

    def test_bogus_serial_never_triggers_false_swap(self) -> None:
        sheet = Cutsheet(
            links=(
                _make_link("C001", ("U41", "P01"), ("U01", "P01")),
                _make_link("C002", ("U41", "P02"), ("U01", "P02")),
            )
        )
        captures = {
            "U41": parse_capture_text(
                "# unit: U41\n"
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: NOTPRESENT\n"
                "  Length: 2.0m\n"
                "Port 2:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: N/A\n"
                "  Length: 2.0m\n"
            ),
            "U01": parse_capture_text(
                "# unit: U01\n"
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: N/A\n"
                "  Length: 2.0m\n"
                "Port 2:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: NOTPRESENT\n"
                "  Length: 2.0m\n"
            ),
        }
        result = audit_rack(sheet, captures)
        codes = [f.code for f in result.findings]
        self.assertEqual(codes, ["BAD_EEPROM_SERIAL"] * 4)
        self.assertNotIn("SWAPPED_ENDPOINT", codes)

    def test_wrong_part_number_and_length_tolerance(self) -> None:
        sheet = Cutsheet(
            links=(
                _make_link("C001", ("U41", "P01"), ("U01", "P01"), length_m=2.0),
                _make_link("C002", ("U41", "P02"), ("U01", "P02"), length_m=2.0),
            )
        )
        captures = {
            "U41": parse_capture_text(
                "# unit: U41\n"
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN1\n  Length: 2.05m\n"
                "Port 2:\n  Part Number: CAB-400G-DAC-3M\n  Serial Number: SN2\n  Length: 2.06m\n"
            ),
            "U01": parse_capture_text(
                "# unit: U01\n"
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN1\n  Length: 1.96m\n"
                "Port 2:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN2\n  Length: 2.0m\n"
            ),
        }
        result = audit_rack(sheet, captures)
        self.assertEqual(result.exit_code, 1)
        self.assertEqual(len(result.findings), 1)
        finding = result.findings[0]
        self.assertEqual(finding.code, "WRONG_PART_OR_LENGTH")
        self.assertEqual(finding.endpoint, "U41:P02")
        self.assertIn("PN expected CAB-400G-DAC-2M", finding.detail)
        self.assertIn("length expected 2m", finding.detail)

    def test_unexpected_extra_cable_emits_warn_and_exit_1(self) -> None:
        sheet = Cutsheet(
            links=(_make_link("C001", ("U41", "P01"), ("U01", "P01")),)
        )
        captures = {
            "U41": parse_capture_text(
                "# unit: U41\n"
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN1\n  Length: 2.0m\n"
                "Port 32:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN32\n  Length: 2.0m\n"
            ),
            "U01": parse_capture_text(
                "# unit: U01\n"
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN1\n  Length: 2.0m\n"
            ),
        }
        result = audit_rack(sheet, captures)
        self.assertEqual(result.exit_code, 1)
        self.assertEqual(result.warn_count, 1)
        self.assertEqual(len(result.findings), 1)
        self.assertEqual(result.findings[0].severity, "WARN")
        self.assertEqual(result.findings[0].code, "UNEXPECTED_EXTRA_CABLE")
        self.assertEqual(result.findings[0].endpoint, "U41:P32")

    def test_incomplete_bom_aliases_emits_pn_unverified_not_wrong_part(self) -> None:
        sheet = Cutsheet(links=(_make_link("C001", ("U41", "P01"), ("U01", "P01")),))
        bom = BomCatalog(
            entries=(
                BomCandidate(
                    length_m=2.0,
                    media="DAC",
                    speed_gbps=400,
                    primary_pn="CAB-400G-DAC-2M",
                    aliases=("CB-ALT-2M",),
                    aliases_complete=False,
                ),
            )
        )
        captures = {
            "U41": parse_capture_text(
                "# unit: U41\n"
                "Port 1:\n  Part Number: VENDOR-NEW-2M\n  Serial Number: SN1\n  Length: 2.0m\n"
            ),
            "U01": parse_capture_text(
                "# unit: U01\n"
                "Port 1:\n  Part Number: VENDOR-NEW-2M\n  Serial Number: SN1\n  Length: 2.0m\n"
            ),
        }
        result = audit_rack(sheet, captures, bom=bom)
        self.assertEqual(result.verdict, "PN_UNVERIFIED")
        self.assertEqual(result.confidence, "medium")
        self.assertEqual(result.exit_code, 1)
        self.assertEqual(result.status, "FAILED")
        self.assertFalse(result.exact_moves_allowed)
        self.assertEqual([f.code for f in result.findings], ["PN_UNVERIFIED", "PN_UNVERIFIED"])

    def test_limit_units_triggers_incomplete_scope_and_blocks(self) -> None:
        sheet = Cutsheet(
            links=(
                _make_link("C001", ("U41", "P01"), ("U01", "P01")),
                _make_link("C002", ("U42", "P01"), ("U02", "P01")),
            )
        )
        captures = {
            "U41": parse_capture_text(
                "# unit: U41\n"
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN1\n  Length: 2.0m\n"
            ),
            "U01": parse_capture_text(
                "# unit: U01\n"
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN1\n  Length: 2.0m\n"
            ),
        }
        result = audit_rack(sheet, captures, limit_units=["U41"])
        self.assertEqual(result.verdict, "INCOMPLETE_SCOPE")
        self.assertEqual(result.exit_code, 2)
        self.assertEqual(result.scoped_out_links, 1)
        self.assertFalse(result.exact_moves_allowed)
        self.assertEqual([f.code for f in result.findings], ["INCOMPLETE_SCOPE"])

    def test_verdict_precedence_comparison_fault_beats_everything(self) -> None:
        findings = (
            AuditFinding("BLOCKED", "COMPARISON_FAULT", "-", "-", "triple serial"),
            AuditFinding("BLOCKED", "INCOMPLETE_SCOPE", "-", "-", "scoped out"),
            AuditFinding("BLOCKED", "SWITCH_IN_ONIE_MODE", "-", "U42", "onie"),
        )
        v = assess_verdict(
            findings,
            links_evaluated=10,
            swapped_links=10,
            uncollected_units={"U42"},
            incomplete_port_count=1,
            scoped_out_links=2,
        )
        self.assertEqual(v.verdict, "COMPARISON_FAULT")
        self.assertFalse(v.exact_moves_allowed)

    def test_verdict_precedence_incomplete_scope_beats_collection_and_storm(self) -> None:
        findings = (
            AuditFinding("BLOCKED", "INCOMPLETE_SCOPE", "-", "-", "scoped out"),
            AuditFinding("BLOCKED", "CONSOLE_PORT_BUSY", "-", "U42", "busy"),
        )
        v = assess_verdict(
            findings,
            links_evaluated=8,
            swapped_links=6,
            uncollected_units={"U42"},
            incomplete_port_count=0,
            scoped_out_links=2,
        )
        self.assertEqual(v.verdict, "INCOMPLETE_SCOPE")
        self.assertFalse(v.exact_moves_allowed)

    def test_verdict_precedence_storm_threshold_at_12_swapped_links(self) -> None:
        findings = tuple(
            AuditFinding("FAIL", "SWAPPED_ENDPOINT", f"C{i:03d}", f"U41:P{i:02d}", "swapped")
            for i in range(1, 13)
        )
        v = assess_verdict(
            findings,
            links_evaluated=40,
            swapped_links=12,
            uncollected_units=set(),
            incomplete_port_count=0,
        )
        self.assertEqual(v.verdict, "LOW_CONFIDENCE_TOPOLOGY_MISMATCH")
        self.assertFalse(v.exact_moves_allowed)

    def test_scenario_clean_swaps_produces_1_step_same_switch_plan(self) -> None:
        scen = SCENARIOS_DIR / "clean_swaps"
        result = audit_rack(
            load_cutsheet(scen / "cutsheet.csv"),
            load_captures_dir(scen / "captures"),
        )
        self.assertEqual(result.verdict, "FAIL_HIGH_CONFIDENCE")
        self.assertEqual(result.exit_code, 1)
        self.assertTrue(result.exact_moves_allowed)
        self.assertEqual(len(result.swap_plan), 1)
        self.assertEqual(
            (result.swap_plan[0].endpoint_a, result.swap_plan[0].endpoint_b),
            ("U41:P03", "U41:P04"),
        )
        self.assertEqual(result.swap_plan[0].remaining_route_issues, 0)

    def test_scenario_rackwide_storm_complete_suppresses_swap_plan(self) -> None:
        scen = SCENARIOS_DIR / "rackwide_storm_complete"
        result = audit_rack(
            load_cutsheet(scen / "cutsheet.csv"),
            load_captures_dir(scen / "captures"),
        )
        self.assertEqual(result.verdict, "LOW_CONFIDENCE_TOPOLOGY_MISMATCH")
        self.assertEqual(result.exit_code, 2)
        self.assertEqual(result.status, "BLOCKED")
        self.assertFalse(result.exact_moves_allowed)
        self.assertEqual(result.swap_plan, ())

    def test_scenario_partial_collection_baud_busy_beats_storm(self) -> None:
        scen = SCENARIOS_DIR / "partial_collection_baud_busy"
        result = audit_rack(
            load_cutsheet(scen / "cutsheet.csv"),
            load_captures_dir(scen / "captures"),
        )
        self.assertEqual(result.verdict, "INCOMPLETE_COLLECTION")
        self.assertEqual(result.exit_code, 2)
        self.assertFalse(result.exact_moves_allowed)
        self.assertEqual(result.swap_plan, ())
        self.assertIn("storm", result.headline.lower())
        codes = {f.code for f in result.findings}
        self.assertIn("CONSOLE_BAUD_MISMATCH", codes)
        self.assertIn("CONSOLE_PORT_BUSY", codes)
        self.assertIn("INCOMPLETE_PORT_CAPTURE", codes)
        # Truncated U41:P08 must NOT emit a false MISSING_CABLE
        missing_eps = {f.endpoint for f in result.findings if f.code == "MISSING_CABLE"}
        self.assertNotIn("U41:P08", missing_eps)

    def test_scenario_unit_offset_and_bom_default_and_aligned(self) -> None:
        scen = SCENARIOS_DIR / "unit_offset_and_bom"
        sheet = load_cutsheet(scen / "cutsheet.csv")
        captures = load_captures_dir(scen / "captures")
        bom = load_bom(scen / "bom.json")

        diag = audit_rack(sheet, captures, bom=bom, align_unit_offsets=False)
        self.assertEqual(diag.verdict, "INCOMPLETE_COLLECTION")
        self.assertEqual(diag.applied_unit_remaps, ())
        self.assertEqual(len(diag.unit_offset_suggestions), 1)
        diag_codes = {f.code for f in diag.findings}
        self.assertIn("UNIT_LABEL_OFFSET_SUSPECT", diag_codes)
        self.assertIn("PN_UNVERIFIED", diag_codes)
        self.assertNotIn("WRONG_PART_OR_LENGTH", diag_codes)

        aligned = audit_rack(sheet, captures, bom=bom, align_unit_offsets=True)
        self.assertEqual(aligned.verdict, "PN_UNVERIFIED")
        self.assertEqual(aligned.exit_code, 1)
        self.assertEqual(aligned.applied_unit_remaps, (("U40", "U41"),))
        self.assertEqual(aligned.unit_offset_suggestions, ())
        self.assertEqual({f.code for f in aligned.findings}, {"PN_UNVERIFIED"})

    def test_scenario_comparison_fault_triple_serial(self) -> None:
        scen = SCENARIOS_DIR / "comparison_fault_triple_serial"
        result = audit_rack(
            load_cutsheet(scen / "cutsheet.csv"),
            load_captures_dir(scen / "captures"),
        )
        self.assertEqual(result.verdict, "COMPARISON_FAULT")
        self.assertEqual(result.exit_code, 2)
        self.assertFalse(result.exact_moves_allowed)
        self.assertEqual(result.swap_plan, ())
        self.assertIn("COMPARISON_FAULT", {f.code for f in result.findings})


if __name__ == "__main__":
    unittest.main()
