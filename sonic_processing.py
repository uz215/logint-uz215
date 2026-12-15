# -*- coding: utf-8 -*-
"""常规声波处理模块（R172）——补齐到可提交水平。

此前 run_sonic 仅"读 DT 曲线出图"，无任何衍生处理。本模块参照 Techlog
Sonic Processing / Rock Physics 交付口径，实现完整处理链：

  加载（DLIS/LAS）→ 通道归类（DTC/DTS/快慢横波/方位/GR/密度）→
  单位归一 us/ft + 死值剔除 → 衍生处理：
    1. 纵横波速度比 VPVS 与泊松比 PR（独立复算，与厂商成果交叉验证）
    2. 动态弹性模量 K/G/E/λ（需密度通道）
    3. 声波孔隙度（Wyllie 时间平均 + 泥质校正；可选 Raymer-Hunt-Gardner）
    4. 各向异性度 ANIS 与快横波方位（交叉偶极 DTXX/DTYY）
  → 成果数据（CSV + LAS）→ 成果图（logvis 深度道成果图 + DTC-DTS 交会图）
  → 处理报告 md

铁律：
- 近似数据不得用于标定：泥质校正仅在本井 GR 在径时生效；
- 厂商成果（VPVS/PR）只作交叉验证参考，不回填本模块成果。
"""
from __future__ import annotations

import logging
import re
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from deliverable_utils import (deliverable_summary, write_processing_report,
                               write_result_las)

logger = logging.getLogger(__name__)

_DEAD_VALUES = (-999.25, -999.0, -998.0, 9999.0, -9999.0, -9999.25, -999.8)

# 通道归类候选（按优先级）；含 SEMB/ERR/TIME/ERR_TOTAL 的整段剔除（误差带/积分时间）
_DTC_CANDS = ('DTC', 'DTCO', 'DT4C', 'DTCP', 'DTCB', 'DT1C', 'DT')
_DTS_CANDS = ('DTS', 'DTSO', 'DTSM', 'DT4S', 'DTST', 'DT1S')
_DTXX_CANDS = ('DTXX', 'DTSX', 'DTFAST')
_DTYY_CANDS = ('DTYY', 'DTSY', 'DTSLOW')
_AZ_CANDS = ('AZI1', 'PSAZ', 'PSAAN', 'HAZI')
_GR_CANDS = ('GR', 'GR_ARC_FILT', 'GRAR', 'GAMA', 'GRGC')
_DEN_CANDS = ('DEN', 'RHOB', 'ZDEN', 'RHOZ', 'DENB')
_VENDOR_VPVS = ('VPVS',)
_VENDOR_PR = ('PR', 'POISSON')

_EXCLUDE_RE = re.compile(r'SEMB|ERR|TIME|_MINUS|_PLUS', re.I)
_DEPTH_NAMES = ('MD', 'TDEP', 'DEPT', 'DEPTH', 'TVD')

_UNIT_TO_USFT = {
    'USPF': 1.0, 'US/FT': 1.0, 'US/F': 1.0, 'U/FT': 1.0, 'USFT': 1.0,
    'US/M': 0.3048, 'U/M': 0.3048, 'USM': 0.3048,
    'MS/M': 304.8, 'MSM': 304.8,
}


def _depth_to_m(depth, unit):
    u = str(unit or '').upper()
    d = np.asarray(depth, dtype=float)
    if 'FT' in u:
        return d * 0.3048
    if '0.1' in u:
        return d * 0.1 * 0.0254
    if 'IN' in u:
        return d * 0.0254
    return d


def _to_usft(values, unit):
    u = str(unit or '').upper().strip()
    f = None
    for key, fac in _UNIT_TO_USFT.items():
        if u == key:
            f = fac
            break
    if f is None:
        # 宽松匹配：取值域在 30-300 视为 us/ft；30-3000 视为 us/m
        a = np.asarray(values, dtype=float)
        a = a[np.isfinite(a)]
        if a.size == 0:
            return np.asarray(values, dtype=float), 1.0, '未知单位按 us/ft'
        p50 = float(np.nanmedian(a))
        if 30 <= p50 <= 300:
            f = 1.0
        elif 100 <= p50 <= 3000:
            f = 0.3048
        else:
            f = 1.0
        logger.warning('声波时差单位 %r 未识别，按中位数 %.1f 推断倍率 %.3f', unit, p50, f)
    v = np.asarray(values, dtype=float) * f
    for dv in _DEAD_VALUES:
        v[np.isclose(v, dv)] = np.nan
    return v, f, '单位 %s -> us/ft (x%.4g)' % (u or '(缺)', f)


