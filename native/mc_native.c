/* Blender MC Voxel - 原生性能核心
 *
 * 纯 C99，只依赖标准 C 库与 Windows 系统库（编译参数 -O3 -shared -static）。
 * 不使用 -march=native，保持 x86-64 基线指令集兼容所有 64 位 Windows 机器。
 * Python 端通过 ctypes 调用，加载失败时回退纯 numpy 实现。
 */

#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#if defined(_WIN32)
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#endif

#if defined(_WIN32)
#define MC_EXPORT __declspec(dllexport)
#else
#define MC_EXPORT __attribute__((visibility("default")))
#endif

#ifdef __cplusplus
extern "C" {
#endif

/* --------------------------------------------------------------------------
 * 外部空气 6 连通 BFS（从网格 6 个边界面向内扩散）
 * 内部静态实现，out_outside 输出 1=外部空气, 0=其他
 * -------------------------------------------------------------------------- */
static void outside_bfs(const uint8_t *solid, int sx, int sy, int sz, uint8_t *outside) {
    const int64_t n = (int64_t)sx * sy * sz;
    memset(outside, 0, (size_t)n);

    uint64_t *queue = (uint64_t *)malloc((size_t)n * sizeof(uint64_t));
    if (!queue) {
        for (int64_t i = 0; i < n; ++i) outside[i] = (uint8_t)(!solid[i]);
        return;
    }
    int64_t head = 0, tail = 0;

    const int32_t row_stride = (int32_t)sz;        /* y 方向一格的内存步长 */
    const int32_t plane_stride = (int32_t)(sy * sz); /* x 方向一格的内存步长 */

    #define MC_PUSH(I, X, Y, Z) do { \
        outside[I] = 1; \
        queue[tail++] = ((uint64_t)(uint32_t)(I) << 32) | ((uint32_t)(X) << 20) | ((uint32_t)(Y) << 10) | (uint32_t)(Z); \
    } while (0)

    for (int y = 0; y < sy; ++y) {
        for (int z = 0; z < sz; ++z) {
            int32_t i0 = (int32_t)(y * row_stride) + z;
            int32_t i1 = (sx - 1) * plane_stride + i0;
            if (solid[i0] == 0 && outside[i0] == 0) MC_PUSH(i0, 0, y, z);
            if (sx > 1 && solid[i1] == 0 && outside[i1] == 0) MC_PUSH(i1, sx - 1, y, z);
        }
    }
    for (int x = 0; x < sx; ++x) {
        for (int z = 0; z < sz; ++z) {
            int32_t i0 = (int32_t)(x * plane_stride) + z;
            int32_t i1 = i0 + (sy - 1) * row_stride;
            if (solid[i0] == 0 && outside[i0] == 0) MC_PUSH(i0, x, 0, z);
            if (sy > 1 && solid[i1] == 0 && outside[i1] == 0) MC_PUSH(i1, x, sy - 1, z);
        }
    }
    for (int x = 0; x < sx; ++x) {
        int32_t base_x = (int32_t)(x * plane_stride);
        for (int y = 0; y < sy; ++y) {
            int32_t i0 = base_x + y * row_stride;
            int32_t i1 = i0 + (sz - 1);
            if (solid[i0] == 0 && outside[i0] == 0) MC_PUSH(i0, x, y, 0);
            if (sz > 1 && solid[i1] == 0 && outside[i1] == 0) MC_PUSH(i1, x, y, sz - 1);
        }
    }

    while (head < tail) {
        uint64_t item = queue[head++];
        int32_t idx = (int32_t)(item >> 32);
        uint32_t lo32 = (uint32_t)(item & 0xFFFFFFFFu);
        int32_t x = (int32_t)(lo32 >> 20);
        int32_t y = (int32_t)((lo32 >> 10) & 0x3FFu);
        int32_t z = (int32_t)(lo32 & 0x3FFu);

        if (x > 0) {
            int32_t ni = idx - plane_stride;
            if (outside[ni] == 0 && solid[ni] == 0) MC_PUSH(ni, x - 1, y, z);
        }
        if (x + 1 < sx) {
            int32_t ni = idx + plane_stride;
            if (outside[ni] == 0 && solid[ni] == 0) MC_PUSH(ni, x + 1, y, z);
        }
        if (y > 0) {
            int32_t ni = idx - row_stride;
            if (outside[ni] == 0 && solid[ni] == 0) MC_PUSH(ni, x, y - 1, z);
        }
        if (y + 1 < sy) {
            int32_t ni = idx + row_stride;
            if (outside[ni] == 0 && solid[ni] == 0) MC_PUSH(ni, x, y + 1, z);
        }
        if (z > 0) {
            int32_t ni = idx - 1;
            if (outside[ni] == 0 && solid[ni] == 0) MC_PUSH(ni, x, y, z - 1);
        }
        if (z + 1 < sz) {
            int32_t ni = idx + 1;
            if (outside[ni] == 0 && solid[ni] == 0) MC_PUSH(ni, x, y, z + 1);
        }
    }
    #undef MC_PUSH
    free(queue);
}

