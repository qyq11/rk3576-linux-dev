#!/usr/bin/env bash
set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1

# 内核没有改动时，复用已核对的内核和系统目录，更新板级设置后重新生成整机镜像。
if [[ $# != 1 || $1 != /* ]]; then
    printf 'Usage: bash refresh_image.sh /absolute/path/update.img\n' >&2
    exit 2
fi
test "${WSL_DISTRO_NAME:-}" = RK3576-Build-22.04
test "$(id -un)" = qyq
entry=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
project=$(realpath "$entry/../..")
sdk=${RK_SYSTEM_SDK_DIR:-/home/qyq/TaishanPi-3-Linux}
sdk=$(realpath "$sdk")
rootfs=$sdk/ubuntu/binary
output=$1
test ! -e "$output"
test "$(realpath "$rootfs")" = "$sdk/ubuntu/binary"
test -f "$rootfs/etc/os-release"
test "$(git -C "$sdk/kernel-6.1" rev-parse HEAD)" = bf3e03f69e6a3b766dc6356a7475e8ad64a48a98
git -C "$sdk/kernel-6.1" apply --check --reverse "$project/04_references/preempt_rt/tspi_6.1.99_rt36_candidate.patch"
cmp "$sdk/kernel-6.1/.config" "$entry/configs/kernel.config"
test -d "$sdk/output/kernel-modules/lib/modules/6.1.99-rt36-tspi"
test -z "$(findmnt -rn -o TARGET | awk -v root="$rootfs/" 'index($0,root)==1')"
test ! -e "$rootfs/tmp/chroot-script.sh"
test ! -e "$rootfs/config"
test ! -e "$rootfs/tmp/rk3576-environment-refresh.sh"
mkdir -p "$(dirname "$output")"
export RK_SYSTEM_EVIDENCE_DIR=${RK_SYSTEM_EVIDENCE_DIR:-$(dirname "$output")/checks}
test "${RK_SYSTEM_EVIDENCE_DIR:0:1}" = /
mkdir -p "$RK_SYSTEM_EVIDENCE_DIR"

python3 "$entry/prepare_board_overlays.py" prepare "$sdk" "$RK_SYSTEM_EVIDENCE_DIR/board_overlays_prepare.json"
python3 "$entry/prepare_image_sources.py" "$sdk"
sudo update-binfmts --enable qemu-aarch64

# 只把安装脚本和服务定义交给已有ARM64系统目录，不执行上位机或硬件业务。
sudo install -d -m 0755 "$rootfs/config"
sudo install -m 0644 "$entry/rootfs/ssh-keygen-firstboot.service" "$rootfs/config/rk3576-ssh-keygen-firstboot.service"
sudo install -m 0755 "$entry/rootfs/setup-environment.sh" "$rootfs/tmp/rk3576-environment-refresh.sh"
sudo install -m 0755 "$entry/rootfs/rk3576-first-setup" "$rootfs/usr/local/sbin/rk3576-first-setup"
sudo touch "$rootfs/tmp/chroot-script.sh"
cleanup() {
    sudo rm -f "$rootfs/config/rk3576-ssh-keygen-firstboot.service" \
        "$rootfs/tmp/rk3576-environment-refresh.sh" "$rootfs/tmp/chroot-script.sh"
    sudo rmdir "$rootfs/config" 2>/dev/null || true
}
trap cleanup EXIT
sudo chroot "$rootfs" /bin/bash /tmp/rk3576-environment-refresh.sh
sudo chroot "$rootfs" /bin/bash -eu -c '
    usermod --password "!" root
    test -z "$(find /root/.ssh -name authorized_keys -type f -print 2>/dev/null)"
    test "$(getent passwd lckfb | cut -d: -f6)" = /home/rkshare/lckfb
    dpkg-query -W -f="\${binary:Package}\t\${Version}\n" > /usr/share/rk3576-image/installed-packages.tsv
    rm -f /etc/ssh/ssh_host_* /var/lib/samba/private/passdb.tdb /var/lib/samba/private/secrets.tdb
    : > /etc/machine-id
    rm -f /var/lib/systemd/random-seed
'
cleanup
trap - EXIT

cd "$sdk/ubuntu"
taskset -c "${RK_SYSTEM_CPUSET:-0-7}" ./mk-image.sh
cd "$sdk"
taskset -c "${RK_SYSTEM_CPUSET:-0-7}" ./build.sh firmware
if ! grep -q '^RK_UPDATE=y' output/.config; then
    ./build.sh updateimg
fi
bash "$entry/sync_boot_image.sh"
bash "$entry/finish_image.sh"
sudo python3 "$entry/verify_image_files.py" "$sdk" "$RK_SYSTEM_EVIDENCE_DIR/packed_image_file_verification.json"
test -s "$sdk/rockdev/update.img"
cp --dereference --sparse=always "$sdk/rockdev/update.img" "$output"
sha256sum "$output"
printf 'SYSTEM_IMAGE_REFRESH_EXIT=0\n'
