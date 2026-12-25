"""从网格到 VoxelModel 的完整流水线（不碰 bpy，可脱离 Blender 跑）。"""

from __future__ import annotations

import numpy as np

from .fill import fill_interior, fill_interior_2d, flood_colors, neighborhood_std
from .gravity import enforce_gravity_support, is_gravity_block
from .color import delta_e76, srgb_to_lab
from .ir import BlockState, VoxelModel
from .palette import TEXTURE_BIN_CENTERS, TEXTURE_BIN_EDGES
from . import schemes as core_schemes
from .voxelize import voxelize_surface
from .yzx import mask_to_flat


def grid_from_bounds(verts, block_size: float):
    """由顶点包围盒算出 origin 和网格尺寸。"""
    v = np.asarray(verts, dtype=np.float64)
    lo = v.min(axis=0)
    hi = v.max(axis=0)
    span = np.maximum(hi - lo, 1e-9)
    size = np.maximum(1, np.ceil(span / float(block_size)).astype(np.int64))
    return lo, tuple(int(s) for s in size)


def pack_rgb_keys(rgb_u8) -> np.ndarray:
    """(n,3) uint8 颜色 -> (n,) uint32 键（r<<16 | g<<8 | b）。

    用来替代 `np.unique(..., axis=0)`：三维唯一值要逐行比较/排序，
    400 万方块时要 3 秒；压成单整数后走一维 unique，只要几十毫秒。
    """
    a = np.asarray(rgb_u8, dtype=np.uint32)
    return (a[:, 0] << 16) | (a[:, 1] << 8) | a[:, 2]


def unpack_rgb_keys(keys) -> np.ndarray:
    """uint32 键 -> (n,3) uint8 颜色。"""
    k = np.asarray(keys, dtype=np.uint32)
    return np.stack(
        [((k >> 16) & 0xFF), ((k >> 8) & 0xFF), (k & 0xFF)], axis=1
    ).astype(np.uint8)


def texture_targets_by_color(uniq_keys, inverse, vox_std):
    """每种颜色一个目标粗糙度 = 该颜色所有体素 std 的 25% 分位。

    按体素直接取会把颜色分界处的体素判成"粗糙"（邻域横跨两种颜色，
    std 被抬高），墙色分界线就会长出花纹理斑点；同色区域内边界体素
    是少数，取低分位整体判"平"。

    uniq_keys : (K,) 唯一色键，只用来定返回长度
    inverse   : (n,) 每个体素所属色号
    vox_std   : (n,) 每个体素的邻域 std

    返回每色的目标 std，长度 K。
    """
    n_colors = len(uniq_keys)
    target = np.zeros(n_colors, dtype=np.float64)
    if n_colors == 0:
        return target
    # 先按色号分组、组内再按 std 升序（等价于 np.unique + 各段 np.percentile(..., 25)
    # 的 linear 插值），避免对十几万组逐组调 np.percentile 的 Python 调度开销。
    inverse_arr = np.asarray(inverse)
    std_arr = np.asarray(vox_std, dtype=np.float64)
    order = np.lexsort((std_arr, inverse_arr))
    sorted_std = std_arr[order]
    counts = np.bincount(inverse_arr, minlength=n_colors)
    edges = np.concatenate(([0], np.cumsum(counts)))
    nonempty = counts > 0
    n = counts[nonempty]
    pos = 0.25 * (n - 1)
    lo = np.floor(pos).astype(np.int64)
    hi = np.minimum(lo + 1, n - 1)
    gamma = pos - lo
    base = edges[:-1][nonempty]
    a = sorted_std[base + lo]
    b = sorted_std[base + hi]
    # 与 numpy _lerp 一致的分支插值，保证浮点结果位级一致
    diff = b - a
    interp = a + gamma * diff
    high_half = gamma >= 0.5
    interp[high_half] = b[high_half] - diff[high_half] * (1.0 - gamma[high_half])
    target[nonempty] = interp
    return target


def _apply_seal(mask, axis, seal_lo: bool, seal_hi: bool):
    """给分块后的截面补一层虚拟封盖，返回新的 mask。

    分段独立体素化时，切面上没有三角形，实心模型的内腔会被 flood fill
    判成"连通外界"从而留空。封盖只在**该截面上模型真占用的投影区域**
    （沿 axis 是否有任何体素）上补，不会凭空填满整面。
    """
    out = np.array(mask, dtype=bool, copy=True)
    for flag, idx in ((seal_lo, 0), (seal_hi, -1)):
        if not flag:
            continue
        # 只根据真正的边界截面封盖；整段投影会把其他位置的形状扩张到切面。
        proj = fill_interior_2d(np.take(mask, idx, axis=axis))
        sl = [slice(None)] * 3
        sl[axis] = idx
        out[tuple(sl)] |= proj
    return out