MC_EXPORT int mc_outside_mask(const uint8_t *solid, int sx, int sy, int sz, uint8_t *outside) {
    outside_bfs(solid, sx, sy, sz, outside);
    return 1;
}

MC_EXPORT int mc_fill_interior(const uint8_t *solid, int sx, int sy, int sz, uint8_t *out_final) {
    const int64_t n = (int64_t)sx * sy * sz;
    uint8_t *outside = (uint8_t *)malloc((size_t)n);
    if (!outside) return 0;
    outside_bfs(solid, sx, sy, sz, outside);
    for (int64_t i = 0; i < n; ++i) {
        out_final[i] = (uint8_t)(outside[i] == 0);
    }
    free(outside);
    return 1;
}

/* --------------------------------------------------------------------------
 * 内部颜色补全：多源 BFS（按层推进），从已知表面色体素向外扩散
 * 与原版语义对应：只往 mask 内且未赋值的体素写入，max_iter<0 表示不限层数；
 * 最后所有仍为 NaN 的位置填 127.0。
 * -------------------------------------------------------------------------- */
MC_EXPORT int mc_flood_colors(
    const uint8_t *mask, int sx, int sy, int sz,
    const float *rgb_in, float *out_rgb, int max_iter
) {
    const int64_t n = (int64_t)sx * sy * sz;
    memcpy(out_rgb, rgb_in, (size_t)n * 3 * sizeof(float));

    uint8_t *done = (uint8_t *)malloc((size_t)n);
    uint64_t *queue = (uint64_t *)malloc((size_t)n * sizeof(uint64_t));
    if (!done || !queue) {
        free(done);
        free(queue);
        return 0;
    }
    memset(done, 0, (size_t)n);

    int64_t head = 0, tail = 0;
    for (int x = 0; x < sx; ++x) {
        for (int y = 0; y < sy; ++y) {
            int64_t base = ((int64_t)x * sy + y) * sz;
            for (int z = 0; z < sz; ++z) {
                int64_t i = base + z;
                if (mask[i]) {
                    float v = rgb_in[i * 3];
                    if (!isnan(v)) {
                        done[i] = 1;
                        queue[tail++] = ((uint64_t)(uint32_t)i << 32) | ((uint32_t)x << 20) | ((uint32_t)y << 10) | (uint32_t)z;
                    }
                }
            }
        }
    }

    const int32_t row_stride = (int32_t)sz;        /* y 方向一格的内存步长 */
    const int32_t plane_stride = (int32_t)(sy * sz); /* x 方向一格的内存步长 */
    #define MC_FC_PUSH(I, X, Y, Z) queue[tail++] = ((uint64_t)(uint32_t)(I) << 32) | ((uint32_t)(X) << 20) | ((uint32_t)(Y) << 10) | (uint32_t)(Z)
    int layers = 0;
    const int limit = (max_iter < 0) ? 0x7fffffff : max_iter;

    while (head < tail && layers < limit) {
        int64_t layer_end = tail;
        while (head < layer_end) {
            uint64_t item = queue[head++];
            int32_t idx = (int32_t)(item >> 32);
            uint32_t lo32 = (uint32_t)(item & 0xFFFFFFFFu);
            int32_t x = (int32_t)(lo32 >> 20);
            int32_t y = (int32_t)((lo32 >> 10) & 0x3FFu);
            int32_t z = (int32_t)(lo32 & 0x3FFu);

            const float r = out_rgb[idx * 3];
            const float g = out_rgb[idx * 3 + 1];
            const float b = out_rgb[idx * 3 + 2];

            int32_t ni;
            if (x > 0) {
                ni = idx - plane_stride;
                if (mask[ni] && !done[ni]) {
                    done[ni] = 1;
                    out_rgb[ni * 3] = r; out_rgb[ni * 3 + 1] = g; out_rgb[ni * 3 + 2] = b;
                    MC_FC_PUSH(ni, x - 1, y, z);
                }
            }
            if (x + 1 < sx) {
                ni = idx + plane_stride;
                if (mask[ni] && !done[ni]) {
                    done[ni] = 1;
                    out_rgb[ni * 3] = r; out_rgb[ni * 3 + 1] = g; out_rgb[ni * 3 + 2] = b;
                    MC_FC_PUSH(ni, x + 1, y, z);
                }
            }
            if (y > 0) {
                ni = idx - row_stride;
                if (mask[ni] && !done[ni]) {
                    done[ni] = 1;
                    out_rgb[ni * 3] = r; out_rgb[ni * 3 + 1] = g; out_rgb[ni * 3 + 2] = b;
                    MC_FC_PUSH(ni, x, y - 1, z);
                }
            }
            if (y + 1 < sy) {
                ni = idx + row_stride;
                if (mask[ni] && !done[ni]) {
                    done[ni] = 1;
                    out_rgb[ni * 3] = r; out_rgb[ni * 3 + 1] = g; out_rgb[ni * 3 + 2] = b;
                    MC_FC_PUSH(ni, x, y + 1, z);
                }
            }
            if (z > 0) {
                ni = idx - 1;
                if (mask[ni] && !done[ni]) {
                    done[ni] = 1;
                    out_rgb[ni * 3] = r; out_rgb[ni * 3 + 1] = g; out_rgb[ni * 3 + 2] = b;
                    MC_FC_PUSH(ni, x, y, z - 1);
                }
            }
            if (z + 1 < sz) {
                ni = idx + 1;
                if (mask[ni] && !done[ni]) {
                    done[ni] = 1;
                    out_rgb[ni * 3] = r; out_rgb[ni * 3 + 1] = g; out_rgb[ni * 3 + 2] = b;
                    MC_FC_PUSH(ni, x, y, z + 1);
                }
            }
        }
        layers++;
    }

    /* 未取到色的位置统一填 127.0（含非 mask 处的 NaN，与原实现一致） */
    for (int64_t i = 0; i < n; ++i) {
        if (isnan(out_rgb[i * 3])) {
            out_rgb[i * 3] = 127.0f;
            out_rgb[i * 3 + 1] = 127.0f;
            out_rgb[i * 3 + 2] = 127.0f;
        }
    }

    #undef MC_FC_PUSH
    free(done);
    free(queue);
    return 1;
}

