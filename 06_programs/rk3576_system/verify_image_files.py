#!/usr/bin/env python3
"""只读核对根文件系统镜像的内容、权限、启用链接和新板身份准备。"""
from pathlib import Path
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile

from image_check_helpers import confined_path, effective_getty_command, root_password_locked

if os.geteuid() != 0:
    raise SystemExit("请通过sudo运行，以只读方式核对系统中仅root可读的配置。")
sdk = Path(sys.argv[1]).resolve()
report = Path(sys.argv[2])
root = sdk / "ubuntu/binary"
image = sdk / "ubuntu/ubuntu-rootfs.img"
assert root.is_dir() and image.is_file()
files = [
    "etc/os-release", "etc/passwd", "etc/machine-id", "etc/samba/smb.conf",
    "etc/NetworkManager/system-connections/rk3576-direct.nmconnection",
    "etc/netplan/90-rk3576-image.yaml",
    "etc/ssh/sshd_config", "etc/ssh/sshd_config.d/20-rk3576-root-password.conf",
    "etc/systemd/system/ssh-keygen-firstboot.service",
    "usr/local/sbin/rk3576-first-setup", "usr/share/rk3576-image/environment.txt",
    "usr/share/rk3576-image/installed-packages.tsv",
    "usr/share/rk3576-image/board-overlays.json",
    "usr/sbin/sshd", "usr/sbin/smbd", "usr/bin/cyclictest", "usr/local/bin/ovtree",
    "boot/overlays/overlays.ini", "boot/overlays/.ubootenv",
    "boot/overlays/tspi-3m-uart-header-five.dtbo",
    "boot/overlays/tspi-3m-can0-m2.dtbo",
    "boot/overlays/tspi-3m-uart3-485-gpio-pin12.dtbo",
]
for unit in ("getty@tty1.service", "serial-getty@ttyFIQ0.service"):
    _, sources = effective_getty_command(root, unit)
    files += sources
module_dir = confined_path(root, "lib/modules")
files += [str(path.relative_to(root)) for path in sorted(module_dir.rglob("*.ko"))]
checks = []


def check(name, passed, **actual):
    checks.append({"name": name, "passed": bool(passed), **actual})


def image_stat(relative):
    # 不使用-w参数，也不挂载镜像；缺失文件时debugfs可能仍返回0，故解析inode而不只看退出码。
    result = subprocess.run(["debugfs", "-R", f"stat /{relative}", str(image)], capture_output=True, text=True)
    info = re.search(r"Inode:\s+\d+\s+Type:\s+(\w+)\s+Mode:\s+([0-7]+)", result.stdout)
    owner = re.search(r"User:\s+(\d+)\s+Group:\s+(\d+)", result.stdout)
    link = re.search(r'Fast link dest:\s+"(.*)"', result.stdout)
    if not info or not owner:
        return None
    return {"type": info[1], "mode": int(info[2], 8), "uid": int(owner[1]), "gid": int(owner[2]),
            "target": link[1] if link else None}


with tempfile.TemporaryDirectory(prefix="rk3576-image-check-") as directory:
    for index, relative in enumerate(dict.fromkeys(files)):
        output = Path(directory) / str(index)
        source = confined_path(root, relative)
        physical = source.relative_to(root)
        result = subprocess.run(["debugfs", "-R", f"dump /{physical} {output}", str(image)], capture_output=True, text=True)
        expected = hashlib.sha256(source.read_bytes()).hexdigest() if source.is_file() else None
        actual = hashlib.sha256(output.read_bytes()).hexdigest() if output.is_file() else None
        check("file:" + relative, expected is not None and result.returncode == 0 and actual == expected, path=relative, sha256=actual)
        source_stat = source.stat() if source.is_file() else None
        packed_stat = image_stat(physical)
        expected_stat = {"type": "regular", "mode": stat.S_IMODE(source_stat.st_mode), "uid": source_stat.st_uid,
                         "gid": source_stat.st_gid} if source_stat else None
        actual_stat = {name: packed_stat[name] for name in ("type", "mode", "uid", "gid")} if packed_stat else None
        check("metadata:" + relative, expected_stat is not None and expected_stat == actual_stat, path=relative, metadata=actual_stat)

    # 只报告锁定和一致性布尔值，临时认证文件在退出时移除，不保存或打印密码摘要。
    shadow = Path(directory) / "shadow-check"
    result = subprocess.run(["debugfs", "-R", f"dump /etc/shadow {shadow}", str(image)], capture_output=True, text=True)
    packed_shadow = shadow.read_bytes() if shadow.is_file() else b""
    source_shadow = confined_path(root, "etc/shadow").read_bytes()
    check("root_password_locked_before_setup", result.returncode == 0 and root_password_locked(packed_shadow)
          and packed_shadow == source_shadow, locked=root_password_locked(packed_shadow), content_matches_source=packed_shadow == source_shadow)

for relative in ("home/rkshare", "home/rkshare/lckfb", "home/rkshare/programs"):
    source = confined_path(root, relative)
    value = source.stat()
    expected = {"type": "directory", "mode": stat.S_IMODE(value.st_mode), "uid": value.st_uid, "gid": value.st_gid}
    actual = image_stat(source.relative_to(root))
    actual = {name: actual[name] for name in ("type", "mode", "uid", "gid")} if actual else None
    check("directory:" + relative, expected == actual, metadata=actual)

# 显式核对启动链接，不能只核对源目录或被链接到的服务内容。
links = ["lib", "var/lib/dbus/machine-id", "etc/systemd/system/ssh.service.requires/ssh-keygen-firstboot.service"]
links += [f"etc/systemd/system/multi-user.target.wants/{name}.service" for name in
          ("ssh", "smbd", "nmbd", "NetworkManager", "chrony", "ssh-keygen-firstboot")]
for folder in ("etc/systemd/system/getty.target.wants", "etc/systemd/system/multi-user.target.wants"):
    for unit in ("getty@tty1.service", "serial-getty@ttyFIQ0.service"):
        path = root / folder / unit
        if path.is_symlink():
            links.append(str(path.relative_to(root)))
for relative in dict.fromkeys(links):
    source = root / relative
    expected = os.readlink(source) if source.is_symlink() else None
    packed = image_stat(relative)
    check("symlink:" + relative, expected is not None and packed is not None
          and packed["type"] == "symlink" and packed["target"] == expected, target=packed.get("target") if packed else None)

absent = [
    "home/lckfb", "var/lib/samba/private/passdb.tdb", "var/lib/samba/private/secrets.tdb",
    "var/lib/systemd/random-seed", "root/.ssh/authorized_keys", "home/rkshare/lckfb/.ssh/authorized_keys",
    "etc/systemd/system/serial-getty@ttyFIQ0.service.d/autologin.conf",
]
absent += [f"etc/ssh/ssh_host_{kind}_key{suffix}" for kind in ("rsa", "ecdsa", "ed25519", "dsa") for suffix in ("", ".pub")]
for relative in absent:
    exists = image_stat(relative) is not None
    check("absent:" + relative, not exists, absent=not exists)

result = {"scope": "只读核对实际根文件系统镜像的关键文件、权限、服务链接和身份准备；未启动RK系统",
          "passed": sum(c["passed"] for c in checks), "failed": sum(not c["passed"] for c in checks), "checks": checks}
report.parent.mkdir(parents=True, exist_ok=True)
report.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
print(f"PACKED_IMAGE_FILE_CHECKS={result['passed']} FAILED={result['failed']}")
raise SystemExit(0 if result["failed"] == 0 else 1)
