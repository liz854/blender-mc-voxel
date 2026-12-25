"""选色方案（预设 + 颜色归并策略）。纯 numpy，不依赖 bpy。

把「选色方案」拆成四个可组合环节里的前三格参数：
  1. 候选池（如哑光净面方案只用低纹理方块族；用户白名单优先）
  2. 颜色归并（经典精确唯一色 / ΔE 阈值合并 / 确定性 K-means / 固定 16 锚点色板）
  3. 约束收口仍由 build.py 统一完成（纹理匹配、噪声、重力、max_kinds）。
"""

from __future__ import annotations

import numpy as np

from .color import srgb_to_lab
from .palette import BlockPalette

SCHEMES = {
    "classic": {
        "id": "classic",
        "label": "经典保真",
        "short": "最像原色，自由度高",
        "summary": "按精确色差 ΔE76 选最像的方块；可用「同色合并阈值」消除同色墙面花斑",
        "best_for": "配色本来就很准的模型、建筑涂装、第一次导出",
        "defaults": {"max_kinds": 24, "noise": 0, "merge_de": 0.0},
    },
    "cluster": {
        "id": "cluster",
        "label": "智能聚类保色",
        "short": "保住小面积强调色",
        "summary": "按色彩距离把颜色聚成上限簇再匹配，眼睛/logo 等小面积点缀色不被大色块吞掉",
        "best_for": "AI 生成模型、手办、角色、带关键小色块的模型",
        "defaults": {"max_kinds": 16, "noise": 0, "merge_de": 0.0},
    },
    "matte_building": {
        "id": "matte_building",
        "label": "哑光净面建筑",
        "short": "低纹理墙面干净无花点",
        "summary": "优先用混凝土、陶瓦等低纹理方块，并先合并相近颜色，墙面干净少花点",
        "best_for": "现代建筑外墙、室内墙面、几何体块",
        "defaults": {"max_kinds": 24, "noise": 0, "merge_de": 6.0},
    },
    "retro16": {
        "id": "retro16",
        "label": "复古 16 色板",
        "short": "16 种固定色块最利落",
        "summary": "颜色吸附到 16 个固定像素锚点色，一锚点固定一种方块，色块利落种类极少",
        "best_for": "像素风雕塑、复古游戏感造型、追求极少方块种类快速加载",
        "defaults": {"max_kinds": 16, "noise": 0, "merge_de": 0.0},
    },
}

DEFAULT_SCHEME = "classic"

# PICO-8 经典 16 色（复古像素游戏常用色板，明暗跨度大、冷暖都有）
RETRO16_ANCHORS = (
    ((0, 0, 0), "黑"),
    ((29, 43, 83), "深蓝"),
    ((126, 37, 83), "暗紫红"),
    ((0, 135, 81), "墨绿"),
    ((171, 82, 54), "棕"),
    ((95, 87, 79), "深灰"),
    ((194, 195, 199), "浅灰"),
    ((255, 241, 232), "米白"),
    ((255, 0, 77), "正红"),
    ((255, 163, 0), "橙"),
    ((255, 236, 39), "黄"),
    ((0, 228, 54), "亮绿"),
    ((41, 173, 255), "天蓝"),
    ((131, 118, 156), "薰衣草紫"),
    ((255, 119, 168), "粉"),
    ((255, 204, 170), "桃肤色"),
)

_RETRO16_RGB = np.asarray([c for c, _ in RETRO16_ANCHORS], dtype=np.float64)
_RETRO16_LAB = srgb_to_lab(_RETRO16_RGB)


def normalize_scheme(scheme: str) -> str:
    s = (scheme or DEFAULT_SCHEME).strip().lower()
    if s not in SCHEMES:
        raise ValueError(f"未知选色方案 {scheme!r}，可选：{', '.join(SCHEMES)}")
    return s


def scheme_defaults(scheme: str) -> dict:
    return dict(SCHEMES[normalize_scheme(scheme)]["defaults"])


