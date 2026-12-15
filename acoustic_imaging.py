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

from deliverable_utils import (deliverable_summary, write_processing_report,
                               write_result_las)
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

def _resample_true_azimuth(image, az_deg):
    """R172: 把仪器参考方位图像逐行重采样到地理方位网格（0-360 度列）。

    image: (深度, 方位列)；az_deg: 逐行工具参考方位（第 0 列指向的地理方位）。
    输出同尺寸图像，列 j 对应地理方位 j*360/N。
    """
    img = np.asarray(image, dtype=float)
    az = np.asarray(az_deg, dtype=float)
    n, w = img.shape
    col_az = np.arange(w) / w * 360.0
    out = np.full_like(img, np.nan)
    for i in range(n):
        row = img[i]
        m = np.isfinite(row)
        if m.sum() < 4:
            continue
        # 该行地理方位 = 列方位 + 工具方位（模 360），重采样回固定网格
        src_az = (col_az[m] + az[i]) % 360.0
        order = np.argsort(src_az)
        sa = src_az[order]
        sv = row[m][order]
        # 环绕填充保证首尾插值闭合
        sa_ext = np.concatenate([sa - 360.0, sa, sa + 360.0])
        sv_ext = np.concatenate([sv, sv, sv])
        out[i] = np.interp(col_az, sa_ext, sv_ext)
    return out


