from __future__ import annotations

import struct
import unittest
from pathlib import Path
from unittest.mock import patch

from buildsys.common import PipelineError
from buildsys.dtb import (
    _normalize_reservations,
    _node_body,
    _remove_bootargs,
    _standard_cvp_icc_dts,
    _validate_cvp_icc,
    _validate_vidc_fastmap,
    _vidc_fastmap_dts,
    split_fdt_blob,
    validate_reserved_memory,
)


def fdt_blob(payload: bytes = b"") -> bytes:
    size = 40 + len(payload)
    return struct.pack(">II", 0xD00DFEED, size) + bytes(32) + payload


class DtbTests(unittest.TestCase):
    def test_splits_concatenated_fdt_and_zero_padding(self) -> None:
        first = fdt_blob(b"first")
        second = fdt_blob(b"second")
        self.assertEqual(split_fdt_blob(first + second + bytes(64)), [first, second])

    def test_rejects_invalid_fdt_and_nonzero_tail(self) -> None:
        with self.assertRaises(PipelineError):
            split_fdt_blob(b"not a dtb")
        with self.assertRaises(PipelineError):
            split_fdt_blob(fdt_blob() + b"x")

    def test_reservation_nodes_must_not_overlap(self) -> None:
        config = {
            "splashlog_bb": {"address": "0x1000", "size": "0x1000"},
            "ramoops_window": {"address": "0x1800", "size": "0x1000"},
        }
        with self.assertRaisesRegex(PipelineError, "overlap"):
            _normalize_reservations(config)

    def test_node_body_handles_nested_nodes_and_quoted_braces(self) -> None:
        source = 'reserved-memory { label = "}"; child@0 { reg = <0 1>; }; };'
        self.assertEqual(_node_body(source, "reserved-memory"),
                         ' label = "}"; child@0 { reg = <0 1>; }; ')

    def test_removes_exact_bootarg_tokens(self) -> None:
        source = '/ {\n chosen {\n  bootargs = "foo disable_dma32=on disable_dma32_extra=on bar";\n };\n};'
        self.assertEqual(
            _remove_bootargs(source, ["disable_dma32=on"]),
            '/ {\n chosen {\n  bootargs = "foo disable_dma32_extra=on bar";\n };\n};',
        )

    def test_adds_cvp_icc_paths_from_existing_bus_ids(self) -> None:
        source = """/ {
            soc {
                interconnect@24100000 { phandle = <1>; };
                interconnect@1600000 { phandle = <2>; };
                interconnect@1400000 { phandle = <3>; };
                interconnect@1 { phandle = <4>; };
                qcom,cvp@ab00000 {
                    cvp_cnoc {
                        qcom,bus-master = <5>;
                        qcom,bus-slave = <6>;
                    };
                    cvp_bus_ddr {
                        qcom,bus-master = <7>;
                        qcom,bus-slave = <8>;
                    };
                };
            };
            __symbols__ {
                gem_noc = "/soc/interconnect@24100000";
                cnoc_cfg = "/soc/interconnect@1600000";
                mmss_noc = "/soc/interconnect@1400000";
                mc_virt = "/soc/interconnect@1";
            };
        };
        """
        patched = _standard_cvp_icc_dts(source)
        self.assertIn("interconnects = <0x1 0x5 0x2 0x6>,", patched)
        self.assertIn("<0x3 0x7 0x4 0x8>;", patched)
        _validate_cvp_icc(patched, 0)

    def test_vidc_fastmap_patches_existing_properties_and_string_lists(self) -> None:
        banks = "".join(
            f'bank@{index} {{\ncompatible = "qcom,vidc,cb-{index}", "fallback";\n'
            'qcom,iommu-dma-addr-pool = <0x100 0x200>;\n'
            'qcom,iommu-dma = "legacy";\nqcom,iommu-geometry = <0 1>;\n};\n'
            for index in range(5)
        )
        source = '/ { vidc {\ncompatible = "fallback", "qcom,cliffs-vidc";\n' + banks + '}; };'
        with self.assertRaisesRegex(PipelineError, "invalid Cliffs VIDC"):
            _validate_vidc_fastmap(source, 0)
        patched = _vidc_fastmap_dts(source)
        self.assertTrue(_validate_vidc_fastmap(patched, 0))
        self.assertEqual(patched.count('qcom,iommu-dma ='), 5)
        self.assertEqual(_vidc_fastmap_dts(patched), patched)
        with self.assertRaisesRegex(PipelineError, "five context banks"):
            _vidc_fastmap_dts(source.replace("qcom,vidc,cb-0", "other"))

    @patch("buildsys.dtb.run")
    def test_missing_cliffs_vidc_is_rejected_across_the_bundle(self, dtc) -> None:
        dtc.return_value.stdout = '/ {\nreserved-memory {\n#address-cells = <2>;\n#size-cells = <2>;\n};\n};'
        with patch("buildsys.dtb._normalize_reservations", return_value=[]):
            with self.assertRaisesRegex(PipelineError, "no Cliffs VIDC node"):
                validate_reserved_memory(fdt_blob(), Path("dtc"), {"vidc_fastmap": True})


if __name__ == "__main__":
    unittest.main()
