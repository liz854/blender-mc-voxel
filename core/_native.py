"""原生 C 加速库（_mc_voxel_native.dll）加载器与状态管理。

设计约束：
  - DLL 随插件预编译分发，用户安装扩展后无需本机编译器即可直接调用；
  - 仅依赖 Windows 系统库（静态链接，通用 x86-64 指令集，无 CPU 特化假设）；
  - 非 Windows 平台、缺少 DLL、ABI 自检失败或设置环境变量
    MC_VOXEL_DISABLE_NATIVE=1 时，统一回退到纯 numpy 实现。
  - C BFS 队列用 10bit/轴打包坐标，故原生路径要求各边长 < 1024；
    超出该尺寸自动回退到 numpy 实现。
"""

from __future__ import annotations

import ctypes
import os
from pathlib import Path

_LIB = None
_LOADED = False
_STATUS = "not_initialized"

# C 核心坐标打包限制：每个轴长度必须 < 1024
NATIVE_MAX_DIM = 1023

_u8_p = ctypes.POINTER(ctypes.c_uint8)
_f32_p = ctypes.POINTER(ctypes.c_float)
_f64_p = ctypes.POINTER(ctypes.c_double)
_i64_p = ctypes.POINTER(ctypes.c_int64)


def _load():
    global _LIB, _LOADED, _STATUS
    if _LOADED:
        return _LIB
    _LOADED = True

    if os.environ.get("MC_VOXEL_DISABLE_NATIVE", "").strip() in ("1", "true", "yes"):
        _STATUS = "disabled_by_env"
        return None
    if os.name != "nt":
        _STATUS = f"unsupported_platform:{os.name}"
        return None

    dll_path = Path(__file__).resolve().with_name("_mc_voxel_native.dll")
    if not dll_path.is_file():
        _STATUS = f"missing_dll:{dll_path.name}"
        return None

    try:
        lib = ctypes.CDLL(str(dll_path))
        c_int = ctypes.c_int

        lib.mc_outside_mask.argtypes = [_u8_p, c_int, c_int, c_int, _u8_p]
        lib.mc_outside_mask.restype = c_int

        lib.mc_fill_interior.argtypes = [_u8_p, c_int, c_int, c_int, _u8_p]
        lib.mc_fill_interior.restype = c_int

        lib.mc_flood_colors.argtypes = [_u8_p, c_int, c_int, c_int, _f32_p, _f32_p, c_int]
        lib.mc_flood_colors.restype = c_int

        lib.mc_voxelize_surface.argtypes = [
            _f64_p, _i64_p, _f32_p, ctypes.c_longlong,
            c_int, c_int, c_int,
            _f64_p, ctypes.c_double, c_int,
            _u8_p, _f32_p,
        ]
        lib.mc_voxelize_surface.restype = c_int

        lib.mc_neighborhood_std.argtypes = [
            _i64_p, _i64_p, _i64_p, ctypes.c_longlong, _f32_p,
            c_int, c_int, c_int, c_int, _f64_p,
        ]
        lib.mc_neighborhood_std.restype = c_int

        # 非对称网格 ABI 自检：封闭薄壁盒内部必须被填实，外部必须可达
        import numpy as np

        solid = np.zeros((7, 9, 11), dtype=np.uint8)
        solid[1:6, 2:7, 3:8] = 1
        solid[2:5, 3:6, 4:7] = 0
        out = np.zeros_like(solid)
        ok = (
            lib.mc_fill_interior(
                solid.ctypes.data_as(_u8_p), 7, 9, 11, out.ctypes.data_as(_u8_p)
            )
            == 1
        )
        if not ok or out.sum() != 125 or out[0, 0, 0] != 0 or out[3, 4, 5] != 1:
            _STATUS = "abi_selftest_failed:fill_interior"
            return None
        _LIB = lib
        _STATUS = f"ok:{dll_path.name}"
    except Exception as exc:  # DLL 损坏 / 架构不符等一律回退
        _LIB = None
        _STATUS = f"load_error:{type(exc).__name__}:{exc}"
    return _LIB


def get_native():
    """返回 ctypes 库句柄；不可用或禁用时返回 None。"""
    return _load()


def can_use_dims(shape) -> bool:
    return all(0 < int(v) <= NATIVE_MAX_DIM for v in shape)


def native_threads() -> int:
    """SAT 并行线程数：可用 MC_VOXEL_THREADS 覆盖（便于测试与排查）。"""
    env = os.environ.get("MC_VOXEL_THREADS", "").strip()
    if env.isdigit() and int(env) > 0:
        return min(int(env), 16)
    return max(1, min(os.cpu_count() or 1, 16))


def status() -> str:
    """原生加速当前状态（供自检与诊断报告使用）。"""
    _load()
    return _STATUS


def info() -> dict:
    """自检报告用的摘要字典；enabled=False 时说明自动使用 numpy 回退，不影响导出。"""
    s = status()
    return {
        "ok": True,  # 原生加速只是加速器，回退路径同样正确，故 ok 恒为 True
        "native_enabled": s.startswith("ok:"),
        "status": s,
        "threads": native_threads() if s.startswith("ok:") else 0,
        "max_dim": NATIVE_MAX_DIM,
    }
