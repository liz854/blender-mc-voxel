# AGENTS.md — 给 AI 的操作手册

这份文件写给**接手这个仓库的 AI**。读完你应该能独立完成：装扩展、把任意 3D 模型转成
Minecraft 投影、读懂结果、以及在需要时安全地改代码。

人类用户不需要读这个（README 更适合），你也不需要问人类任何环境问题——下面都写了怎么自己查。

---

## 1. 这是什么

一个 Blender 扩展：把 3D 模型体素化成 Minecraft 方块，导出成 **`.litematic`** 投影文件，
在游戏里用 Litematica 加载后照着搭。

核心能力：

- 直接读客户端 jar，用 **真实方块平均色** 做 CIE Lab ΔE76 最近邻匹配（不是拍脑袋的色表）
- 按纹理粗糙度做二次匹配（平面配平纹理方块）
- 自动限高、重力方块保护、方块种类上限、分块导出、噪声去单调

**唯一输出格式是 `.litematic`。** `.schem` 和结构方块 `.nbt` 已经删了，别去找。

---

## 2. 装（不用打开 Blender）

```bash
python tools/install.py
```

它会自己找 Blender（PATH / 环境变量 `BLENDER` / 官方安装 / Steam 各盘库 / 便携版），
然后打包 → 装到 `user_default` → 自检。全程输出 JSON。

指定 Blender：

```bash
python tools/install.py --blender "D:/Blender/blender.exe"
```

**读结果**：`ok: true` 才算成功。失败时看 `error` 字段，`steps` 里会指出哪一步挂了。

---

## 3. 导出（核心命令）

```bash
<blender> -b --python tools/cli_export.py -- --input <模型> --cells <格数>
```

例：

```bash
# glb 模型 → 最长边 64 格
blender -b --python tools/cli_export.py -- --input avocado.glb --cells 64

# blend 场景 → 实心 + 最多 16 种方块 + 带预览图
blender -b --python tools/cli_export.py -- --input house.blend --cells 120 \
    --solid --max-kinds 16 --preview house.png

# 结果写成 JSON 文件（推荐，便于解析）
blender -b --python tools/cli_export.py -- --input a.glb --cells 80 --json result.json
```

**注意 `--` 分隔符**：`--` 之前是 Blender 的参数，之后才是本脚本的。漏了会报
`unrecognized arguments`。

### 参数表

| 参数 | 默认 | 说明 |
|---|---|---|
| `--input, -i` | 必填 | `.blend` `.glb` `.gltf` `.obj` `.fbx` `.stl` `.ply` |
| `--out, -o` | 输入同目录同名 `.litematic` | 输出路径 |
| `--json` | 打印到 stdout | 结果 JSON 落盘 |
| `--cells` | — | **推荐**。按最长边切成 N 格 |
| `--block-size` | 1.0 | 1 体素 = N 米。与 `--cells` 二选一，`--cells` 优先 |
| `--solid` | 关 | 实心填充。默认只出外壳 |
| `--color-scheme` | `classic` | 选色方案：`classic`(经典保真) / `cluster`(智能聚类保色) / `matte_building`(哑光净面建筑) / `retro16`(复古 16 色板) |
| `--merge-de` | 按方案（classic=0, matte=6） | 同色合并阈值 ΔE。把 Lab 网格内相近色先吸平再匹配，0 = 不合并 |
| `--max-kinds` | 按方案（24 / 16 / 24 / 16） | 方块种类上限，0 = 不限（显式传值优先于方案默认） |
| `--noise` | 按方案（均 0） | 0–100，打散同色大面积 |
| `--work-blocks` | 关 | 允许工作方块（熔炉/工作台/红石机械等，默认排除防卡顿） |
| `--no-light-blocks` | 关 | 排除照明方块（默认允许） |
| `--object` | 合并全部 | `.blend` 里只导指定物体 |
| `--jar` | 自动找 | 客户端 jar 路径 |
| `--data-version` | 自动 | MinecraftDataVersion，26.3 = 5023 |
| `--dimension` | overworld | `overworld` / `nether` / `end` |
| `--region-size` | 0（整块） | litematic region 边长 |
| `--max-voxels` | 24,000,000 | 单段网格上限，超了自动分块 |
| `--no-split` | 关 | 禁止分块，超了直接报错 |
| `--preview` | — | 同时渲染等距预览图（`.png`） |
| `--compare-schemes` | 关 | 额外渲染 4 个选色方案的 2×2 对比预览图，并在 JSON 里给出各方案的块数/种类/色差（需单段网格） |
| `--compare-out` | `<输出名>.schemes.png` | `--compare-schemes` 对比图保存路径 |
| `--check` | — | 只做环境自检（含 `native_accel` 原生加速状态） |
| `--list-blocks` | — | 列出当前可用方块（JSON） |
| `--list-schemes` | — | 列出 4 个选色方案的风格说明、适用场景与默认参数（JSON） |

