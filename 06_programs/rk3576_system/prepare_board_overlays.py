#!/usr/bin/env python3
"""把已核对的引脚配置装入新镜像，不操作板卡，也不启动任何收发程序。"""
from pathlib import Path
import configparser
import hashlib
import json
import shutil
import struct
import subprocess
import sys
import tempfile


OVERLAYS = (
    ("can0_m2.dts", "tspi-3m-can0-m2.dtbo", "CAN0的7脚接收和11脚发送"),
    ("uart_header_five.dts", "tspi-3m-uart-header-five.dtbo", "五组串口发送和接收引脚"),
    ("uart3_485_gpio_pin12.dts", "tspi-3m-uart3-485-gpio-pin12.dtbo", "关闭12脚PWM，供程序申请普通GPIO"),
)
KERNEL_DTB = "kernel-6.1/arch/arm64/boot/dts/rockchip/tspi-3m-rk3576-panfrost.dtb"
SCOPE = "只核对镜像文件与设备树合并结果；新镜像启动及目标新板的GPIO电平、外部通信仍待验证，旧板用户实测结果另记。"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(command):
    subprocess.run([str(value) for value in command], check=True)


def sdk_path(value):
    path = Path(value).resolve()
    if not (path / "device/rockchip/common/scripts/build.sh").is_file():
        raise ValueError("没有找到官方SDK构建入口，停止配置。")
    return path


def safe_root(sdk, value):
    root = Path(value).resolve()
    root.relative_to(sdk)
    if root == sdk or not (root / "etc/os-release").is_file():
        raise ValueError("目标必须是本SDK生成的根文件系统目录。")
    if not (root / "usr/share/rk3576-image/environment.txt").is_file():
        raise ValueError("目标没有本项目的镜像标记，停止安装。")
    return root


def assets_path(sdk):
    return sdk / "output/rk3576-board-overlays"


def load_manifest(sdk):
    assets = assets_path(sdk)
    manifest = json.loads((assets / "manifest.json").read_text())
    expected = [item[1] for item in OVERLAYS]
    if [item["output"] for item in manifest["overlays"]] != expected:
        raise ValueError("叠加配置素材清单与本脚本不同。")
    for item in manifest["overlays"]:
        if digest(assets / item["output"]) != item["sha256"]:
            raise ValueError("叠加配置文件指纹不一致：" + item["output"])
    return manifest


def read_dtb(path):
    """读取设备树属性，供完整对照；不把符号名称当作引脚配置已正确的证据。"""
    data = path.read_bytes()
    magic, total, offset, strings_offset, reserve, version, compatible, cpu, strings_size, structure_size = struct.unpack_from(">10I", data)
    if magic != 0xD00DFEED or total > len(data):
        raise ValueError("设备树头部不完整：" + str(path))
    strings = data[strings_offset:strings_offset + strings_size]
    position, stack, properties = offset, [], {}
    while position < offset + structure_size:
        token = struct.unpack_from(">I", data, position)[0]
        position += 4
        if token == 1:
            end = data.index(b"\0", position)
            stack.append(data[position:end].decode())
            position = (end + 4) & ~3
        elif token == 2:
            stack.pop()
        elif token == 3:
            length, name_offset = struct.unpack_from(">2I", data, position)
            position += 8
            name_end = strings.index(b"\0", name_offset)
            name = strings[name_offset:name_end].decode()
            node = "/" + "/".join(stack[1:])
            properties[(node, name)] = data[position:position + length]
            position = (position + length + 3) & ~3
        elif token == 4:
            continue
        elif token == 9:
            return properties
        else:
            raise ValueError("设备树结构标记不正确。")
    raise ValueError("设备树缺少结束标记。")


