from __future__ import annotations

import re
import struct
import tempfile
from pathlib import Path
from typing import Any

from .common import PipelineError, run


FDT_MAGIC = 0xD00DFEED


def split_fdt_blob(data: bytes) -> list[bytes]:
    blobs: list[bytes] = []
    offset = 0
    while offset < len(data):
        if not any(data[offset:]):
            break
        if offset + 8 > len(data):
            raise PipelineError(f"truncated FDT header at offset {offset:#x}")
        magic, total_size = struct.unpack_from(">II", data, offset)
        if magic != FDT_MAGIC or total_size < 40 or offset + total_size > len(data):
            raise PipelineError(f"invalid concatenated FDT at offset {offset:#x}")
        blobs.append(data[offset:offset + total_size])
        offset += total_size
    if not blobs:
        raise PipelineError("DTB input contains no FDT blobs")
    if any(data[offset:]):
        raise PipelineError("DTB input has non-zero trailing bytes")
    return blobs


def _node_body(source: str, name: str) -> str | None:
    match = re.search(
        rf"(?m)^\s*(?:[A-Za-z_][\w]*\s*:\s*)?{re.escape(name)}\s*\{{",
        source,
    )
    if not match:
        return None
    start = source.find("{", match.start())
    depth = 0
    quoted = False
    escaped = False
    for index in range(start, len(source)):
        char = source[index]
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
            continue
        if char == '"':
            quoted = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return source[start + 1:index]
    raise PipelineError(f"unterminated DTS node {name}")


def _property_cells(body: str, name: str) -> list[int] | None:
    match = re.search(rf"(?m)^\s*{re.escape(name)}\s*=\s*<([^>]*)>;", body)
    if not match:
        return None
    try:
        return [int(value, 0) for value in match.group(1).split()]
    except ValueError as error:
        raise PipelineError(f"invalid cell value in DTS property {name}") from error


def _property_string(body: str, name: str) -> str | None:
    match = re.search(rf'(?m)^\s*{re.escape(name)}\s*=\s*"([^"]*)";', body)
    return match.group(1) if match else None


def _property_strings(body: str, name: str) -> list[str] | None:
    match = re.search(rf"(?m)^\s*{re.escape(name)}\s*=\s*([^;]+);", body)
    if not match:
        return None
    values = re.findall(r'"([^"]*)"', match.group(1))
    return values or None


def _node_from_symbols(source: str, names: tuple[str, ...]) -> str | None:
    symbols = _node_body(source, "__symbols__")
    if symbols is None:
        return None
    for name in names:
        match = re.search(rf'(?m)^\s*{re.escape(name)}\s*=\s*"([^"]+)";', symbols)
        if match:
            return _node_body(source, match.group(1).rsplit("/", 1)[-1])
    return None


def _cvp_icc_cells(source: str) -> list[int]:
    cvp = _node_body(source, "qcom,cvp@ab00000")
    if cvp is None:
        raise PipelineError("vendor_boot FDT is missing the CVP node")

    routes = (
        ("cvp_cnoc", ("gem_noc",), ("config_noc", "cnoc_cfg")),
        ("cvp_bus_ddr", ("mmss_noc",), ("mc_virt",)),
    )
    cells: list[int] = []
    for bus_name, source_symbols, destination_symbols in routes:
        bus = _node_body(cvp, bus_name)
        source_node = _node_from_symbols(source, source_symbols)
        destination_node = _node_from_symbols(source, destination_symbols)
        if bus is None or source_node is None or destination_node is None:
            raise PipelineError(f"CVP ICC route {bus_name} is missing DT nodes")
        source_phandle = _property_cells(source_node, "phandle")
        destination_phandle = _property_cells(destination_node, "phandle")
        master = _property_cells(bus, "qcom,bus-master")
        slave = _property_cells(bus, "qcom,bus-slave")
        if not source_phandle or not destination_phandle or not master or not slave:
            raise PipelineError(f"CVP ICC route {bus_name} is missing phandle or bus IDs")
        cells.extend((source_phandle[0], master[0], destination_phandle[0], slave[0]))
    return cells


