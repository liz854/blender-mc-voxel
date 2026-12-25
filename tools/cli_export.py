"""无头导出：把一个模型文件直接变成 Minecraft 投影，不需要打开 Blender 界面。

这是给 AI / 脚本用的入口。所有参数走命令行，结果走 JSON，不依赖任何 GUI。

用法：
    blender -b --python tools/cli_export.py -- --input house.glb --out house.litematic

常用：
    # 按最长边 80 格导出（推荐，比按米数直观）
    blender -b --python tools/cli_export.py -- --input a.glb --cells 80

    # 实心 + 最多 16 种方块 + 带预览图
    blender -b --python tools/cli_export.py -- --input a.glb --solid --max-kinds 16 --preview a.png

    # 只做环境自检（AI 装完先跑这个）
    blender -b --python tools/cli_export.py -- --check

    # 列出当前可用的方块（JSON）
    blender -b --python tools/cli_export.py -- --list-blocks

支持的输入格式：.blend / .glb / .gltf / .obj / .fbx / .stl / .ply
输出：.litematic（单文件或分块多个），可选 .png 预览图。

退出码：0 成功，1 失败（失败时 JSON 里 ok=false，并带 stage 和 error）。
"""

import argparse
import json
import os
import sys
import traceback

import bpy

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)

PKG = "bl_ext.user_default.mc_voxel_export"


def _import_core():
    """延迟导入扩展模块。扩展没装时给出可读的报错，而不是 ImportError 栈。"""
    try:
        from bl_ext.user_default.mc_voxel_export.core import build as core_build
        from bl_ext.user_default.mc_voxel_export.core import limits
        from bl_ext.user_default.mc_voxel_export.core import litematic as core_litematic
        from bl_ext.user_default.mc_voxel_export.core import mcver
        from bl_ext.user_default.mc_voxel_export.core import mesh_data
        from bl_ext.user_default.mc_voxel_export.core import schemes as core_schemes
        from bl_ext.user_default.mc_voxel_export.core import tiles as core_tiles
        from bl_ext.user_default.mc_voxel_export.core.pack import (
            LIGHT_BLOCKS,
            WORKSTATION_BLOCKS,
            load_cached_stats,
        )
        from bl_ext.user_default.mc_voxel_export.core.palette import (
            BlockPalette,
            load_fallback_palette,
        )
    except ImportError as exc:
        raise SystemExit(
            f"扩展 {PKG} 没装或装坏了：{exc}\n"
            "先跑 python tools/install.py 安装，再重试。"
        ) from exc
    return {
        "build": core_build,
        "litematic": core_litematic,
        "limits": limits,
        "mcver": mcver,
        "mesh_data": mesh_data,
        "tiles": core_tiles,
        "pack": {"LIGHT_BLOCKS": LIGHT_BLOCKS, "WORKSTATION_BLOCKS": WORKSTATION_BLOCKS,
                 "load_cached_stats": load_cached_stats},
        "palette": {"BlockPalette": BlockPalette, "load_fallback_palette": load_fallback_palette},
        "schemes": core_schemes,
    }


# ---------------------------------------------------------------- 参数