def validate_merge(sdk, overlay_paths, add_check):
    base = sdk / KERNEL_DTB
    overlay_paths = list(overlay_paths)
    project_names = {item[1] for item in OVERLAYS}
    existing = [path for path in overlay_paths if path.name not in project_names]
    tool = sdk / "kernel-6.1/scripts/dtc/fdtoverlay"
    command = str(tool) if tool.is_file() else "fdtoverlay"
    with tempfile.TemporaryDirectory(prefix="rk3576-board-dtb-") as directory:
        # 厂商原有启用项先组成对照，再确认本项目只改变约定的引脚属性。
        baseline = Path(directory) / "baseline.dtb"
        if existing:
            run([command, "-i", base, "-o", baseline, *existing])
        else:
            baseline = base
        original = read_dtb(baseline)
        symbols = {name: value.rstrip(b"\0").decode() for (node, name), value in original.items() if node == "/__symbols__"}
        candidate = Path(directory) / "candidate.dtb"
        run([command, "-i", base, "-o", candidate, *overlay_paths])
        merged = read_dtb(candidate)
    allowed = set()

    def expect(symbol, name, value):
        node = symbols[symbol]
        actual = merged.get((node, name))
        allowed.add((node, name))
        add_check("device_tree:" + symbol + ":" + name, actual == value,
                  {"node": node, "actual_hex": actual.hex() if actual is not None else None, "expected_hex": value.hex()})

    pin_groups = {
        "uart3": ("uart3m0_xfer", [(3, 1, 9), (3, 0, 9)]),
        "uart4": ("uart4m0_xfer", [(2, 25, 9), (2, 24, 9)]),
        "uart7": ("uart7m0_xfer", [(2, 15, 9), (2, 14, 9)]),
        "uart8": ("uart8m1_xfer", [(2, 7, 9), (2, 6, 9)]),
        "uart9": ("uart9m0_xfer", [(2, 16, 9), (2, 17, 9)]),
        "can0": ("can0m2_pins", [(4, 6, 13), (4, 4, 13)]),
    }
    for symbol, (pin_symbol, expected_pins) in pin_groups.items():
        expect(symbol, "status", b"okay\0")
        expect(symbol, "pinctrl-names", b"default\0")
        pin_node = symbols[pin_symbol]
        expect(symbol, "pinctrl-0", original[(pin_node, "phandle")])
        data = merged[(pin_node, "rockchip,pins")]
        cells = struct.unpack(">" + "I" * (len(data) // 4), data)
        actual_pins = [tuple(cells[index:index + 3]) for index in range(0, len(cells), 4)]
        add_check("pin_assignment:" + symbol, actual_pins == expected_pins, actual_pins)
    for symbol in ("i2c7", "i2c8", "pwm1_6ch_1"):
        expect(symbol, "status", b"disabled\0")
    spi_node = symbols["spi1"]
    allowed.add((spi_node + "/spidev@1", "status"))
    add_check("device_tree:spi1:second_device_disabled", merged.get((spi_node + "/spidev@1", "status")) == b"disabled\0", spi_node)
    expect("spi1", "pinctrl-0", b"".join(original[(symbols[name], "phandle")] for name in ("spi1m1_csn0", "spi1m1_pins")))
    differences = sorted(f"{node}:{name}" for node, name in original.keys() | merged.keys()
                         if original.get((node, name)) != merged.get((node, name)) and (node, name) not in allowed)
    add_check("device_tree:no_unrelated_changes", not differences, differences)


def read_ini(path):
    parser = configparser.ConfigParser(interpolation=None, strict=True)
    parser.read_string(path.read_text())
    return parser


def enabled_sections(parser):
    import re
    names = [name for name in parser.sections() if name.endswith(".dtbo") and parser.get(name, "enabled", fallback="false").strip().lower() == "true"]
    if any(not re.fullmatch(r"[A-Za-z0-9_.+-]+\.dtbo", name) for name in names):
        raise ValueError("启用项必须是当前叠加目录中的简单文件名。")
    return names


def check_rootfs(sdk, root):
    checks = []

    def add(name, passed, actual):
        checks.append({"name": name, "passed": bool(passed), "actual": actual})

    manifest = load_manifest(sdk)
    target = root / "boot/overlays"
    for item in manifest["overlays"]:
        path = target / item["output"]
        actual = digest(path) if path.is_file() else None
        add("overlay_hash:" + item["output"], actual == item["sha256"], actual)
    parser = read_ini(target / "overlays.ini")
    enabled = enabled_sections(parser)
    expected = [item[1] for item in OVERLAYS]
    for name in expected:
        add("overlay_enabled:" + name, name in enabled, parser.get(name, "enabled", fallback=None))
    rows = (target / ".ubootenv").read_text().splitlines()
    loading = [line.split("=", 1)[1].split() for line in rows if line.startswith("overlays=")]
    add("overlay_boot_list", loading == [enabled], loading)
    add("enabled_overlay_files_exist", all((target / name).is_file() for name in enabled), enabled)
    metadata_path = root / "usr/share/rk3576-image/board-overlays.json"
    metadata = json.loads(metadata_path.read_text()) if metadata_path.is_file() else {}
    add("overlay_metadata", metadata.get("overlays") == manifest["overlays"] and metadata.get("enabled_overlays") == enabled, str(metadata_path.relative_to(root)))
    ovtree = root / "usr/local/bin/ovtree"
    header = ovtree.read_bytes()[:20] if ovtree.is_file() else b""
    add("overlay_tool_arm64", len(header) == 20 and header[:6] == b"\x7fELF\x02\x01" and struct.unpack_from("<H", header, 18)[0] == 183 and bool(ovtree.stat().st_mode & 0o111), str(ovtree.relative_to(root)))
    if all((target / name).is_file() for name in enabled):
        validate_merge(sdk, [target / name for name in enabled], add)
    return {"scope": SCOPE, "passed": sum(c["passed"] for c in checks), "failed": sum(not c["passed"] for c in checks), "checks": checks}


def prepare(sdk):
    # 此阶段从原工程调用；安装阶段的脚本副本只读取SDK内已编译素材。
    source = Path(__file__).resolve().parent / "configs"
    assets = assets_path(sdk)
    assets.mkdir(parents=True, exist_ok=True)
    rows = []
    for filename, output, description in OVERLAYS:
        original = source / filename
        temporary = assets / (output + ".partial")
        run(["dtc", "-@", "-I", "dts", "-O", "dtb", "-o", temporary, original])
        read_dtb(temporary)
        temporary.replace(assets / output)
        rows.append({"source": filename, "source_sha256": digest(original), "output": output, "sha256": digest(assets / output), "description": description})
    manifest = {"schema": 1, "scope": SCOPE, "overlays": rows, "default_enabled": [row[1] for row in OVERLAYS]}
    (assets / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    return {"scope": "只编译三份叠加配置；在根文件系统安装阶段再与本轮基准设备树核对。", "passed": len(rows), "failed": 0, "overlays": rows}


def install_rootfs(sdk, root):
    manifest = load_manifest(sdk)
    assets = assets_path(sdk)
    target = root / "boot/overlays"
    if not (target / "overlays.ini").is_file():
        raise ValueError("官方叠加配置尚未安装；请在92-overlays.sh之后调用。")
    original = (target / "overlays.ini").read_text()
    # 仅替换本项目的三个条目，厂商显示配置及原有说明保持原样。
    import re
    for _, name, _ in OVERLAYS:
        original = re.sub(r"(?ms)^\[" + re.escape(name) + r"\][ \t]*\n.*?(?=^\[|\Z)", "", original)
    original = original.replace("# 本项目默认启用的引脚配置；实际外部功能仍按记录逐项验证。\n", "")
    buffer = original.rstrip() + "\n\n# 本项目默认启用的引脚配置；实际外部功能仍按记录逐项验证。\n"
    for item in manifest["overlays"]:
        shutil.copyfile(assets / item["output"], target / item["output"])
        (target / item["output"]).chmod(0o644)
        buffer += f"\n[{item['output']}]\nenabled = true\nname_zh = {item['description']}\nname_en = {item['output']}\ndesc_zh = 仅设置控制器与引脚，不自动收发或保持GPIO输出\n"
    parser = configparser.ConfigParser(interpolation=None, strict=True)
    parser.read_string(buffer)
    enabled = enabled_sections(parser)
    preliminary = []
    validate_merge(sdk, [target / name for name in enabled], lambda name, passed, actual: preliminary.append({"name": name, "passed": bool(passed), "actual": actual}))
    if any(not row["passed"] for row in preliminary):
        raise ValueError("叠加配置与本轮设备树的属性检查不通过：" + json.dumps([row for row in preliminary if not row["passed"]], ensure_ascii=False))
    (target / "overlays.ini").write_text(buffer)
    (target / ".ubootenv").write_text("# 由本项目镜像构建生成，保留所有已启用配置。\noverlays=" + " ".join(enabled) + "\n")
    for name in ("overlays.ini", ".ubootenv"):
        (target / name).chmod(0o644)
    ovtree = sdk / "app/ovtree/ovtree"
    if ovtree.is_file():
        destination = root / "usr/local/bin/ovtree"
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ovtree, destination)
        destination.chmod(0o755)
    metadata = {**manifest, "enabled_overlays": enabled, "base_dtb_sha256": digest(sdk / KERNEL_DTB), "device_tree_checks": preliminary}
    (root / "usr/share/rk3576-image/board-overlays.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n")
    return check_rootfs(sdk, root)


def main():
    if len(sys.argv) not in (4, 5) or sys.argv[1] not in ("prepare", "install-rootfs", "check"):
        raise SystemExit("用法：prepare_board_overlays.py prepare SDK 报告.json；或 install-rootfs/check SDK 根文件系统 报告.json")
    mode = sys.argv[1]
    sdk = sdk_path(sys.argv[2])
    if mode == "prepare":
        if len(sys.argv) != 4:
            raise SystemExit("prepare只接收SDK和报告路径。")
        result = prepare(sdk)
    else:
        if len(sys.argv) != 5:
            raise SystemExit("安装或检查需要根文件系统和报告路径。")
        root = safe_root(sdk, sys.argv[3])
        result = install_rootfs(sdk, root) if mode == "install-rootfs" else check_rootfs(sdk, root)
    report = Path(sys.argv[-1])
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(f"BOARD_OVERLAYS_{mode.upper().replace('-', '_')}_CHECKS={result['passed']} FAILED={result['failed']}")
    raise SystemExit(1 if result["failed"] else 0)


if __name__ == "__main__":
    main()
