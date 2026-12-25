"""内部填充与颜色补全。

优先使用随包分发的原生 C 核心（_mc_voxel_native.dll），通过 6 连通 BFS 精确计算
外部空气、多源 BFS 补全内部颜色；无 DLL 或非 Windows 环境自动回退到纯 numpy 实现。
"""

from __future__ import annotations

import numpy as np

from . import _native


def outside_mask(solid: np.ndarray, max_iter: int = None) -> np.ndarray:
    """可达外界的空气掩码。与逐格 6 连通洪泛的收敛结果严格一致。"""
    solid = np.asarray(solid, dtype=bool)
    lib = _native.get_native()
    if lib is not None and max_iter is None and _native.can_use_dims(solid.shape):
        s_u8 = np.ascontiguousarray(solid, dtype=np.uint8)
        out = np.empty(solid.shape, dtype=np.uint8)
        p = s_u8.ctypes.data_as(_native._u8_p)
        q = out.ctypes.data_as(_native._u8_p)
        if lib.mc_outside_mask(p, solid.shape[0], solid.shape[1], solid.shape[2], q) == 1:
            return out.astype(bool)
    return _outside_mask_numpy(solid, max_iter=max_iter)


def fill_interior(solid: np.ndarray, max_iter: int = None) -> np.ndarray:
    """实心化：表面 + 被包住的内部空气。开口的壳保持空心。"""
    solid = np.asarray(solid, dtype=bool)
    if not solid.any():
        return np.zeros_like(solid)
    lib = _native.get_native()
    if lib is not None and max_iter is None and _native.can_use_dims(solid.shape):
        s_u8 = np.ascontiguousarray(solid, dtype=np.uint8)
        out = np.empty(solid.shape, dtype=np.uint8)
        p = s_u8.ctypes.data_as(_native._u8_p)
        q = out.ctypes.data_as(_native._u8_p)
        if lib.mc_fill_interior(p, solid.shape[0], solid.shape[1], solid.shape[2], q) == 1:
            return out.astype(bool)
    return ~outside_mask(solid, max_iter=max_iter)


def _outside_mask_numpy(solid: np.ndarray, max_iter: int = None) -> np.ndarray:
    """纯 numpy 回退：沿轴 running-max 直线扫描传播（不穿墙，收敛结果与 BFS 相同）。"""
    air = ~solid
    outside = np.zeros_like(solid)
    outside[0, :, :] |= air[0, :, :]
    outside[-1, :, :] |= air[-1, :, :]
    outside[:, 0, :] |= air[:, 0, :]
    outside[:, -1, :] |= air[:, -1, :]
    outside[:, :, 0] |= air[:, :, 0]
    outside[:, :, -1] |= air[:, :, -1]

    limit = max_iter if max_iter is not None else int(sum(solid.shape)) + 8
    for _ in range(limit):
        before = int(outside.sum())
        for axis in range(3):
            for rev in (False, True):
                o = np.moveaxis(outside, axis, 0)
                s = np.moveaxis(solid, axis, 0)
                if rev:
                    o = o[::-1]
                    s = s[::-1]
                n = o.shape[0]
                pos = np.arange(n, dtype=np.int32).reshape((n,) + (1,) * (o.ndim - 1))
                marker = np.where(o, pos * 2 + 3, np.where(s, pos * 2 + 4, np.int32(0)))
                last = np.maximum.accumulate(marker, axis=0)
                last &= 1
                o |= last.astype(bool)
        if int(outside.sum()) == before:
            break
    return outside


def _dir_slices(shape, step: int):
    out = []
    for ax in range(3):
        d = shape[ax]
        if step >= d:
            continue
        for sign in (1, -1):
            dst = [slice(None)] * 3
            src = [slice(None)] * 3
            if sign > 0:
                dst[ax], src[ax] = slice(step, d), slice(0, d - step)
            else:
                dst[ax], src[ax] = slice(0, d - step), slice(step, d)
            out.append((tuple(dst), tuple(src)))
    return out


def _flood_colors_numpy(mask: np.ndarray, rgb: np.ndarray, max_iter: int = None) -> np.ndarray:
    """纯 numpy 回退：倍增步长把最近已知表面颜色推入未填色体素，步长 1 收尾。"""
    out = np.array(rgb, dtype=np.float32, copy=True)
    if not mask.any():
        out[:] = 127.0
        return out
    known = ~np.isnan(out[..., 0]) & mask
    if not known.any():
        out[:] = 127.0
        return out
    limit = max_iter if max_iter is not None else int(sum(mask.shape)) + 8
    max_pow = max(0, (max(mask.shape) - 1).bit_length() - 1)
    steps = [1 << k for k in range(max_pow, 0, -1)]
    slices_map = {s: _dir_slices(mask.shape, s) for s in set(steps + [1])}

    for step in steps:
        for dst, src in slices_map[step]:
            m = mask[dst] & ~known[dst]
            m &= known[src]
            if m.any():
                out_d = out[dst]
                out_d[m] = out[src][m]
                k_d = known[dst]
                k_d[m] = True

    for _ in range(limit):
        changed = False
        for dst, src in slices_map[1]:
            m = mask[dst] & ~known[dst]
            m &= known[src]
            if m.any():
                out_d = out[dst]
                out_d[m] = out[src][m]
                k_d = known[dst]
                k_d[m] = True
                changed = True
        if not changed:
            break
    isn = np.isnan(out[..., 0])
    if isn.any():
        out[isn] = 127.0
    return out


