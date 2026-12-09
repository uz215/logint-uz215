# -*- coding: utf-8 -*-
"""成像通用原语：全井眼展开、静/动态归一化、正弦倾角拾取、崩落识别。

独立于 skimage，电成像（FMI/EMI）与声成像（UBI/ARI）共用，保证产状/图面口径一致。
"""
import logging

import cv2
import numpy as np

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# R150: 全井眼图像重建 / 静动态归一化 / 倾角拾取 / 崩落识别
# 参照 Techlog FullImageComputation + ExpertDip + FractureAnalysis 的口径，
# 仅实现可离线复现的核心算法；方位零点是图像第 0 列方向，需按仪器方位角
# （azimuth_offset_deg）与磁偏角自行校正到真北。
# ---------------------------------------------------------------------------

def build_fullbore_image(values, num_pads=8, pad_gap=0):
    """把 (深度点, 极板×传感器) 二维阵列展开成 (深度点, 井周像素) 图像。"""
    arr = np.asarray(values, dtype=float)
    if arr.ndim == 1:
        arr = arr[None, :]
    if arr.ndim != 2:
        raise ValueError('成像阵列必须为二维 (depth, pads*sensors)')
    n_depth, n_cols = arr.shape
    n_pads = max(1, int(num_pads))
    pad_len = n_cols // n_pads
    if pad_len < 2:
        raise ValueError('成像通道数 %d 不足以分 %d 个极板' % (n_cols, n_pads))
    used = pad_len * n_pads
    if used < n_cols:
        logger.warning('成像通道 %d 个，按 %d 个极板使用其中 %d 个，余列忽略',
                       n_cols, n_pads, used)
    pads = arr[:, :used].reshape(n_depth, n_pads, pad_len)
    gap = max(0, int(pad_gap))
    width = used + gap * (n_pads - 1)
    image = np.full((n_depth, width), np.nan)
    for p in range(n_pads):
        start = p * (pad_len + gap)
        image[:, start:start + pad_len] = pads[:, p, :]
    for p in range(n_pads - 1):
        start = (p + 1) * pad_len + p * gap
        left, right = pads[:, p, -1], pads[:, p + 1, 0]
        for j in range(gap):
            w = (j + 1) / (gap + 1)
            image[:, start + j] = left * (1 - w) + right * w
    return image


_IMG_DEAD_VALS = (-999.25, -999.0, -998.0, 9999.0, -9999.0, -9999.25, -999.8)


def normalize_image(image, mode='static', window=80, low_pct=2, high_pct=98,
                    equalize=True):
    """静/动态归一化到 0-1。

    static=全井统一口径：先剔除死值哨兵（R173：死值不参与统计、不渲染为
    黑白极值——曾把 2-98 百分位窗口拉宽导致整图发白"不清楚"），百分位截断
    后默认做全井统一 CDF 直方图均衡（工业静态图标准做法，全局单调映射，
    岩相/岩性对比口径不变而对比度充分展开；equalize=False 回退线性映射）。
    dynamic=沿深度滑窗均衡。死值/无效点渲染为中灰 0.5。
    """
    arr = np.asarray(image, dtype=float)
    finite = np.isfinite(arr)
    for dv in _IMG_DEAD_VALS:
        finite &= (arr != dv)
    valid = arr[finite]
    if valid.size < 10:
        return np.full(arr.shape, 0.5)
    if mode == 'static':
        lo, hi = np.percentile(valid, [low_pct, high_pct])
        out = np.full(arr.shape, np.nan)
        out[finite] = (valid - lo) / max(hi - lo, 1e-6)
        out = np.clip(out, 0.0, 1.0)
        if equalize and valid.size > 1000:
            # 全井统一 CDF 均衡：仅用有效点的累积分布做单调映射
            sv = np.sort(out[finite])
            ys = np.linspace(0.0, 1.0, sv.size)
            eq = np.interp(out[finite], sv, ys)
            out = np.full(arr.shape, np.nan)
            out[finite] = eq
    elif mode == 'dynamic':
        from scipy.ndimage import uniform_filter
        a = np.where(finite, arr, 0.0)
        cnt = np.where(finite, 1.0, 0.0)
        w = max(3, min(int(window), arr.shape[0]))
        # R176: 动态归一化必须在“深度窗×全井周”上统计。旧实现 size=(w,1)
        # 是按方位列各自统计，极板定向后会把极板响应差异放大成垂直色带。
        rs = uniform_filter(a.sum(axis=1), size=w, mode='nearest')
        rc = uniform_filter(cnt.sum(axis=1), size=w, mode='nearest')
        rs2 = uniform_filter((a * a).sum(axis=1), size=w, mode='nearest')
        mean = (rs / np.maximum(rc, 1.0))[:, None]
        mean2 = (rs2 / np.maximum(rc, 1.0))[:, None]
        std = np.sqrt(np.maximum(mean2 - mean * mean, 1e-6))
        out = np.where(finite, 0.5 + (a - mean) / (6 * std), 0.5)
    else:
        raise ValueError("归一化模式仅支持 'static' / 'dynamic'")
    return np.clip(np.nan_to_num(out, nan=0.5), 0.0, 1.0)


