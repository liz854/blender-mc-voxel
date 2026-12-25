"""体素化：三角形 vs 体素 AABB 的 SAT 分离轴测试。

优先调用随包分发的原生 C 多线程核心（_mc_voxel_native.dll，X 轴条带无锁并行）；
无 DLL 时回退到预计算轴极值 + 紧凑候选对逐轴剔除的纯 numpy 实现。

掩码约定：三维 bool 数组，形状 (sx, sy, sz)，下标顺序 [x, y, z]。
落盘前用 yzx.mask_to_flat() 转成 YZX 展平。
"""

from __future__ import annotations

import numpy as np

from . import _native

_EPS = 1e-9
_BATCH_CELLS = 200_000  # 单批 (三角形数 × 每三角形候选体素数) 上限


def _norm_size(size):
    if np.isscalar(size):
        s = int(size)
        return (s, s, s)
    s = tuple(int(v) for v in size)
    if len(s) != 3:
        raise ValueError(f"size 必须是 int 或三元组，收到 {size}")
    return s


def _voxelize_surface_c(V, T, size, origin, block, C, want_color):
    lib = _native.get_native()
    if lib is None or not _native.can_use_dims(size):
        return None
    mask_u8 = np.empty(size, dtype=np.uint8)
    rgb = np.empty(size + (3,), dtype=np.float32) if want_color else np.empty(0, dtype=np.float32)
    p_v = V.ctypes.data_as(_native._f64_p)
    p_t = T.ctypes.data_as(_native._i64_p)
    p_c = C.ctypes.data_as(_native._f32_p) if want_color else None
    p_o = origin.ctypes.data_as(_native._f64_p)
    p_m = mask_u8.ctypes.data_as(_native._u8_p)
    p_r = rgb.ctypes.data_as(_native._f32_p)
    rc = lib.mc_voxelize_surface(
        p_v, p_t, p_c, len(T),
        int(size[0]), int(size[1]), int(size[2]),
        p_o, float(block), _native.native_threads(),
        p_m, p_r,
    )
    if rc != 1:
        return None
    mask = mask_u8.astype(bool)
    return (mask, rgb) if want_color else mask