def resolve_scheme_options(scheme="classic", max_kinds=None, noise=None, merge_de=None) -> dict:
    """把 None 参数替换成方案默认值；显式传入的值（包括 0）原样保留。"""
    sid = normalize_scheme(scheme)
    d = SCHEMES[sid]["defaults"]
    return {
        "color_scheme": sid,
        "max_kinds": int(d["max_kinds"] if max_kinds is None else max_kinds),
        "noise": int(d["noise"] if noise is None else noise),
        "merge_de": float(d["merge_de"] if merge_de is None else merge_de),
    }


def list_schemes() -> list:
    """给 CLI --list-schemes 用的可 JSON 序列化列表。"""
    return [
        {
            "id": s["id"],
            "label": s["label"],
            "short": s["short"],
            "summary": s["summary"],
            "best_for": s["best_for"],
            "defaults": dict(s["defaults"]),
        }
        for s in SCHEMES.values()
    ]


def _is_matte_family(name: str) -> bool:
    short = name.split(":", 1)[-1]
    if short.endswith("_concrete"):
        return True
    if short == "terracotta" or short.endswith("_terracotta"):
        return "glazed" not in short
    return short in {
        "smooth_stone",
        "quartz_block",
        "smooth_quartz",
        "smooth_basalt",
        "polished_andesite",
        "polished_diorite",
        "polished_granite",
        "polished_deepslate",
    }