def pick_dips(image, depth, borehole_diameter_m=0.216, azimuth_offset_deg=0.0,
              max_amplitude_pixels=16, n_phases=48, min_quality=1.25, stride=1,
              azimuth_ref=None):
    # R172: azimuth_ref——逐行真方位（工具参考方位通道，如 UBAZ/P1AZ），
    # 提供时拾取方位 = 正弦相位 + 该行工具方位（真北口径）；否则用常数偏移。
    """正弦轨迹拟合拾取层面/裂缝产状。

    z = z0 + (D/2)*tan(dip)*cos(theta-phi)，故 dip=atan(2*A_depth/D)。
    返回 (dip_deg, azimuth_deg, quality)，未拾取处为 NaN；quality 为
    正弦轨迹上的梯度均值 / 全图梯度均值。
    """
    arr = np.asarray(image, dtype=float)
    n, w = arr.shape
    mag = np.full(n, np.nan)
    az = np.full(n, np.nan)
    qual = np.full(n, np.nan)
    if n < 3 or w < 8:
        return mag, az, qual
    g = cv2.GaussianBlur(np.nan_to_num(arr, nan=0.5).astype(np.float32), (3, 3), 0)
    gz = np.abs(np.diff(g, axis=0))
    dz = float(np.median(np.diff(depth))) if n > 1 else 1.0
    phases = np.linspace(0, 2 * np.pi, int(n_phases), endpoint=False)
    xs = np.arange(w)
    base = float(gz.mean()) + 1e-6
    amps = np.arange(1, min(int(max_amplitude_pixels), max(1, n // 4)) + 1, 2)
    for i in range(0, n - 1, max(1, int(stride))):
        best = None
        cols = xs[:, None]
        for a in amps:
            idx = i + np.rint(a * np.sin(2 * np.pi * cols / w
                                        + phases[None, :])).astype(int)
            idx = np.clip(idx, 0, gz.shape[0] - 1)
            scores = gz[idx, np.broadcast_to(cols, idx.shape)].sum(axis=0) / w / base
            k = int(np.argmax(scores))
            if best is None or scores[k] > best[0]:
                best = (float(scores[k]), int(a), float(phases[k]))
        if best is not None and best[0] >= min_quality:
            mag[i] = np.degrees(np.arctan(2 * best[1] * dz / max(borehole_diameter_m, 1e-3)))
            if azimuth_ref is not None and np.ndim(azimuth_ref) == 1 \
                    and np.asarray(azimuth_ref).size == n:
                az[i] = (np.degrees(best[2]) + float(azimuth_ref[i])) % 360.0
            else:
                az[i] = (np.degrees(best[2]) + float(azimuth_offset_deg)) % 360.0
            qual[i] = best[0]
    return mag, az, qual


def detect_breakouts(image, depth, arc_fraction=0.12, dark_threshold=0.3,
                     min_score=0.45, window=40, azimuth_ref=None):
    # R172: azimuth_ref——逐行真方位，提供时崩落方位换算到真北口径。
    """对称低阻/低幅度扇区 = 井壁崩落。返回 (flag, azimuth, width_deg, score)。"""
    arr = np.asarray(image, dtype=float)
    n, w = arr.shape
    dark = (arr < dark_threshold).astype(float)
    from scipy.ndimage import uniform_filter
    ww = max(3, min(int(window), n))
    prof = uniform_filter(dark, size=(ww, 1), mode='nearest')
    arc = max(2, int(round(w * arc_fraction)))
    ext = np.concatenate([prof[:, -arc:], prof, prof[:, :arc]], axis=1)
    csum = np.cumsum(ext, axis=1)
    means = (csum[:, 2 * arc:2 * arc + w] - csum[:, arc:arc + w]) / arc
    opp = np.roll(means, w // 2, axis=1)
    score = (means + opp) / 2.0
    flag = (score >= min_score) & (means >= min_score * 0.6) & (opp >= min_score * 0.6)
    az = np.arange(w, dtype=float) / w * 360.0
    # 每个深度点取得分最高方位作为代表值（供曲线登记），flag 也压成逐深度。
    depth_flag = np.any(flag, axis=1)
    best = np.argmax(score, axis=1)
    best_az = az[best]
    if azimuth_ref is not None and np.ndim(azimuth_ref) == 1 \
            and np.asarray(azimuth_ref).size == n:
        best_az = (az[best] + np.asarray(azimuth_ref, dtype=float)) % 360.0
    return (depth_flag, np.where(depth_flag, best_az, np.nan),
            np.where(depth_flag, arc / w * 360.0, np.nan), score)


