"""选色方案（classic / cluster / matte_building / retro16）与对比预览拼图测试。"""

import numpy as np
import pytest

from core import compare as core_compare
from core import png as core_png
from core import schemes as core_schemes
from core.build import build_voxel_model
from core.color import srgb_to_lab
from core.palette import BlockPalette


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


def _palette():
    colors = {
        "minecraft:white_concrete": (240, 240, 240),
        "minecraft:red_concrete": (220, 40, 40),
        "minecraft:blue_concrete": (40, 80, 220),
        "minecraft:yellow_concrete": (240, 220, 40),
        "minecraft:green_concrete": (40, 180, 60),
        "minecraft:black_concrete": (20, 20, 20),
        "minecraft:stone": (125, 125, 125),
        "minecraft:cobblestone": (110, 110, 110),
        "minecraft:diamond_ore": (130, 190, 190),
        "minecraft:glazed_terracotta_test": (180, 90, 120),
    }
    # 把测试用的伪方块名换成真名，避免 _is_matte_family 误判
    colors["minecraft:red_glazed_terracotta"] = colors.pop("minecraft:glazed_terracotta_test")
    stds = {k: 3.0 for k in colors}
    stds["minecraft:stone"] = 22.0
    stds["minecraft:cobblestone"] = 28.0
    stds["minecraft:diamond_ore"] = 35.0
    stds["minecraft:red_glazed_terracotta"] = 30.0
    return BlockPalette(colors, stds=stds)


def _non_air_names(model):
    return {s.name for s in model.palette if s.name != "minecraft:air"}


def test_scheme_registry_and_defaults():
    ids = [s["id"] for s in core_schemes.list_schemes()]
    assert ids == ["classic", "cluster", "matte_building", "retro16"]
    for s in core_schemes.list_schemes():
        assert s["label"] and s["summary"] and s["best_for"]
    assert core_schemes.resolve_scheme_options("classic")["max_kinds"] == 24
    assert core_schemes.resolve_scheme_options("retro16")["max_kinds"] == 16
    assert core_schemes.resolve_scheme_options("cluster", max_kinds=32)["max_kinds"] == 32
    assert core_schemes.resolve_scheme_options("matte_building")["merge_de"] == 6.0
    with pytest.raises(ValueError):
        core_schemes.normalize_scheme("does_not_exist")


def test_classic_default_is_unchanged_by_scheme_params():
    v, t = _box_mesh((0, 0, 0), (10, 10, 10))
    c = np.tile(np.array([[120.0, 140.0, 160.0]]), (len(v), 1))
    pal = _palette()
    m_default = build_voxel_model(v, t, c, 1.0, pal, solid=True)
    m_explicit = build_voxel_model(
        v, t, c, 1.0, pal, solid=True, color_scheme="classic", merge_de=0.0
    )
    assert np.array_equal(m_default.blocks, m_explicit.blocks)
    assert m_default._color_quality["mean_delta_e"] >= 0.0


def test_merge_color_groups_by_delta_e():
    # 两个相距很近的颜色 + 一个很远的大红色
    rgb = np.array([[120, 120, 120], [123, 121, 119], [230, 20, 20]], dtype=np.float64)
    lab = srgb_to_lab(rgb)
    groups = core_schemes.merge_color_groups(lab, np.array([100.0, 50.0, 80.0]), merge_de=6.0)
    assert groups[0] == groups[1]
    assert groups[2] != groups[0]
    groups0 = core_schemes.merge_color_groups(lab, np.array([1.0, 1.0, 1.0]), merge_de=0.0)
    assert np.array_equal(groups0, [0, 1, 2])


def test_merge_color_groups_exact_match_bruteforce():
    rng = np.random.default_rng(11)
    for mde in (4.0, 8.0, 12.0):
        lab = srgb_to_lab(rng.uniform(0, 255, (900, 3)))
        w = rng.uniform(1, 50, 900)
        order = np.lexsort((np.arange(len(lab)), -w))
        got = core_schemes.merge_color_groups(lab, w, mde)
        expected = np.empty(len(lab), dtype=np.int64)
        leaders = []
        for idx in order:
            best = -1
            best_d2 = float("inf")
            for li, L in enumerate(leaders):
                d2 = float(((L - lab[idx]) ** 2).sum())
                if d2 <= mde * mde and d2 < best_d2:
                    best_d2 = d2
                    best = li
            if best >= 0:
                expected[idx] = best
            else:
                expected[idx] = len(leaders)
                leaders.append(lab[idx])
        assert np.array_equal(got, expected)


def test_kmeans_preserves_small_accent_color():
    # 1000 个近似灰 + 30 个跳脱的大红：k=3 时红色必须独占一个簇
    rng = np.random.default_rng(0)
    grey_rgb = np.clip(rng.normal(120, 4, (40, 3)), 0, 255)
    red_rgb = np.array([[240, 25, 30], [235, 30, 28]])
    all_rgb = np.concatenate([grey_rgb, red_rgb])
    # 每个唯一色给体素权重（灰各 ~25 格，红共 30 格）
    w = np.concatenate([np.full(len(grey_rgb), 25.0), np.array([15.0, 15.0])])
    lab = srgb_to_lab(all_rgb)
    g1 = core_schemes.kmeans_color_groups(lab, w, k=3)
    g2 = core_schemes.kmeans_color_groups(lab, w, k=3)
    assert np.array_equal(g1, g1)  # 标签自身合法
    # 用相同输入跑两次，标签可能因簇号命名不同，但同组关系必须一致（矩阵法比较）
    def same_partition(a, b):
        return np.array_equal(a[:, None] == a[None, :], b[:, None] == b[None, :])
    assert same_partition(g1, g2)
    assert g1[-2] == g1[-1]
    assert np.all(g1[-2] != g1[:-2])
    # 灰族内部不会被拆出比红还大的簇数（两个灰簇 + 一个红簇）
    assert len(np.unique(g1)) == 3