def parse_args():
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    p = argparse.ArgumentParser(
        prog="cli_export",
        description="把 3D 模型导出成 Minecraft .litematic 投影（无头）",
    )
    p.add_argument("--input", "-i", help="模型文件：.blend/.glb/.gltf/.obj/.fbx/.stl/.ply")
    p.add_argument("--out", "-o", help="输出 .litematic 路径（默认与输入同目录同名）")
    p.add_argument("--json", dest="json_path", help="结果 JSON 写到这里（默认打印到 stdout）")

    size = p.add_argument_group("尺寸")
    size.add_argument("--block-size", type=float, default=None,
                      help="1 体素 = N 米。与 --cells 二选一")
    size.add_argument("--cells", type=int, default=None,
                      help="按最长边切成 N 格（推荐，比按米数直观）")

    shape = p.add_argument_group("形状与配色")
    shape.add_argument("--solid", action="store_true", help="实心填充（默认只出外壳）")
    shape.add_argument("--color-scheme", default="classic",
                       help="选色方案：classic(经典保真) / cluster(智能聚类保色) / "
                            "matte_building(哑光净面建筑) / retro16(复古16色板)。用 --list-schemes 查看说明")
    shape.add_argument("--merge-de", type=float, default=None,
                       help="同色合并阈值 ΔE（相近颜色先合并再选方块，0=不合并；默认按方案给）")
    shape.add_argument("--max-kinds", type=int, default=None,
                       help="方块种类上限，0=不限（默认按选色方案给，classic 为 24）")
    shape.add_argument("--noise", type=int, default=None,
                       help="噪声 0-100，打散同色大面积（默认按选色方案给，均为 0）")
    shape.add_argument("--work-blocks", action="store_true",
                       help="允许工作方块（熔炉/工作台/红石机械等，默认不允许，防卡顿）")
    shape.add_argument("--no-light-blocks", action="store_true",
                       help="排除照明方块（蛙鸣灯/海晶灯等，默认允许）")
    shape.add_argument("--object", dest="object_name",
                       help=".blend 里只导这个物体（默认合并全部网格）")

    mc = p.add_argument_group("Minecraft")
    mc.add_argument("--jar", help="客户端 jar 路径（默认自动找）")
    mc.add_argument("--data-version", type=int, default=0,
                    help="MinecraftDataVersion，0=从 jar 自动解析")
    mc.add_argument("--dimension", default="overworld",
                    choices=["overworld", "nether", "end"])
    mc.add_argument("--region-size", type=int, default=0, help="litematic region 边长，0=整块")
    mc.add_argument("--author", default="mc_voxel_export")

    split = p.add_argument_group("大模型")
    split.add_argument("--max-voxels", type=int, default=24_000_000,
                       help="单段网格上限，超过自动分块（默认 2400 万格）")
    split.add_argument("--no-split", action="store_true", help="禁止自动分块，超了就报错")

    out = p.add_argument_group("附带产物")
    out.add_argument("--preview", help="同时渲染等距预览图到这个 .png")
    out.add_argument("--preview-size", type=int, default=900)
    out.add_argument("--compare-schemes", action="store_true",
                     help="额外渲染 4 个选色方案的 2×2 对比预览图（含各方案方块数/色差统计）")
    out.add_argument("--compare-out", help="方案对比预览图保存路径 .png（默认 <输出名>.schemes.png）")

    util = p.add_argument_group("工具")
    util.add_argument("--check", action="store_true", help="只做环境自检")
    util.add_argument("--list-blocks", action="store_true", help="列出可用方块")
    util.add_argument("--list-schemes", action="store_true", help="列出所有选色方案及默认参数（JSON）")

    return p.parse_args(argv)


# ---------------------------------------------------------------- 导入


IMPORTERS = [
    ((".blend",), "wm.open_mainfile"),
    ((".glb", ".gltf"), "import_scene.gltf"),
    ((".obj",), "wm.obj_import"),
    ((".fbx",), "import_scene.fbx"),
    ((".stl",), "wm.stl_import"),
    ((".ply",), "wm.ply_import"),
]


def import_model(path):
    """按扩展名导入模型，返回合并后的单个网格物体。"""
    ext = os.path.splitext(path)[1].lower()
    op_name = next((op for exts, op in IMPORTERS if ext in exts), None)
    if op_name is None:
        raise ValueError(f"不支持的格式 {ext}，可用：.blend/.glb/.gltf/.obj/.fbx/.stl/.ply")

    bpy.ops.wm.read_factory_settings(use_empty=True)
    op = bpy.ops
    for part in op_name.split("."):
        op = getattr(op, part)
    try:
        op(filepath=path)
    except RuntimeError as exc:
        raise RuntimeError(f"导入失败（{ext}）：{exc}") from exc

    meshes = [o for o in bpy.data.objects if o.type == "MESH"]
    if not meshes:
        raise RuntimeError("导入后没有任何网格物体")
    return meshes


def pick_object(meshes, name=None):
    """选一个网格。给了名字就按名字找，否则合并全部。"""
    if name:
        hit = [o for o in meshes if o.name == name]
        if not hit:
            raise RuntimeError(f"找不到名为 {name} 的物体，现有：{[o.name for o in meshes]}")
        return hit[0]

    if len(meshes) == 1:
        return meshes[0]

    bpy.ops.object.select_all(action="DESELECT")
    for o in meshes:
        o.select_set(True)
    bpy.context.view_layer.objects.active = meshes[0]
    bpy.ops.object.join()
    print(f"[cli] 合并 {len(meshes)} 个网格为一个")
    return bpy.context.active_object


# ---------------------------------------------------------------- 贴图烘焙