def _pick(cands, names, units_map=None):
    for n in cands:
        for m in names:
            if m.upper() == n.upper() and not _EXCLUDE_RE.search(m):
                return m
    return None


class SonicProcessor:
    """常规声波全处理链。"""

    def __init__(self, config=None):
        # 三层合并：模块默认 → 传入覆盖（R170 教训：部分 config 不得顶掉默认键）
        cfg = self._get_default_config()
        if config:
            cfg.update(config)
        self.config = cfg
        self.output_dir = Path(self.config.get('output_dir', 'output/sonic'))
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.results = {}

    @staticmethod
    def _get_default_config():
        return {
            'output_dir': 'output/sonic',
            # 声波孔隙度参数（Wyllie/Raymer 共用骨架/流体时差）
            'dt_ma_usft': 55.5,          # 砂岩骨架（石灰岩 47.5 / 白云岩 43.5）
            'dt_f_usft': 189.0,          # 孔隙流体
            'dt_sh_usft': 100.0,         # 泥岩
            'porosity_method': 'wyllie',  # wyllie | raymer
            # 骨架岩性：auto=按本井 VPVS 中位数在 Pickett 三角内自动选
            # （砂 1.60/灰岩 1.80/云岩 1.90 → 对应 DTma），显式 sandstone/limestone/dolomite 则固定
            'matrix': 'auto',
            # 泥质校正 GR 端点：None=本井分位 P5/P95（铁律：GR 不用死值）；
            # 显式数值则覆盖（需按本井岩相给定）
            'gr_clean': None,
            'gr_shale': None,
            # VPVS 物理窗（越界点置 NaN 并计 WARN）
            'vpvs_min': 1.35,
            'vpvs_max': 3.0,
            # 声波时差合理窗
            'dt_min_usft': 30.0,
            'dt_max_usft': 300.0,
        }

    # ------------------------------------------------------------------
    # 加载
    # ------------------------------------------------------------------
    def load_data(self, file_path):
        p = Path(file_path)
        ext = p.suffix.lower()
        if ext == '.dlis':
            return self._load_dlis(p)
        if ext in ('.las', '.las2', '.laz'):
            import lasio
            las = lasio.read(str(p))
            df = las.df().reset_index()
            units = {}
            for c in las.curves:
                units[c.mnemonic] = c.unit
            return df, units
        raise ValueError('声波处理不支持的格式：%s' % ext)

    @staticmethod
    def _load_dlis(p):
        from dlisio import dlis
        scalars = {}
        units = {}
        depth_unit = ''
        with dlis.load(str(p)) as files:
            for logical in files:
                for frame in logical.frames:
                    depth_name = None
                    for ch in frame.channels:
                        if ch.name.upper() in ('TDEP', 'DEPT', 'DEPTH', 'MD', 'TVD'):
                            depth_name = ch.name
                            depth_unit = ch.units or ''
                            break
                    if depth_name is None:
                        continue
                    try:
                        cv = frame.curves()
                    except Exception as exc:
                        logger.warning('帧 %s 读取失败：%s', getattr(frame, 'name', '?'), exc)
                        continue
                    names = getattr(getattr(cv, 'dtype', None), 'names', None) or ()
                    for n in names:
                        arr = np.asarray(cv[n], dtype=float)
                        if arr.ndim == 1:
                            scalars[n] = arr
                            units[n] = next((c.units or '' for c in frame.channels
                                             if c.name == n), '')
                    if 'DEPTH' not in scalars:
                        scalars['DEPTH'] = scalars.get(depth_name, None)
                        units['DEPTH'] = depth_unit
                    break   # 只取第一个含深度的帧（成果曲线帧优先）
        if 'DEPTH' not in scalars or scalars['DEPTH'] is None:
            raise ValueError('DLIS 未找到深度通道')
        # 长度对齐：取多数长度
        lens = {}
        for k, v in scalars.items():
            lens[len(v)] = lens.get(len(v), [])
            lens[len(v)].append(k)
        n = max(lens.keys(), key=lambda k: len(lens[k]))
        drop = [k for k, v in scalars.items() if len(v) != n]
        for k in drop:
            scalars.pop(k)
            units.pop(k, None)
            if drop:
                logger.info('DLIS 帧混长剔除通道 %s（长度 != %d）', drop, n)
        df = pd.DataFrame(scalars)
        return df, units

    # ------------------------------------------------------------------
    # 处理链
    # ------------------------------------------------------------------
    def run_workflow(self, file_path):
        p = Path(file_path)
        well = p.stem.split(' ')[0]
        logger.info('声波处理开始：%s', p)
        df, units = self.load_data(p)
        cfg = self.config

        names = [c for c in df.columns if c != 'DEPTH']
        depth_name = next((c for c in ('MD', 'TDEP', 'DEPT', 'DEPTH', 'TVD')
                           if c in df.columns), None)
        if depth_name is None:
            raise ValueError('未找到深度通道')
        depth_m = _depth_to_m(df[depth_name].values, units.get(depth_name, ''))

        dtc_n = _pick(_DTC_CANDS, names)
        dts_n = _pick(_DTS_CANDS, names)
        dtxx_n = _pick(_DTXX_CANDS, names)
        dtyy_n = _pick(_DTYY_CANDS, names)
        az_n = _pick(_AZ_CANDS, names)
        gr_n = _pick(_GR_CANDS, names)
        den_n = _pick(_DEN_CANDS, names)
        vpv_v = _pick(_VENDOR_VPVS, names)
        pr_v = _pick(_VENDOR_PR, names)
        if dtc_n is None and dtxx_n is None:
            raise ValueError('未识别到纵波时差通道（DTC/DTCO/DT4C…）')

        curves, unit_notes = {}, {}
        for tag, n in (('DTC', dtc_n), ('DTS', dts_n), ('DTXX', dtxx_n),
                       ('DTYY', dtyy_n)):
            if n is None:
                continue
            v, f, note = _to_usft(df[n].values, units.get(n, ''))
            cov = float(np.isfinite(v).mean())
            if cov < 0.05:
                logger.info('通道 %s 覆盖率 %.1f%% 过低，弃用', n, cov * 100)
                continue
            oor = float(np.mean((v < cfg['dt_min_usft']) | (v > cfg['dt_max_usft']))
                        if np.any(np.isfinite(v)) else 1.0)
            if oor > 0.5:
                logger.info('通道 %s 越界 %.0f%% 过高，弃用', n, oor * 100)
                continue
            curves[tag] = v
            unit_notes[tag] = (n, note)

        if 'DTC' not in curves and 'DTXX' in curves:
            curves['DTC'] = curves['DTXX']   # 极端情况：仅有交叉偶极
            unit_notes['DTC'] = unit_notes['DTXX']

        order = np.argsort(depth_m)
        depth_m = depth_m[order]
        curves = {k: v[order] for k, v in curves.items()}

        n = len(depth_m)
        res, warns = {}, []
        # R180: 原始辅助道与厂商参考曲线进入提交包和图版，不回填计算成果。
        aux_curves = {}
        for tag, candidates in (
                ('GR', ('GR_EDTC', 'GR', 'GR_ARC_FILT')),
                ('TENS', ('TENS',)), ('BS', ('BS',)),
                ('HDAR', ('HDAR',)), ('INCL', ('INCL', 'SDEV', 'DEVI'))):
            src = _pick(candidates, names)
            if src is None:
                continue
            vv = pd.to_numeric(df[src], errors='coerce').values[order].astype(float)
            vv[~np.isfinite(vv) | (vv <= -900) | (vv >= 9999)] = np.nan
            if np.isfinite(vv).mean() > 0.05:
                aux_curves[tag] = vv
                unit_notes[tag] = (src, units.get(src, ''))
        reference_curves = {}
        for tag, candidates in (('VPVS_REF', _VENDOR_VPVS), ('PR_REF', _VENDOR_PR)):
            src = _pick(candidates, names)
            if src is not None:
                vv = pd.to_numeric(df[src], errors='coerce').values[order].astype(float)
                vv[~np.isfinite(vv) | (vv <= -900) | (vv >= 9999)] = np.nan
                if np.isfinite(vv).mean() > 0.05:
                    reference_curves[tag] = vv

        for tag, vv in aux_curves.items():
            unit = unit_notes[tag][1]
            res[tag] = (vv, unit, '原始辅助道（源 %s）' % unit_notes[tag][0])
        for tag, vv in reference_curves.items():
            res[tag] = (vv, '', '厂商参考曲线，仅用于对照')

        # 原始时差也是成果曲线（提交包必须含 DTC/DTS 本身）
        if 'DTC' in curves:
            res['DTC'] = (curves['DTC'], 'us/ft',
                          '纵波时差（源 %s）' % unit_notes['DTC'][0])
        if 'DTS' in curves:
            res['DTS'] = (curves['DTS'], 'us/ft',
                          '横波时差（源 %s）' % unit_notes['DTS'][0])

        # ---- VPVS / 泊松比（独立复算）----
        if 'DTS' in curves and 'DTC' in curves:
            with np.errstate(divide='ignore', invalid='ignore'):
                vpvs = curves['DTS'] / curves['DTC']
            bad = (~np.isfinite(vpvs)) | (vpvs < cfg['vpvs_min']) | (vpvs > cfg['vpvs_max'])
            bad_n = int(bad.sum())
            if bad_n:
                warns.append('VPVS 越物理窗 %d 点（%.0f%%）置空' %
                             (bad_n, 100.0 * bad_n / n))
            vpvs[bad] = np.nan
            res['VPVS'] = (vpvs, '', 'Vp/Vs 纵横波速度比（独立复算）')
            denom = 2.0 * vpvs ** 2 - 2.0
            with np.errstate(divide='ignore', invalid='ignore'):
                pr = (vpvs ** 2 - 2.0) / denom
            pr[(pr < -1.0) | (pr > 0.5)] = np.nan
            res['PR'] = (pr, '', '泊松比（独立复算）')
            # 厂商成果交叉验证
            if vpv_v is not None and vpv_v in df.columns:
                ref = pd.to_numeric(df[vpv_v], errors='coerce').values[order]
                both = np.isfinite(vpvs) & np.isfinite(ref) & (ref != -999.25)
                if both.sum() > 30:
                    d = np.median(np.abs(vpvs[both] - ref[both]))
                    warns.append('VPVS 与厂商 %s 中位偏差 %.3f（%d 点）' %
                                 (vpv_v, d, int(both.sum())))
            if pr_v is not None and pr_v in df.columns:
                ref = pd.to_numeric(df[pr_v], errors='coerce').values[order]
                both = np.isfinite(pr) & np.isfinite(ref) & (ref != -999.25)
                if both.sum() > 30:
                    d = np.median(np.abs(pr[both] - ref[both]))
                    warns.append('PR 与厂商 %s 中位偏差 %.3f（%d 点）' %
                                 (pr_v, d, int(both.sum())))

        # ---- 动态弹性模量（需密度）----
        if den_n is not None and 'DTC' in curves:
            rho = pd.to_numeric(df[den_n], errors='coerce').values[order]
            for dv in _DEAD_VALUES:
                rho[np.isclose(rho, dv)] = np.nan
            # g/cc 或 kg/m3 归一到 g/cc
            if np.nanmedian(rho) > 500:
                rho = rho / 1000.0
            rho[(rho < 1.0) | (rho > 3.5)] = np.nan
            if np.isfinite(rho).mean() > 0.3:
                vp = 304800.0 / curves['DTC']          # m/s
                vs = 304800.0 / curves['DTS'] if 'DTS' in curves else None
                rr = rho * 1000.0                       # kg/m3
                gmod = rr * vs ** 2 / 1e9 if vs is not None else None   # GPa
                kmod = rr * (vp ** 2 - (4.0 / 3.0) * (vs ** 2 if vs is not None else 0)) / 1e9
                kmod[kmod <= 0] = np.nan
                res['KDYN'] = (kmod, 'GPa', '动态体积模量')
                if gmod is not None:
                    gmod[gmod <= 0] = np.nan
                    res['GDYN'] = (gmod, 'GPa', '动态剪切模量')
                    lmod = kmod - 2.0 * gmod / 3.0
                    res['LDYN'] = (lmod, 'GPa', '动态拉梅系数 λ')
                    edyn = 9.0 * kmod * gmod / (3.0 * kmod + gmod)
                    res['EDYN'] = (edyn, 'GPa', '动态杨氏模量')
            else:
                warns.append('密度 %s 在径点不足，弹性模量未计算' % den_n)

        # ---- 声波孔隙度 ----
        if 'DTC' in curves:
            dt_ma = float(cfg['dt_ma_usft'])
            dt_f = float(cfg['dt_f_usft'])
            dt_sh = float(cfg['dt_sh_usft'])
            matrix_note = '固定 DTma=%.1f' % dt_ma
            if str(cfg.get('matrix', 'sandstone')).lower() == 'auto' and 'VPVS' in res:
                med = float(np.nanmedian(res['VPVS'][0]))
                cand = ((1.60, 'sandstone', 55.5), (1.80, 'limestone', 47.5),
                        (1.90, 'dolomite', 43.5))
                best = min(cand, key=lambda t: abs(med - t[0]))
                dt_ma = best[2]
                matrix_note = ('auto：本井 VPVS 中位 %.2f → %s（参考比 %.2f），'
                               'DTma=%.1f' % (med, best[1], best[0], best[2]))
                logger.info('声波孔隙度骨架自动选型：%s', matrix_note)
            dtc = curves['DTC'].copy()
            vsh = None
            if gr_n is not None:
                gr = pd.to_numeric(df[gr_n], errors='coerce').values[order]
                gr_valid = np.isfinite(gr) & (gr >= 0) & (gr < 1000)
                if gr_valid.mean() > 0.3:
                    g0 = float(cfg['gr_clean']) if cfg.get('gr_clean') is not None \
                        else float(np.nanpercentile(gr[gr_valid], 5))
                    g100 = float(cfg['gr_shale']) if cfg.get('gr_shale') is not None \
                        else float(np.nanpercentile(gr[gr_valid], 95))
                    logger.info('泥质校正 GR 端点：G0=%.1f G100=%.1f（%s）',
                                g0, g100,
                                '显式配置' if cfg.get('gr_clean') is not None else '本井 P5/P95')
                    if g100 > g0 + 5:
                        vsh = np.clip((gr - g0) / (g100 - g0), 0.0, 1.0)
                        vsh[~gr_valid] = np.nan
            if cfg.get('porosity_method', 'wyllie') == 'raymer':
                # RHG: Δt = (1-φ)^2·Δtma + φ·Δtf（φ<0.37）
                a = dt_ma
                b = dt_f - 2.0 * dt_ma
                c = dt_ma - dtc
                disc = b ** 2 - 4.0 * a * c
                phi = np.full(n, np.nan)
                ok = np.isfinite(disc) & (disc >= 0)
                with np.errstate(invalid='ignore'):
                    r1 = (-b + np.sqrt(np.where(ok, disc, np.nan))) / (2.0 * a)
                    r2 = (-b - np.sqrt(np.where(ok, disc, np.nan))) / (2.0 * a)
                phi = np.where(ok & (r1 >= 0) & (r1 <= 0.45), r1,
                               np.where(ok & (r2 >= 0) & (r2 <= 0.45), r2, np.nan))
                meth = 'Raymer'
            else:
                with np.errstate(invalid='ignore'):
                    phi = (dtc - dt_ma) / (dt_f - dt_ma)
                meth = 'Wyllie'
            if vsh is not None and meth == 'Wyllie':
                phi = phi - vsh * (dt_sh - dt_ma) / (dt_f - dt_ma)
                meth += '+泥质校正'
            elif vsh is not None:
                phi = phi * (1.0 - vsh)
                meth += '+泥质校正'
            phi[(phi < 0) | (phi > 0.45)] = np.nan
            res['PHIS'] = (phi, 'v/v', '声波孔隙度（%s；%s；DTf=%.1f）' %
                           (meth, matrix_note, dt_f))
            cov = float(np.isfinite(phi).mean())
            if cov < 0.5:
                warns.append('PHIS 覆盖率仅 %.0f%%：DTC 中位 %.1f 与骨架 DTma=%.1f '
                             '明显失配，请复核岩性与骨架参数'
                             % (cov * 100, float(np.nanmedian(dtc)), dt_ma))

        # ---- 各向异性 ----
        fast_az = None
        if 'DTXX' in curves and 'DTYY' in curves:
            a = curves['DTXX']
            b = curves['DTYY']
            with np.errstate(invalid='ignore'):
                dfast = np.fmin(a, b)
                dslow = np.fmax(a, b)
                anis = (dslow - dfast) / (0.5 * (dslow + dfast)) * 100.0
            anis[anis > 50] = np.nan
            res['ANIS'] = (anis, '%', '横波各向异性度（交叉偶极）')
            res['DTFAST'] = (dfast, 'us/ft', '快横波时差')
            res['DTSLOW'] = (dslow, 'us/ft', '慢横波时差')
            if az_n is not None:
                az = pd.to_numeric(df[az_n], errors='coerce').values[order]
                az[(az < 0) | (az > 360)] = np.nan
                fast_az = az

        if not res:
            raise ValueError('声波处理无任何成果曲线产出')

        # ---- 成果数据 ----
        out = {'MD_m': depth_m}
        for k, (v, _u, _d) in res.items():
            out[k] = v
        csv_path = self.output_dir / 'sonic_results.csv'
        pd.DataFrame(out).to_csv(csv_path, index=False, encoding='utf-8-sig')

        las_path = self.output_dir / 'sonic_results.las'
        _las, written = write_result_las(
            las_path, depth_m,
            {k: (v, u, d) for k, (v, u, d) in res.items()}, well=well)

        # ---- 成果图 ----
        import logvis
        images = []
        tracks = []
        track_spec = [
            (('DTC', 'DTS'), '时差 (us/ft)', '纵/横波时差'),
            (('DTFAST', 'DTSLOW'), '快/慢横波 (us/ft)', '交叉偶极快慢横波'),
            (('VPVS',), 'Vp/Vs', '纵横波速度比'),
            (('PR',), '泊松比', '泊松比'),
            (('PHIS',), '孔隙度 (v/v)', '声波孔隙度'),
            (('ANIS',), '各向异性 (%)', '横波各向异性'),
            (('KDYN', 'GDYN', 'EDYN'), '模量 (GPa)', '动态弹性模量'),
        ]
        for keys, xlabel, title in track_spec:
            cur = {k: res[k][0] for k in keys if k in res}
            if cur:
                tracks.append({'curves': cur, 'xlabel': xlabel, 'title': title})
        techlog_tracks = [
            {'curves': {'GR': aux_curves['GR']} if 'GR' in aux_curves else {},
             'xlabel': 'GR (gAPI)', 'title': 'GR', 'xlim': (0, 150), 'color': 'green'},
            {'curves': {'TENS': aux_curves['TENS']} if 'TENS' in aux_curves else {},
             'xlabel': 'TENS (lbf)', 'title': 'TENS', 'color': 'black'},
            {'curves': {'BS': aux_curves['BS']} if 'BS' in aux_curves else {},
             'xlabel': 'BS (in)', 'title': 'BS', 'xlim': (6, 12), 'color': 'black'},
            {'curves': {'HDAR': aux_curves['HDAR']} if 'HDAR' in aux_curves else {},
             'xlabel': 'HDAR (in)', 'title': 'HDAR', 'xlim': (6, 12), 'color': 'red'},
            {'curves': {'VPVS': res['VPVS'][0]} if 'VPVS' in res else {},
             'xlabel': 'Vp/Vs', 'title': 'VPVS', 'xlim': (1.4, 2.4), 'color': '#c8a000'},
            {'curves': {'PR': res['PR'][0]} if 'PR' in res else {},
             'xlabel': 'PR', 'title': 'PR', 'xlim': (-0.2, 0.45), 'color': 'red'},
            {'curves': {'DTSM': res['DTS'][0]} if 'DTS' in res else {},
             'xlabel': 'DTSM (us/ft)', 'title': 'DTSM', 'xlim': (40, 240), 'color': '#c8a000'},
            {'curves': {'DTCO': res['DTC'][0]} if 'DTC' in res else {},
             'xlabel': 'DTCO (us/ft)', 'title': 'DTCO', 'xlim': (40, 240), 'color': 'blue'},
        ]
        techlog_tracks = [t for t in techlog_tracks if t['curves']]
        img = logvis.visualize_sonic_techlog(
            depth_m, techlog_tracks, well_name=well,
            output_dir=str(self.output_dir), depth_scale=200.0)
        if img:
            images.insert(0, img)
        if tracks:
            img = logvis.visualize_sonic_results(
                depth_m, tracks, well_name=well,
                output_dir=str(self.output_dir))
            if img:
                images.append(img)
        if 'DTC' in curves and 'DTS' in curves:
            img = logvis.visualize_sonic_crossplot(
                curves['DTC'], curves['DTS'], depth=depth_m, well_name=well,
                output_dir=str(self.output_dir))
            if img:
                images.append(img)
        if fast_az is not None and 'ANIS' in res:
            img = logvis.visualize_sonic_slowness(
                depth_m, {}, well_name=well, output_dir=str(self.output_dir),
                azimuth=fast_az, azimuth_label=az_n or '快横波方位')
            if img:
                images.append(img)

        # ---- 处理报告 ----
        matrix_note_all = matrix_note if 'DTC' in curves else '未计算孔隙度'
        sec = [('输入', ['文件：%s' % p, '井名：%s' % well,
                        '深度范围：%.1f - %.1f m（%d 点）' %
                        (np.nanmin(depth_m), np.nanmax(depth_m), n),
                        '源通道：' + ', '.join('%s→%s' % (k, v[0]) for k, v in unit_notes.items())]),
               ('处理参数', ['孔隙度骨架：%s' % matrix_note_all,
                            '流体时差 DTf=%.1f；泥岩时差 DTsh=%.1f'
                            % (cfg['dt_f_usft'], cfg['dt_sh_usft']),
                            '孔隙度方法：%s' % cfg.get('porosity_method', 'wyllie'),
                            'VPVS 物理窗：%.2f - %.2f' % (cfg['vpvs_min'], cfg['vpvs_max'])]),
               ('成果清单', ['%s（%s）%s' % (k, u, d) for k, (v, u, d) in res.items()]),
               ('QC 与告警', warns or ['无'])]
        report = write_processing_report(
            self.output_dir, 'sonic_report.md',
            '%s 声波处理报告' % well, sec)

        self.results = {
            'well': well,
            'depth_range_m': [round(float(np.nanmin(depth_m)), 1),
                              round(float(np.nanmax(depth_m)), 1)],
            'rows': int(n),
            'curves': {k: d for k, (v, u, d) in res.items()},
            'unit_notes': {k: v[0] for k, v in unit_notes.items()},
            'auxiliary_curves': sorted(aux_curves),
            'reference_curves': sorted(reference_curves),
            'warnings': warns,
            'grade': 'WARN' if warns else 'PASS',
            'csv': str(csv_path), 'las': str(las_path),
            'las_curves': written,
            'images': images, 'report': report,
            'out_dir': str(self.output_dir),
            'deliverable': deliverable_summary(self.output_dir, images,
                                               [csv_path, las_path], report),
            'time': datetime.now().isoformat(timespec='seconds'),
        }
        logger.info('声波处理完成：%s（成果曲线 %d 条，图 %d 张，%s）',
                    self.output_dir, len(res), len(images), self.results['grade'])
        return self.results


if __name__ == '__main__':
    import sys
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
    if len(sys.argv) < 2:
        raise SystemExit('用法：python sonic_processing.py <声波 dlis/las>')
    SonicProcessor().run_workflow(sys.argv[1])