/* --------------------------------------------------------------------------
 * 三角形-体素 SAT 表面体素化
 * 与 core/voxelize.py 使用完全相同的 16 根分离轴和阈值公式。
 * 多线程按 X 轴切条带：每个体素只属于唯一条带，各线程无锁并行写。
 * -------------------------------------------------------------------------- */
static inline void cross3(const double *a, const double *b, double *out) {
    out[0] = a[1] * b[2] - a[2] * b[1];
    out[1] = a[2] * b[0] - a[0] * b[2];
    out[2] = a[0] * b[1] - a[1] * b[0];
}

typedef struct {
    const double *verts;
    const int64_t *tris;
    const float *colors;
    int64_t num_tris;
    int sx, sy, sz;
    double ox, oy, oz;
    double block;
    int x_begin, x_end;          /* 本线程负责的 x 区间 [x_begin, x_end) */
    uint8_t *mask_out;
    float *rgb_out;
    double *acc;                 /* 共享，但按 idx 分片无重叠 */
    int32_t *cnt;
} VoxTask;

static void vox_slab(VoxTask *task) {
    const double *verts = task->verts;
    const int64_t *tris = task->tris;
    const float *colors = task->colors;
    const int64_t num_tris = task->num_tris;
    const int sx = task->sx, sy = task->sy, sz = task->sz;
    const double origin[3] = {task->ox, task->oy, task->oz};
    const double block = task->block;
    uint8_t *mask_out = task->mask_out;
    float *rgb_out = task->rgb_out;
    double *acc = task->acc;
    int32_t *cnt = task->cnt;

    const int want_color = (colors != NULL);
    const int64_t band_cap = (int64_t)(task->x_end - task->x_begin) * sy * sz;
    int32_t *touched = NULL;
    int64_t ntouched = 0;
    if (want_color) {
        touched = (int32_t *)malloc((size_t)band_cap * sizeof(int32_t));
    }

    const double radius_base = 0.5 * block;
    const double box_radius = radius_base * (1.0 + 1e-9);
    const double eps_rad = 1e-9 * radius_base;

    for (int64_t t = 0; t < num_tris; ++t) {
        const int64_t i0 = tris[t * 3];
        const int64_t i1 = tris[t * 3 + 1];
        const int64_t i2 = tris[t * 3 + 2];
        const double *p0 = verts + i0 * 3;
        const double *p1 = verts + i1 * 3;
        const double *p2 = verts + i2 * 3;

        /* 先算 x 范围，与当前条带不相交的三角形立即跳过 */
        double xmin = p0[0] < p1[0] ? (p0[0] < p2[0] ? p0[0] : p2[0]) : (p1[0] < p2[0] ? p1[0] : p2[0]);
        double lox = ceil((xmin - origin[0]) / block) - 1.0;
        int lx0 = (int)lox;
        if (lx0 < 0) lx0 = 0;
        int band_x0 = task->x_begin > lx0 ? task->x_begin : lx0;
        if (band_x0 >= task->x_end) continue;

        int lo[3] = {0, 0, 0}, hi[3] = {0, 0, 0};
        lo[0] = band_x0;
        double xmax = p0[0] > p1[0] ? (p0[0] > p2[0] ? p0[0] : p2[0]) : (p1[0] > p2[0] ? p1[0] : p2[0]);
        double hix = floor((xmax - origin[0]) / block);
        int hx0 = (int)hix;
        if (hx0 > sx - 1) hx0 = sx - 1;
        int band_x1 = task->x_end - 1 < hx0 ? task->x_end - 1 : hx0;
        if (lo[0] > band_x1) continue;
        hi[0] = band_x1;

        for (int a = 1; a < 3; ++a) {
            double mn = p0[a], mx = p0[a];
            if (p1[a] < mn) mn = p1[a];
            if (p1[a] > mx) mx = p1[a];
            if (p2[a] < mn) mn = p2[a];
            if (p2[a] > mx) mx = p2[a];
            double l = ceil((mn - origin[a]) / block) - 1.0;
            double h = floor((mx - origin[a]) / block);
            int li = (int)l, hi_i = (int)h;
            const int dim = (a == 1) ? sy : sz;
            if (li < 0) li = 0;
            if (hi_i < 0) hi_i = 0;
            if (li > dim - 1) li = dim - 1;
            if (hi_i > dim - 1) hi_i = dim - 1;
            if (li > hi_i) { hi[1] = -1; hi[2] = -1; break; }
            lo[a] = li; hi[a] = hi_i;
        }
        if (hi[1] < lo[1]) continue;

        double e0[3] = {p1[0]-p0[0], p1[1]-p0[1], p1[2]-p0[2]};
        double e1[3] = {p2[0]-p1[0], p2[1]-p1[1], p2[2]-p1[2]};
        double e2[3] = {p0[0]-p2[0], p0[1]-p2[1], p0[2]-p2[2]};
        double axes[13][3];
        cross3(e0, e1, axes[0]);
        cross3(e0, axes[0], axes[1]);
        cross3(e1, axes[0], axes[2]);
        cross3(e2, axes[0], axes[3]);
        const double *edges[3] = {e0, e1, e2};
        int ai = 4;
        for (int e = 0; e < 3; ++e) {
            const double ex = edges[e][0], ey = edges[e][1], ez = edges[e][2];
            axes[ai][0] = 0.0;  axes[ai][1] = -ez; axes[ai][2] = ey; ++ai;
            axes[ai][0] = ez;   axes[ai][1] = 0.0; axes[ai][2] = -ex; ++ai;
            axes[ai][0] = -ey;  axes[ai][1] = ex;  axes[ai][2] = 0.0; ++ai;
        }
        double ux[13], uy[13], uz[13], rad[13];
        int valid[13];
        for (int k = 0; k < 13; ++k) {
            double ax = axes[k][0], ay = axes[k][1], az = axes[k][2];
            double norm2 = ax * ax + ay * ay + az * az;
            valid[k] = (norm2 > 1e-20) ? 1 : 0;
            double inv = valid[k] ? (1.0 / sqrt(norm2)) : 0.0;
            ux[k] = ax * inv; uy[k] = ay * inv; uz[k] = az * inv;
            rad[k] = radius_base * (fabs(ux[k]) + fabs(uy[k]) + fabs(uz[k])) + eps_rad;
        }

        float tri_col[3] = {0.0f, 0.0f, 0.0f};
        if (want_color) {
            const float *c0 = colors + i0 * 3, *c1 = colors + i1 * 3, *c2 = colors + i2 * 3;
            for (int c = 0; c < 3; ++c) tri_col[c] = (c0[c] + c1[c] + c2[c]) * (1.0f / 3.0f);
        }

        for (int x = lo[0]; x <= hi[0]; ++x) {
            const double cx = origin[0] + (x + 0.5) * block;
            for (int y = lo[1]; y <= hi[1]; ++y) {
                const double cy = origin[1] + (y + 0.5) * block;
                for (int z = lo[2]; z <= hi[2]; ++z) {
                    const double cz = origin[2] + (z + 0.5) * block;

                    double ax0 = p0[0] - cx, ax1 = p1[0] - cx, ax2 = p2[0] - cx;
                    double mn = ax0, mx = ax0;
                    if (ax1 < mn) mn = ax1;
                    if (ax1 > mx) mx = ax1;
                    if (ax2 < mn) mn = ax2;
                    if (ax2 > mx) mx = ax2;
                    if (mn > box_radius || mx < -box_radius) continue;

                    double bx0 = p0[1] - cy, bx1 = p1[1] - cy, bx2 = p2[1] - cy;
                    mn = bx0; mx = bx0;
                    if (bx1 < mn) mn = bx1;
                    if (bx1 > mx) mx = bx1;
                    if (bx2 < mn) mn = bx2;
                    if (bx2 > mx) mx = bx2;
                    if (mn > box_radius || mx < -box_radius) continue;

                    double cz0 = p0[2] - cz, cz1 = p1[2] - cz, cz2 = p2[2] - cz;
                    mn = cz0; mx = cz0;
                    if (cz1 < mn) mn = cz1;
                    if (cz1 > mx) mx = cz1;
                    if (cz2 < mn) mn = cz2;
                    if (cz2 > mx) mx = cz2;
                    if (mn > box_radius || mx < -box_radius) continue;

                    int separated = 0;
                    for (int k = 0; k < 13; ++k) {
                        if (!valid[k]) continue;
                        const double kx = ux[k], ky = uy[k], kz = uz[k], kr = rad[k];
                        double d0 = ax0 * kx + bx0 * ky + cz0 * kz;
                        double d1 = ax1 * kx + bx1 * ky + cz1 * kz;
                        double d2 = ax2 * kx + bx2 * ky + cz2 * kz;
                        double kmin = d0, kmax = d0;
                        if (d1 < kmin) kmin = d1;
                        if (d1 > kmax) kmax = d1;
                        if (d2 < kmin) kmin = d2;
                        if (d2 > kmax) kmax = d2;
                        if (kmin > kr || kmax < -kr) { separated = 1; break; }
                    }
                    if (separated) continue;

                    const int64_t idx = ((int64_t)x * sy + y) * sz + z;
                    mask_out[idx] = 1;
                    if (want_color) {
                        if (cnt[idx] == 0 && touched != NULL) touched[ntouched++] = (int32_t)idx;
                        cnt[idx] += 1;
                        acc[idx * 3] += tri_col[0];
                        acc[idx * 3 + 1] += tri_col[1];
                        acc[idx * 3 + 2] += tri_col[2];
                    }
                }
            }
        }
    }

    if (want_color && touched != NULL) {
        for (int64_t k = 0; k < ntouched; ++k) {
            const int64_t i = touched[k];
            const double inv_c = 1.0 / (double)cnt[i];
            rgb_out[i * 3] = (float)(acc[i * 3] * inv_c);
            rgb_out[i * 3 + 1] = (float)(acc[i * 3 + 1] * inv_c);
            rgb_out[i * 3 + 2] = (float)(acc[i * 3 + 2] * inv_c);
        }
        free(touched);
    }
}