ALBEDO_KEYS = ("albedo", "basecolor", "base_color", "diffuse", "color", "col")


def find_image(mat):
    """找 base color 贴图。不能拿第一个 TEX_IMAGE——那是法线/发光/粗糙度。"""
    if not mat or not mat.use_nodes:
        return None
    cands = [n.image for n in mat.node_tree.nodes if n.type == "TEX_IMAGE" and n.image]
    if not cands:
        return None
    for node in mat.node_tree.nodes:
        if node.type != "BSDF_PRINCIPLED":
            continue
        sock = node.inputs.get("Base Color")
        if sock is None:
            continue
        seen, stack = set(), [l.from_node for l in mat.node_tree.links if l.to_socket == sock]
        while stack:
            n = stack.pop()
            if n is None or n.name in seen:
                continue
            seen.add(n.name)
            if n.type == "TEX_IMAGE" and n.image:
                return n.image
            for l in mat.node_tree.links:
                if l.to_node == n:
                    stack.append(l.from_node)
    for key in ALBEDO_KEYS:
        for img in cands:
            if key in img.name.lower():
                return img
    return cands[0]


def bake_uv_to_vcol(obj):
    """贴图按 UV 采样到顶点色。模型已有顶点色时不动它。返回是否烘焙。"""
    import numpy as np

    me = obj.data
    has_vcol = me.color_attributes.get("VoxelColor") is not None or (
        me.color_attributes.active_color is not None
    )
    if has_vcol:
        print("[cli] 模型自带顶点色，跳过烘焙")
        return False
    if not me.uv_layers.active:
        print("[cli] 没有 UV 也没有顶点色，将按纯白导出（颜色会全是白）")
        return False

    img = None
    for mat in me.materials:
        img = find_image(mat)
        if img:
            break
    if img is None:
        print("[cli] 材质里没有贴图，跳过烘焙")
        return False

    w, h = img.size
    if w == 0 or h == 0:
        return False
    buf = np.empty(w * h * 4, dtype=np.float32)
    img.pixels.foreach_get(buf)
    px = buf.reshape(h, w, 4)

    nloop = len(me.loops)
    uv = np.empty(nloop * 2, dtype=np.float32)
    me.uv_layers.active.data.foreach_get("uv", uv)
    uv = uv.reshape(nloop, 2)
    xi = np.clip((uv[:, 0] % 1.0) * (w - 1), 0, w - 1).astype(np.int64)
    yi = np.clip((uv[:, 1] % 1.0) * (h - 1), 0, h - 1).astype(np.int64)
    lin = px[yi, xi, :3]
    srgb = np.where(lin <= 0.0031308, lin * 12.92, 1.055 * np.power(np.clip(lin, 0, 1), 1 / 2.4) - 0.055)

    vidx = np.empty(nloop, dtype=np.int64)
    me.loops.foreach_get("vertex_index", vidx)
    nv = len(me.vertices)
    acc = np.zeros((nv, 3), dtype=np.float64)
    cnt = np.zeros(nv, dtype=np.float64)
    np.add.at(acc, vidx, srgb)
    np.add.at(cnt, vidx, 1.0)
    vcol = acc / np.maximum(cnt, 1.0)[:, None]

    ca = me.color_attributes.get("VoxelColor")
    if ca is None:
        ca = me.color_attributes.new("VoxelColor", "FLOAT_COLOR", "POINT")
    rgba = np.ones((nv, 4), dtype=np.float32)
    rgba[:, :3] = vcol
    ca.data.foreach_set("color", rgba.ravel())
    me.color_attributes.active_color = ca
    print(f"[cli] 贴图 {img.name} {w}×{h} 烘焙到顶点色，均值 {vcol.mean(axis=0).round(3).tolist()}")
    return True


# ---------------------------------------------------------------- 色板


def build_palette(mods, jar, work_blocks=False, light_blocks=True, cache_path=None):
    """按面板同样的规则建色板。返回 (palette, info)。"""
    colors, stds = None, None
    if jar and os.path.exists(jar):
        try:
            colors, stds = mods["pack"]["load_cached_stats"](
                jar, cache_path or os.path.join(REPO, "dist", "cache_cli.json")
            )
        except Exception as exc:
            print(f"[cli] 读资源包失败：{exc}")

    if not colors:
        palette = mods["palette"]["BlockPalette"](mods["palette"]["load_fallback_palette"]())
        return palette, {"source": "fallback", "total": len(palette.names), "jar": None}

    deny = []
    if not work_blocks:
        deny += [n for n in mods["pack"]["WORKSTATION_BLOCKS"] if n in colors]
    if not light_blocks:
        deny += [n for n in mods["pack"]["LIGHT_BLOCKS"] if n in colors]
    palette = mods["palette"]["BlockPalette"](colors, stds=stds, deny=deny)
    return palette, {
        "source": "jar",
        "jar": os.path.basename(jar),
        "total": len(palette.names),
        "candidates": len(colors),
        "excluded_work_blocks": len(deny) if not work_blocks else 0,
    }