def voxelize_surface(verts, tris, size, origin=None, block_size=1.0, colors=None):
    """三角形表面体素化。

    参数
    ----
    verts  : (N,3) 顶点（Minecraft 坐标）
    tris   : (M,3) 顶点下标
    size   : int 或 (sx,sy,sz)，体素网格尺寸
    origin : 网格最小角（MC 坐标），默认取 verts 最小值
    block_size : 1 体素边长（米）
    colors : 可选 (N,3) 顶点颜色（0-255），给了就返回 (mask, rgb)

    返回
    ----
    mask : (sx,sy,sz) bool，[x,y,z]
    rgb  : 给了 colors 时返回 (sx,sy,sz,3) float，未命中处为 NaN
    """
    V = np.asarray(verts, dtype=np.float64)
    if V.ndim != 2 or V.shape[1] != 3:
        raise ValueError(f"verts 必须是 (N,3)，收到 {V.shape}")
    T = np.asarray(tris, dtype=np.int64)
    if T.ndim != 2 or T.shape[1] != 3:
        raise ValueError(f"tris 必须是 (M,3)，收到 {T.shape}")
    if T.size and (T.max() >= len(V) or T.min() < 0):
        raise IndexError("tris 里有越界顶点下标")

    size = _norm_size(size)
    block = float(block_size)
    if block <= 0:
        raise ValueError("block_size 必须为正")
    if origin is None:
        origin = V.min(axis=0) if len(V) else np.zeros(3)
    origin = np.asarray(origin, dtype=np.float64)

    mask = np.zeros(size, dtype=bool)
    want_color = colors is not None
    if want_color:
        C = np.asarray(colors, dtype=np.float64)
        if C.shape != V.shape:
            raise ValueError("colors 形状必须与 verts 一致")


    if len(T) == 0:
        empty_rgb = np.full(size + (3,), np.nan, dtype=np.float32)
        return (mask, empty_rgb) if want_color else mask


    # 原生 C 加速路径（无 DLL 时返回 None 自动回退）
    if len(T) > 0:
        V_c = np.ascontiguousarray(V, dtype=np.float64)
        T_c = np.ascontiguousarray(T, dtype=np.int64)
        origin_c = np.ascontiguousarray(origin, dtype=np.float64)
        C_c = np.ascontiguousarray(colors, dtype=np.float32) if want_color else None
        c_res = _voxelize_surface_c(V_c, T_c, size, origin_c, block, C_c, want_color)
        if c_res is not None:
            return c_res

    tri_min = np.minimum(np.minimum(V[T[:, 0]], V[T[:, 1]]), V[T[:, 2]])
    tri_max = np.maximum(np.maximum(V[T[:, 0]], V[T[:, 1]]), V[T[:, 2]])

    # 三角形覆盖的体素索引区间，用精确解：
    #   体素 k 的盒是 [origin+k*block, origin+(k+1)*block]，与三角形 AABB
    #   相交 ⟺ k >= min' − 1 且 k <= max'（min'/max' 是除以 block 后的相对坐标）。
    #   所以下界 = ceil(min') − 1、上界 = floor(max')。
    # 注意不能写成 floor(min')：顶点恰好落在格子边界上时（轴对齐的立方体
    # 全是这样），min' 是整数，floor 会漏掉左侧那一圈相切的格子——实测
    # bugtest 的沙柱会少掉三分之一体素。
    lo = np.ceil((tri_min - origin) / block).astype(np.int64) - 1
    hi = np.floor((tri_max - origin) / block).astype(np.int64)
    for a in range(3):
        lo[:, a] = np.clip(lo[:, a], 0, size[a] - 1)
        hi[:, a] = np.clip(hi[:, a], 0, size[a] - 1)

    extent = hi - lo + 1
    alive = np.all(extent > 0, axis=1)
    if not alive.any():
        if want_color:
            rgb = np.full(size + (3,), np.nan, dtype=np.float32)
            return mask, rgb
        return mask

    radius_base = 0.5 * block
    # ---- 纯 numpy 回退：按覆盖尺寸分组，预计算轴极值后逐轴剔除紧凑候选对 ----
    sx, sy, sz = size
    tsel_all = np.nonzero(alive)[0]
    ext_alive = extent[tsel_all]
    keys = (
        ext_alive[:, 0].astype(np.int64) * 10 ** 10
        + ext_alive[:, 1].astype(np.int64) * 10 ** 5
        + ext_alive[:, 2].astype(np.int64)
    )
    order = np.argsort(keys, kind="stable")
    sorted_keys = keys[order]
    group_edges = np.nonzero(np.diff(sorted_keys))[0] + 1
    groups = np.split(order, group_edges)

    hit_lin_parts = []
    hit_tri_parts = []
    box_radius = radius_base * (1.0 + _EPS)
    eps_rad = _EPS * radius_base

    for group in groups:
        tidx = tsel_all[group]
        ex, ey, ez = (int(v) for v in extent[tidx[0]])
        cells = ex * ey * ez
        per_batch = max(1, _BATCH_CELLS // min(cells, _BATCH_CELLS))

        for start in range(0, len(tidx), per_batch):
            batch = tidx[start : start + per_batch]
            P = V[T[batch]]  # (B,3,3)
            p0 = P[:, 0, :]
            p1 = P[:, 1, :]
            p2 = P[:, 2, :]
            e0 = p1 - p0
            e1 = p2 - p1
            e2 = p0 - p2
            normal = np.cross(e0, e1)
            axes = [normal, np.cross(e0, normal), np.cross(e1, normal), np.cross(e2, normal)]
            for edge in (e0, e1, e2):
                ex_a, ey_a, ez_a = edge[:, 0], edge[:, 1], edge[:, 2]
                zero = np.zeros_like(ex_a)
                axes.append(np.stack([zero, -ez_a, ey_a], axis=1))
                axes.append(np.stack([ez_a, zero, -ex_a], axis=1))
                axes.append(np.stack([-ey_a, ex_a, zero], axis=1))
            A = np.stack(axes, axis=1)  # (B,13,3)
            norm2 = np.einsum("bki,bki->bk", A, A)
            valid = norm2 > 1e-20
            inv_n = np.where(valid, 1.0 / np.sqrt(np.where(valid, norm2, 1.0)), 0.0)
            U = A * inv_n[:, :, None]
            ux_b, uy_b, uz_b = U[:, :, 0], U[:, :, 1], U[:, :, 2]
            rad_b = radius_base * (np.abs(ux_b) + np.abs(uy_b) + np.abs(uz_b)) + eps_rad
            proj = P @ U.transpose(0, 2, 1)  # (B, 3顶点, 13轴)
            tmin_b = proj.min(axis=1)
            tmax_b = proj.max(axis=1)

            # 候选体素网格坐标 (B, cells) -> 先盒轴快筛
            linear = np.arange(cells, dtype=np.int64)
            ox = linear // (ey * ez)
            oy = (linear // ez) % ey
            oz = linear % ez
            gx = lo[batch, 0:1] + ox[None, :]
            gy = lo[batch, 1:2] + oy[None, :]
            gz = lo[batch, 2:3] + oz[None, :]
            cx = origin[0] + (gx + 0.5) * block
            cy = origin[1] + (gy + 0.5) * block
            cz = origin[2] + (gz + 0.5) * block
            tmn0 = P[:, :, 0].min(axis=1)[:, None]
            tmx0 = P[:, :, 0].max(axis=1)[:, None]
            box_sep = (tmn0 > cx + box_radius) | (tmx0 < cx - box_radius)
            tmn1 = P[:, :, 1].min(axis=1)[:, None]
            tmx1 = P[:, :, 1].max(axis=1)[:, None]
            box_sep |= (tmn1 > cy + box_radius) | (tmx1 < cy - box_radius)
            tmn2 = P[:, :, 2].min(axis=1)[:, None]
            tmx2 = P[:, :, 2].max(axis=1)[:, None]
            box_sep |= (tmn2 > cz + box_radius) | (tmx2 < cz - box_radius)

            bi, ci = np.nonzero(~box_sep)
            if bi.size == 0:
                continue
            lx = gx[bi, ci]
            ly = gy[bi, ci]
            lz = gz[bi, ci]
            lcx = cx[bi, ci]
            lcy = cy[bi, ci]
            lcz = cz[bi, ci]

            for k in range(13):
                if bi.size == 0:
                    break
                u = valid[bi, k]
                c_proj = lcx * ux_b[bi, k] + lcy * uy_b[bi, k] + lcz * uz_b[bi, k]
                lo_proj = tmin_b[bi, k] - c_proj
                hi_proj = tmax_b[bi, k] - c_proj
                sep = u & ((lo_proj > rad_b[bi, k]) | (hi_proj < -rad_b[bi, k]))
                if sep.any():
                    keep = ~sep
                    bi = bi[keep]
                    lx = lx[keep]; ly = ly[keep]; lz = lz[keep]
                    lcx = lcx[keep]; lcy = lcy[keep]; lcz = lcz[keep]

            if bi.size:
                hit_lin_parts.append((lx * sy + ly) * sz + lz)
                hit_tri_parts.append(batch[bi])

    mask = np.zeros(size, dtype=bool)
    if want_color:
        rgb = np.full(size + (3,), np.nan, dtype=np.float32)
    if hit_lin_parts:
        all_lin = np.concatenate(hit_lin_parts)
        all_tri = np.concatenate(hit_tri_parts)
        if want_color:
            # 按 (体素, 原三角形下标) 排序累加，保证结果与分批方式无关
            order_h = np.lexsort((all_tri, all_lin))
            s_lin = all_lin[order_h]
            s_tri = all_tri[order_h]
            starts = np.concatenate(([0], np.flatnonzero(np.diff(s_lin)) + 1))
            uniq_lin = s_lin[starts]
            ends = np.concatenate((starts[1:], [len(s_lin)]))
            counts = (ends - starts).astype(np.float64)
            tcols = C[T[s_tri]].mean(axis=1)
            sums = np.add.reduceat(tcols, starts, axis=0)
            means = (sums / counts[:, None]).astype(np.float32)
            mask_flat = mask.ravel()
            mask_flat[uniq_lin] = True
            rgb.reshape(-1, 3)[uniq_lin] = means
        else:
            mask.ravel()[np.unique(all_lin)] = True

    if want_color:
        return mask, rgb
    return mask
