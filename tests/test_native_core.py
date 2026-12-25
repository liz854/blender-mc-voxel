"""原生 C 核心与纯 numpy 回退的一致性、以及纹理统计向量化的回归测试。"""

import numpy as np
import pytest

from core import _native
from core import build as core_build
from core import fill as core_fill
from core import palette as core_palette
from core import voxelize as core_voxelize


def _box_mesh(lo, hi):
    lo = np.asarray(lo, dtype=float)
    hi = np.asarray(hi, dtype=float)
    corners = np.array([
        [lo[0], lo[1], lo[2]], [hi[0], lo[1], lo[2]],
        [hi[0], hi[1], lo[2]], [lo[0], hi[1], lo[2]],
        [lo[0], lo[1], hi[2]], [hi[0], lo[1], hi[2]],
        [hi[0], hi[1], hi[2]], [lo[0], hi[1], hi[2]],
    ])
    faces = [
        (0, 1, 2), (0, 2, 3), (4, 6, 5), (4, 7, 6),
        (0, 4, 5), (0, 5, 1), (1, 5, 6), (1, 6, 2),
        (2, 6, 7), (2, 7, 3), (3, 7, 4), (3, 4, 0),
    ]
    return corners, np.asarray(faces, dtype=np.int64)


def test_native_loader_status_and_info():
    s = _native.status()
    assert isinstance(s, str) and s
    info = _native.info()
    assert info["ok"] is True  # 缺 DLL 或非 Windows 时回退也不应判失败
    assert isinstance(info["native_enabled"], bool)


@pytest.mark.parametrize("seed", range(5))
def test_fill_and_flood_native_vs_numpy_fallback(seed, monkeypatch):
    rng = np.random.default_rng(seed)
    sx, sy, sz = 24, 28, 22
    solid = rng.random((sx, sy, sz)) < 0.25
    # 保证一部分种子连通外壁
    solid[:, 0, :] |= rng.random((sx, sz)) < 0.5
    solid[10:15, 10:15, 10:15] = True

    got_fill = core_fill.fill_interior(solid)
    got_outside = core_fill.outside_mask(solid)
    rgb = np.where(
        solid[..., None], rng.uniform(0, 255, (sx, sy, sz, 3)), np.nan
    ).astype(np.float32)
    got_flood = core_fill.flood_colors(got_fill, rgb)

    monkeypatch.setattr(_native, "get_native", lambda: None)
    exp_fill = core_fill.fill_interior(solid)
    exp_outside = core_fill.outside_mask(solid)
    exp_flood = core_fill.flood_colors(exp_fill, rgb)

    # 实心填充与外部空气是拓扑唯一解，必须逐格一致
    assert np.array_equal(got_fill, exp_fill)
    assert np.array_equal(got_outside, exp_outside)
    # 补色：不允许残留 NaN，且所有颜色都必须来自已知表面色或 127 兜底
    assert not np.isnan(got_flood[got_fill]).any()
    assert not np.isnan(exp_flood[got_fill]).any()
    assert np.all(got_flood >= -1e-3) and np.all(got_flood <= 255.5)


def test_voxelize_and_std_native_vs_fallback(monkeypatch):
    v, t = _box_mesh((1.2, 2.3, 3.4), (19.7, 21.2, 18.5))
    vc = np.tile(np.array([[210.0, 60.0, 40.0]]), (len(v), 1))
    size = (24, 26, 24)
    origin = np.zeros(3)

    m1, rgb1 = core_voxelize.voxelize_surface(v, t, size, origin, 1.0, colors=vc)
    s1 = core_fill.neighborhood_std(*np.nonzero(m1), rgb1, size) if m1.any() else np.zeros(0)

    monkeypatch.setattr(_native, "get_native", lambda: None)
    m0, rgb0 = core_voxelize.voxelize_surface(v, t, size, origin, 1.0, colors=vc)
    s0 = core_fill.neighborhood_std(*np.nonzero(m0), rgb0, size) if m0.any() else np.zeros(0)

    # 三角形体素化 SAT 是精确几何谓词，原生与回退掩码必须完全一致
    assert np.array_equal(m1, m0)
    assert np.allclose(s1, s0, atol=1e-3)


def test_texture_targets_vectorized_matches_numpy_percentile():
    rng = np.random.default_rng(7)
    for _ in range(20):
        k = int(rng.integers(1, 80))
        n = int(rng.integers(0, 3000))
        inverse = rng.integers(0, k, size=n)
        std = rng.gamma(2.0, 12.0, size=n)
        got = core_build.texture_targets_by_color(np.arange(k), inverse, std)
        for ci in range(k):
            seg = std[inverse == ci]
            expected = float(np.percentile(seg, 25)) if seg.size else 0.0
            assert got[ci] == pytest.approx(expected, abs=1e-12, rel=1e-12)
        assert np.array_equal(got, np.nan_to_num(got))


def test_nearest_topk_matches_exact_batch_and_is_deterministic():
    pal = core_palette.BlockPalette(
        {f"minecraft:b{i}": (10 * i % 256, (17 * i) % 256, (31 * i) % 256) for i in range(40)},
        stds={f"minecraft:b{i}": (i * 7) % 50 for i in range(40)},
    )
    rng = np.random.default_rng(3)
    rgbs = rng.uniform(0, 255, (500, 3))
    stds = np.asarray(core_palette.TEXTURE_BIN_CENTERS)[rng.integers(0, 4, size=500)]

    top2 = pal.nearest_topk(rgbs, stds=stds, k=2)
    top2_again = pal.nearest_topk(rgbs, stds=stds, k=2)
    assert top2.shape == (2, 500)
    assert np.array_equal(top2, top2_again)

    # 第 1 名应与 nearest_index / nearest_batch(exact=True) 的 argmin 完全一致
    names = pal.nearest_batch(rgbs, stds=stds, exact=True)
    for i, name in enumerate(names):
        assert int(top2[0, i]) == int(pal.nearest_index(rgbs[i], std=stds[i]))
        assert pal.names[int(top2[0, i])] == name

    # k=1 必须与最近邻下标完全一致
    top1 = pal.nearest_topk(rgbs, stds=stds, k=1)
    assert top1.shape == (1, 500)
    assert np.array_equal(top1[0], [pal.nearest_index(c, std=s) for c, s in zip(rgbs, stds)])