def _compact_palette(model, out):
    """去掉调色板里没被用到的项（air 固定在索引 0），返回重映射后的 out。

    只归并颜色还不够：那几种方块仍然留在 BlockStatePalette 里，Litematica 照样
    要给每一项建模型缓存。必须把没用的项从调色板里删掉才算真省。
    """
    used = np.unique(out)
    old = list(model.palette)
    air_i = next((i for i, st in enumerate(old) if st.name == "minecraft:air"), None)
    keep = [int(i) for i in used if i != air_i]
    order = ([air_i] if air_i is not None else []) + keep
    lut = np.zeros(len(old), dtype=np.int64)
    for new_i, old_i in enumerate(order):
        lut[old_i] = new_i
    model.palette = [old[i] for i in order]
    return lut[out]


def _limit_model_kinds(model, palette, max_kinds, protect_gravity):
    """把最终使用的方块种类压到上限，并避免折回悬空重力方块。"""
    if max_kinds <= 0:
        return

    used, counts = np.unique(model.blocks, return_counts=True)
    air = next((i for i, state in enumerate(model.palette) if state.is_air), None)
    active = [int(i) for i in used if int(i) != air]
    if len(active) <= max_kinds:
        return

    def rank(indices):
        return sorted(indices, key=lambda i: (-int(counts[np.searchsorted(used, i)]), i))

    non_gravity = [i for i in active if not is_gravity_block(model.palette[i].name)]
    if protect_gravity and non_gravity:
        kept_non_gravity = rank(non_gravity)[:max_kinds]
        remaining = max_kinds - len(kept_non_gravity)
        kept_gravity = rank([i for i in active if i not in non_gravity])[:remaining]
        keep = kept_non_gravity + kept_gravity
        targets = kept_non_gravity
    else:
        keep = rank(active)[:max_kinds]
        targets = keep

    keep_labs = []
    for i in targets:
        name = model.palette[i].name
        try:
            keep_labs.append(palette.labs[palette.names.index(name)])
        except ValueError:
            keep_labs.append(None)

    remap = np.arange(len(model.palette), dtype=np.int64)
    for i in active:
        if i in keep:
            continue
        name = model.palette[i].name
        try:
            lab = palette.labs[palette.names.index(name)]
        except ValueError:
            remap[i] = targets[0]
            continue
        comparable = [j for j, value in enumerate(keep_labs) if value is not None]
        if comparable:
            distances = [np.linalg.norm(keep_labs[j] - lab) for j in comparable]
            target = targets[comparable[int(np.argmin(distances))]]
        else:
            target = targets[0]
        remap[i] = target

    model.blocks = _compact_palette(model, remap[model.blocks])


