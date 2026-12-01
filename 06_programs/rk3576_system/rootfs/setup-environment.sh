#!/usr/bin/env bash
set -euo pipefail

# 本脚本只由系统镜像构建过程在新的根文件系统中调用。
test "$(id -u)" = 0
test -f /tmp/chroot-script.sh
export DEBIAN_FRONTEND=noninteractive
apt-get -o Dpkg::Use-Pty=0 install -y --no-install-recommends \
    samba openssh-server network-manager chrony rt-tests stress-ng \
    iproute2 iputils-ping ethtool lsof procps gpiod

getent passwd lckfb >/dev/null
install -d -o lckfb -g lckfb -m 0700 /home/rkshare
install -d -o lckfb -g lckfb -m 0750 /home/rkshare/programs

# 重编时也更新已有共享段；其他共享及全局设置保持原样。
python3 - <<'PY'
from pathlib import Path
import re

path = Path('/etc/samba/smb.conf')
current = path.read_text()
section = '''[rkshare]
    path = /home/rkshare
    browseable = yes
    read only = no
    guest ok = no
    valid users = root
    invalid users =
    create mask = 0600
    directory mask = 0700
'''
pattern = r'(?ms)^\s*\[rkshare\][^\n]*\n.*?(?=^\s*\[[^\n]+\]|\Z)'
if re.search(pattern, current, flags=re.I):
    current = re.sub(pattern, lambda _: section + '\n', current, flags=re.I)
else:
    current = current.rstrip() + '\n\n' + section
path.write_text(current)
PY
testparm -s >/dev/null
test "$(testparm -s --section-name=rkshare --parameter-name='valid users' 2>/dev/null)" = root
# 本共享清空继承的禁止账号列表，避免全局禁止root时仍无法登录。
test -z "$(testparm -s --section-name=rkshare --parameter-name='invalid users' 2>/dev/null)"

install -d -m 0755 /etc/ssh/sshd_config.d
cat > /etc/ssh/sshd_config.d/20-rk3576-root-password.conf <<'EOF'
# 新板现场设置root密码后，可直接远程登录；不允许空密码。
PermitRootLogin yes
PasswordAuthentication yes
PubkeyAuthentication yes
PermitEmptyPasswords no
EOF
chmod 0644 /etc/ssh/sshd_config.d/20-rk3576-root-password.conf

# 仅作用于本次生成的系统；首用通过lckfb登录并运行设置工具。
# 官方主脚本后面还会设置默认密码，最终清理步骤须再次锁定root。
usermod --password '!' root
install -d -m 0755 /etc/systemd/system/getty@tty1.service.d \
    /etc/systemd/system/serial-getty@ttyFIQ0.service.d
rm -f /etc/systemd/system/serial-getty@ttyFIQ0.service.d/autologin.conf
cat > /etc/systemd/system/getty@tty1.service.d/99-rk3576-password-login.conf <<'EOF'
# 屏幕终端等待账号和密码，不自动登录。
[Service]
ExecStart=
ExecStart=-/sbin/agetty --noclear - $TERM
EOF
cat > /etc/systemd/system/serial-getty@ttyFIQ0.service.d/99-rk3576-password-login.conf <<'EOF'
# 三针调试口保留1500000速率，等待账号和密码。
[Service]
ExecStart=
ExecStart=-/sbin/agetty --noclear %I 1500000 linux
EOF
chmod 0644 /etc/systemd/system/getty@tty1.service.d/99-rk3576-password-login.conf \
    /etc/systemd/system/serial-getty@ttyFIQ0.service.d/99-rk3576-password-login.conf
SYSTEMD_OFFLINE=1 systemctl enable getty@tty1.service serial-getty@ttyFIQ0.service

install -d -m 0700 /etc/NetworkManager/system-connections
cat > /etc/NetworkManager/system-connections/rk3576-direct.nmconnection <<'EOF'
[connection]
id=rk3576-direct
uuid=702e01e4-f710-52a3-a1b4-4e760868c376
type=ethernet
interface-name=end0
autoconnect=true
autoconnect-priority=100

[ethernet]

[ipv4]
method=manual
address1=192.168.100.123/24
never-default=true

[ipv6]
method=link-local
EOF
chmod 0600 /etc/NetworkManager/system-connections/rk3576-direct.nmconnection
install -d /etc/netplan
cat > /etc/netplan/90-rk3576-image.yaml <<'EOF'
network:
  version: 2
  renderer: NetworkManager
EOF
chmod 0600 /etc/netplan/90-rk3576-image.yaml
# 直接生成缺失的主机密钥，避免首次启动时重配置软件包并再次操作SSH服务。
install -m 0644 /config/rk3576-ssh-keygen-firstboot.service /etc/systemd/system/ssh-keygen-firstboot.service
SYSTEMD_OFFLINE=1 systemctl enable ssh-keygen-firstboot.service ssh.service smbd.service nmbd.service NetworkManager.service chrony.service

install -d /usr/share/rk3576-image
cat > /usr/share/rk3576-image/environment.txt <<'EOF'
RK3576 Ubuntu 24.04 Server with PREEMPT_RT 6.1.99-rt36-tspi
有线网口end0：192.168.100.123/24，不设置默认网关。
共享目录：/home/rkshare；用户主目录：/home/rkshare/lckfb。
SSH、Samba、NetworkManager和chrony已设置为开机启动。
Samba共享账号为root；屏幕和调试口等待输入账号及密码，不自动登录。
首次先用lckfb登录，执行sudo rk3576-first-setup，现场设置root系统密码和Samba密码。
初始化前root保持锁定；设置后可使用root登录SSH及文件共享，root主目录为/root。
未加入SN100程序、旧板数据、私人SSH密钥或旧Samba账号库。
编译及镜像内容核对不能代替新板启动和网络共享实测。
EOF
printf 'RK3576_ENVIRONMENT_SETUP_EXIT=0\n'
