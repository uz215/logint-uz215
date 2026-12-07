# -*- coding: utf-8 -*-
"""声成像（UBI/ARI/超声井壁成像）基础处理模块。

参照 Techlog Acoustics Interpretation / FullImageComputation / ExpertDip 的
处理顺序：幅度与传播时间双通道 → 全井眼展开 → 静/动态归一化 → 裂缝倾角
拾取 + 崩落识别 + 由传播时间估算井径。算法与电成像共用
``microresistivity_imaging`` 中的图像原语，保证同一套图面/产状口径。

说明：
- 方位零点为图像第 0 列（仪器参考方位），真北方位需配置 azimuth_offset_deg，
  并另行叠加磁偏角。
- caliper 由传播时间线性刻度得到，系数必须由本井 CAL / 岩心标定；默认值仅
  用于量级检查，不作为最终井径成果。
"""
from __future__ import annotations

import logging
import os
import re
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from imaging_image_utils import (
    build_fullbore_image,
    detect_breakouts,
    normalize_image,
    pick_dips,
)

logger = logging.getLogger(__name__)

_DEPTH_NAMES = ('MD', 'DEPTH', 'Depth', 'depth', 'DEPT', 'dept',
                'TDEP', 'TDEPTH', 'tdep', 'tdepth', 'MEASURED_DEPTH')
_AMP_RE = re.compile(r'(UBI_?AMP|AMP|AMPLITUDE|ECHO|回波|声幅)', re.I)
_TT_RE = re.compile(r'(UBI_?TT|TT|TOF|TRANSIT|TWTT|传播时间|旅行时)', re.I)


def _find_depth_col(df):
    for name in _DEPTH_NAMES:
        if name in df.columns:
            return name
    for c in df.columns:
        if str(c).upper() in ('MD', 'DEPT', 'TDEP', 'DEPTH'):
            return c
    raise ValueError('未找到深度列（MD/DEPTH/DEPT/TDEP）')


def _depth_to_m(depth, unit):
    """R168: 按通道单位把深度换算为米。"""
    u = str(unit or '').upper()
    if 'FT' in u or 'FOOT' in u:
        return np.asarray(depth, dtype=float) * 0.3048
    if 'IN' in u:
        factor = 0.1 * 0.0254 if '0.1' in u else 0.0254
        return np.asarray(depth, dtype=float) * factor
    return np.asarray(depth, dtype=float)


def _read_usit_dlis(file_path):
    """R168: USIT/UBI DLIS 定向读取。

    只取标准处理通道 UBI_AMP / UBI_TT（180 方位 bin）与 UBI_RAD（传播时间
    半径），不展开无关帧；深度 TDEP 按单位换算并升序排列。返回
    (df, extras)，df 含 MD + UBI_AMP_000.. / UBI_TT_000.. 列。
    R170b: 泛化支持 CAST-V（裸 AMP/TT/RADI，216 方位），输出列名不变。
    """
    from dlisio import dlis
    amp_names = ('UBI_AMP', 'AMP')
    tt_names = ('UBI_TT', 'TT', 'FTT')
    rad_names = ('UBI_RAD', 'RADI')
    ori_names = ('UBAZ', 'UBRB', 'P1AZ', 'HAZIM', 'DEVI', 'BS', 'DCAL')
    target = None
    depth_unit = None
    with dlis.load(str(file_path)) as files:
        # R168b: dlisio 懒加载文件句柄随 with 退出关闭，curves() 必须在块内完成
        for logical in files:
            for frame in logical.frames:
                names = {c.name: c for c in frame.channels}
                amp_n = next((n for n in amp_names if n in names), None)
                tt_n = next((n for n in tt_names if n in names), None)
                if amp_n and tt_n:
                    target = (frame, names, amp_n, tt_n)
                    break
            if target:
                break
        if not target:
            raise ValueError('DLIS 中未找到 UBI_AMP/AMP + UBI_TT/TT 成像通道')
        frame, chans, amp_name, tt_name = target
        depth_ch = next((chans[n] for n in ('TDEP', 'DEPT', 'DEPTH', 'MD')
                         if n in chans), None)
        if depth_ch is None:
            raise ValueError('USIT 帧中未找到深度通道')
        depth_unit = getattr(depth_ch, 'units', '') or ''
        depth = _depth_to_m(depth_ch.curves(), depth_unit)

        def _arr(name):
            ch = chans.get(name)
            if ch is None:
                return None
            a = np.asarray(ch.curves(), dtype=float)
            return a if a.ndim == 2 and a.shape[1] > 1 else (a if a.ndim == 1 else None)

        amp = _arr(amp_name)
        tt = _arr(tt_name)
        if amp is None or tt is None:
            raise ValueError('UBI_AMP/AMP 与 UBI_TT/TT 需为二维通道（深度×方位）')
        rad_name = next((n for n in rad_names if n in chans), None)
        radius = _arr(rad_name)
        if radius is not None and radius.ndim == 1:
            radius = radius[:, None]
        ori = {}
        for n in ori_names:
            v = _arr(n)
            if v is not None and v.ndim == 1 and len(v) == len(depth):
                ori[n] = v

        mask = np.isfinite(depth)
        amp, tt = amp[mask], tt[mask]
        if radius is not None:
            radius = radius[mask]
        depth = depth[mask]
        order = np.argsort(depth)
        depth, amp, tt = depth[order], amp[order], tt[order]
        if radius is not None:
            radius = radius[order]
        ori = {k: v[mask][order] for k, v in ori.items()}

        cols = {'MD': depth}
        for j in range(amp.shape[1]):
            cols['%s_%03d' % ('UBI_AMP', j)] = amp[:, j]
        for j in range(tt.shape[1]):
            cols['%s_%03d' % ('UBI_TT', j)] = tt[:, j]
        logger.info('USIT/CAST 定向读取：%d 点 × %d 方位（深度 %.1f-%.1f m，单位 %s），'
                    '半径通道 %s，方位通道 %s', len(depth), amp.shape[1],
                    depth[0], depth[-1], depth_unit or '?',
                    (rad_name or '无'),
                    ','.join(sorted(ori)) or '无')
        extras = {'radius': radius, 'orientation': ori, 'depth_unit': depth_unit,
                  'fullbore': True}
        return pd.DataFrame(cols), extras


