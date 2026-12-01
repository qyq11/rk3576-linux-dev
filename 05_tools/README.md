# 本机工具与独立硬件实验

本目录的安装包/工具本体只在本地保留。正式应用源码在06_programs；这里的tests用于接口、系统能力和上位机测试。

[返回上级说明](../README.md)

## 文件用途

| 文件或目录 | 用途 |
| --- | --- |
| [tests/](tests/README.md) | GPIO、UART、CAN、实时内核和上位机测试；源码、脚本及说明随Git保存，用户提供的已编译工具本体仅在本地保留。 |
| [drivers/](drivers/README.md) | 电脑侧驱动相关本地工具。 |
| [flash/](flash/README.md) | 烧录工具。 |
| [terminal/](terminal/README.md) | SSH、串口和终端相关工具。 |
| [virtualization/](virtualization/README.md) | 虚拟化相关本地工具。 |
| `toolchains/` | 泰山派 RK3576 的 ARM64 交叉编译工具包，保存在本机。见下方使用说明。 |

本次只为工具目录放行README；安装包和解压内容仍按根忽略规则留在本机。恢复RK所需的正式镜像、配置和必要包放[07_backups](../07_backups/README.md)。

<a id="rk3576-gcc-gpio-v2"></a>
## RK3576 交叉编译工具包

在电脑的 WSL 里用这个工具包编译 C 或 C++ 程序，生成可供 RK3576 板端 Linux 使用的 ARM64 可执行文件。工具包使用泰山派 SDK 的 GCC/G++ 10.3.1。GPIO（通用输入输出引脚）头文件来自该 SDK 的 Linux 6.1.99 内核，支持 GPIO v2。压缩包按本机工具管理约定保存在以下路径，换电脑时需要复制这个文件。

    05_tools/toolchains/gcc-arm-10.3-2021.07-x86_64-aarch64-none-linux-gnu.tar.gz

压缩包的 SHA-256 文件校验值如下。

    c2bc74d78c82cc61b34c499e2aa2217f6ccb2cfbc976afcbb1e78656808c0ee8

在 x86_64 电脑的 WSL 中进入项目根目录，再解包到 WSL 的 Linux 用户目录。修正版解包后的目录名带有 `-rk3576-gpio-v2`。用下列命令检查版本和 GPIO v2 声明。

~~~bash
archive="$PWD/05_tools/toolchains/gcc-arm-10.3-2021.07-x86_64-aarch64-none-linux-gnu.tar.gz"
install_dir="$HOME/rk3576-tools"
mkdir -p "$install_dir"
tar -xzf "$archive" -C "$install_dir"

toolchain="$install_dir/gcc-arm-10.3-2021.07-x86_64-aarch64-none-linux-gnu-rk3576-gpio-v2"
gcc="$toolchain/bin/aarch64-none-linux-gnu-gcc"
"$gcc" -dumpfullversion
printf '#include <linux/gpio.h>\n' | "$gcc" -x c -E -dM - | grep '^#define GPIO_V2_GET_LINE_IOCTL '
~~~

第一条检查应输出 `10.3.1`，第二条应找到 `GPIO_V2_GET_LINE_IOCTL`。编译 C++ 时调用同一 `bin` 目录下的 `aarch64-none-linux-gnu-g++`。

下面以 I485 调试程序为例。把 `/path/to/rs485TestCopy.c` 换成源码实际路径。最后一条命令应显示 `ELF64` 和 `AArch64`，分别表示 64 位 Linux 可执行文件格式和 RK3576 使用的处理器架构。

~~~bash
mkdir -p temp/rs485
"$gcc" -std=gnu11 -O2 -Wall -Wextra /path/to/rs485TestCopy.c -o temp/rs485/rs485TestCopy
"$toolchain/bin/aarch64-none-linux-gnu-readelf" -h temp/rs485/rs485TestCopy
~~~

这份源码已在 WSL 编译及链接通过。板端启动、方向控制和实际 RS485 收发待验证。[工具包变更及编译记录](../02_records/20261021_ai_workflow.md#rk3576-gpio-v2-toolchain-20261201)