#if defined(_WIN32)
static DWORD WINAPI vox_thread_entry(LPVOID param) {
    vox_slab((VoxTask *)param);
    return 0;
}
#endif

MC_EXPORT int mc_voxelize_surface(
    const double *verts, const int64_t *tris, const float *colors, int64_t num_tris,
    int sx, int sy, int sz, const double *origin, double block,
    int num_threads, uint8_t *mask_out, float *rgb_out
) {
    const int64_t n = (int64_t)sx * sy * sz;
    memset(mask_out, 0, (size_t)n);
    const int want_color = (colors != NULL);
    double *acc = NULL;
    int32_t *cnt = NULL;
    if (want_color) {
        /* float32 quiet NaN = 0x7FC00000（小端字节 00 00 C0 7F） */
        for (int64_t i = 0; i < n; ++i) {
            rgb_out[i * 3] = (float)NAN;
            rgb_out[i * 3 + 1] = (float)NAN;
            rgb_out[i * 3 + 2] = (float)NAN;
        }
        acc = (double *)calloc((size_t)n * 3, sizeof(double));
        cnt = (int32_t *)calloc((size_t)n, sizeof(int32_t));
        if (!acc || !cnt) {
            free(acc); free(cnt);
            return 0;
        }
    }

    if (num_threads < 1) num_threads = 1;
    if (num_threads > 16) num_threads = 16;
    /* 小任务或小网格直接单线程，省去建线程开销 */
    if (num_threads > sx / 4) num_threads = sx / 4;
    if (num_tris < 256 || num_threads < 2) num_threads = 1;

    if (num_threads == 1) {
        VoxTask task = {verts, tris, colors, num_tris, sx, sy, sz,
                        origin[0], origin[1], origin[2], block, 0, sx,
                        mask_out, rgb_out, acc, cnt};
        vox_slab(&task);
    } else {
#if defined(_WIN32)
        HANDLE threads[16];
        VoxTask tasks[16];
        int n_handles = 0;
        for (int t = 0; t < num_threads; ++t) {
            int xb = (int)((int64_t)t * sx / num_threads);
            int xe = (int)((int64_t)(t + 1) * sx / num_threads);
            tasks[t] = (VoxTask){verts, tris, colors, num_tris, sx, sy, sz,
                                 origin[0], origin[1], origin[2], block, xb, xe,
                                 mask_out, rgb_out, acc, cnt};
            HANDLE h = CreateThread(NULL, 0, vox_thread_entry, &tasks[t], 0, NULL);
            if (h) {
                threads[n_handles++] = h;
            } else {
                vox_slab(&tasks[t]);
            }
        }
        if (n_handles > 0) {
            WaitForMultipleObjects((DWORD)n_handles, threads, TRUE, INFINITE);
            for (int i = 0; i < n_handles; ++i) CloseHandle(threads[i]);
        }
#else
        VoxTask task = {verts, tris, colors, num_tris, sx, sy, sz,
                        origin[0], origin[1], origin[2], block, 0, sx,
                        mask_out, rgb_out, acc, cnt};
        vox_slab(&task);
#endif
    }

    free(acc);
    free(cnt);
    return 1;
}

