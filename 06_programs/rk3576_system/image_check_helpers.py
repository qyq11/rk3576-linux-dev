"""只读检查系统目录时，将绝对符号链接限制在目标系统内。"""
from pathlib import Path
import os


def confined_path(root, relative):
    """按目标系统的根目录解释链接，不跟随到电脑自己的/etc或/usr。"""
    root = Path(root).resolve()
    pending = list(Path(str(relative).lstrip("/")).parts)
    resolved = []
    links = 0
    while pending:
        part = pending.pop(0)
        if part in ("", "."):
            continue
        if part == "..":
            if not resolved:
                raise ValueError("目标系统中的链接越过根目录。")
            resolved.pop()
            continue
        candidate = root.joinpath(*resolved, part)
        if candidate.is_symlink():
            links += 1
            if links > 64:
                raise ValueError("目标系统中的符号链接循环。")
            target = os.readlink(candidate)
            if target.startswith("/"):
                resolved = []
            pending = list(Path(target).parts)[1:] + pending if target.startswith("/") else list(Path(target).parts) + pending
        else:
            resolved.append(part)
    return root.joinpath(*resolved)


def root_password_locked(data):
    """只返回是否锁定，不把认证内容写入报告。"""
    for line in data.decode().splitlines():
        if line.startswith("root:"):
            value = line.split(":", 2)[1]
            return bool(value) and value.startswith(("!", "*"))
    return False


def effective_getty_command(root, unit):
    """合并厂家基础服务与按名称排序的本地补充设置。"""
    template = unit.split("@", 1)[0] + "@.service"
    base = None
    for folder in ("etc/systemd/system", "usr/lib/systemd/system", "lib/systemd/system"):
        candidate = confined_path(root, f"{folder}/{unit}")
        if candidate.is_file():
            base = candidate
            break
        candidate = confined_path(root, f"{folder}/{template}")
        if candidate.is_file():
            base = candidate
            break
    sources = [base] if base else []
    dropins = {}
    # 高优先级目录覆盖同名补充文件；最终按文件名执行。
    for folder in ("usr/lib/systemd/system", "lib/systemd/system", "etc/systemd/system"):
        for service_name in (template, unit):
            directory = confined_path(root, f"{folder}/{service_name}.d")
            if directory.is_dir():
                for path in directory.glob("*.conf"):
                    dropins[path.name] = path
    sources += [dropins[name] for name in sorted(dropins)]
    commands = []
    for source in sources:
        for line in source.read_text().splitlines():
            if line.startswith("ExecStart="):
                value = line.partition("=")[2].strip()
                if not value:
                    commands = []
                else:
                    commands.append(value)
    return commands, [str(path.relative_to(root)) for path in sources]
