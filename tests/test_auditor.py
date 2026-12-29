"""Unit tests for the core rack cable audit engine."""

from __future__ import annotations

import unittest

from rack_cable_audit.auditor import audit_rack
from rack_cable_audit.console import parse_capture_text
from rack_cable_audit.cutsheet import CableLink, Cutsheet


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
                # 2.05m is within the 0.05m tolerance -> clean
                "Port 1:\n  Part Number: CAB-400G-DAC-2M\n  Serial Number: SN1\n  Length: 2.05m\n"
                # 2.06m exceeds tolerance and PN mismatches -> single WRONG_PART_OR_LENGTH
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


if __name__ == "__main__":
    unittest.main()