def _read_dlis(file_path):
    """读 DLIS 二维通道；保留幅度/传播时间的阵列结构，不压成一维。"""
    from dlisio import dlis
    channels = {}
    with dlis.load(str(file_path)) as files:
        for logical in files:
            for frame in logical.frames:
                try:
                    curves = frame.curves()
                except Exception as exc:
                    logger.warning('帧 %s 读取失败：%s', getattr(frame, 'name', '?'), exc)
                    continue
                names = getattr(getattr(curves, 'dtype', None), 'names', None)
                if not names:
                    continue
                for name in names:
                    arr = np.asarray(curves[name])
                    if arr.ndim == 1:
                        channels[name] = arr
                    elif arr.ndim == 2:
                        for j in range(arr.shape[1]):
                            channels['%s_%d' % (name, j)] = arr[:, j]
    return pd.DataFrame(channels)


class AcousticImagingProcessor:
    """声成像幅度/传播时间处理。"""

    def __init__(self, config=None):
        self.config = config or self._get_default_config()
        self.output_dir = Path(self.config.get('output_dir', 'output/acoustic_imaging'))
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.results = {}

    def _get_default_config(self):
        return {
            'output_dir': 'output/acoustic_imaging',
            'num_pads': 8,
            'pad_gap': 0,
            'borehole_diameter': 0.216,
            'image_normalization': 'dynamic',
            'dynamic_window': 80,
            'azimuth_offset_deg': 0.0,
            'dip_min_quality': 1.25,
            'breakout_dark_threshold': 0.45,
            'breakout_min_score': 0.45,
            'fracture_density_window_m': 1.0,
            'caliper_tt_ref_us': 200.0,
            'caliper_slope_mm_per_us': 0.8,
            'caliper_base_mm': 216.0,
        }

    def load_data(self, file_path):
        file_path = Path(file_path)
        ext = file_path.suffix.lower()
        self._fullbore = False
        self._radius = None
        if ext == '.dlis':
            try:
                df, extras = _read_usit_dlis(file_path)
                self._fullbore = True
                self._radius = extras.get('radius')
                self._orientation = extras.get('orientation', {})
            except ValueError:
                df = _read_dlis(file_path)
        elif ext in ('.xlsx', '.xls'):
            df = pd.read_excel(file_path)
        elif ext in ('.las', '.las2'):
            import lasio
            df = lasio.read(str(file_path)).df().reset_index()
        elif ext == '.csv':
            df = pd.read_csv(file_path)
        else:
            raise ValueError('声成像不支持的格式：%s' % ext)
        depth_col = _find_depth_col(df)
        depth = pd.to_numeric(df[depth_col], errors='coerce').values
        amp_cols = [c for c in df.columns
                    if _AMP_RE.search(str(c)) and not _TT_RE.search(str(c))]
        tt_cols = [c for c in df.columns if _TT_RE.search(str(c))]
        if not amp_cols or not tt_cols:
            raise ValueError('未识别到声成像双通道：幅度列 %d 个、传播时间列 %d 个；'
                             '请使用 UBI_AMP_* / UBI_TT_* 命名' % (len(amp_cols), len(tt_cols)))
        amp = df[amp_cols].apply(pd.to_numeric, errors='coerce').values
        tt = df[tt_cols].apply(pd.to_numeric, errors='coerce').values
        order = np.argsort(depth)
        return depth[order], amp[order], tt[order]

    def run_workflow(self, file_path):
        well = Path(file_path).stem.split(' ')[0]
        logger.info('声成像处理开始：%s', file_path)
        depth, amp, tt = self.load_data(file_path)
        if len(depth) < 3:
            raise ValueError('声成像深度点数不足 3，无法做动态归一化')

        cfg = self.config
        if getattr(self, '_fullbore', False):
            # R168: UBI/USIT 已是 180 方位全井眼图，直接使用
            amp_img, tt_img = amp, tt
        else:
            amp_img = build_fullbore_image(amp, cfg.get('num_pads', 8), cfg.get('pad_gap', 0))
            tt_img = build_fullbore_image(tt, cfg.get('num_pads', 8), cfg.get('pad_gap', 0))
        amp_n = normalize_image(amp_img, mode=cfg.get('image_normalization', 'dynamic'),
                                window=cfg.get('dynamic_window', 80))
        tt_n = normalize_image(tt_img, mode=cfg.get('image_normalization', 'dynamic'),
                               window=cfg.get('dynamic_window', 80))
        # R171d: 静态归一化对照图（全井统一均衡）
        amp_s = normalize_image(amp_img, mode='static')
        tt_s = normalize_image(tt_img, mode='static')

        # 裂缝在幅度图上是暗色正弦；崩落处幅度低且传播时间大。
        dip, dip_az, dip_q = pick_dips(
            1.0 - amp_n, depth,
            borehole_diameter_m=cfg.get('borehole_diameter', 0.216),
            azimuth_offset_deg=cfg.get('azimuth_offset_deg', 0.0),
            min_quality=cfg.get('dip_min_quality', 1.25))
        dz = float(np.median(np.diff(depth))) if len(depth) > 1 else 1.0
        w = max(1, int(round(cfg.get('fracture_density_window_m', 1.0) / max(dz, 1e-6))))
        density = pd.Series(np.isfinite(dip).astype(float)).rolling(
            w, center=True, min_periods=1).sum().values / (w * dz)

        combo = 0.5 * (1.0 - amp_n) + 0.5 * tt_n
        bflag, baz, bwidth, _ = detect_breakouts(
            combo, depth,
            dark_threshold=cfg.get('breakout_dark_threshold', 0.45),
            min_score=cfg.get('breakout_min_score', 0.45),
            window=cfg.get('dynamic_window', 80))
        radius = getattr(self, '_radius', None)
        if radius is not None and radius.size:
            # R168: 传播时间半径通道存在时直接取平均直径（in→mm）
            caliper = 2.0 * np.nanmean(radius, axis=1) * 25.4
            caliper_source = 'UBI_RAD'
        else:
            caliper = (cfg.get('caliper_base_mm', 216.0)
                       + cfg.get('caliper_slope_mm_per_us', 0.8)
                       * (np.nanmean(tt, axis=1) - cfg.get('caliper_tt_ref_us', 200.0)))
            caliper_source = 'TT linear (需标定)'

        out = pd.DataFrame({
            'MD': depth,
            'UBI_FRAC_DENSITY': density,
            'UBI_DIP_MAG': dip,
            'UBI_DIP_AZ': dip_az,
            'UBI_DIP_QUALITY': dip_q,
            'UBI_BREAKOUT_FLAG': bflag.astype(int),
            'UBI_BREAKOUT_AZ': baz,
            'UBI_BREAKOUT_WIDTH': bwidth,
            'UBI_CALIPER': caliper,
        })
        csv_path = self.output_dir / 'ubi_results.csv'
        out.to_csv(csv_path, index=False, encoding='utf-8-sig')

        viz_dir = self.output_dir / 'visualization'
        viz_dir.mkdir(exist_ok=True, parents=True)
        import logvis
        # R171d: 成果图顺序——先静态/动态归一化图（幅度、传播时间），再组合图
        try:
            logvis.visualize_imaging_static_dynamic(
                amp_s, amp_n, depth=depth, prefix='ubi_amp', title='声成像幅度',
                output_dir=str(self.output_dir))
            logvis.visualize_imaging_static_dynamic(
                tt_s, tt_n, depth=depth, prefix='ubi_tt', title='声成像传播时间',
                output_dir=str(self.output_dir))
        except Exception as exc:
            logger.warning('静态/动态归一化图生成失败：%s', exc)
        img_path = logvis.visualize_acoustic_image(
            amp_n, tt_n, dip, dip_az, bflag,
            well_name=well, output_dir=str(self.output_dir))

        self.results = {
            'well': well, 'csv': str(csv_path), 'image': str(img_path),
            'depth': depth, 'dip': dip, 'dip_az': dip_az,
            'breakout_flag': bflag, 'caliper': caliper,
            'rows': int(len(depth)),
            'caliper_source': caliper_source,
            'orientation': getattr(self, '_orientation', {}),
            'time': datetime.now().isoformat(timespec='seconds'),
        }
        logger.info('声成像处理完成：%s（%d 点，倾角 %d，崩落 %d）',
                    csv_path, len(depth), int(np.isfinite(dip).sum()), int(bflag.sum()))
        return self.results


if __name__ == '__main__':
    import sys
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
    if len(sys.argv) < 2:
        raise SystemExit('用法：python acoustic_imaging.py <UBI csv/dlis/las>')
    AcousticImagingProcessor().run_workflow(sys.argv[1])
