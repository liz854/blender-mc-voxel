"""一键安装：找 Blender → 打包 → 装扩展 → 自检，全程无需打开界面。

给 AI / 脚本用。跑完输出 JSON，包含装到哪个 Blender、版本号、自检结果。

用法：
    python tools/install.py
    python tools/install.py --blender "D:/Blender/blender.exe"
    python tools/install.py --json out.json

退出码：0 成功，1 失败。
"""

import argparse
import glob
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
ZIP = os.path.join(REPO, "dist", "mc_voxel_export.zip")
PKG = "bl_ext.user_default.mc_voxel_export"


def find_blender(explicit=None):
    """找 Blender 可执行文件。按可靠性从高到低试。"""
    cands = []
    if explicit:
        cands.append(explicit)
    if os.environ.get("BLENDER"):
        cands.append(os.environ["BLENDER"])
    which = shutil.which("blender")
    if which:
        cands.append(which)

    # 官方安装
    for base in (r"C:\Program Files\Blender Foundation", r"D:\Program Files\Blender Foundation"):
        cands += sorted(glob.glob(os.path.join(base, "Blender *", "blender.exe")), reverse=True)

    # Steam（默认库 + 各盘自定义库）
    steam_roots = [
        r"C:\Program Files (x86)\Steam\steamapps\common",
        r"C:\Program Files\Steam\steamapps\common",
    ]
    for drive in "CDEFGH":
        steam_roots.append(f"{drive}:\\SteamLibrary\\steamapps\\common")
        steam_roots.append(f"{drive}:\\Steam\\steamapps\\common")
    for root in steam_roots:
        cands.append(os.path.join(root, "Blender", "blender.exe"))

    # 便携版 / 其它常见位置
    for drive in "CDEFGH":
        cands += sorted(glob.glob(f"{drive}:\\Blender*\\blender.exe"), reverse=True)

    seen = set()
    for c in cands:
        if not c:
            continue
        p = os.path.abspath(c)
        if p in seen:
            continue
        seen.add(p)
        if os.path.isfile(p):
            return p
    return None


def run(cmd, timeout=900):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                       encoding="utf-8", errors="replace")
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def blender_version(exe):
    code, out = run([exe, "--version"], timeout=120)
    for line in out.splitlines():
        if line.startswith("Blender "):
            return line.split()[1]
    return None


def parse_result(text):
    """从 blender 输出里抠出 `=== RESULT ===` 之后的 JSON。"""
    marker = "=== RESULT ==="
    if marker not in text:
        return None
    body = text.split(marker, 1)[1].strip()
    start = body.find("{")
    if start < 0:
        return None
    depth = 0
    for i, ch in enumerate(body[start:], start):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(body[start : i + 1])
                except json.JSONDecodeError:
                    return None
    return None


def main():
    ap = argparse.ArgumentParser(description="安装 Blender MC Voxel 扩展到本机 Blender")
    ap.add_argument("--blender", help="Blender 可执行文件路径（默认自动找）")
    ap.add_argument("--json", dest="json_path", help="结果 JSON 写到这个文件")
    ap.add_argument("--skip-check", action="store_true", help="装完不做自检")
    args = ap.parse_args()

    result = {"ok": False, "steps": []}

    def step(name, ok, detail=None):
        result["steps"].append({"step": name, "ok": ok, "detail": detail})
        print(f"[install] {'✓' if ok else '✗'} {name}" + (f" — {detail}" if detail else ""))

    exe = find_blender(args.blender)
    if not exe:
        result["error"] = "找不到 Blender。用 --blender 指定路径，或设 BLENDER 环境变量。"
        step("找 Blender", False, result["error"])
        finish(result, args)
        return

    ver = blender_version(exe)
    result["blender"] = exe
    result["blender_version"] = ver
    step("找 Blender", True, f"{exe}（{ver}）")

    # 1) 打包
    code, out = run([sys.executable, os.path.join(HERE, "pack.py")])
    if code != 0 or not os.path.exists(ZIP):
        result["error"] = f"打包失败：{out[-400:]}"
        step("打包", False, result["error"])
        finish(result, args)
        return
    result["zip"] = ZIP
    result["zip_bytes"] = os.path.getsize(ZIP)
    step("打包", True, f"{result['zip_bytes']:,} 字节")

    # 2) 装扩展
    code, out = run([
        exe, "--command", "extension", "install-file",
        "-r", "user_default", "-e", ZIP,
    ])
    ok = code == 0 and ("Installed" in out or "Reinstalled" in out or "installed" in out)
    if not ok:
        result["error"] = f"安装失败：{out[-500:]}"
        step("装扩展", False, result["error"])
        finish(result, args)
        return
    step("装扩展", True, "user_default")

    # 3) 自检
    if not args.skip_check:
        code, out = run([
            exe, "-b", "--python", os.path.join(HERE, "cli_export.py"), "--", "--check",
        ])
        check = parse_result(out)
        if check is None:
            result["error"] = f"自检输出无法解析：{out[-400:]}"
            step("自检", False, result["error"])
            finish(result, args)
            return
        result["check"] = check
        ok = bool(check.get("ok"))
        step("自检", ok, json.dumps(
            {k: v.get("ok") for k, v in (check.get("checks") or {}).items()},
            ensure_ascii=False,
        ))
        if not ok:
            result["error"] = "自检未通过，看 check 字段"
            finish(result, args)
            return

    result["ok"] = True
    result["next"] = (
        f'"{exe}" -b --python tools/cli_export.py -- --input <模型> --cells 64'
    )
    finish(result, args)


def finish(result, args):
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.json_path:
        os.makedirs(os.path.dirname(os.path.abspath(args.json_path)) or ".", exist_ok=True)
        with open(args.json_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text + "\n")
    print("=== RESULT ===")
    print(text)
    if not result.get("ok"):
        sys.stdout.flush()
        sys.exit(1)


if __name__ == "__main__":
    main()
