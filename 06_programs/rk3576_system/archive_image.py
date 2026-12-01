#!/usr/bin/env python3
"""核对整机镜像内部内容后，保存一份新的正式归档；不覆盖旧归档。"""
from datetime import datetime, timezone
from pathlib import Path
import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile

from image_check_helpers import confined_path


def digest(path):
    value = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def describe(path):
    path = Path(path)
    return {"file": path.name, "bytes": path.stat().st_size, "sha256": digest(path)}


def require_same(left, right, label):
    a, b = describe(left), describe(right)
    if a["bytes"] != b["bytes"] or a["sha256"] != b["sha256"]:
        raise RuntimeError(f"{label}与本轮输入不一致，停止归档。")
    return {"name": label, "passed": True, "bytes": a["bytes"], "sha256": a["sha256"]}


def run(arguments, log):
    result = subprocess.run([str(part) for part in arguments], capture_output=True, text=True)
    with log.open("a", encoding="utf-8") as output:
        output.write("$ " + " ".join(str(part) for part in arguments) + "\n")
        output.write(result.stdout + result.stderr + "\n")
    if result.returncode:
        raise RuntimeError(f"{Path(arguments[0]).name}返回{result.returncode}，见{log.name}。")
    return result.stdout


def main():
    if len(sys.argv) != 5:
        raise SystemExit("用法：archive_image.py SDK 新的绝对归档目录 检查报告目录 已输出的update.img")
    raw = [Path(value) for value in sys.argv[1:]]
    if not all(path.is_absolute() for path in raw):
        raise SystemExit("四个路径均须为绝对路径。")
    sdk, destination, evidence, update = [path.resolve() for path in raw]
    entry = Path(__file__).resolve().parent
    project = entry.parent.parent
    backup_root = (project / "07_backups/system_image").resolve()
    destination.relative_to(backup_root)
    if destination == backup_root or destination.exists():
        raise SystemExit("使用07_backups/system_image中的一个全新子目录，避免覆盖既有归档。")
    if not update.is_file() or not (sdk / "ubuntu/ubuntu-rootfs.img").is_file():
        raise SystemExit("本轮整机或根文件系统镜像不存在。")
    evidence.mkdir(parents=True, exist_ok=True)
    report_inputs = []
    for name in ("rootfs_content_verification.json", "packed_image_file_verification.json"):
        path = evidence / name
        report = json.loads(path.read_text())
        if report.get("failed") != 0 or report.get("passed", 0) <= 0:
            raise SystemExit(f"{name}尚未全部通过，停止归档。")
        report_inputs.append(describe(path))
    root = sdk / "ubuntu/binary"
    rootfs_image = sdk / "ubuntu/ubuntu-rootfs.img"
    checks = [require_same(update, sdk / "rockdev/update.img", "输出整机镜像")]
    with update.open("rb") as stream:
        if stream.read(4) != b"RKFW":
            raise SystemExit("整机镜像缺少RKFW文件头。")
    log = evidence / "image_archive_tools.log"
    if log.exists():
        raise SystemExit("归档日志已经存在，请使用新的检查报告目录或先核对本次状态。")
    pack_tools = sdk / "tools/linux/Linux_Pack_Firmware/rockdev"
    # 使用新Linux临时目录解包，不能在已有输出目录运行厂家unpack.sh中的清理命令。
    with tempfile.TemporaryDirectory(prefix="rk3576-image-archive-") as temporary:
        scratch = Path(temporary)
        unpack = scratch / "unpacked"
        unpack.mkdir()
        run([pack_tools / "rkImageMaker", "-unpack", update, unpack], log)
        run([pack_tools / "afptool", "-unpack", unpack / "firmware.img", unpack], log)
        packed_rootfs = unpack / "rootfs.img"
        if not packed_rootfs.is_file():
            candidates = list(unpack.rglob("rootfs.img"))
            if len(candidates) != 1:
                raise RuntimeError("无法唯一找到整机镜像内的rootfs.img。")
            packed_rootfs = candidates[0]
        checks.append(require_same(packed_rootfs, rootfs_image, "整机镜像内的根文件系统"))
        for filename in ("boot.img", "uboot.img", "MiniLoaderAll.bin", "parameter.txt"):
            packed = packed_rootfs.parent / filename
            if not packed.is_file():
                candidates = list(unpack.rglob(filename))
                if len(candidates) != 1:
                    raise RuntimeError(f"无法唯一找到整机镜像内的{filename}。")
                packed = candidates[0]
            checks.append(require_same(packed, sdk / "rockdev" / filename, "整机中的" + filename))

        fit_info = run(["dumpimage", "-l", sdk / "rockdev/boot.img"], log)
        (evidence / "boot_fit_information.txt").write_text(fit_info)
        components = (("0", "board.dtb", sdk / "kernel-6.1/arch/arm64/boot/dts/rockchip/tspi-3m-rk3576-panfrost.dtb"),
                      ("1", "Image", sdk / "kernel-6.1/arch/arm64/boot/Image"),
                      ("2", "resource.img", sdk / "kernel-6.1/resource.img"))
        for index, filename, compiled in components:
            extracted = scratch / filename
            run(["dumpimage", "-T", "flat_dt", "-p", index, "-o", extracted, sdk / "rockdev/boot.img"], log)
            checks.append(require_same(extracted, compiled, "启动镜像内的" + filename))
        # 先完成整机与启动镜像核对，再建立新归档，避免把半成品当作正式输入。
        destination.mkdir(parents=True)
        for filename in ("boot.img", "uboot.img", "MiniLoaderAll.bin", "parameter.txt"):
            shutil.copyfile(sdk / "rockdev" / filename, destination / filename)
        shutil.copyfile(scratch / "Image", destination / "Image")
        shutil.copyfile(scratch / "board.dtb", destination / "tspi-3m-rk3576-panfrost.dtb")
        shutil.copyfile(scratch / "resource.img", destination / "resource.img")

    for source, name in ((sdk / "output/.config", "system.config"),
                         (sdk / "kernel-6.1/.config", "kernel.config"),
                         (sdk / "output/update/Image/package-file", "package-file"),
                         (project / "07_backups/system_image/sources/manifest_pinned.xml", "manifest_pinned.xml"),
                         (root / "usr/share/rk3576-image/environment.txt", "environment.txt"),
                         (root / "usr/share/rk3576-image/installed-packages.tsv", "installed-packages.tsv"),
                         (root / "usr/share/rk3576-image/board-overlays.json", "board-overlays.json")):
        shutil.copyfile(source, destination / name)
    overlays = destination / "overlays"
    overlays.mkdir()
    source_overlays = root / "boot/overlays"
    for filename in ("overlays.ini", ".ubootenv", "tspi-3m-can0-m2.dtbo", "tspi-3m-uart-header-five.dtbo", "tspi-3m-uart3-485-gpio-pin12.dtbo"):
        shutil.copyfile(source_overlays / filename, overlays / filename)
    module_root = confined_path(root, "lib/modules")
    modules = sorted(module_root.rglob("*.ko"))
    if len(modules) != 157:
        raise RuntimeError(f"预期155个内核模块及2个附加无线模块，实际{len(modules)}个。")
    with tarfile.open(destination / "modules-6.1.99-rt36-tspi.tar.gz", "w:gz", dereference=False) as archive:
        archive.add(module_root, arcname="modules")
    shutil.copyfile(update, destination / "update.img")
    checks.append(require_same(destination / "update.img", update, "归档的展开镜像"))
    partial = destination / "update.img.gz.partial"
    with partial.open("wb") as output:
        result = subprocess.run(["pigz", "-p", "8", "-6", "-n", "-c", str(update)], stdout=output)
    if result.returncode or partial.stat().st_size >= 2 * 1024 ** 3:
        raise RuntimeError("压缩失败或压缩包超过2GiB，保留.partial供核对。")
    expanded_digest = hashlib.sha256()
    expanded_size = 0
    with gzip.open(partial, "rb") as stream:
        for block in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            expanded_digest.update(block)
            expanded_size += len(block)
    update_info = describe(destination / "update.img")
    if expanded_digest.hexdigest() != update_info["sha256"] or expanded_size != update_info["bytes"]:
        raise RuntimeError("压缩归档的解压流与完整镜像不一致。")
    partial.rename(destination / "update.img.gz")
    checks.append({"name": "压缩归档实际解压流", "passed": True, "bytes": expanded_size, "sha256": expanded_digest.hexdigest()})
    overlay_manifest = json.loads((destination / "board-overlays.json").read_text())
    source_files = sorted(path for path in entry.rglob("*") if path.is_file()
                          and (path.suffix in (".py", ".sh", ".dts", ".config", ".service") or path.name == "rk3576-first-setup")
                          and "__pycache__" not in path.parts)
    source_fingerprints = [{"path": str(path.relative_to(project)), "bytes": path.stat().st_size, "sha256": digest(path)} for path in source_files]
    patch = project / "04_references/preempt_rt/tspi_6.1.99_rt36_candidate.patch"
    source_fingerprints.append({"path": str(patch.relative_to(project)), "bytes": patch.stat().st_size, "sha256": digest(patch)})
    manifest = {
        "schema": 2, "prepared_at": datetime.now(timezone.utc).isoformat(),
        "board": "LCKFB TaishanPi 3M RK3576", "system": "Ubuntu 24.04 Server ARM64",
        "kernel": "6.1.99-rt36-tspi", "kernel_source_commit": "bf3e03f69e6a3b766dc6356a7475e8ad64a48a98",
        "manifest_commit": "36d3aadff62760df0a12ebcfcfa9d1373ef66654",
        "fixed_ipv4": "192.168.100.123/24", "interface": "end0", "samba_user": "root",
        "root_initial_password": "locked; set interactively on target with rk3576-first-setup",
        "update_header": "RKFW", "update_img": update_info,
        "compressed": describe(destination / "update.img.gz"), "rootfs": describe(rootfs_image),
        "kernel_modules": 155, "external_wifi_modules": 2,
        "default_overlays": overlay_manifest.get("default_enabled"),
        "boot_fit_components_verified": True, "packed_rootfs_matches_verified_rootfs": True,
        "compressed_stream_verified": True, "board_flashed": False, "board_verified": False,
        "scope": "系统目录、实际根文件系统镜像、最终整机打包及压缩恢复核对通过；未烧录，板端启动和硬件功能待验。",
        "verification_reports": report_inputs, "checks": checks,
        "source_input_fingerprints": source_fingerprints,
        "files": [{**describe(path), "file": str(path.relative_to(destination))} for path in sorted(destination.rglob("*")) if path.is_file()],
    }
    (destination / "image_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    sums = [f"{digest(path)}  {path.relative_to(destination)}" for path in sorted(destination.rglob("*")) if path.is_file() and path.name != "SHA256SUMS"]
    (destination / "SHA256SUMS").write_text("\n".join(sums) + "\n")
    result = {"scope": manifest["scope"], "passed": len(checks), "failed": 0, "checks": checks,
              "archive_directory": str(destination), "image_manifest_sha256": digest(destination / "image_manifest.json")}
    (evidence / "final_archive_verification.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(f"IMAGE_ARCHIVE_CHECKS={len(checks)} FAILED=0")
    print(f"ARCHIVE_DIRECTORY={destination}")
    print(f"UPDATE_SHA256={update_info['sha256']}")


if __name__ == "__main__":
    main()