def _standard_cvp_icc_dts(source: str) -> str:
    cells = _cvp_icc_cells(source)
    cvp_match = re.search(
        r"(?m)^(\s*)(?:[A-Za-z_][\w]*\s*:\s*)?qcom,cvp@ab00000\s*\{",
        source,
    )
    if not cvp_match:
        raise PipelineError("vendor_boot FDT is missing the CVP node")
    node_start = source.find("{", cvp_match.start())
    depth = 0
    quoted = False
    escaped = False
    node_end = None
    for index in range(node_start, len(source)):
        char = source[index]
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
            continue
        if char == '"':
            quoted = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                node_end = index
                break
    if node_end is None:
        raise PipelineError("unterminated CVP node")

    body = source[node_start + 1:node_end]
    body = re.sub(
        r"(?ms)^[ \t]*(?:interconnects|interconnect-names)\s*=.*?;[ \t]*(?:\n|$)",
        "",
        body,
    )
    indent = cvp_match.group(1) + "\t"
    properties = (
        f"\n{indent}interconnects = <" + " ".join(f"0x{cell:x}" for cell in cells[:4]) + ">,\n"
        f"{indent}\t\t\t<" + " ".join(f"0x{cell:x}" for cell in cells[4:]) + ">;\n"
        f'{indent}interconnect-names = "cvp-cnoc", "cvp-ddr";\n'
    )
    body = properties + body.lstrip("\n")
    return source[:node_start + 1] + body + source[node_end:]


def _validate_cvp_icc(source: str, index: int) -> None:
    cvp = _node_body(source, "qcom,cvp@ab00000")
    if cvp is None:
        raise PipelineError(f"FDT {index} is missing the CVP node")
    match = re.search(r"(?ms)^\s*interconnects\s*=\s*(.*?);", cvp)
    actual = []
    if match:
        for group in re.findall(r"<([^>]*)>", match.group(1)):
            try:
                actual.extend(int(value, 0) for value in group.split())
            except ValueError as error:
                raise PipelineError(f"FDT {index} has invalid CVP interconnect cells") from error
    expected = _cvp_icc_cells(source)
    if actual != expected:
        raise PipelineError(
            f"FDT {index} CVP interconnects={actual}, expected {expected}"
        )
    if _property_strings(cvp, "interconnect-names") != ["cvp-cnoc", "cvp-ddr"]:
        raise PipelineError(f"FDT {index} has invalid CVP interconnect names")


def _remove_bootargs(source: str, tokens: list[str]) -> str:
    if not tokens:
        return source
    if any(not token or any(char.isspace() for char in token) for token in tokens):
        raise PipelineError("bootargs removal entries must be single non-empty tokens")

    pattern = re.compile(r'(?m)^(\s*bootargs\s*=\s*")((?:\\.|[^"\\])*)(";)')

    def remove(match: re.Match[str]) -> str:
        remaining = match.group(2).split()
        remaining = [token for token in remaining if token not in tokens]
        return f'{match.group(1)}{" ".join(remaining)}{match.group(3)}'

    return pattern.sub(remove, source)


def _reservation_values(config: dict[str, Any], name: str) -> tuple[int, int]:
    entry = config.get(name)
    if not isinstance(entry, dict):
        raise PipelineError(f"missing images.dtb_reservations.{name} configuration")
    try:
        address = int(str(entry["address"]), 0)
        size = int(str(entry["size"]), 0)
    except (KeyError, ValueError) as error:
        raise PipelineError(f"invalid reservation configuration for {name}") from error
    if address < 0 or size <= 0 or address + size > 1 << 64:
        raise PipelineError(f"reservation {name} is outside the 64-bit physical range")
    return address, size


def _normalize_reservations(config: dict[str, Any]) -> list[tuple[str, int, int]]:
    if config.get("standard_dt_ramoops"):
        return []

    reservations = []
    for name in ("splashlog_bb", "ramoops_window"):
        address, size = _reservation_values(config, name)
        reservations.append((name, address, size))
    for index, (left_name, left_address, left_size) in enumerate(reservations):
        for right_name, right_address, right_size in reservations[index + 1:]:
            if left_address < right_address + right_size and right_address < left_address + left_size:
                raise PipelineError(f"reserved regions overlap: {left_name} and {right_name}")
    return reservations


