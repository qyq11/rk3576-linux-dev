#!/usr/bin/env bash
set -euo pipefail

# 厂家生成头文件包时可能重新生成Image；确保boot.img使用同一轮的内核、设备树和资源。
sdk=${RK_SYSTEM_SDK_DIR:-/home/qyq/TaishanPi-3-Linux}
scratch=$(mktemp -d /tmp/rk3576-boot-sync-XXXXXX)
trap 'rm -f "$scratch/Image" "$scratch/board.dtb" "$scratch/resource.img"; rmdir "$scratch"' EXIT
matches() {
    dumpimage -T flat_dt -p 0 -o "$scratch/board.dtb" "$sdk/rockdev/boot.img" >/dev/null
    dumpimage -T flat_dt -p 1 -o "$scratch/Image" "$sdk/rockdev/boot.img" >/dev/null
    dumpimage -T flat_dt -p 2 -o "$scratch/resource.img" "$sdk/rockdev/boot.img" >/dev/null
    cmp -s "$scratch/Image" "$sdk/kernel-6.1/arch/arm64/boot/Image" \
        && cmp -s "$scratch/board.dtb" "$sdk/kernel-6.1/arch/arm64/boot/dts/rockchip/tspi-3m-rk3576-panfrost.dtb" \
        && cmp -s "$scratch/resource.img" "$sdk/kernel-6.1/resource.img"
}
if ! matches; then
    printf '启动镜像与本轮编译产物有差异，重新生成匹配的boot.img和整机打包。\n'
    cd "$sdk"
    taskset -c "${RK_SYSTEM_CPUSET:-0-7}" ./build.sh kernel
    matches
    taskset -c "${RK_SYSTEM_CPUSET:-0-7}" ./build.sh firmware
    if ! grep -q '^RK_UPDATE=y' output/.config; then
        ./build.sh updateimg
    fi
fi
printf 'BOOT_COMPONENTS_MATCH_CURRENT_BUILD=passed\n'
