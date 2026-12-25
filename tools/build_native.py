"""编译预分发原生加速库 core/_mc_voxel_native.dll（只需维护者/开发者运行）。

    python tools/build_native.py [--gcc <gcc.exe 路径>]

普通用户**不需要**运行本脚本：编译好的 DLL 已随源码和扩展 zip 分发，安装即用。
本脚本只用于修改 native/mc_native.c 后重新出包。

编译约束（保证别人电脑性能一致、无需装运行库）：
  - 指令集固定 `-march=x86-64 -mtune=generic`：所有 64 位 Intel/AMD CPU 都能跑满，
    不带 AVX-512 等特定机器才有的指令，也**不使用** `-march=native`。
  - `-shared -static`：全静态链接，DLL 只依赖 Windows 自带的 KERNEL32 和 UCRT，
    不会缺 libgcc/libwinpthread/libstdc++ 等 MinGW 运行库。
  - 并行用 Win32 CreateThread（线程数上限 16），不引 OpenMP 额外依赖。
"""

from __future__ import annotations

import argparse
import glob
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "native" / "mc_native.c"
OUT_DLL = ROOT / "core" / "_mc_voxel_native.dll"

BANNED_DLLS = {
    "libgcc_s_seh-1.dll",
    "libgcc_s_dw2-1.dll",
    "libwinpthread-1.dll",
    "libstdc++-6.dll",
    "libgomp-1.dll",
    "libquadmath-0.dll",
}


def find_gcc(explicit=None) -> str:
    cands = []
    if explicit:
        cands.append(explicit)
    if os.environ.get("CC"):
        cands.append(os.environ["CC"])
    which = shutil.which("gcc")
    if which:
        cands.append(which)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        cands += glob.glob(
            os.path.join(
                local, "Microsoft", "WinGet", "Packages",
                "BrechtSanders.WinLibs*", "mingw64", "bin", "gcc.exe",
            )
        )
    for c in cands:
        if c and os.path.isfile(c):
            return os.path.abspath(c)
    raise SystemExit(
        "找不到 gcc。请装 MinGW-w64（例如 winget install BrechtSanders.WinLibs.POSIX.UCRT）"
        "或用 --gcc 指定 gcc.exe 路径。"
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="编译 MC Voxel 原生加速 DLL")
    ap.add_argument("--gcc", help="gcc.exe 完整路径（默认自动搜索）")
    args = ap.parse_args()

    if os.name != "nt":
        raise SystemExit("预分发包只发布 Windows x86-64 DLL；其它平台会自动使用纯 numpy 回退。")

    gcc = find_gcc(args.gcc)
    print(f"[native] gcc = {gcc}")
    OUT_DLL.parent.mkdir(parents=True, exist_ok=True)

    cmd = [
        gcc, "-O3", "-march=x86-64", "-mtune=generic",
        "-shared", "-static", "-Wall", "-Wextra",
        str(SRC), "-o", str(OUT_DLL), "-lm",
    ]
    print("[native] " + " ".join(cmd))
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.stdout:
        print(r.stdout.rstrip())
    if r.stderr:
        print(r.stderr.rstrip(), file=sys.stderr)
    if r.returncode != 0 or not OUT_DLL.is_file():
        print(f"[native] 编译失败，退出码 {r.returncode}", file=sys.stderr)
        return 1

    # 依赖表检查：确保没有把 MinGW 运行库动态依赖带进去
    objdump = Path(gcc).with_name("objdump.exe")
    if objdump.is_file():
        dep = subprocess.run(
            [str(objdump), "-p", str(OUT_DLL)],
            capture_output=True, text=True,
        ).stdout
        imported = [
            line.split("DLL Name:", 1)[1].strip()
            for line in dep.splitlines() if "DLL Name:" in line
        ]
        print(f"[native] 导入库: {', '.join(sorted(set(imported)))}")
        bad = [d for d in imported if d.lower() in BANNED_DLLS]
        if bad:
            print(f"[native] 错误：DLL 仍动态依赖 MinGW 运行库 {bad}", file=sys.stderr)
            return 1

    # 独立进程做一次真实加载与 ABI 自检
    env = dict(os.environ)
    env.pop("MC_VOXEL_DISABLE_NATIVE", None)
    code = (
        "import sys; sys.path.insert(0, r'%s'); "
        "from core import _native; "
        "s = _native.status(); print('[native] status =', s); "
        "sys.exit(0 if s.startswith('ok:') else 1)"
    ) % str(ROOT)
    chk = subprocess.run([sys.executable, "-c", code], env=env)
    if chk.returncode != 0:
        print("[native] 自检失败", file=sys.stderr)
        return 1

    size_kb = OUT_DLL.stat().st_size / 1024
    print(f"[native] 编译成功：{OUT_DLL}（{size_kb:.1f} KB），已可随 tools/pack.py 分发")
    return 0


if __name__ == "__main__":
    sys.exit(main())
