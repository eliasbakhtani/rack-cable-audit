"""Unit tests for BOM length-bucket PN alias catalog loading and resolution."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rack_cable_audit import bom as bom_mod
from rack_cable_audit.bom import (
    BomCandidate,
    BomCatalog,
    BomError,
    load_bom,
    normalize_pn,
    parse_bom_json,
    pn_matches_candidate,
    resolve_expected_pn,
)
from rack_cable_audit.cutsheet import CableLink


def _make_link(
    length_m: float = 2.0,
    media: str = "DAC",
    speed_gbps: int = 400,
    expected_pn: str = "CAB-400G-DAC-2M",
) -> CableLink:
    return CableLink(
        cable_id="C001",
        end_a=("U41", "P01"),
        end_b=("U01", "P01"),
        expected_pn=expected_pn,
        expected_length_m=length_m,
        media=media,
        speed_gbps=speed_gbps,
    )


class TestBom(unittest.TestCase):
    def test_normalize_pn_strips_separators_and_uppercases(self) -> None:
        self.assertEqual(normalize_pn(" cab-400g_dac 2m "), "CAB400GDAC2M")
        self.assertEqual(normalize_pn("OPT-800G-DR8-10M"), "OPT800GDR810M")

    def test_pn_matches_candidate_exact_alias_and_revision_prefix(self) -> None:
        cand = BomCandidate(
            length_m=2.0,
            primary_pn="CAB-400G-DAC-2M",
            aliases=("CB-400G-2M-ALT", "SHORT"),
            aliases_complete=True,
        )
        self.assertTrue(pn_matches_candidate("CAB-400G-DAC-2M", cand))
        self.assertTrue(pn_matches_candidate("cab_400g_dac_2m", cand))
        self.assertTrue(pn_matches_candidate("CB-400G-2M-ALT", cand))
        self.assertTrue(pn_matches_candidate("CB-400G-2M-ALT-R2", cand))
        self.assertTrue(pn_matches_candidate("CAB-400G-DAC-2M-A1", cand))
        # Short alias (<6 chars) matches exact only, never prefix
        self.assertTrue(pn_matches_candidate("SHORT", cand))
        self.assertFalse(pn_matches_candidate("SHORT-REV2", cand))
        # Different length PN must never match
        self.assertFalse(pn_matches_candidate("CAB-400G-DAC-3M", cand))
        self.assertFalse(pn_matches_candidate("", cand))

    def test_pn_matches_candidate_rejects_numeric_length_prefix_collision(self) -> None:
        cand = BomCandidate(
            length_m=10.0,
            primary_pn="OPT-800G-10",
            aliases=(),
            aliases_complete=True,
        )
        self.assertFalse(pn_matches_candidate("OPT-800G-100", cand))
        self.assertTrue(pn_matches_candidate("OPT-800G-10-A", cand))

    def test_resolve_expected_pn_matched_unresolved_and_ambiguous(self) -> None:
        catalog = BomCatalog(
            entries=(
                BomCandidate(
                    length_m=2.0,
                    media="DAC",
                    speed_gbps=400,
                    primary_pn="CAB-400G-DAC-2M",
                    aliases=("CB-400G-2M-ALT",),
                ),
                BomCandidate(
                    length_m=10.0,
                    media="OPTICAL",
                    speed_gbps=800,
                    primary_pn="OPT-800G-DR8-10M",
                ),
                BomCandidate(
                    length_m=10.0,
                    media="OPTICAL",
                    speed_gbps=800,
                    primary_pn="OPT-800G-2FR4-10M",
                ),
            )
        )
        matched = resolve_expected_pn(_make_link(2.0, "DAC", 400), catalog)
        self.assertEqual(matched.status, "MATCHED")
        assert matched.candidate is not None
        self.assertEqual(matched.candidate.primary_pn, "CAB-400G-DAC-2M")

        ambiguous = resolve_expected_pn(_make_link(10.0, "OPTICAL", 800), catalog)
        self.assertEqual(ambiguous.status, "AMBIGUOUS")
        self.assertIsNone(ambiguous.candidate)
        self.assertEqual(len(ambiguous.candidates), 2)

        unresolved = resolve_expected_pn(_make_link(5.0, "AOC", 400), catalog)
        self.assertEqual(unresolved.status, "UNRESOLVED")
        self.assertIsNone(unresolved.candidate)
        self.assertEqual(unresolved.candidates, ())

    def test_resolve_optional_media_and_speed_wildcards(self) -> None:
        catalog = parse_bom_json(
            '{"entries": [{"length_m": 2.0, "primary_pn": "CAB-2M", "aliases": []}]}'
        )
        res = resolve_expected_pn(_make_link(2.03, "DAC", 400), catalog)
        self.assertEqual(res.status, "MATCHED")
        assert res.candidate is not None
        self.assertEqual(res.candidate.primary_pn, "CAB-2M")

    def test_parse_bom_json_rejects_invalid_types_bools_and_nonfinite(self) -> None:
        bad_payloads = (
            "[]",
            "{}",
            '{"entries": "not-a-list"}',
            '{"entries": [{"length_m": true, "primary_pn": "CAB-1"}]}',
            '{"entries": [{"length_m": 2.0, "speed_gbps": true, "primary_pn": "CAB-1"}]}',
            '{"entries": [{"length_m": 2.0, "speed_gbps": 400.5, "primary_pn": "CAB-1"}]}',
            '{"entries": [{"length_m": NaN, "primary_pn": "CAB-1"}]}',
            '{"entries": [{"length_m": Infinity, "primary_pn": "CAB-1"}]}',
            '{"entries": [{"length_m": -1.0, "primary_pn": "CAB-1"}]}',
            '{"entries": [{"length_m": 2.0, "primary_pn": ""}]}',
            '{"entries": [{"length_m": 2.0, "primary_pn": "CAB-1", "aliases": "bad"}]}',
            '{"entries": [{"length_m": 2.0, "primary_pn": "CAB-1", "aliases_complete": "yes"}]}',
            '{"entries": [{"length_m": 2.0, "primary_pn": "CAB-1", "aliases_complete": 1}]}',
        )
        for idx, payload in enumerate(bad_payloads):
            with self.subTest(idx=idx), self.assertRaises(BomError):
                parse_bom_json(payload)

    def test_load_bom_size_limit_utf8_and_missing_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(BomError):
                load_bom(root / "missing.json")

            bad_utf8 = root / "bad_utf8.json"
            bad_utf8.write_bytes(b"\xff\xfe\x00\x80")
            with self.assertRaises(BomError):
                load_bom(bad_utf8)

            big = root / "big.json"
            big.write_text('{"entries": []}' + (" " * 100), encoding="utf-8")
            with (
                mock.patch.object(bom_mod, "MAX_BOM_BYTES", 32),
                self.assertRaises(BomError),
            ):
                load_bom(big)


if __name__ == "__main__":
    unittest.main()