### 其他入口

```bash
# 环境自检：扩展装没装、jar 找到没、色板多少种
blender -b --python tools/cli_export.py -- --check

# 当前能用的方块清单
blender -b --python tools/cli_export.py -- --list-blocks

# 选色方案清单（描述 + 默认参数）
blender -b --python tools/cli_export.py -- --list-schemes

# 一次出 4 个方案的对比图与各方案色差统计，方便替用户挑
blender -b --python tools/cli_export.py -- --input a.glb --cells 72 \
    --color-scheme cluster --compare-schemes --json result.json
```

---

## 4. 读结果

成功：

```json
{
  "ok": true,
  "input": "…/a.glb",
  "block_size": 0.136719,
  "grid": [60, 44, 38],
  "parts": 1,
  "blocks": 8596,
  "kinds": 14,
  "outputs": [
    {"path": "…/a.litematic", "blocks": 8596, "size": [60,44,38], "kinds": 14, "bytes": 558733}
  ],
  "preview": "…/a.png",
  "color_scheme": {"id": "classic", "label": "经典保真", "max_kinds": 24, "noise": 0, "merge_de": 0.0, "mean_delta_e": 7.1, "p95_delta_e": 14.2},
  "comparison_preview": null,
  "baked_texture": false,
  "data_version": 5023,
  "palette": {"source": "jar", "total": 345, "candidates": 369, "excluded_work_blocks": 24},
  "warnings": []
}
```

关键字段：

- **`blocks`** — 方块总数。这是 Litematica 加载压力的主要来源
- **`kinds`** — 用了多少种方块。Litematica 按调色板逐项建模型缓存，**种类多比块数多更容易卡**
- **`parts`** — 大于 1 表示分块了，`outputs` 会有多个文件
- **`warnings`** — 非致命问题（超限高、没给尺寸按 1 米算、选色色差偏大等），**要转告用户**
- **`color_scheme.mean_delta_e` / `p95_delta_e`** — 选色质量指标（原模型颜色到最终匹配方块颜色的加权平均 ΔE76 与 95% 分位 ΔE76，不含噪声/重力微调）。`p95_delta_e > 25` 时脚本会自动往 `warnings` 写建议（换 `cluster` 或调大 `--max-kinds`）。
- **`comparison_preview`** — 开了 `--compare-schemes` 时给出对比图路径与 4 个方案各自的 `kinds`、`mean_delta_e`、`p95_delta_e` 数组（`comparison_preview.schemes`），可以直接让用户看图挑，或 AI 自己看图挑。

**给 AI 的选色决策建议**：
1. 拿不准配色风格时先跑一次 `--compare-schemes`（可加 `--preview`），用 Read/看图工具看对比 PNG，结合各方案的 `mean_delta_e` 挑一个。
2. 模型有大面积近似色 + 少量关键点缀色（角色、手办、带 logo 道具）优先 `--color-scheme cluster`（它按 Lab 色彩距离聚类，不像按频率砍 `max_kinds` 那样把小面积强调色并掉）。
3. 外墙/现代建筑嫌墙上有花点用 `matte_building`（或 `classic --merge-de 5`）；追求像素块感、极少方块种类秒加载用 `retro16`。
4. 选定方案后用 `--color-scheme <id>` 正式导出 `.litematic`。方案预览默认各自用招牌 `max_kinds` 出图，显式传 `--max-kinds` 只影响主导出。
- **`baked_texture`** — 模型原本是贴图，被烘到顶点色了。为 `false` 且模型有贴图时，颜色可能全白

失败：

```json
{"ok": false, "error": "…", "traceback": "…"}
```

**退出码非 0**。别只看 stdout 就以为成功。

---

## 5. 常见任务