/* --------------------------------------------------------------------------
 * 3x3x3 邻域颜色标准差（与 fill.neighborhood_std 同一公式）
 * 输入为命中体素的坐标数组 xs/ys/zs，输出每个命中体素一个 float64 std。
 * -------------------------------------------------------------------------- */
typedef struct {
    const int64_t *xs;
    const int64_t *ys;
    const int64_t *zs;
    const float *rgb;
    int sx, sy, sz;
    int64_t i_begin, i_end;
    double *out_std;
} StdTask;

static void std_slab(StdTask *t) {
    const int sx = t->sx, sy = t->sy, sz = t->sz;
    const float *rgb = t->rgb;
    for (int64_t n = t->i_begin; n < t->i_end; ++n) {
        int x0 = (int)t->xs[n], y0 = (int)t->ys[n], z0 = (int)t->zs[n];
        int xs3[3] = {x0 > 0 ? x0 - 1 : 0, x0, x0 + 1 < sx ? x0 + 1 : sx - 1};
        int ys3[3] = {y0 > 0 ? y0 - 1 : 0, y0, y0 + 1 < sy ? y0 + 1 : sy - 1};
        int zs3[3] = {z0 > 0 ? z0 - 1 : 0, z0, z0 + 1 < sz ? z0 + 1 : sz - 1};

        double ar = 0.0, ag = 0.0, ab = 0.0;
        double rr = 0.0, gg = 0.0, bb = 0.0;
        int cnt = 0;
        for (int ix = 0; ix < 3; ++ix) {
            int64_t base_x = (int64_t)xs3[ix] * sy;
            for (int iy = 0; iy < 3; ++iy) {
                int64_t base_xy = (base_x + ys3[iy]) * sz;
                for (int iz = 0; iz < 3; ++iz) {
                    int z = zs3[iz];
                    const float *v = rgb + (base_xy + z) * 3;
                    float fr = v[0];
                    if (!isnan(fr)) {
                        float fg = v[1], fb = v[2];
                        ar += fr; ag += fg; ab += fb;
                        rr += (double)fr * fr; gg += (double)fg * fg; bb += (double)fb * fb;
                        cnt++;
                    }
                }
            }
        }
        double std_v = 0.0;
        if (cnt > 0) {
            double dc = (double)cnt;
            double mr = ar / dc, mg = ag / dc, mb = ab / dc;
            double vr = rr / dc - mr * mr, vg = gg / dc - mg * mg, vb = bb / dc - mb * mb;
            if (vr < 0.0) vr = 0.0;
            if (vg < 0.0) vg = 0.0;
            if (vb < 0.0) vb = 0.0;
            std_v = (sqrt(vr) + sqrt(vg) + sqrt(vb)) / 3.0;
        }
        t->out_std[n] = std_v;
    }
}