def resolve_data_version(mods, jar, explicit):
    if explicit:
        return int(explicit)
    try:
        return mods["mcver"].resolve_data_version(jar or mods["mcver"].find_client_jar())
    except Exception:
        return 5023  # 26.3，兜底


# ---------------------------------------------------------------- 自检 / 列表


def do_check(mods):
    info = {
        "ok": True,
        "blender": bpy.app.version_string,
        "package": PKG,
        "checks": {},
    }
    checks = info["checks"]

    try:
        import bl_ext.user_default.mc_voxel_export as ext

        # 扩展的版本号在 blender_manifest.toml 里，不在 bl_info
        ver = None
        manifest = os.path.join(os.path.dirname(ext.__file__), "blender_manifest.toml")
        if os.path.exists(manifest):
            try:
                import tomllib

                with open(manifest, "rb") as f:
                    ver = tomllib.load(f).get("version")
            except Exception:
                ver = None
        checks["extension_installed"] = {"ok": True, "version": ver}
    except Exception as exc:
        checks["extension_installed"] = {"ok": False, "error": str(exc)}
        info["ok"] = False

    jar = mods["mcver"].find_client_jar()
    checks["client_jar"] = {"ok": bool(jar), "path": jar}

    if jar:
        try:
            colors, _ = mods["pack"]["load_cached_stats"](
                jar, os.path.join(REPO, "dist", "cache_cli.json")
            )
            checks["palette"] = {"ok": len(colors) > 100, "blocks": len(colors)}
        except Exception as exc:
            checks["palette"] = {"ok": False, "error": str(exc)}
            info["ok"] = False
    else:
        checks["palette"] = {"ok": False, "note": "没有客户端 jar，只能用内置 96 色"}

    try:
        from bl_ext.user_default.mc_voxel_export.core import _native

        checks["native_accel"] = _native.info()
    except Exception as exc:
        checks["native_accel"] = {"ok": True, "native_enabled": False, "status": f"error:{exc}"}

    info["data_version"] = resolve_data_version(mods, jar, 0)
    return info


def do_list_blocks(mods, args):
    jar = args.jar or mods["mcver"].find_client_jar()
    palette, info = build_palette(
        mods, jar,
        work_blocks=args.work_blocks,
        light_blocks=not args.no_light_blocks,
    )
    return {
        "ok": True,
        "palette": info,
        "blocks": sorted(n for n in palette.names if n != "minecraft:air"),
    }


# ---------------------------------------------------------------- 主流程