def build_voxel_model(
    verts,
    tris,
    colors,
    block_size: float,
    palette,
    solid: bool = True,
    origin=None,
    size=None,
    progress=None,
    no_floating_gravity: bool = True,
    texture_match: bool = True,
    seal_axis=None,
    seal_lo: bool = False,
    seal_hi: bool = False,
    noise: int = 0,
    max_kinds: int = 0,
    max_voxels: int = 64_000_000,
    color_scheme: str = "classic",
    merge_de: float = None,
    filter_scheme_pool: bool = True,
) -> VoxelModel:
    """网格 -> VoxelModel。

    verts  : (N,3) Minecraft 坐标
    tris   : (M,3)
    colors : (N,3) 顶点色 0-255（可全 255）
    palette: core.palette.BlockPalette
    solid  : True 填充内部，False 只留外壳
    no_floating_gravity : 悬空的沙子/沙砾换成近似色，见 core/gravity.py
    texture_match : 色板带纹理 std 时，按局部颜色粗糙度匹配
                  （平的面配平纹理的方块）。色板没带 std 时自动不起作用。
    noise : 0-100。同一颜色区域里按这个百分比改用「次优」方块，用来打散
            大面积墙面的单调感。选谁由体素坐标哈希决定，同一模型每次结果
            一致，不会引入随机闪烁。
    max_kinds : 方块种类上限（0 = 不限）。超过时把用得最少的方块并到颜色最接近的
            保留方块上。Litematica 要为每种 BlockState 单独建模型缓存，种类越多
            加载越慢——69 种灰阶方块能把一个头盔渲染到卡死，压到 20 多种几乎
            看不出差别。
    seal_axis / seal_lo / seal_hi : 分块导出专用。沿 seal_axis 的 low / high
                  端面补一层"虚拟封盖"再做内部填充——分段后切面上没有表面，
                  实心模型会被 flood fill 判成空心。封盖只盖"该截面上模型
                  真正占用的投影区域"，不会凭空填满整面。封盖层会保留在
                  结果里，因此相邻两段在切面处重叠一层（摆放时叠加无害）。
    max_voxels : 网格体积上限（默认 6400 万格 ≈ 400³），超了直接报错而不是 OOM
    color_scheme : 选色方案（classic / cluster / matte_building / retro16，见 core.schemes）。
                  classic 且 merge_de=0 时与原版逐位一致。
    merge_de : 同色合并阈值 ΔE。None 用方案默认值（classic 为 0，哑光净面为 6）。
    filter_scheme_pool : True 时方案可进一步筛选候选方块池（哑光净面方案用）；
                  用户给了白名单时应传 False，避免方案的池子盖过用户指定方块。
    """
    scheme_id = core_schemes.normalize_scheme(color_scheme)
    verts = np.asarray(verts, dtype=np.float64)
    if origin is None or size is None:
        auto_origin, auto_size = grid_from_bounds(verts, block_size)
        origin = auto_origin if origin is None else np.asarray(origin, dtype=np.float64)
        size = auto_size if size is None else tuple(int(s) for s in size)

    # 内存守卫：体素网格是稠密的，体积 × ~57 字节才是峰值占用。
    # 512³ 要 6 GB 以上，与其 OOM 崩掉不如提前说清楚。
    volume = int(size[0]) * int(size[1]) * int(size[2])
    if volume > max_voxels:
        need_gb = volume * 57 / 2 ** 30
        raise ValueError(
            f"网格 {size[0]}x{size[1]}x{size[2]} = {volume:,} 格，超过上限 {max_voxels:,}"
            f"（约需 {need_gb:.1f} GB 内存）。调大方块尺寸，或把模型拆成几段分别导出。"
        )

    if progress:
        progress("体素化")

    mask, rgb = voxelize_surface(verts, tris, size, origin, block_size, colors=colors)

    if progress:
        progress("内部填充" if solid else "整理外壳")

    if solid:
        if seal_axis is not None and (seal_lo or seal_hi):
            mask = _apply_seal(mask, seal_axis, seal_lo, seal_hi)
        final = fill_interior(mask)
        rgb = flood_colors(final, rgb)
    else:
        final = mask
        rgb = np.where(np.isnan(rgb), 127.0, rgb)

    flat = mask_to_flat(final)
    model = VoxelModel(size)
    model._color_scheme = scheme_id
    model._color_quality = {"mean_delta_e": 0.0, "p95_delta_e": 0.0}
    hit = np.nonzero(flat)[0]
    if hit.size == 0:
        return model

    # 只取命中格的颜色。老写法先把整个颜色网格 transpose + reshape
    # 复制一份（300³ 时 648 MB 白复制），换成三维花式索引省掉这一份。
    ys, zs, xs = np.unravel_index(hit, (size[1], size[2], size[0]))
    # 先按原生精度（C 路径为 float32）只抽取命中格，再转 float64 给 Lab 计算，
    # 避免把整张 300³ 颜色网格先复制成 float64（约 648 MB）再做三维花式索引。
    vox_rgb = np.asarray(rgb)[xs, ys, zs]
    vox_rgb = np.where(np.isnan(vox_rgb), 127.0, vox_rgb)

    if progress:
        progress("匹配方块")

    vox_u8 = np.clip(np.rint(vox_rgb), 0, 255).astype(np.uint8)

    # 唯一色用 uint32 键做一维 unique（见 pack_rgb_keys 的注释）。
    uniq_keys, inverse = np.unique(pack_rgb_keys(vox_u8), return_inverse=True)
    uniq_rgb = unpack_rgb_keys(uniq_keys).astype(np.float64)

    # 候选池筛选（哑光净面）+ 颜色归并分组（阈值合并 / 聚类 / 固定锚点）。
    # classic 且 merge_de=0 时 group_inverse 就等于 inverse、group_rgb 就等于 uniq_rgb。
    match_palette = (
        core_schemes.apply_scheme_palette(palette, scheme_id) if filter_scheme_pool else palette
    )
    group_plan = core_schemes.plan_color_groups(
        uniq_rgb, inverse, scheme_id, merge_de=merge_de, max_kinds=max_kinds
    )
    group_of_color_arr = group_plan["group_of_color"]
    group_rgb = group_plan["group_rgb"]
    n_groups = group_plan["group_count"]
    group_inverse = (
        group_plan["group_of_color"][inverse] if not group_plan["is_identity"] else inverse
    )

    # 匹配走精确 ΔE 而不是 32³ LUT：唯一色通常只有几十到几百个，
    # 精确算一遍是毫秒级，却完全消除了 LUT 把查询色吸附到格子中心
    # 带来的选色偏差（两个同色方块在 LUT 里可能投给第三个方块）。
    bin_centers = None
    if texture_match and group_plan["use_texture"] and getattr(match_palette, "has_texture_info", False):
        vox_std = neighborhood_std(xs, ys, zs, rgb, size)
        target_std = texture_targets_by_color(np.arange(n_groups), group_inverse, vox_std)
        bins = np.searchsorted(np.asarray(TEXTURE_BIN_EDGES), target_std, side="right")
        bin_centers = np.asarray(TEXTURE_BIN_CENTERS, dtype=np.float64)[bins]

    use_noise = (
        noise > 0 and n_groups > 0 and len(match_palette.names) > 1
        and hasattr(match_palette, "nearest_topk")
    )
    if not use_noise:
        matched = match_palette.nearest_batch(group_rgb, stds=bin_centers, exact=True)

    if use_noise:
        # 噪声：同色区域里按比例换成绩次优的方块，打散大面墙的单调感。
        # 用体素坐标哈希而不是随机数，保证同一模型每次导出一致。
        # 注意：此分支只用 top[0]/top[1]，不再额外跑一遍 nearest_batch。
        top = match_palette.nearest_topk(group_rgb, stds=bin_centers, k=2)
        h = (
            (np.asarray(xs, dtype=np.int64) * 73856093)
            ^ (np.asarray(ys, dtype=np.int64) * 19349663)
            ^ (np.asarray(zs, dtype=np.int64) * 83492791)
        ) % 100
        use_alt = h < int(noise)
        chosen = np.where(use_alt, top[1][group_inverse], top[0][group_inverse])
        uniq_block, inv_block = np.unique(chosen, return_inverse=True)
        state_of = np.empty(len(uniq_block), dtype=np.int64)
        for i, bi in enumerate(uniq_block):
            state_of[i] = model.add_state(BlockState(match_palette.names[int(bi)]))
        out = state_of[inv_block]
    else:
        # 每个颜色组一个调色板下标，再靠 group_inverse 一次散射到全部体素。
        state_index = {}
        per_color = np.empty(n_groups, dtype=np.int64)
        for i, name in enumerate(matched):
            idx = state_index.get(name)
            if idx is None:
                idx = model.add_state(BlockState(name))
                state_index[name] = idx
            per_color[i] = idx
        out = per_color[group_inverse]

    # 选色质量指标：按体素数加权的平均色差与 95% 分位色差。
    # 关键：按「每个原始唯一色 -> 它最终分到的方块色」算（而不是组代表色到方块色），
    # 这样 retro16 / cluster / merge_de 把原始色偏移到锚点或簇中心的那段损失也如实计入。
    uniq_lab = srgb_to_lab(uniq_rgb)
    color_weights = np.bincount(inverse, minlength=len(uniq_keys)).astype(np.float64)
    if use_noise:
        lab0 = match_palette.labs[top[0]][group_of_color_arr]
        lab1 = match_palette.labs[top[1]][group_of_color_arr]
        de0 = delta_e76(uniq_lab, lab0)
        de1 = delta_e76(uniq_lab, lab1)
        p_alt = min(1.0, max(0.0, float(noise) / 100.0))
        de_color = (1.0 - p_alt) * de0 + p_alt * de1
    else:
        lab_of_name = {nm: match_palette.labs[i] for i, nm in enumerate(match_palette.names)}
        group_block_lab = np.asarray([lab_of_name[nm] for nm in matched], dtype=np.float64)
        de_color = delta_e76(uniq_lab, group_block_lab[group_of_color_arr])
    total_w = max(float(color_weights.sum()), 1.0)
    mean_de = float(np.sum(de_color * color_weights) / total_w)
    order_de = np.argsort(de_color, kind="stable")
    cum_w = np.cumsum(color_weights[order_de])
    cut = int(np.searchsorted(cum_w, 0.95 * total_w))
    p95_de = float(de_color[order_de[min(cut, len(order_de) - 1)]]) if len(order_de) else 0.0
    model._color_quality = {
        "mean_delta_e": round(mean_de, 3),
        "p95_delta_e": round(p95_de, 3),
    }

    model.blocks[hit] = out

    if no_floating_gravity:
        if progress:
            progress("重力方块支撑检查")
        n = enforce_gravity_support(
            model,
            palette,
            report=lambda cnt, olds, news: print(
                f"[gravity] {cnt} 个悬空的重力方块换成 {', '.join(news)}"
                f"（原为 {', '.join(olds)}）"
            ),
        )
        if n and progress:
            progress(f"{n} 个悬空重力方块已替换")

    _limit_model_kinds(model, palette, int(max_kinds), protect_gravity=no_floating_gravity)

    # 每个方块的平均色：mesh_export / 预览图都靠这张表上色。
    # 以前这里不设，model_to_mesh 就一路退回 (200,200,200) 灰，渲染出来全灰。
    model._colors = {
        st.name: (palette.color_of(st.name) or (200, 200, 200)) for st in model.palette
    }
    return model