def test_build_cluster_deterministic_and_bounded():
    v, t = _box_mesh((0, 0, 0), (14, 14, 14))
    xs = np.linspace(0, 255, len(v))
    c = np.stack([xs, 255 - xs, (xs * 2) % 255], axis=1)
    pal = _palette()
    m1 = build_voxel_model(v, t, c, 1.0, pal, color_scheme="cluster", max_kinds=4, solid=True)
    m2 = build_voxel_model(v, t, c, 1.0, pal, color_scheme="cluster", max_kinds=4, solid=True)
    assert np.array_equal(m1.blocks, m2.blocks)
    assert len(_non_air_names(m1)) <= 4
    assert m1._color_scheme == "cluster"
    assert 0 <= m1._color_quality["mean_delta_e"] <= m1._color_quality["p95_delta_e"] + 1e-9


def test_matte_building_pool_filters_ore_and_glazed():
    pal = _palette()
    sub = core_schemes.apply_scheme_palette(pal, "matte_building")
    assert "minecraft:red_concrete" in sub.names
    assert "minecraft:diamond_ore" not in sub.names
    assert "minecraft:stone" not in sub.names
    assert "minecraft:red_glazed_terracotta" not in sub.names

    v, t = _box_mesh((0, 0, 0), (10, 10, 10))
    c = np.tile(np.array([[125.0, 130.0, 128.0]]), (len(v), 1))
    m = build_voxel_model(v, t, c, 1.0, pal, color_scheme="matte_building", solid=True)
    names = _non_air_names(m)
    assert names and all(n in sub.names for n in names)

    # filter_scheme_pool=False 时不应用哑光过滤（例如用户显式指定了白名单）
    m2 = build_voxel_model(
        v, t, np.full((len(v), 3), 125.0), 1.0, pal,
        color_scheme="matte_building", filter_scheme_pool=False, solid=True,
    )
    assert _non_air_names(m2)


def test_retro16_at_most_16_kinds_even_without_max_kinds():
    pal = _palette()
    v, t = _box_mesh((0, 0, 0), (20, 20, 20))
    xs = np.linspace(0, 255, len(v))
    c = np.stack([(xs * 3) % 255, (xs * 5) % 255, (xs * 7) % 255], axis=1)
    m = build_voxel_model(
        v, t, c, 1.0, pal, color_scheme="retro16", max_kinds=0, noise=0, solid=False
    )
    assert 1 <= len(_non_air_names(m)) <= 16


def test_png_encode_roundtrip_and_comparison_grid(tmp_path):
    rng = np.random.default_rng(5)
    rgb = rng.integers(0, 255, size=(40, 60, 3), dtype=np.uint8)
    data = core_png.encode_rgb(rgb)
    w, h, rgba = core_png.decode(data)
    assert (w, h) == (60, 40)
    assert np.array_equal(rgba[..., :3], rgb)
    assert np.all(rgba[..., 3] == 255)

    colors = [(200, 30, 30), (30, 200, 30), (30, 30, 200), (230, 220, 40)]
    cells = []
    for i, col in enumerate(colors):
        arr = np.empty((300, 400, 4), dtype=np.uint8)
        arr[..., :3] = col
        arr[..., 3] = 255
        p = tmp_path / f"cell_{i}.png"
        p.write_bytes(core_png.encode_rgb(arr[..., :3]))
        cells.append({"title": f"{i + 1} SCHEME_{i}", "subtitle": f"KINDS 1{i}  DE 2.{i}", "path": str(p)})

    out_png = tmp_path / "compare.png"
    info = core_compare.write_comparison_grid(cells, str(out_png), cols=2, cell_size=200)
    assert info["width"] == 2 * 200 + 3 * 16
    assert info["height"] == 2 * (50 + 200) + 3 * 16
    w2, h2, grid_rgba = core_png.decode(out_png.read_bytes())
    assert (w2, h2) == (info["width"], info["height"])

    # 每个格子的图像区中心应是对应的纯色（附近取中位数避开像素噪声）
    pad, cs, hh = 16, 200, 50
    for i, col in enumerate(colors):
        r, c = divmod(i, 2)
        x = pad + c * (cs + pad) + cs // 2
        y = pad + r * (hh + cs + pad) + hh + cs // 2
        patch = grid_rgba[y - 5 : y + 5, x - 5 : x + 5, :3].reshape(-1, 3)
        med = np.median(patch, axis=0)
        assert np.allclose(med, np.array(col), atol=2)

    # 标题栏里确实画了点阵字（白色像素存在）
    hdr = grid_rgba[pad + 4 : pad + hh - 4, pad + 8 : pad + 160, :3]
    assert int((hdr == 255).all(axis=2).sum()) > 30