def flood_colors(mask: np.ndarray, rgb: np.ndarray, max_iter: int = None):
    """把表面颜色补全到被填充的内部体素（未取到色的位置为 (127,127,127)）。

    C 路径用多源 BFS：每个内部体素得到 6 连通距离最近的表面颜色，O(体素数) 一次完成。
    """
    mask = np.asarray(mask, dtype=bool)
    lib = _native.get_native()
    if lib is not None and _native.can_use_dims(mask.shape):
        m_u8 = np.ascontiguousarray(mask, dtype=np.uint8)
        src = np.ascontiguousarray(rgb, dtype=np.float32)
        out = np.empty_like(src)
        lim = -1 if max_iter is None else int(max_iter)
        p = m_u8.ctypes.data_as(_native._u8_p)
        a = src.ctypes.data_as(_native._f32_p)
        b = out.ctypes.data_as(_native._f32_p)
        if lib.mc_flood_colors(p, mask.shape[0], mask.shape[1], mask.shape[2], a, b, lim) == 1:
            return out
    return _flood_colors_numpy(mask, rgb, max_iter=max_iter)


_DIRS = ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))


def fill_interior_2d(solid: np.ndarray) -> np.ndarray:
    """二维版的实心化：把被围住的空洞填实。

    分块导出补截面封盖要用。不能拿三维版凑：厚度只有 1 的维度上
    `outside_mask` 的两侧种子会退化成同一层，所有空气都会被判成外部。
    """
    solid = np.asarray(solid, dtype=bool)
    if solid.size == 0 or solid.all():
        return solid.copy()
    h, w = solid.shape
    air = ~solid
    outside = np.zeros_like(solid)
    outside[0, :] |= air[0, :]
    outside[-1, :] |= air[-1, :]
    outside[:, 0] |= air[:, 0]
    outside[:, -1] |= air[:, -1]

    for _ in range(max(h, w) + 2):
        nxt = outside.copy()
        nxt[1:, :] |= outside[:-1, :] & air[1:, :]
        nxt[:-1, :] |= outside[1:, :] & air[:-1, :]
        nxt[:, 1:] |= outside[:, :-1] & air[:, 1:]
        nxt[:, :-1] |= outside[:, 1:] & air[:, :-1]
        if np.array_equal(nxt, outside):
            break
        outside = nxt
    return solid | ~outside


def _box_sum_1d(arr: np.ndarray, axis: int) -> np.ndarray:
    """沿 axis 做宽度 3 的求和（边界按 clip 重复语义取边缘值），纯切片实现。"""
    p = np.roll(arr, 1, axis=axis)
    n = np.roll(arr, -1, axis=axis)
    # 修正 roll 带来的首尾环绕，替换为边缘值
    sl0 = [slice(None)] * arr.ndim
    sl1 = [slice(None)] * arr.ndim
    sl0[axis] = 0
    sl1[axis] = -1
    p[tuple(sl0)] = arr[tuple(sl0)]
    n[tuple(sl1)] = arr[tuple(sl1)]
    return (p + arr) + n


def neighborhood_std(xs, ys, zs, rgb, size) -> np.ndarray:
    """每个命中体素在 3×3×3 邻域内的颜色标准差（各通道平均）。

    C 路径按命中坐标直接累加 27 邻居；numpy 回退用可分离滑窗在整张网格上
    先算 3×3×3 求和与平方和，再只取命中位置计算，避免 27 次三维花式索引。
    """
    xs = np.asarray(xs)
    ys = np.asarray(ys)
    zs = np.asarray(zs)
    n = xs.size
    if n == 0:
        return np.zeros(0, dtype=np.float64)
    sx, sy, sz = (int(v) for v in size)
    rgb_f = np.ascontiguousarray(rgb, dtype=np.float32)
    lib = _native.get_native()
    if lib is not None and _native.can_use_dims(size):
        out = np.empty(n, dtype=np.float64)
        xs64 = np.ascontiguousarray(xs, dtype=np.int64)
        ys64 = np.ascontiguousarray(ys, dtype=np.int64)
        zs64 = np.ascontiguousarray(zs, dtype=np.int64)
        rc = lib.mc_neighborhood_std(
            xs64.ctypes.data_as(_native._i64_p),
            ys64.ctypes.data_as(_native._i64_p),
            zs64.ctypes.data_as(_native._i64_p),
            int(n),
            rgb_f.ctypes.data_as(_native._f32_p),
            sx, sy, sz,
            _native.native_threads(),
            out.ctypes.data_as(_native._f64_p),
        )
        if rc == 1:
            return out

    # numpy 回退：可分离 box filter 计算 E[x] 与 E[x^2]（float32 流式切片）
    finite = np.isfinite(rgb_f[..., 0])
    s1 = np.where(finite[..., None], rgb_f, 0.0).astype(np.float32)
    s2 = s1 * s1
    c = finite.astype(np.float32)
    for ax in range(3):
        for arr in (s1, s2):
            prev_a = np.roll(arr, 1, axis=ax)
            next_a = np.roll(arr, -1, axis=ax)
            sl0 = [slice(None)] * 4; sl0[ax] = 0
            sl1 = [slice(None)] * 4; sl1[ax] = -1
            prev_a[tuple(sl0)] = arr[tuple(sl0)]
            next_a[tuple(sl1)] = arr[tuple(sl1)]
            arr[:] = prev_a + arr + next_a
            del prev_a, next_a
        c = _box_sum_1d(c, ax)

    cnt = c[xs, ys, zs].astype(np.float64)
    good = cnt > 0
    std = np.zeros(n, dtype=np.float64)
    if good.any():
        m1 = s1[xs[good], ys[good], zs[good]].astype(np.float64) / cnt[good, None]
        m2 = s2[xs[good], ys[good], zs[good]].astype(np.float64) / cnt[good, None]
        var = np.clip(m2 - m1 * m1, 0.0, None)
        std[good] = np.sqrt(var).mean(axis=1)
    return std