#if defined(_WIN32)
static DWORD WINAPI std_thread_entry(LPVOID param) {
    std_slab((StdTask *)param);
    return 0;
}
#endif

MC_EXPORT int mc_neighborhood_std(
    const int64_t *xs, const int64_t *ys, const int64_t *zs,
    int64_t count, const float *rgb, int sx, int sy, int sz,
    int num_threads, double *out_std
) {
    if (count <= 0) return 1;
    if (num_threads < 1) num_threads = 1;
    if (num_threads > 16) num_threads = 16;
    if (num_threads > count / 5000) num_threads = count / 5000 + 1;
    if (num_threads < 1) num_threads = 1;

    if (num_threads == 1) {
        StdTask t = {xs, ys, zs, rgb, sx, sy, sz, 0, count, out_std};
        std_slab(&t);
    } else {
#if defined(_WIN32)
        HANDLE threads[16];
        StdTask tasks[16];
        int n_handles = 0;
        for (int t = 0; t < num_threads; ++t) {
            int64_t b = (int64_t)t * count / num_threads;
            int64_t e = (int64_t)(t + 1) * count / num_threads;
            tasks[t] = (StdTask){xs, ys, zs, rgb, sx, sy, sz, b, e, out_std};
            HANDLE h = CreateThread(NULL, 0, std_thread_entry, &tasks[t], 0, NULL);
            if (h) threads[n_handles++] = h;
            else std_slab(&tasks[t]);
        }
        if (n_handles > 0) {
            WaitForMultipleObjects((DWORD)n_handles, threads, TRUE, INFINITE);
            for (int i = 0; i < n_handles; ++i) CloseHandle(threads[i]);
        }
#else
        StdTask t = {xs, ys, zs, rgb, sx, sy, sz, 0, count, out_std};
        std_slab(&t);
#endif
    }
    return 1;
}

#ifdef __cplusplus
}
#endif