def _reservation_node(name: str, address: int, size: int) -> str:
    return (
        f"      {name}@{address:x} {{\n"
        f"        reg = <0x{address >> 32:x} 0x{address & 0xffffffff:x} "
        f"0x{size >> 32:x} 0x{size & 0xffffffff:x}>;\n"
        "      };\n"
    )


def _config_int(config: dict[str, Any], name: str, default: int) -> int:
    try:
        value = int(str(config.get(name, default)), 0)
    except ValueError as error:
        raise PipelineError(f"invalid standard ramoops property {name}") from error
    if value < 0 or value > 0xffffffff:
        raise PipelineError(f"standard ramoops property {name} is outside the 32-bit range")
    return value


def _standard_ramoops_overlay(config: dict[str, Any]) -> str:
    address, size = _reservation_values(config, "ramoops_window")
    record_size = _config_int(config, "ramoops_record_size", 0x100000)
    console_size = _config_int(config, "ramoops_console_size", 0x80000)
    pmsg_size = _config_int(config, "ramoops_pmsg_size", 0x80000)
    ftrace_size = _config_int(config, "ramoops_ftrace_size", 0)
    mem_type = _config_int(config, "ramoops_mem_type", 2)
    ecc_size = _config_int(config, "ramoops_ecc_size", 16)
    max_reason = _config_int(config, "ramoops_max_reason", 4)
    return (
        "/dts-v1/;\n/plugin/;\n/ {\n"
        "  fragment@0 {\n"
        '    target-path = "/reserved-memory/ramoops_region";\n'
        "    __overlay__ {\n"
        f"      reg = <0x{address >> 32:x} 0x{address & 0xffffffff:x} "
        f"0x{size >> 32:x} 0x{size & 0xffffffff:x}>;\n"
        "      /delete-property/ alloc-ranges;\n"
        "      /delete-property/ size;\n"
        "      no-map;\n"
        f"      record-size = <0x{record_size:x}>;\n"
        f"      console-size = <0x{console_size:x}>;\n"
        f"      ftrace-size = <0x{ftrace_size:x}>;\n"
        f"      pmsg-size = <0x{pmsg_size:x}>;\n"
        f"      mem-type = <0x{mem_type:x}>;\n"
        f"      ecc-size = <0x{ecc_size:x}>;\n"
        f"      max-reason = <0x{max_reason:x}>;\n"
        '      status = "okay";\n'
        "    };\n"
        "  };\n"
        "};\n"
    )


def _standard_ramoops_dts(source: str, config: dict[str, Any]) -> str:
    address, size = _reservation_values(config, "ramoops_window")
    node_match = re.search(
        r"(?m)^(\s*)(?:[A-Za-z_][\w]*\s*:\s*)?ramoops_region\s*\{",
        source,
    )
    if not node_match:
        raise PipelineError("standard DT ramoops_region is missing")
    node_start = source.find("{", node_match.start())
    depth = 0
    quoted = False
    escaped = False
    node_end = None
    for index in range(node_start, len(source)):
        char = source[index]
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
            continue
        if char == '"':
            quoted = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                node_end = index
                break
    if node_end is None:
        raise PipelineError("unterminated DTS node ramoops_region")

    record_size = _config_int(config, "ramoops_record_size", 0x100000)
    console_size = _config_int(config, "ramoops_console_size", 0x80000)
    pmsg_size = _config_int(config, "ramoops_pmsg_size", 0x80000)
    ftrace_size = _config_int(config, "ramoops_ftrace_size", 0)
    mem_type = _config_int(config, "ramoops_mem_type", 2)
    ecc_size = _config_int(config, "ramoops_ecc_size", 16)
    max_reason = _config_int(config, "ramoops_max_reason", 4)
    properties = (
        f"\t\treg = <0x{address >> 32:x} 0x{address & 0xffffffff:x} "
        f"0x{size >> 32:x} 0x{size & 0xffffffff:x}>;\n"
        "\t\tno-map;\n"
        f"\t\trecord-size = <0x{record_size:x}>;\n"
        f"\t\tconsole-size = <0x{console_size:x}>;\n"
        f"\t\tftrace-size = <0x{ftrace_size:x}>;\n"
        f"\t\tpmsg-size = <0x{pmsg_size:x}>;\n"
        f"\t\tmem-type = <0x{mem_type:x}>;\n"
        f"\t\tecc-size = <0x{ecc_size:x}>;\n"
        f"\t\tmax-reason = <0x{max_reason:x}>;\n"
        '\t\tstatus = "okay";\n'
    )
    body = source[node_start + 1:node_end]
    property_pattern = re.compile(
        r"^[ \t]*(?:reg|alloc-ranges|size|record-size|console-size|"
        r"ftrace-size|pmsg-size|mem-type|ecc-size|max-reason|status|"
        r"no-map|#address-cells|#size-cells)[ \t]*(?:=\s*[^;]*;|;)[ \t]*(?:\n|$)"
    )
    body = "".join(
        line for line in body.splitlines(keepends=True)
        if not property_pattern.match(line)
    )
    body = properties + body.lstrip("\n")
    return source[:node_start + 1] + "\n" + body + source[node_end:]