def _read_usit_dlis(file_path):
    """R168: USIT/UBI DLIS 定向读取。

    只取标准处理通道 UBI_AMP / UBI_TT（180 方位 bin）与 UBI_RAD（传播时间
    半径），不展开无关帧；深度 TDEP 按单位换算并升序排列。返回
    (df, extras)，df 含 MD + UBI_AMP_000.. / UBI_TT_000.. 列。
    R170b: 泛化支持 CAST-V（裸 AMP/TT/RADI，216 方位），输出列名不变。
    """
    from dlisio import dlis
    # R172: 候选扩展支持原始 UBI 帧（AWBK 幅度背散射/TTBK 传播时间 180 方位）
    amp_names = ('UBI_AMP', 'AWBK', 'AWCN', 'DAMP', 'AMP')
    tt_names = ('UBI_TT', 'TTBK', 'TTCN', 'TT', 'FTT', 'FFDI')
    rad_names = ('UBI_RAD', 'RADI', 'RCAV')
    ori_names = ('UBAZ', 'UBRB', 'P1AZ', 'HAZIM', 'DEVI', 'BS', 'DCAL', 'FCVL')
    target = None
    depth_unit = None
    # R173: 帧选择按通道名 tier 优先级——泛名 AMP/TT 曾劫持帧选择
    # （更早的 QC 帧含泛名通道，导致 UBI_RAD/UBAZ 全丢，回归 FAIL）。
    # 正名对永远优先于泛名对。
    amp_tt_pairs = [('UBI_AMP', 'UBI_TT'), ('AWBK', 'TTBK'), ('AWCN', 'TTCN'),
                    ('DAMP', 'FFDI'), ('AMP', 'TT')]
    with dlis.load(str(file_path)) as files:
        # R168b: dlisio 懒加载文件句柄随 with 退出关闭，curves() 必须在块内完成
        for a_pref, t_pref in amp_tt_pairs:
            for logical in files:
                for frame in logical.frames:
                    names = {c.name: c for c in frame.channels}
                    if a_pref in names and t_pref in names:
                        target = (frame, names, a_pref, t_pref)
                        break
                if target:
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
        fcvl = None
        for n in ori_names:
            v = _arr(n)
            if n == 'FCVL':
                # R172: 流体声速慢度 us/ft → m/s（仪器实测，可用于 TT→半径标定）
                if v is not None and v.ndim == 1 and len(v) == len(depth):
                    vv = np.asarray(v, dtype=float)
                    vv = vv[(vv > 30) & (vv < 400)]
                    if vv.size:
                        fcvl = float(304800.0 / np.nanmedian(vv))
                continue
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
        if fcvl:
            extras['fluid_velocity_mps'] = fcvl
            logger.info('流体声速（FCVL 实测）%.0f m/s，用于 TT→半径标定', fcvl)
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
            # R172: 流体声速（m/s）。None 时井径由 TT 按默认 1500 m/s 换算并在
            # 报告中提示未标定；有本井刻度值须显式配置。
            'fluid_velocity_mps': None,
        }

    @staticmethod
    def _drop_dead(a, signed=False):
        """R181: 剔除声成像负哨兵/死值（-999.25/-9999 等）→ NaN。

        幅度、传播时间、半径物理上非负，负值必为仪器死值；方位允许负值
        （-180~180），仅剔除 < -900 的哨兵。负离群不剔除会把动态归一化
        拉偏，整幅成像图饱和成单色。
        """
        if a is None:
            return None
        x = np.asarray(a, dtype=float).copy()
        thr = -900.0 if signed else 0.0
        with np.errstate(invalid='ignore'):
            x[(~np.isfinite(x)) | (x < thr)] = np.nan
        return x

    def load_data(self, file_path):
        file_path = Path(file_path)
        ext = file_path.suffix.lower()
        self._fullbore = False
        self._radius = None
        if ext == '.dlis':
            try:
                df, extras = _read_usit_dlis(file_path)
                self._fullbore = True
                self._radius = self._drop_dead(extras.get('radius'))
                self._orientation = {k: self._drop_dead(v, signed=True)
                                     for k, v in extras.get('orientation', {}).items()}
                self._fluid_velocity = extras.get('fluid_velocity_mps')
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
        # R181: 哨兵死值统一置 NaN（CAST-V -999.25 等），避免归一化饱和成单色。
        amp = self._drop_dead(amp)
        tt = self._drop_dead(tt)
        order = np.argsort(depth)
        return depth[order], amp[order], tt[order]

    def run_workflow(self, file_path):
        well = Path(file_path).stem.split(' ')[0]
        logger.info('声成像处理开始：%s', file_path)
        depth, amp, tt = self.load_data(file_path)
        if len(depth) < 3:
            raise ValueError('声成像深度点数不足 3，无法做动态归一化')

        cfg = self.config
        notes = []
        if getattr(self, '_fullbore', False):
            # R168: UBI/USIT 已是全井眼方位图，直接使用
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

        # R172: 真方位校正——方位通道逐行参与产状与崩落方位（真北口径）
        ori = getattr(self, '_orientation', {}) or {}
        az_ch = next((k for k in ('UBAZ', 'UBRB', 'P1AZ', 'HAZIM') if k in ori), None)
        az_ref = None
        az_source = '仪器参考方位（无可用方位通道）'
        if az_ch is not None:
            cand = np.asarray(ori[az_ch], dtype=float)
            if cand.size == len(depth) and np.isfinite(cand).mean() > 0.5:
                az_ref = np.nan_to_num(cand, nan=0.0)
                az_source = '%s 逐行真方位' % az_ch
            else:
                logger.info('方位通道 %s 长度/覆盖不足（%d vs %d），回退参考方位',
                            az_ch, cand.size, len(depth))
        notes.append('方位基准：%s' % az_source)

        # 裂缝在幅度图上是暗色正弦；崩落处幅度低且传播时间大。
        dip, dip_az, dip_q = pick_dips(
            1.0 - amp_n, depth,
            borehole_diameter_m=cfg.get('borehole_diameter', 0.216),
            azimuth_offset_deg=cfg.get('azimuth_offset_deg', 0.0),
            min_quality=cfg.get('dip_min_quality', 1.25),
            azimuth_ref=az_ref)
        dz = float(np.median(np.diff(depth))) if len(depth) > 1 else 1.0
        w = max(1, int(round(cfg.get('fracture_density_window_m', 1.0) / max(dz, 1e-6))))
        density = pd.Series(np.isfinite(dip).astype(float)).rolling(
            w, center=True, min_periods=1).sum().values / (w * dz)

        combo = 0.5 * (1.0 - amp_n) + 0.5 * tt_n
        bflag, baz, bwidth, _ = detect_breakouts(
            combo, depth,
            dark_threshold=cfg.get('breakout_dark_threshold', 0.45),
            min_score=cfg.get('breakout_min_score', 0.45),
            window=cfg.get('dynamic_window', 80),
            azimuth_ref=az_ref)

        # R172: 井眼几何——优先级：UBI_RAD 逐方位 > TT+实测流体声速换算
        # > RCAV 平均半径 > TT 未标定换算（必须告警）
        radius = getattr(self, '_radius', None)
        radius_src = None
        radius_2d = None
        caliper = None
        v_fluid = cfg.get('fluid_velocity_mps') or getattr(self, '_fluid_velocity', None)
        if radius is not None and np.ndim(radius) == 2 and np.asarray(radius).shape[1] > 1:
            radius_2d = np.asarray(radius, dtype=float) * 25.4   # in→mm
            radius_src = 'UBI_RAD 逐方位半径（in→mm）'
        elif (radius is None or np.ndim(radius) < 2 or np.asarray(radius).shape[1] < 2) \
                and tt_img.ndim == 2 and tt_img.shape[1] > 1:
            if v_fluid:
                notes.append('TT→半径标定采用实测流体声速 %.0f m/s' % float(v_fluid))
                uncal = False
            else:
                v_fluid = 1500.0
                uncal = True
            # 传播时间 us → 总路径 m → 半径 mm
            radius_2d = np.asarray(tt_img, dtype=float) * 1e-6 * float(v_fluid) / 2.0 * 1000.0
            radius_src = 'TT 逐方位换算（v_fluid=%.0f m/s%s）' % (
                float(v_fluid), '，未标定默认值' if uncal else '，实测标定')
            if uncal:
                notes.append('井径由 TT 未标定换算（默认 1500 m/s），仅量级参考；'
                             '提交前须以本井流体声速或井径刻度复核')
        if radius_2d is not None:
            radius_2d = np.array(radius_2d, dtype=float, copy=True)
            with np.errstate(invalid='ignore'):
                caliper = np.nanmean(radius_2d, axis=1) * 2.0
        elif radius is not None and np.asarray(radius).size:
            # RCAV 平均半径（in→mm 直径）
            r1 = np.asarray(radius, dtype=float).reshape(len(depth), -1)
            with np.errstate(invalid='ignore'):
                caliper = np.nanmean(r1, axis=1) * 2.0 * 25.4
            radius_src = 'RCAV 平均半径（in→mm）'
        else:
            # 兜底：线性检查口径（仅 QC 用）
            caliper = (cfg.get('caliper_base_mm', 216.0)
                       + cfg.get('caliper_slope_mm_per_us', 0.8)
                       * (np.nanmean(tt_img, axis=1) - cfg.get('caliper_tt_ref_us', 200.0)))
            radius_src = 'TT 线性检查口径（需标定，不作成果）'
        cal_min = cal_max = cal_oval = None
        if radius_2d is not None and radius_2d.shape[1] > 1:
            with np.errstate(invalid='ignore'):
                cal_min = np.nanmin(radius_2d, axis=1) * 2.0
                cal_max = np.nanmax(radius_2d, axis=1) * 2.0
                cal_oval = (cal_max - cal_min) / np.maximum(caliper, 1e-3) * 100.0
            caliper_source = radius_src + '，min/max/椭圆度可用'
        else:
            caliper_source = radius_src + '（仅平均）'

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
        if cal_min is not None:
            out['UBI_CALMIN'] = cal_min
            out['UBI_CALMAX'] = cal_max
            out['UBI_OVALITY'] = cal_oval
        csv_path = self.output_dir / 'ubi_results.csv'
        out.to_csv(csv_path, index=False, encoding='utf-8-sig')

        viz_dir = self.output_dir / 'visualization'
        viz_dir.mkdir(exist_ok=True, parents=True)
        import logvis
        # R171d: 成果图顺序——先静态/动态归一化图（幅度、传播时间），再组合图
        images = []
        try:
            made = logvis.visualize_imaging_static_dynamic(
                amp_s, amp_n, depth=depth, prefix='ubi_amp', title='声成像幅度',
                output_dir=str(self.output_dir))
            images.extend(made or [])
            made = logvis.visualize_imaging_static_dynamic(
                tt_s, tt_n, depth=depth, prefix='ubi_tt', title='声成像传播时间',
                output_dir=str(self.output_dir))
            images.extend(made or [])
        except Exception as exc:
            logger.warning('静态/动态归一化图生成失败：%s', exc)
        img_path = logvis.visualize_acoustic_image(
            amp_n, tt_n, dip, dip_az, bflag,
            well_name=well, output_dir=str(self.output_dir))
        if img_path:
            images.append(img_path)
        # R181: Techlog 风格声成像单张长图（1:40、N-E-S-W、幅度/传播时间
        # 动态彩色展开 + 辅助道），与电成像/核磁/声波成果图同口径对比。
        aux_acoustic = {
            'CALIPER': caliper, 'DIP': dip, 'DIP_AZ': dip_az,
            'BREAKOUT_AZ': baz, 'FRAC_DENSITY': density,
        }
        for _gk in ('GR', 'GR_EDTC', 'ECGR', 'ECGR_EDTC'):
            _gv = np.asarray(ori.get(_gk), dtype=float)
            if _gv.size == len(depth) and np.isfinite(_gv).any():
                aux_acoustic['GR'] = _gv
                break
        try:
            tech_path = logvis.visualize_acoustic_techlog(
                amp_n, tt_n, depth, auxiliary_curves=aux_acoustic,
                well_name=well, output_dir=str(self.output_dir))
            if tech_path:
                images.append(tech_path)
        except Exception as exc:
            logger.warning('声成像 Techlog 长图生成失败：%s', exc)
        # R172: 倾角矢量（tadpole）+ 崩落方位道 + 井眼横截面
        try:
            tp = logvis.visualize_tadpole(depth, dip, dip_az, quality=dip_q,
                                          breakout_az=baz, well_name=well,
                                          output_dir=str(self.output_dir))
            if tp:
                images.append(tp)
            r2d_disp = radius_2d if radius_2d.shape[1] > 1 else None
            bit_mm = cfg.get('borehole_diameter', 0.216) * 1000.0
            sec = logvis.visualize_borehole_sections(
                r2d_disp, depth, bit_diameter_mm=bit_mm,
                well_name=well, output_dir=str(self.output_dir))
            if sec:
                images.append(sec)
        except Exception as exc:
            logger.warning('tadpole/横截面图生成失败：%s', exc)

        # R172: 成果 LAS（提交包数据交付）
        las_curves = {
            'UBI_CALIPER': (caliper, 'mm', '声成像井径（%s）' % radius_src),
            'UBI_FRAC_DENSITY': (density, '1/m', '裂缝密度'),
            'UBI_DIP': (dip, 'deg', '倾角'),
            'UBI_DIP_AZ': (dip_az, 'deg', '倾角方位（%s）' % az_source),
            'UBI_DIP_QUALITY': (dip_q, '', '倾角拾取质量'),
            'UBI_BREAKOUT_FLAG': (bflag.astype(int), '', '崩落标志'),
            'UBI_BREAKOUT_AZ': (baz, 'deg', '崩落方位'),
            'UBI_BREAKOUT_WIDTH': (bwidth, 'deg', '崩落张角'),
        }
        if cal_min is not None:
            las_curves['UBI_CALMIN'] = (cal_min, 'mm', '最小井径')
            las_curves['UBI_CALMAX'] = (cal_max, 'mm', '最大井径')
            las_curves['UBI_OVALITY'] = (cal_oval, '%', '井眼椭圆度')
        las_path = self.output_dir / 'ubi_results.las'
        _las, written = write_result_las(las_path, depth, las_curves, well=well)

        # R172: 处理报告
        rep_sec = [
            ('输入', ['文件：%s' % file_path, '井名：%s' % well,
                     '深度范围：%.1f - %.1f m（%d 行）' %
                     (float(np.nanmin(depth)), float(np.nanmax(depth)), len(depth))]),
            ('方位与井径', notes),
            ('处理成果', ['倾角拾取 %d 个（质量>=%.2f）' %
                        (int(np.isfinite(dip).sum()), cfg.get('dip_min_quality', 1.25)),
                        '崩落点 %d（%.1f%%）' % (int(bflag.sum()), 100.0 * bflag.mean()),
                        '井径来源：%s' % caliper_source,
                        '井径范围：%.1f - %.1f mm' %
                        (float(np.nanmin(caliper)), float(np.nanmax(caliper)))]),
            ('成果清单', ['成果数据：%s' % csv_path,
                        '成果 LAS：%s（%d 曲线）' % (las_path, len(written)),
                        '成果图 %d 张：%s' % (len(images),
                                            '; '.join(Path(x).name for x in images))]),
        ]
        report = write_processing_report(
            self.output_dir, 'acoustic_imaging_report.md',
            '%s 声成像处理报告' % well, rep_sec)

        self.results = {
            'well': well, 'csv': str(csv_path), 'image': img_path,
            'images': images,
            'las': str(las_path), 'las_curves': written,
            'report': report,
            'deliverable': deliverable_summary(self.output_dir, images,
                                               [csv_path, las_path], report),
            'depth': depth, 'dip': dip, 'dip_az': dip_az,
            'breakout_flag': bflag, 'caliper': caliper,
            'rows': int(len(depth)),
            'caliper_source': caliper_source,
            'azimuth_source': az_source,
            'notes': notes,
            'orientation': getattr(self, '_orientation', {}),
            'time': datetime.now().isoformat(timespec='seconds'),
        }
        logger.info('声成像处理完成：%s（%d 点，倾角 %d，崩落 %d，成果图 %d）',
                    csv_path, len(depth), int(np.isfinite(dip).sum()),
                    int(bflag.sum()), len(images))
        return self.results


if __name__ == '__main__':
    import sys
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
    if len(sys.argv) < 2:
        raise SystemExit('用法：python acoustic_imaging.py <UBI csv/dlis/las>')
    AcousticImagingProcessor().run_workflow(sys.argv[1])