def apply_scheme_palette(palette: BlockPalette, scheme: str, max_std: float = 18.0) -> BlockPalette:
    """按方案筛选候选方块池。返回 palette 或其子集 BlockPalette（不修改原 palette）。"""
    sid = normalize_scheme(scheme)
    if sid != "matte_building":
        return palette

    names = list(palette.names)
    n = len(names)
    matte_flags = np.array([_is_matte_family(nm) for nm in names], dtype=bool)
    if getattr(palette, "has_texture_info", False):
        stds = np.asarray(palette.stds, dtype=np.float64)
        low_std = stds <= max_std
        keep = matte_flags & low_std
        # 仅当色板本身较大而哑光族太窄（不足 24 色）时，才用低 std 方块补齐到一小池；
        # 小色板（如兜底 96 色或小测试集）保持纯哑光子集，不把矿石/花釉塞回来。
        target_min = min(24, max(4, n // 12))
        if int(keep.sum()) < target_min:
            order = np.argsort(stds, kind="stable")
            pool_cap = max(int(keep.sum()), min(32, n // 4))
            pool_cap = min(pool_cap, n)
            for idx in order:
                if int(keep.sum()) >= pool_cap:
                    break
                short = names[idx].split(":", 1)[-1]
                if not keep[idx] and not _is_gravity_name(names[idx]) and "glazed" not in short and stds[idx] <= max_std * 1.5:
                    keep[idx] = True
    else:
        keep = matte_flags

    if not keep.any() or int(keep.sum()) == n:
        return palette

    sub_names = [names[i] for i in range(n) if keep[i]]
    sub_colors = {nm: tuple(float(v) for v in palette.rgbs[i]) for i, nm in enumerate(names) if keep[i]}
    sub_stds = None
    if getattr(palette, "stds", None) is not None and len(palette.stds) == n:
        sub_stds = {nm: float(palette.stds[i]) for i, nm in enumerate(names) if keep[i]}
    return BlockPalette(
        sub_colors,
        stds=sub_stds,
        texture_weight=float(getattr(palette, "texture_weight", 1.0)) * 2.0,
    )


def _is_gravity_name(name: str) -> bool:
    from .gravity import is_gravity_block

    return is_gravity_block(name)


def merge_color_groups(uniq_lab: np.ndarray, weights: np.ndarray, merge_de: float) -> np.ndarray:
    """把相近颜色吸平成组：网格加速的贪心组长聚类（星形结构，非传递串联）。

    - 按体素权重从大到小（平局按原下标）处理：常见墙面主色优先当组长，相近色并入它。
    - 组内每个点都与组长距离 <= merge_de（星形半径约束），红蓝灰不会跨色串成一锅。
    - 速度关键：用边长 merge_de 的空间网格索引，只搜该点周围 27 个格里的候选组长，
      不跟全局所有组长算距离，十万级唯一色也只要零点几秒。
    全程固定顺序与最小下标平局规则，结果严格确定。
    """
    k = len(uniq_lab)
    if k == 0 or merge_de <= 0:
        return np.arange(k, dtype=np.int64)
    h = float(merge_de)
    thresh2 = h * h
    labs = np.asarray(uniq_lab, dtype=np.float64)
    w = np.asarray(weights, dtype=np.float64)
    order = np.lexsort((np.arange(k), -w))

    q = np.floor(labs / h).astype(np.int64)
    stride = np.int64(1 << 20)  # 每轴 20 bit（Lab/h 网格远小于此范围，留 512 余量）
    bias = np.int64(1 << 19)
    cell_codes = (q[:, 0] + bias) * stride * stride + (q[:, 1] + bias) * stride + (q[:, 2] + bias)

    offsets = np.array(
        [(dx, dy, dz) for dx in (-1, 0, 1) for dy in (-1, 0, 1) for dz in (-1, 0, 1)],
        dtype=np.int64,
    )
    offset_codes = (
        offsets[:, 0] * stride * stride + offsets[:, 1] * stride + offsets[:, 2]
    )  # (27,)

    leader_labs = np.empty((k, 3), dtype=np.float64)
    leader_codes = np.empty(k, dtype=np.int64)
    n_leaders = 0
    groups = np.empty(k, dtype=np.int64)

    step = 512
    for start in range(0, k, step):
        idx_chunk = order[start : start + step]
        m = len(idx_chunk)
        old_lid = np.full(m, -1, dtype=np.int64)
        old_d2 = np.full(m, np.inf, dtype=np.float64)

        if n_leaders:
            l_codes = leader_codes[:n_leaders]
            sort_l = np.argsort(l_codes, kind="stable")
            scodes = l_codes[sort_l]  # 有序组长格编码

            # (m, 27) 邻居格编码 -> 平铺后查左右边界，展开成 CSR 候选对
            nb_codes = (cell_codes[idx_chunk][:, None] + offset_codes[None, :]).reshape(-1)
            lo = np.searchsorted(scodes, nb_codes, side="left")
            hi = np.searchsorted(scodes, nb_codes, side="right")
            cnt = hi - lo
            active = cnt > 0
            if np.any(active):
                s_lo = lo[active]
                s_cnt = cnt[active]
                p_of_entry = np.repeat(np.arange(m, dtype=np.int64), 27)[active]
                total_pairs = int(s_cnt.sum())
                entry_idx = np.repeat(np.arange(len(s_lo)), s_cnt)
                within = np.arange(total_pairs, dtype=np.int64) - np.repeat(
                    np.cumsum(s_cnt) - s_cnt, s_cnt
                )
                sorted_pos = s_lo[entry_idx] + within
                pair_p = p_of_entry[entry_idx]
                pair_lid = sort_l[sorted_pos]

                diff = labs[idx_chunk[pair_p]] - leader_labs[pair_lid]
                d2 = np.einsum("ij,ij->i", diff, diff)
                close = d2 <= thresh2
                if np.any(close):
                    cp = pair_p[close]
                    cl = pair_lid[close]
                    cd2 = d2[close]
                    ord_idx = np.lexsort((cl, cd2, cp))
                    sp = cp[ord_idx]
                    first = np.empty(len(sp), dtype=bool)
                    first[0] = True
                    first[1:] = sp[1:] != sp[:-1]
                    chosen_rows = ord_idx[first]
                    old_lid[cp[chosen_rows]] = cl[chosen_rows]
                    old_d2[cp[chosen_rows]] = cd2[chosen_rows]

        # 逐点与「本块内更早产生的新组长」和「旧组长最优解」择优，与顺序暴力贪心完全等价
        assigned = np.empty(m, dtype=np.int64)
        new_rows = []
        new_labs = []
        new_gids = []
        for row in range(m):
            p = labs[idx_chunk[row]]
            n_best = -1
            n_d2 = np.inf
            if new_labs:
                nl = np.asarray(new_labs, dtype=np.float64)
                nd = nl - p
                nd2 = np.einsum("ij,ij->i", nd, nd)
                n_best = int(np.argmin(nd2))
                n_d2 = float(nd2[n_best])
                if n_d2 > thresh2:
                    n_best = -1
            o_id = int(old_lid[row])
            # 平局时旧组长 id 更小（编号排在前面），优先选旧组长
            if o_id >= 0 and (n_best < 0 or old_d2[row] <= n_d2):
                assigned[row] = o_id
            elif n_best >= 0:
                assigned[row] = new_gids[n_best]
            else:
                assigned[row] = n_leaders + len(new_labs)
                new_rows.append(row)
                new_labs.append(p)
                new_gids.append(int(assigned[row]))

        if new_rows:
            cnt_new = len(new_rows)
            src_idx = idx_chunk[np.asarray(new_rows, dtype=np.int64)]
            leader_labs[n_leaders : n_leaders + cnt_new] = labs[src_idx]
            leader_codes[n_leaders : n_leaders + cnt_new] = cell_codes[src_idx]
            n_leaders += cnt_new

        groups[idx_chunk] = assigned

    return groups


def kmeans_color_groups(uniq_lab: np.ndarray, weights: np.ndarray, k: int, iters: int = 10) -> np.ndarray:
    """确定性 Lab K-means：最远点（按 sqrt(体素数) 加权）初始化 + 体素数加权 Lloyd 迭代。

    相比按出现次数砍 max_kinds，小面积但色彩跳脱的强调色（眼睛、嘴唇、logo）距离主色远，
    会优先拿到独立簇中心，不会被大面积底色吞掉。
    """
    n = len(uniq_lab)
    if n == 0:
        return np.zeros(0, dtype=np.int64)
    k = max(1, min(int(k), n))
    if k == n:
        return np.arange(n, dtype=np.int64)
    if k == 1:
        return np.zeros(n, dtype=np.int64)

    w = np.asarray(weights, dtype=np.float64)
    sqrt_w = np.sqrt(np.maximum(w, 1.0))
    labs = np.asarray(uniq_lab, dtype=np.float64)

    centers = np.empty((k, 3), dtype=np.float64)
    centers[0] = labs[int(np.argmax(w))]
    min_d2 = np.einsum("ij,ij->i", labs - centers[0], labs - centers[0])
    for c in range(1, k):
        idx = int(np.argmax(min_d2 * sqrt_w))
        centers[c] = labs[idx]
        diff = labs - centers[c]
        d2 = np.einsum("ij,ij->i", diff, diff)
        min_d2 = np.minimum(min_d2, d2)

    labels = np.full(n, -1, dtype=np.int64)
    c_norm2 = np.einsum("ij,ij->i", centers, centers)
    q_norm2 = np.einsum("ij,ij->i", labs, labs)
    for _ in range(max(1, int(iters))):
        new_labels = np.empty(n, dtype=np.int64)
        step = 16384
        for s in range(0, n, step):
            chunk = labs[s : s + step]
            d2 = q_norm2[s : s + step, None] + c_norm2[None, :] - 2.0 * (chunk @ centers.T)
            new_labels[s : s + step] = np.argmin(d2, axis=1)
        labels_changed = not np.array_equal(new_labels, labels)
        labels = new_labels

        tot_w = np.bincount(labels, weights=w, minlength=k)
        for ch in range(3):
            centers[:, ch] = np.bincount(labels, weights=w * labs[:, ch], minlength=k) / np.maximum(tot_w, 1e-12)
        # 空簇：放到当前离所属中心最远的体素点上，保证簇数不缩水
        for j in range(k):
            if tot_w[j] <= 0:
                nearest_idx = labels
                d2_own = np.einsum("ij,ij->i", labs - centers[nearest_idx], labs - centers[nearest_idx])
                j_far = int(np.argmax(d2_own))
                centers[j] = labs[j_far]
                tot_w[j] = 1.0
        c_norm2 = np.einsum("ij,ij->i", centers, centers)
        if not labels_changed:
            break
    return np.unique(labels, return_inverse=True)[1]


def _group_mean_rgb(uniq_rgb, group_of_color, weights, n_groups):
    tot = np.bincount(group_of_color, weights=weights, minlength=n_groups)
    out = np.empty((n_groups, 3), dtype=np.float64)
    for ch in range(3):
        num = np.bincount(group_of_color, weights=weights * uniq_rgb[:, ch], minlength=n_groups)
        out[:, ch] = num / np.maximum(tot, 1e-12)
    return out


def plan_color_groups(uniq_rgb, inverse, scheme="classic", merge_de=None, max_kinds=0) -> dict:
    """把唯一色映射到颜色组。

    返回 dict:
      group_of_color : (K_unique,) int64，每个唯一色属于哪个组（0..G-1）
      group_rgb      : (G,3) float64，每组用于匹配方块的代表 RGB
      group_count    : int，组数 G
      is_identity    : bool，True 表示没有发生归并（group_of_color 就是恒等映射）
      use_texture    : bool，本方案是否建议继续做纹理 std 匹配
    """
    sid = normalize_scheme(scheme)
    rgb = np.asarray(uniq_rgb, dtype=np.float64).reshape(-1, 3)
    k = len(rgb)
    weights = np.bincount(np.asarray(inverse), minlength=k).astype(np.float64)
    eff_merge = SCHEMES[sid]["defaults"]["merge_de"] if merge_de is None else float(merge_de)

    if sid == "retro16" and k > 0:
        lab_rgb = srgb_to_lab(rgb)
        d2 = (
            np.einsum("ij,ij->i", lab_rgb, lab_rgb)[:, None]
            + np.einsum("ij,ij->i", _RETRO16_LAB, _RETRO16_LAB)[None, :]
            - 2.0 * (lab_rgb @ _RETRO16_LAB.T)
        )
        group_of_color = np.argmin(d2, axis=1).astype(np.int64)
        return {
            "group_of_color": group_of_color,
            "group_rgb": _RETRO16_RGB.copy(),
            "group_count": 16,
            "is_identity": False,
            "use_texture": False,
        }

    if sid == "cluster" and k > 0:
        kk = int(max_kinds) if int(max_kinds or 0) > 0 else int(SCHEMES["cluster"]["defaults"]["max_kinds"])
        group_of_color = kmeans_color_groups(srgb_to_lab(rgb), weights, kk)
        n_groups = int(group_of_color.max()) + 1 if k else 0
        return {
            "group_of_color": group_of_color,
            "group_rgb": _group_mean_rgb(rgb, group_of_color, weights, n_groups),
            "group_count": n_groups,
            "is_identity": False,
            "use_texture": True,
        }

    if eff_merge > 0 and k > 0:
        group_of_color = merge_color_groups(srgb_to_lab(rgb), weights, eff_merge)
        n_groups = int(group_of_color.max()) + 1 if k else 0
        return {
            "group_of_color": group_of_color.astype(np.int64),
            "group_rgb": _group_mean_rgb(rgb, group_of_color, weights, n_groups),
            "group_count": n_groups,
            "is_identity": False,
            "use_texture": True,
        }

    identity = np.arange(k, dtype=np.int64)
    return {
        "group_of_color": identity,
        "group_rgb": rgb,
        "group_count": k,
        "is_identity": True,
        "use_texture": True,
    }