_DTS_TOKEN = re.compile(
    r'"(?:\\.|[^"\\])*"|[{}]|(?m:^[ \t]*compatible[ \t]*=[ \t]*(?:"[^"\n]+"[ \t\n]*,?[ \t\n]*)+;)'
)


def _vidc_banks(source: str) -> list[tuple[int, int]] | None:
    stack: list[tuple[int, tuple[str, ...], list[tuple[int, int]]]] = []
    vidc = None
    for token in _DTS_TOKEN.finditer(source):
        value = token.group()
        if value == "{":
            stack.append((token.end(), (), []))
        elif value == "}" and stack:
            start, compatible, banks = stack.pop()
            if "qcom,cliffs-vidc" in compatible:
                if vidc is not None or len(banks) != 5:
                    raise PipelineError("expected one Cliffs VIDC node with five context banks")
                vidc = banks
            if stack and any(name.startswith("qcom,vidc,cb-") for name in compatible):
                stack[-1][2].append((start, token.start()))
        elif value.lstrip().startswith("compatible") and stack:
            start, _, banks = stack[-1]
            stack[-1] = (start, tuple(re.findall(r'"([^"]+)"', value)), banks)
    return vidc


def _vidc_fastmap_dts(source: str) -> str:
    for start, end in reversed(_vidc_banks(source) or []):
        body = source[start:end]
        cells = _property_cells(body, "qcom,iommu-dma-addr-pool")
        if not cells or len(cells) != 2:
            raise PipelineError("Cliffs VIDC context bank has no valid DMA address pool")
        body = re.sub(r"(?m)^[ \t]*qcom,iommu-(?:dma|geometry)\s*=\s*[^;]+;[ \t]*\n?",
                      "", body)
        geometry = " ".join(f"0x{cell:x}" for cell in cells)
        properties = f'\n\tqcom,iommu-dma = "fastmap";\n\tqcom,iommu-geometry = <{geometry}>;'
        source = source[:start] + properties + body + source[end:]
    return source


def _validate_vidc_fastmap(source: str, index: int) -> bool:
    banks = _vidc_banks(source)
    if banks is None:
        return False
    for start, end in banks:
        body = source[start:end]
        pool = _property_cells(body, "qcom,iommu-dma-addr-pool")
        if not pool or len(pool) != 2 or _property_string(body, "qcom,iommu-dma") != "fastmap" or \
                _property_cells(body, "qcom,iommu-geometry") != pool:
            raise PipelineError(f"FDT {index} has invalid Cliffs VIDC fastmap properties")
    return True