**模型导出来全是白的**
→ 模型没有顶点色也没有贴图/UV。Blender 的 `mesh_to_mc` 只认顶点色。
→ 让用户在 Blender 里涂色，或给模型贴图（脚本会自动按 UV 烘焙）。

**加载投影卡到动不了**
按顺序调：`--max-kinds 12` → `--cells` 减半（块数约降到 1/4）→ 确认没加 `--solid`。
还卡就是游戏侧：让用户关掉 Litematica 的 Schematic Verifier。

**模型太高摆不下**
`warnings` 会提示超过 384 格。减 `--cells`，或换 `--dimension nether`（限高 256 更严，别这么干）。

**想要特定颜色/排除某些方块**
面板有「禁用方块」，但 CLI 没暴露。用 `--list-blocks` 看有哪些，需要精细控制就改
`core/pack.py` 的 `NON_BUILDING_BLOCKS`（加进去 = 永不用）。

**批量转一整个目录**
循环调用即可，每次都是独立的 Blender 进程：

```bash
for f in models/*.glb; do
  blender -b --python tools/cli_export.py -- --input "$f" --cells 64
done
```

---

## 6. 别踩这些坑

| 坑 | 后果 |
|---|---|
| 改完源码只跑 pytest | 假验证。`cli_export.py` / 真机脚本走的是**已安装的扩展**，必须 `python tools/install.py` 重装 |
| 忘了 `--` 分隔符 | 参数被 Blender 吃掉，报 `unrecognized arguments` |
| 用 GUI 的 `bpy.ops.mc_voxel.*` | `blender -b` 下没有窗口，`popup_menu` 会**段错误**（C 层崩，try 拦不住） |
| 改 `pack.py` 的筛选规则不升 `CACHE_VERSION` | 旧的色板缓存一直命中，改了等于没改 |
| 全局替换数字（如 `s.replace("401","345")`） | 会误伤无关数字（曾经把倍率 1.0417 改成 1.0412） |

---

## 7. 改代码前必须知道的

### 验证三件套（全绿才算改完）

```bash
python -m pytest -q                                   # 250 项（原生路径）
MC_VOXEL_DISABLE_NATIVE=1 python -m pytest -q         # 250 项（纯 numpy 回退路径，两种模式都应全绿）
python tools/verify.py                                # 19 项端到端
blender -b --python tools/blender_m1.py               # 真机验收
```

改完代码**必须**先 `python tools/install.py` 再跑真机——真机脚本加载的是已安装的扩展。

### 目录职责

```
core/           纯 Python，不 import bpy（除 mesh_data）
  pack.py       ★ jar 解析、方块筛选（黑名单/会变形/工作方块/照明）
  build.py      ★ 体素化主流程、颜色匹配、种类上限、噪声
  voxelize.py   ★ 三角形-AABB 相交（16 轴 SAT）
  fill.py       内部填充、颜色扩散、二维填充
  palette.py    色板与最近邻匹配
  litematic.py  .litematic 读写
  tiles.py      分块导出
  limits.py     世界限高
ui/             Blender 侧：面板、属性、操作符、等距渲染
tools/          命令行工具（AI 主要用这几个）
  install.py    ★ 一键安装
  cli_export.py ★ 无头导出（AI 入口）
  list_blocks.py 方块清单
  verify.py / blender_m1.py  验收
```

### 方块筛选的唯一判据

「**放下去之后，它还是不是它**」。三条线：

1. 放不进去 → `cactus`
2. 放进去会变 → 活珊瑚（变死珊瑚）、`ice`/`frosted_ice`（融化）、非 `waxed_` 铜（氧化）
3. 点名不要 → `NON_BUILDING_BLOCKS`（刷怪笼/命令方块/基岩/箱子…）

外加一条开关：**工作方块默认排除**（`WORKSTATION_BLOCKS`，带 BlockEntity 会 tick 的），
面板和 `--work-blocks` 控制。

**不要因为「不好看」「不是建材」加黑名单。** 那是审美判断，不归这个项目管——
用户已经明确纠正过三次。真觉得某个方块碍事，让用户用「禁用方块」自己排。

---

## 8. 汇报给用户时

- **先说结果**：导出了几个文件、多少方块、多少种、尺寸
- **`warnings` 必须转述**，别吞
- 块数上万或种类超过 24 时，主动提一句「Litematica 可能卡，要不要降格数/种类」
- 别贴大段 JSON，挑关键字段说