def export(mods, args):
    core_build = mods["build"]
    core_litematic = mods["litematic"]
    core_tiles = mods["tiles"]

    schemes_mod = mods["schemes"]
    opts = schemes_mod.resolve_scheme_options(
        getattr(args, "color_scheme", "classic"),
        max_kinds=getattr(args, "max_kinds", None),
        noise=getattr(args, "noise", None),
        merge_de=getattr(args, "merge_de", None),
    )
    if opts["max_kinds"] < 0:
        raise ValueError("--max-kinds 不能为负数")
    if opts["noise"] < 0 or opts["noise"] > 100:
        raise ValueError("--noise 必须在 0..100 之间")
    if opts["merge_de"] < 0:
        raise ValueError("--merge-de 不能为负数")
    eff_max_kinds, eff_noise, eff_merge_de = (
        opts["max_kinds"], opts["noise"], opts["merge_de"]
    )
    scheme_label = schemes_mod.SCHEMES[opts["color_scheme"]]["label"]

    warnings = []
    src = os.path.abspath(args.input)
    if not os.path.exists(src):
        raise FileNotFoundError(f"输入文件不存在：{src}")

    if args.region_size < 0:
        raise ValueError("--region-size 不能为负数")

    out = args.out or os.path.splitext(src)[0] + ".litematic"
    out = os.path.abspath(out)
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)

    meshes = import_model(src)
    obj = pick_object(meshes, args.object_name)
    baked = bake_uv_to_vcol(obj)

    verts, tris, colors = mods["mesh_data"].mesh_to_mc(obj)
    if len(tris) == 0:
        raise RuntimeError("模型没有三角面")
    span = verts.max(axis=0) - verts.min(axis=0)
    print(f"[cli] 尺寸 {span.round(3).tolist()} 米，{len(tris)} 个三角面")

    if args.cells:
        block_size = float(max(span)) / int(args.cells)
    elif args.block_size:
        block_size = float(args.block_size)
    else:
        block_size = 1.0
        warnings.append("没给 --cells 或 --block-size，按 1 体素 = 1 米")
    if block_size <= 0:
        raise ValueError(f"方块尺寸必须为正，收到 {block_size}")
    print(f"[cli] 方块尺寸 {block_size:.4g} 米/格")

    jar = os.path.abspath(args.jar) if args.jar else mods["mcver"].find_client_jar()
    palette, pal_info = build_palette(
        mods, jar,
        work_blocks=args.work_blocks,
        light_blocks=not args.no_light_blocks,
    )
    print(f"[cli] 色板 {pal_info['total']} 种（来源 {pal_info['source']}）")

    data_version = resolve_data_version(mods, jar, args.data_version)

    origin, size = core_build.grid_from_bounds(verts, block_size)
    axis, parts = (0, 1)
    if not args.no_split:
        axis, parts = core_tiles.plan_parts(size, int(args.max_voxels))
    elif int(size[0]) * int(size[1]) * int(size[2]) > args.max_voxels:
        raise RuntimeError(
            f"网格 {'×'.join(map(str, size))} 超过 {args.max_voxels} 格，"
            "加 --max-voxels 或去掉 --no-split"
        )

    height = mods["limits"].check_height(
        size[1], dimension=args.dimension, jar_path=jar, block_size=block_size
    )
    if height.level == "error":
        raise RuntimeError(height.message)
    if height.level == "warn":
        warnings.append(height.message)

    outputs = []
    total_blocks = 0
    kinds = set()

    def emit(path, model):
        core_litematic.write_litematic(
            model, path,
            mc_data_version=data_version,
            region_size=args.region_size,
            name=os.path.splitext(os.path.basename(path))[0],
            author=args.author,
        )
        used = {s.name for s in model.palette if s.name != "minecraft:air"}
        kinds.update(used)
        outputs.append({
            "path": path,
            "blocks": model.total_blocks,
            "size": list(model.size),
            "kinds": len(used),
            "bytes": os.path.getsize(path),
        })

    built_models = []
    if parts > 1:
        print(f"[cli] 网格 {'×'.join(map(str, size))} 超过单段上限，按 {'XYZ'[axis]} 轴切 {parts} 段")
        segments = core_tiles.plan_segments(size, origin, block_size, axis, parts)
        stem, ext = os.path.splitext(out)
        for i, (seg_origin, seg_size, start, stop) in enumerate(segments):
            sub = core_tiles.select_triangles(
                verts, tris, origin, block_size, axis, start, stop
            )
            model = core_build.build_voxel_model(
                verts, sub, colors,
                block_size=block_size, palette=palette,
                solid=args.solid,
                no_floating_gravity=True,
                origin=seg_origin, size=seg_size,
                seal_axis=axis, seal_lo=i > 0, seal_hi=i < len(segments) - 1,
                noise=eff_noise,
                max_kinds=eff_max_kinds,
                color_scheme=opts["color_scheme"],
                merge_de=eff_merge_de,
                max_voxels=int(args.max_voxels),
            )
            built_models.append(model)
            total_blocks += model.total_blocks
            emit(stem + core_tiles.part_suffix(axis, i, parts) + (ext or ""), model)
    else:
        model = core_build.build_voxel_model(
            verts, tris, colors,
            block_size=block_size, palette=palette,
            solid=args.solid,
            no_floating_gravity=True,
            noise=eff_noise,
            max_kinds=eff_max_kinds,
            color_scheme=opts["color_scheme"],
            merge_de=eff_merge_de,
            max_voxels=int(args.max_voxels),
        )
        built_models.append(model)
        total_blocks = model.total_blocks
        emit(out, model)
        size = model.size

    preview = None
    if args.preview:
        try:
            from bl_ext.user_default.mc_voxel_export.ui.preview_render import render_iso

            preview = os.path.abspath(args.preview)
            os.makedirs(os.path.dirname(preview) or ".", exist_ok=True)
            info = render_iso(model, palette=palette, path=preview, size=args.preview_size)
            preview = info["path"]
            print(f"[cli] 预览图 {info['width']}×{info['height']} -> {preview}")
        except Exception as exc:
            warnings.append(f"预览图失败：{exc}")
            preview = None

    w_sum = float(sum(max(1, m.total_blocks) for m in built_models))
    mean_de = sum(
        float(getattr(m, "_color_quality", {}).get("mean_delta_e", 0.0)) * max(1, m.total_blocks)
        for m in built_models
    ) / w_sum
    p95_de = max(
        float(getattr(m, "_color_quality", {}).get("p95_delta_e", 0.0)) for m in built_models
    )
    quality = {"mean_delta_e": round(mean_de, 3), "p95_delta_e": round(p95_de, 3)}
    if p95_de > 25.0 and len(palette.names) > 8:
        warnings.append(
            f"选色色差偏大（P95 ΔE={p95_de:.1f}）：可尝试 --color-scheme cluster "
            "或调大 --max-kinds 后再导出"
        )

    comparison = None
    if getattr(args, "compare_schemes", False):
        if parts > 1:
            warnings.append(
                f"对比预览需单段网格（当前切了 {parts} 段）：请调大 --block-size 或减小 --cells 后再用 --compare-schemes"
            )
        else:
            try:
                from bl_ext.user_default.mc_voxel_export.ui.preview_render import render_scheme_compare

                cmp_path = (args.compare_out or "").strip()
                if cmp_path:
                    cmp_path = os.path.abspath(cmp_path)
                    if not cmp_path.lower().endswith(".png"):
                        cmp_path += ".png"
                else:
                    stem_src = os.path.splitext(preview)[0] if preview else os.path.splitext(out)[0]
                    cmp_path = stem_src + ".schemes.png"
                cmp_info = render_scheme_compare(
                    verts, tris, colors,
                    block_size=block_size, palette=palette,
                    out_path=cmp_path,
                    cell_size=max(256, min(int(args.preview_size) // 2, 800)),
                    solid=args.solid,
                    no_floating_gravity=True,
                    filter_scheme_pool=True,
                    max_voxels=int(args.max_voxels),
                )
                comparison = cmp_info
                print(f"[cli] 四方案对比预览 -> {cmp_info['path']}")
            except Exception as exc:
                warnings.append(f"方案对比预览失败：{exc}")
                comparison = {"error": str(exc)}

    return {
        "ok": True,
        "input": src,
        "block_size": round(block_size, 6),
        "grid": list(size),
        "parts": parts,
        "blocks": total_blocks,
        "kinds": len(kinds),
        "color_scheme": {
            "id": opts["color_scheme"],
            "label": scheme_label,
            "max_kinds": eff_max_kinds,
            "noise": eff_noise,
            "merge_de": eff_merge_de,
            **quality,
        },
        "outputs": outputs,
        "preview": preview,
        "comparison_preview": comparison,
        "baked_texture": baked,
        "data_version": data_version,
        "palette": pal_info,
        "warnings": warnings,
    }


def main():
    args = parse_args()
    result = {}
    try:
        if args.list_schemes and not args.check:
            if REPO not in sys.path:
                sys.path.insert(0, REPO)
            from core import schemes as _core_schemes

            result = {"ok": True, "schemes": _core_schemes.list_schemes()}
        else:
            mods = _import_core()
            if args.check:
                result = do_check(mods)
            elif args.list_blocks:
                result = do_list_blocks(mods, args)
            elif not args.input:
                result = {"ok": False, "error": "需要 --input，或用 --check / --list-blocks / --list-schemes"}
            else:
                result = export(mods, args)
    except SystemExit:
        raise
    except Exception as exc:
        result = {
            "ok": False,
            "error": str(exc),
            "traceback": traceback.format_exc(limit=4),
        }

    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.json_path:
        os.makedirs(os.path.dirname(os.path.abspath(args.json_path)) or ".", exist_ok=True)
        with open(args.json_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text + "\n")
        print(f"[cli] 结果写入 {args.json_path}")
    print("=== RESULT ===")
    print(text)

    if not result.get("ok"):
        sys.stdout.flush()
        os._exit(1)


if __name__ == "__main__":
    main()