def _validate_standard_ramoops(reserved: str, config: dict[str, Any]) -> None:
    address, size = _reservation_values(config, "ramoops_window")
    node = _node_body(reserved, "ramoops_region")
    if node is None:
        raise PipelineError("standard DT ramoops_region is missing")
    if _property_string(node, "compatible") != "ramoops":
        raise PipelineError("standard DT ramoops_region has an invalid compatible")
    if _property_string(node, "status") != "okay" or not re.search(r"(?m)^\s*no-map;", node):
        raise PipelineError("standard DT ramoops_region must be enabled and no-map")
    expected_reg = [address >> 32, address & 0xffffffff,
                    size >> 32, size & 0xffffffff]
    if _property_cells(node, "reg") != expected_reg:
        raise PipelineError(
            f"standard DT ramoops_region reg={_property_cells(node, 'reg')}, "
            f"expected {expected_reg}"
        )
    if _property_cells(node, "size") is not None or \
            re.search(r"(?m)^\s*alloc-ranges\s*=", node):
        raise PipelineError("standard DT ramoops_region must use reg, not dynamic allocation")
    expected = {
        "record-size": _config_int(config, "ramoops_record_size", 0x100000),
        "console-size": _config_int(config, "ramoops_console_size", 0x80000),
        "ftrace-size": _config_int(config, "ramoops_ftrace_size", 0),
        "pmsg-size": _config_int(config, "ramoops_pmsg_size", 0x80000),
        "mem-type": _config_int(config, "ramoops_mem_type", 2),
        "ecc-size": _config_int(config, "ramoops_ecc_size", 16),
        "max-reason": _config_int(config, "ramoops_max_reason", 4),
    }
    for name, value in expected.items():
        if _property_cells(node, name) != [value]:
            raise PipelineError(
                f"standard DT ramoops_region {name}={_property_cells(node, name)}, "
                f"expected {[value]}"
            )


def validate_reserved_memory(
    data: bytes,
    dtc: Path,
    config: dict[str, Any],
) -> int:
    reservations = _normalize_reservations(config)
    blobs = split_fdt_blob(data)
    found_cliffs_vidc = False
    with tempfile.TemporaryDirectory(prefix="fdt-verify-") as temporary:
        root = Path(temporary)
        for index, blob in enumerate(blobs):
            binary = root / f"{index}.dtb"
            binary.write_bytes(blob)
            result = run([str(dtc), "-I", "dtb", "-O", "dts", str(binary)], capture=True)
            reserved = _node_body(result.stdout, "reserved-memory")
            if reserved is None:
                raise PipelineError(f"FDT {index} has no /reserved-memory node")
            if _property_cells(reserved, "#address-cells") != [2] or \
                    _property_cells(reserved, "#size-cells") != [2]:
                raise PipelineError(f"FDT {index} /reserved-memory must use 64-bit cells")
            if config.get("standard_dt_ramoops"):
                _validate_standard_ramoops(reserved, config)
            if config.get("cvp_icc_paths"):
                _validate_cvp_icc(result.stdout, index)
            if config.get("vidc_fastmap"):
                found_cliffs_vidc |= _validate_vidc_fastmap(result.stdout, index)
            for bootargs in re.findall(r'(?m)^\s*bootargs\s*=\s*"([^"\n]*)";', result.stdout):
                remaining = set(bootargs.split()) & set(config.get("remove_bootargs", []))
                if remaining:
                    raise PipelineError(f"FDT {index} retains bootargs: {', '.join(sorted(remaining))}")
            for name, address, size in reservations:
                node = _node_body(reserved, f"{name}@{address:x}")
                if node is None:
                    raise PipelineError(f"FDT {index} lacks {name}@{address:x}")
                cells = _property_cells(node, "reg")
                expected = [address >> 32, address & 0xffffffff,
                            size >> 32, size & 0xffffffff]
                if cells != expected:
                    raise PipelineError(
                        f"FDT {index} {name} reg={cells}, expected {expected}"
                    )
                if re.search(r"(?m)^\s*(?:no-map|compatible)\s*(?:=|;)", node):
                    raise PipelineError(f"FDT {index} {name} must remain a plain reservation")
            if config.get("disable_dt_ramoops"):
                ramoops = _node_body(reserved, "ramoops_region")
                if ramoops is not None and _property_string(ramoops, "status") != "disabled":
                    raise PipelineError(
                        f"FDT {index} ramoops_region must be disabled when cmdline ramoops is used"
                    )
    if config.get("vidc_fastmap") and not found_cliffs_vidc:
        raise PipelineError("vendor_boot has no Cliffs VIDC node for fastmap")
    return len(blobs)


def validate_reserved_geometry(data: bytes, dtc: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="fdt-geometry-") as temporary:
        root = Path(temporary)
        for index, blob in enumerate(split_fdt_blob(data)):
            binary = root / f"{index}.dtb"
            binary.write_bytes(blob)
            result = run([str(dtc), "-I", "dtb", "-O", "dts", str(binary)], capture=True)
            reserved = _node_body(result.stdout, "reserved-memory")
            if reserved is None:
                raise PipelineError(f"FDT {index} has no /reserved-memory node")
            if _property_cells(reserved, "#address-cells") != [2] or \
                    _property_cells(reserved, "#size-cells") != [2]:
                raise PipelineError(f"FDT {index} /reserved-memory must use 64-bit cells")


def build_reserved_vendor_boot_dtb(
    source: Path,
    destination: Path,
    dtc: Path,
    fdtoverlay: Path,
    config: dict[str, Any],
) -> int:
    if not source.is_file():
        raise PipelineError(f"vendor_boot DTB input does not exist: {source}")
    if not dtc.is_file() or not fdtoverlay.is_file():
        raise PipelineError("kernel build is missing dtc or fdtoverlay")
    reservations = _normalize_reservations(config)
    original = source.read_bytes()
    blobs = split_fdt_blob(original)
    validate_reserved_geometry(original, dtc)
    if config.get("standard_dt_ramoops"):
        overlay_source = None
    else:
        node_source = "".join(_reservation_node(name, address, size)
                              for name, address, size in reservations)
        disable_dt_ramoops = ""
        if config.get("disable_dt_ramoops"):
            disable_dt_ramoops = (
                "  fragment@1 {\n"
                '    target-path = "/reserved-memory/ramoops_region";\n'
                "    __overlay__ {\n"
                '      status = "disabled";\n'
                "    };\n"
                "  };\n"
            )
        overlay_source = (
            "/dts-v1/;\n/plugin/;\n/ {\n"
            "  fragment@0 {\n"
            '    target-path = "/reserved-memory";\n'
            "    __overlay__ {\n"
            "      #address-cells = <2>;\n"
            "      #size-cells = <2>;\n"
            f"{node_source}"
            "    };\n"
            "  };\n"
            f"{disable_dt_ramoops}"
            "};\n"
        )
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="fdt-reserve-", dir=destination.parent) as temporary:
        root = Path(temporary)
        patched = []
        for index, blob in enumerate(blobs):
            base = root / f"base-{index}.dtb"
            result = root / f"reserved-{index}.dtb"
            base.write_bytes(blob)
            remove_bootargs = config.get("remove_bootargs", [])
            standard_ramoops = config.get("standard_dt_ramoops")
            if standard_ramoops or remove_bootargs or config.get("cvp_icc_paths") or config.get("vidc_fastmap"):
                source_dts = root / f"patched-{index}.dts"
                source_text = run([str(dtc), "-I", "dtb", "-O", "dts", str(base)],
                                  capture=True).stdout
                source_text = _remove_bootargs(source_text, remove_bootargs)
                if standard_ramoops:
                    source_text = _standard_ramoops_dts(source_text, config)
                if config.get("cvp_icc_paths"):
                    source_text = _standard_cvp_icc_dts(source_text)
                if config.get("vidc_fastmap"):
                    source_text = _vidc_fastmap_dts(source_text)
                source_dts.write_text(source_text)
                patched_base = result if standard_ramoops else root / f"patched-{index}.dtb"
                run([str(dtc), "-@", "-I", "dts", "-O", "dtb", "-o", str(patched_base),
                     str(source_dts)])
                base = patched_base
            if not standard_ramoops:
                source_dts = root / "reservations.dtso"
                overlay = root / "reservations.dtbo"
                source_dts.write_text(overlay_source)
                run([str(dtc), "-@", "-I", "dts", "-O", "dtb", "-o", str(overlay),
                     str(source_dts)])
                run([str(fdtoverlay), "-i", str(base), "-o", str(result), str(overlay)])
            patched.append(result.read_bytes())
        combined = b"".join(patched)
        validate_reserved_memory(combined, dtc, config)
        temporary_output = root / "vendor_boot.dtb"
        temporary_output.write_bytes(combined)
        temporary_output.replace(destination)
    return len(blobs)
