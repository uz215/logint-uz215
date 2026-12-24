# -*- coding: utf-8 -*-
"""R188 声/电成像 + 核磁联合解释（logInt 主解释链的专项融合层）。

定位
----
三个专项作业（``process_cli.py nmr / fmi / ubi``）已经能出处理成果并把
逐深度列并入 ``<井>_processed.csv``，但 ``logInt.py`` 的综合解释链此前只做两件事：
从 LAS 描述里认核磁有效孔隙度、从井目录读核磁 CSV 出图。**没有把专项成果变成
解释结论**。本模块补这一层：

1. 汇总 ``<井>_processed.csv``（或主流程的 processed_data）与三份专项 CSV，
   按 DEPTH 对齐到主解释深度网格（数值插值、不外推）；
2. 核磁：可动流体指数、SDR/Coates 渗透率、T2 长组分、储层有效性分级；
3. 成像：电+声裂缝联合置信、构造倾角/方位、崩落 → 现今最大水平主应力方向、
   井壁稳定（扩径/崩落）；
4. 与常规解释结论（INTERPRETATION/PHI/SW）交叉复核，只给**提示**不改判；
5. 落盘逐深度 CSV + JSON 摘要 + Markdown 解释章节，并给 HTML 报告供章节。

领域口径
--------
- 核磁孔隙度 v/v、渗透率 mD、T2 ms、孔喉 um；T2 截止值砂岩 33 ms、
  碳酸盐岩 92 ms（可配）。K_SDR 未用岩心/仪器 KSDR 标定时仅作相对参考。
- 井壁崩落沿**最小**水平主应力 Shmin 方向，故 SHmax = 崩落方位 ± 90°；
  方位是轴向 0~180°，圆形平均用 2 倍角。
- 电成像低阻正弦带（导电泥浆侵入）与声成像低幅度+长传播时间（张开缝/粗糙面）
  机理不同：两者同深度吻合才算高置信张开裂缝，单证必须标注需排除的假象。

纯计算模块：不 import logInt / GUI / matplotlib，可在子进程与单测里直接调用。
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path

import numpy as np
import pandas as pd

__all__ = [
    'run_special_interpretation', 'build_report_section',
    'load_special_data', 'interpret_nmr', 'interpret_imaging',
    'cross_check', 'segment_intervals',
]

DEPTH_ALIASES = ('DEPTH', 'MD', 'Depth', 'depth', 'DEPT', 'TDEP')

#: 规范列 → 别名（按优先级）。规范名与 logsys/variable_catalog.py 一致。
COLUMN_ALIASES = {
    # 常规解释曲线
    'PHI': ('PHI', 'PHI_DISP', 'POR', 'POROSITY'),
    'SW': ('SW', 'Sw', 'SW_ARCHIE'),
    'VSH': ('VSH', 'Vsh', 'VSHALE'),
    'GR': ('GR', 'GR_EDTC', 'GR_RAW'),
    'INTERPRETATION': ('INTERPRETATION', 'FLUID', 'CLASS'),
    # 核磁
    'TCMR': ('TCMR', 'Porosity', 'NMR_POR', 'TCMR_Tool', 'MRP_Tool'),
    'FFI': ('FFI', 'Free_Fluid', 'NMR_FFI', 'FFV_Tool', 'CMFF'),
    'BVI': ('BVI', 'Capillary_Bound_Fluid', 'NMR_BVI', 'BFV_Tool'),
    'NMR_CBW': ('NMR_CBW', 'Clay_Bound_Fluid', 'CBW_Tool', 'CBW'),
    'T2LM': ('T2LM', 'T2_GM', 'T2LM_Tool_ms', 'T2GM'),
    'NMR_T2_CUTOFF': ('NMR_T2_CUTOFF', 'T2_Cutoff_ms', 'T2_Cutoff_Tool_ms'),
    'NMR_PERM_SDR': ('NMR_PERM_SDR', 'Permeability_SDR', 'KSDR_Tool_mD', 'NMR_PERM'),
    'NMR_PERM_COATES': ('NMR_PERM_COATES', 'Permeability_Coates', 'KTIM_Tool_mD'),
    'NMR_PORE_THROAT': ('NMR_PORE_THROAT', 'Pore_Throat_um'),
    # 电成像
    'FMI_FRAC': ('FMI_FRAC', 'Fracture_Count'),
    'FMI_VUG': ('FMI_VUG', 'Pore_Count'),
    'FMI_POROSITY': ('FMI_POROSITY',),
    'FMI_DIP_MAG': ('FMI_DIP_MAG', 'dip_mag'),
    'FMI_DIP_AZ': ('FMI_DIP_AZ', 'dip_az'),
    'FMI_DIP_QUALITY': ('FMI_DIP_QUALITY', 'dip_quality'),
    'FMI_BREAKOUT_FLAG': ('FMI_BREAKOUT_FLAG', 'breakout_flag'),
    'FMI_BREAKOUT_AZ': ('FMI_BREAKOUT_AZ', 'breakout_az'),
    'FMI_BREAKOUT_WIDTH': ('FMI_BREAKOUT_WIDTH', 'breakout_width_deg'),
    # 声成像
    'UBI_FRAC_DENSITY': ('UBI_FRAC_DENSITY',),
    'UBI_DIP_MAG': ('UBI_DIP_MAG',),
    'UBI_DIP_AZ': ('UBI_DIP_AZ',),
    'UBI_DIP_QUALITY': ('UBI_DIP_QUALITY',),
    'UBI_BREAKOUT_FLAG': ('UBI_BREAKOUT_FLAG',),
    'UBI_BREAKOUT_AZ': ('UBI_BREAKOUT_AZ',),
    'UBI_BREAKOUT_WIDTH': ('UBI_BREAKOUT_WIDTH',),
    'UBI_CALIPER': ('UBI_CALIPER',),
    # T2 区间孔隙度（长组分用）
    'NMR_IV03_1': ('NMR_IV03_1', '0.3-1ms'),
    'NMR_IV1_10': ('NMR_IV1_10', '1-10ms'),
    'NMR_IV10_33': ('NMR_IV10_33', '10-33ms'),
    'NMR_IV33_100': ('NMR_IV33_100', '33-100ms'),
    'NMR_IV100_300': ('NMR_IV100_300', '100-300ms'),
    'NMR_IV300_1000': ('NMR_IV300_1000', '300-1000ms'),
    'NMR_IV1000_3000': ('NMR_IV1000_3000', '1000-3000ms'),
}
NMR_KEYS = ('TCMR', 'FFI', 'BVI', 'NMR_CBW', 'T2LM', 'NMR_T2_CUTOFF',
            'NMR_PERM_SDR', 'NMR_PERM_COATES', 'NMR_PORE_THROAT') \
           + tuple('NMR_IV%s' % s for s in ('03_1', '1_10', '10_33', '33_100',
                                           '100_300', '300_1000', '1000_3000'))
FMI_KEYS = tuple(k for k in COLUMN_ALIASES if k.startswith('FMI_'))
UBI_KEYS = tuple(k for k in COLUMN_ALIASES if k.startswith('UBI_'))

#: 专项 CSV 里只在这些来源里找对应别名，避免 'Porosity' 在核磁/电成像间串味。
SOURCE_OF = {}
for _k in NMR_KEYS:
    SOURCE_OF[_k] = 'nmr'
for _k in FMI_KEYS:
    SOURCE_OF[_k] = 'fmi'
for _k in UBI_KEYS:
    SOURCE_OF[_k] = 'ubi'

DEFAULT_PARAMS = {
    'min_porosity': 0.05,       # v/v，低于此值按非储层
    'good_mfi': 0.50,           # 可动流体指数
    'fair_mfi': 0.30,
    'good_perm_md': 10.0,
    'fair_perm_md': 1.0,
    'low_perm_md': 0.5,         # 交叉复核：油气层但渗透率过低
    'long_t2_ms': 100.0,        # 砂岩长 T2 参考（碳酸盐岩 200）
    'long_frac': 0.35,          # 长组分占比提示阈值
    'frac_fmi_count': 1.0,      # 电成像裂缝计数（每深度窗）
    'frac_ubi_density': 0.5,    # 声成像裂缝密度 1/m
    'breakout_caliper_ratio': 1.10,  # 相对井径中位数的扩径
    'min_interval_m': 1.0,      # 层段最小厚度
    'dip_quality_min': 0.25,    # 倾角拾取质量下限
}


# ----------------------------------------------------------------- 数据装载

def _find_col(df, aliases):
    """按别名取实际列名（大小写不敏感）。"""
    if df is None or not hasattr(df, 'columns'):
        return ''
    cols = {str(c).strip(): str(c) for c in df.columns}
    for a in aliases:
        if a in cols:
            return cols[a]
    low = {str(c).strip().lower(): str(c) for c in df.columns}
    for a in aliases:
        if a.lower() in low:
            return low[a.lower()]
    return ''


def _depth_of(df):
    c = _find_col(df, DEPTH_ALIASES)
    if not c:
        return np.array([], dtype=float)
    return pd.to_numeric(df[c], errors='coerce').to_numpy(dtype=float)


def _values(df, key):
    c = _find_col(df, COLUMN_ALIASES.get(key, (key,)))
    if not c:
        return None
    v = df[c]
    # pandas 新版读 CSV 的字符串列是 StringDtype（不是 object），
    # 不能用 `dtype == object` 判定性列，否则 INTERPRETATION 会被 coerce 成 NaN 丢掉。
    if not pd.api.types.is_numeric_dtype(v):
        return v.astype(str).to_numpy(dtype=object)
    return pd.to_numeric(v, errors='coerce').to_numpy(dtype=float)


def _align(src_depth, src_vals, grid):
    """把专项列插值到主深度网格；范围外留 NaN（不外推），定性列最近邻。"""
    if src_vals is None:
        return None
    d = np.asarray(src_depth, dtype=float)
    ok = np.isfinite(d)
    if d.size == 0 or not ok.any():
        return None
    d = d[ok]
    v = np.asarray(src_vals)[ok]
    order = np.argsort(d)
    d, v = d[order], v[order]
    if v.dtype.kind in 'USO':
        idx = np.searchsorted(d, grid, side='left')
        idx = np.clip(idx, 0, len(d) - 1)
        left = np.clip(idx - 1, 0, len(d) - 1)
        use_left = np.abs(grid - d[left]) < np.abs(grid - d[idx])
        out = np.where(use_left, v[left], v[idx]).astype(object)
        out[(grid < d[0]) | (grid > d[-1])] = ''
        return out
    okv = np.isfinite(v.astype(float))
    if not okv.any():
        return np.full(len(grid), np.nan)
    out = np.interp(grid, d[okv], v[okv].astype(float),
                    left=np.nan, right=np.nan)
    return out


def _read(path):
    try:
        if path and os.path.isfile(path):
            return pd.read_csv(path, encoding='utf-8-sig')
    except (OSError, ValueError, pd.errors.ParserError):
        pass
    return None


def load_special_data(well_name, out_dir, processed_data=None):
    """汇总主曲线集与三份专项 CSV → (DataFrame, 来源信息)。

    主深度网格优先取主流程传入的 ``processed_data``，其次 ``<井>_processed.csv``。
    返回 ``(None, {})`` 表示无任何可用数据，调用方应安全跳过。
    """
    out = Path(out_dir or 'output')
    well = str(well_name or '').strip()
    proc_path = out / ('%s_processed.csv' % well)
    base = processed_data if processed_data is not None else _read(proc_path)
    if base is not None and hasattr(base, 'copy'):
        base = base.copy()
        base.columns = [str(c).strip() for c in base.columns]
    sources = {
        'nmr': out / ('%s_nmr_results_latest.csv' % well),
        'fmi': out / ('%s_fmi_results.csv' % well),
        'ubi': out / ('%s_ubi_results.csv' % well),
    }
    extra = {k: _read(p) for k, p in sources.items()}

    grid = _depth_of(base)
    if grid.size == 0:
        # 主解释没给曲线集时，退到任一专项 CSV 的深度
        for key in ('nmr', 'fmi', 'ubi'):
            grid = _depth_of(extra[key])
            if grid.size:
                break
    ok = np.isfinite(grid)
    if not ok.any():
        return None, {}
    grid = grid[ok]
    order = np.argsort(grid)
    grid = grid[order]

    data = {'DEPTH': grid}
    meta = {'well': well, 'out_dir': str(out), 'points': int(len(grid)),
            'base': str(proc_path) if processed_data is None else 'processed_data',
            'files': {}, 'columns': {}}
    for key in COLUMN_ALIASES:
        val = None
        origin = ''
        if base is not None:
            raw = _values(base, key)
            if raw is not None:
                val = np.asarray(raw)[ok][order]
                origin = 'processed'
        if val is None:
            src = SOURCE_OF.get(key)
            df = extra.get(src) if src else None
            if df is not None:
                val = _align(_depth_of(df),
                             _values(df, key), grid)
                if val is not None:
                    origin = src
        if val is None:
            continue
        val = np.asarray(val, dtype=object) if val.dtype.kind in 'USO' else \
            np.asarray(val, dtype=float)
        if val.dtype.kind == 'f':
            val[~np.isfinite(val)] = np.nan
            if not np.isfinite(val).any():
                continue
        elif not any(str(x).strip() for x in val):
            continue
        data[key] = val
        meta['columns'][key] = origin
    for k, p in sources.items():
        if extra[k] is not None:
            meta['files'][k] = str(p)
    df = pd.DataFrame(data)
    # 有任何**可解释**的专项列才算有料（仅 T2LM 这类常规 LAS 里也带的
    # 单条参考曲线不触发，避免在没跑过专项作业的井上生成空章节）。
    core = ('TCMR', 'FFI', 'BVI', 'NMR_PERM_SDR', 'NMR_PERM_COATES',
            'NMR_PORE_THROAT', 'FMI_FRAC', 'FMI_VUG', 'FMI_POROSITY',
            'FMI_DIP_MAG', 'FMI_BREAKOUT_AZ', 'UBI_FRAC_DENSITY',
            'UBI_DIP_MAG', 'UBI_BREAKOUT_AZ', 'UBI_CALIPER')
    has_special = any(k in df.columns for k in core)
    if not has_special:
        return None, meta
    return df, meta


# ----------------------------------------------------------------- 核磁解释

def _finite(v, n):
    if v is None:
        return np.full(n, np.nan)
    return np.asarray(v, dtype=float)


def interpret_nmr(df, params=None):
    """核磁逐深度解释：可动流体、渗透率、储层分级、长 T2 组分。"""
    p = dict(DEFAULT_PARAMS)
    p.update(params or {})
    n = len(df)
    phi = _finite(df.get('TCMR'), n)
    ffi = _finite(df.get('FFI'), n)
    bvi = _finite(df.get('BVI'), n)
    cbw = _finite(df.get('NMR_CBW'), n)
    t2 = _finite(df.get('T2LM'), n)
    k_sdr = _finite(df.get('NMR_PERM_SDR'), n)
    k_co = _finite(df.get('NMR_PERM_COATES'), n)
    throat = _finite(df.get('NMR_PORE_THROAT'), n)
    with np.errstate(invalid='ignore', divide='ignore'):
        mfi = np.where(phi > 1e-6, ffi / phi, np.nan)
        bvi_frac = np.where(phi > 1e-6, (bvi + np.nan_to_num(cbw)) / phi, np.nan)
    mfi = np.clip(mfi, 0.0, 1.0)
    k = np.where(np.isfinite(k_sdr) & (k_sdr > 0), k_sdr, k_co)
    # 无渗透率成果时可用 T2GM + MFI 给相对指示，但不冒充 mD
    k_model = bool(np.isfinite(k).any())

    long_cols = ('NMR_IV100_300', 'NMR_IV300_1000', 'NMR_IV1000_3000')
    long_vol = np.zeros(n)
    got_long = False
    for c in long_cols:
        if c in df.columns:
            long_vol += np.nan_to_num(_finite(df[c], n))
            got_long = True
    with np.errstate(invalid='ignore', divide='ignore'):
        long_frac = np.where(got_long & (phi > 1e-6), long_vol / phi, ffi / phi)
    long_frac = np.clip(np.nan_to_num(long_frac, nan=np.nan), 0, 1)

    cls = np.full(n, '无资料', dtype=object)
    valid = np.isfinite(phi)
    cls[valid & (phi < p['min_porosity'])] = '非储层'
    res = valid & (phi >= p['min_porosity'])
    good = res & (mfi >= p['good_mfi']) & (k >= p['good_perm_md'])
    fair = res & ~good & (mfi >= p['fair_mfi']) & (k >= p['fair_perm_md'])
    cls[good] = '有效储层（好）'
    cls[fair] = '有效储层（中等）'
    cls[res & ~good & ~fair] = '低效/致密'
    # 有孔隙度但无渗透率模型时，按可动流体单独分级（注明未标定）
    no_k = res & ~np.isfinite(k)
    cls[no_k] = np.where(mfi[no_k] >= p['good_mfi'], '可动流体高（渗透率未标定）',
                         np.where(mfi[no_k] >= p['fair_mfi'],
                                  '可动流体中（渗透率未标定）', '高束缚水（渗透率未标定）'))

    out = {
        'NMR_MFI': mfi,
        'NMR_BVI_FRAC': bvi_frac,
        'NMR_K_mD': k,
        'NMR_LONG_FRAC': long_frac,
        'NMR_PORE_THROAT_UM': throat,
        'NMR_RES_CLASS': cls,
    }
    stats = {
        'available': bool(valid.any()),
        'points': int(valid.sum()),
        'phi_median': _med(phi), 'mfi_median': _med(mfi),
        'k_median_md': _med(k), 't2gm_median_ms': _med(t2),
        'throat_median_um': _med(throat),
        'permeability_model_available': k_model,
        'class_counts': {s: int((cls == s).sum()) for s in sorted(set(cls))},
        'long_t2_hint_points': int(np.nansum((t2 > p['long_t2_ms']) &
                                             (long_frac > p['long_frac']))),
    }
    return out, stats


def _med(v):
    v = np.asarray(v, dtype=float)
    v = v[np.isfinite(v)]
    return round(float(np.median(v)), 4) if v.size else None


def _mean(v):
    v = np.asarray(v, dtype=float)
    v = v[np.isfinite(v)]
    return round(float(np.mean(v)), 4) if v.size else None


# ----------------------------------------------------------------- 成像解释

def _circ_mean_axial(deg, weight=None):
    """轴向方位（0~180°）的圆形平均，返回 (方位, 集中度R)。"""
    a = np.asarray(deg, dtype=float)
    w = np.ones_like(a) if weight is None else np.asarray(weight, dtype=float)
    m = np.isfinite(a) & np.isfinite(w) & (w > 0)
    if not m.any():
        return None, 0.0
    rad = np.deg2rad(2.0 * a[m])
    wm = w[m]
    s, c = np.sum(wm * np.sin(rad)), np.sum(wm * np.cos(rad))
    r = float(math.hypot(s, c) / np.sum(wm))
    az = (math.degrees(math.atan2(s, c)) / 2.0) % 180.0
    return round(az, 1), round(r, 3)


def interpret_imaging(df, params=None):
    """电/声成像联合：裂缝置信、倾角、崩落→SHmax、井壁稳定。"""
    p = dict(DEFAULT_PARAMS)
    p.update(params or {})
    n = len(df)
    f_cnt = _finite(df.get('FMI_FRAC'), n)
    u_den = _finite(df.get('UBI_FRAC_DENSITY'), n)
    f_hit = np.nan_to_num(f_cnt) >= p['frac_fmi_count']
    u_hit = np.nan_to_num(u_den) >= p['frac_ubi_density']
    has_f = np.isfinite(f_cnt)
    has_u = np.isfinite(u_den)
    both = f_hit & u_hit
    score = np.where(both, 1.0,
                     np.where(f_hit | u_hit, 0.6, 0.0))
    conf = np.full(n, '无', dtype=object)
    conf[both] = '双证（张开裂缝高置信）'
    conf[f_hit & ~both] = '单证（电成像：需排除泥质条带/层理）'
    conf[u_hit & ~both] = '单证（声成像：需排除井壁粗糙/扩径）'
    conf[(score == 0) & (has_f | has_u)] = '未发育'
    conf[(~has_f) & (~has_u)] = '无资料'

    # 倾角：电成像优先（方位分辨率高），声成像补缺
    dip = _finite(df.get('FMI_DIP_MAG'), n)
    az = _finite(df.get('FMI_DIP_AZ'), n)
    q = _finite(df.get('FMI_DIP_QUALITY'), n)
    if not np.isfinite(dip).any():
        dip = _finite(df.get('UBI_DIP_MAG'), n)
        az = _finite(df.get('UBI_DIP_AZ'), n)
        q = _finite(df.get('UBI_DIP_QUALITY'), n)
    good_dip = np.isfinite(dip) & (dip < 90) & (
        ~np.isfinite(q) | (q >= p['dip_quality_min']))
    dip_mean = _med(np.where(good_dip, dip, np.nan))
    dip_az, dip_r = _circ_mean_axial(np.where(good_dip, az, np.nan))

    # 崩落方位：电/声合并，声成像的崩落判据含传播时间，权重略高
    b_az = np.full(n, np.nan)
    b_w = np.zeros(n)
    for key, flag, w in (('FMI_BREAKOUT_AZ', 'FMI_BREAKOUT_FLAG', 1.0),
                         ('UBI_BREAKOUT_AZ', 'UBI_BREAKOUT_FLAG', 1.2)):
        a = _finite(df.get(key), n)
        f = _finite(df.get(flag), n)
        hit = (np.nan_to_num(f) > 0) & np.isfinite(a)
        take = hit & ~np.isfinite(b_az)
        b_az[take] = a[take]
        b_w[take] = w
    shmax_point = np.full(n, np.nan)
    hit = np.isfinite(b_az)
    shmax_point[hit] = (b_az[hit] + 90.0) % 180.0
    shmax_az, shmax_r = _circ_mean_axial(b_az, b_w)
    if shmax_az is not None:
        shmax_az = (shmax_az + 90.0) % 180.0   # 崩落方位 ±90° → SHmax

    cal = _finite(df.get('UBI_CALIPER'), n)
    cal_med = _med(cal)
    over = np.zeros(n, dtype=bool)
    if cal_med and cal_med > 0:
        over = cal > cal_med * p['breakout_caliper_ratio']
    breakout = (np.nan_to_num(_finite(df.get('FMI_BREAKOUT_FLAG'), n)) > 0) | \
               (np.nan_to_num(_finite(df.get('UBI_BREAKOUT_FLAG'), n)) > 0)

    out = {
        'IMG_FRAC_SCORE': score,
        'IMG_FRAC_CONF': conf,
        'IMG_SHMAX_AZ': shmax_point,
        'IMG_BREAKOUT_FLAG': breakout.astype(int),
        'IMG_OVERGAUGE': over.astype(int),
    }
    stats = {
        'electrical_available': bool(has_f.any()),
        'acoustic_available': bool(has_u.any()),
        'both_available': bool((has_f & has_u).any()),
        'fracture_points': int((score > 0).sum()),
        'fracture_high_conf_points': int(both.sum()),
        'confidence_counts': {s: int((conf == s).sum()) for s in sorted(set(conf))},
        'dip_mean_deg': dip_mean, 'dip_az_deg': dip_az, 'dip_concentration': dip_r,
        'breakout_points': int(breakout.sum()),
        'shmax_az_deg': shmax_az, 'shmax_concentration': shmax_r,
        'shmax_from': '崩落方位±90°（轴向 0~180°）',
        'overgauge_points': int(over.sum()),
        'caliper_median': cal_med,
    }
    return out, stats


# ----------------------------------------------------------------- 交叉复核

def cross_check(df, nmr, img, params=None):
    """与常规解释结论交叉复核。只出提示，不改判 INTERPRETATION。"""
    p = dict(DEFAULT_PARAMS)
    p.update(params or {})
    n = len(df)
    itp = pd.Series(df['INTERPRETATION'] if 'INTERPRETATION' in df.columns
                    else np.full(n, '', dtype=object)).astype(str) \
        .str.upper().str.strip().to_numpy()
    hc = np.array([any(k in str(x) for k in ('OIL', 'GAS', '油', '气'))
                   and 'POSSIBLE' not in str(x) for x in itp])
    mfi, k = nmr['NMR_MFI'], nmr['NMR_K_mD']
    frac = img['IMG_FRAC_SCORE'] >= 1.0
    low_q = img['IMG_FRAC_CONF'] != '无资料'
    notes = np.full(n, '', dtype=object)
    tags = np.full(n, '', dtype=object)
    counts = {}

    def _add(mask, text, key, tag=''):
        m = np.asarray(mask, dtype=bool)
        if not m.any():
            return
        counts[key] = int(m.sum())
        for i in np.flatnonzero(m):
            notes[i] = (notes[i] + '；' if notes[i] else '') + text
            if tag:
                tags[i] = tag

    _add(hc & (np.nan_to_num(mfi, nan=1.0) < p['fair_mfi']),
         '核磁可动流体偏低，复核流体结论与产能', '油气层但可动流体偏低')
    _add(hc & (np.isfinite(k) & (k < p['low_perm_md'])),
         '核磁渗透率<%.1f mD，复核产能与渗透率标定' % p['low_perm_md'],
         '油气层但渗透率过低')
    _add(hc & frac, '电/声成像双证张开裂缝：裂缝型储层，注意漏失与产能贡献',
         '裂缝型油气层', '裂缝型有效储层')
    _add(~hc & frac & low_q,
         '成像显示张开裂缝，复核裂缝型储层/井壁漏失', '非油气层但裂缝发育')
    _add(np.nan_to_num(mfi, nan=1.0) < p['fair_mfi'],
         '高束缚水/低可动流体，注意低产与束缚水饱和度取值',
         '高束缚水', '高束缚水低产')
    _add(img['IMG_BREAKOUT_FLAG'] | img['IMG_OVERGAUGE'],
         '崩落/扩径段：成像质量下降，倾角与裂缝拾取需人工复核',
         '井壁不稳定段')
    # 综合标签（优先级：裂缝型 > 高束缚水 > 核磁分级）
    cls = nmr['NMR_RES_CLASS']
    for i in range(n):
        if not tags[i]:
            c = str(cls[i])
            if '有效储层' in c or '可动流体高' in c:
                tags[i] = '常规有效储层'
            elif '低效' in c or '致密' in c or '可动流体中' in c:
                tags[i] = '低效储层'
    return {'CROSS_CHECK': notes, 'SPECIAL_INTERPRETATION': tags,
            'check_counts': counts}


# ----------------------------------------------------------------- 层段与产物

#: 即使短于最小层段厚度也必须保留的结论（裂缝段关系到漏失与产能）
PROTECTED_LABELS = frozenset(('裂缝型有效储层',))


def _smooth_labels(tag, min_pts):
    """吸收短于最小厚度的标签抖动段（并入更长的相邻主导标签）。"""
    tag = np.asarray(tag, dtype=object).copy()
    n = len(tag)
    if n < 3:
        return tag
    starts = [0] + [i for i in range(1, n) if str(tag[i]) != str(tag[i - 1])] + [n]
    spans = [(starts[j], starts[j + 1]) for j in range(len(starts) - 1)]
    for j, (a, b) in enumerate(spans):
        if b - a >= min_pts or str(tag[a]) in PROTECTED_LABELS:
            continue
        left_len = spans[j - 1][1] - spans[j - 1][0] if j > 0 else 0
        right_len = spans[j + 1][1] - spans[j + 1][0] if j + 1 < len(spans) else 0
        if not (left_len or right_len):
            continue
        rep = tag[a - 1] if left_len >= right_len else tag[b]
        tag[a:b] = rep
    return tag


def segment_intervals(df, out, min_interval_m=None):
    """把逐深度综合结论合并为连续层段（深度断开或标签变化即切段）。"""
    p = DEFAULT_PARAMS['min_interval_m'] if min_interval_m is None else min_interval_m
    dep = df['DEPTH'].to_numpy(dtype=float)
    if len(dep) < 2:
        return []
    step = float(np.nanmedian(np.diff(dep)))
    gap = max(3.0 * step, 0.5)
    tag = _smooth_labels(np.asarray(out['SPECIAL_INTERPRETATION'], dtype=object),
                         max(2, int(np.ceil(p / max(step, 1e-6)))))
    segs, start = [], 0
    for i in range(1, len(dep) + 1):
        cut = (i == len(dep) or str(tag[i]) != str(tag[start])
               or dep[i] - dep[i - 1] > gap)
        if not cut:
            continue
        label = str(tag[start]).strip()
        min_len = max(2.0 * step, 0.3) if label in PROTECTED_LABELS else p
        if label and dep[i - 1] - dep[start] >= min_len:
            sl = slice(start, i)
            segs.append({
                'top_m': round(float(dep[start]), 2),
                'bottom_m': round(float(dep[i - 1]), 2),
                'thickness_m': round(float(dep[i - 1] - dep[start]), 2),
                'conclusion': label,
                'mfi_mean': _med(out['NMR_MFI'][sl]),
                'k_mean_md': _med(out['NMR_K_mD'][sl]),
                'fracture_score_mean': _mean(out['IMG_FRAC_SCORE'][sl]),
                'high_conf_fracture_points': int((out['IMG_FRAC_SCORE'][sl] >= 1).sum()),
                'review_note': '；'.join(sorted({
                    t.strip() for cell in out['CROSS_CHECK'][sl]
                    for t in str(cell).split('；') if t.strip()}))[:300],
            })
        start = i
    return segs


def _write_json(path, payload):
    with open(path, 'w', encoding='utf-8') as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2, default=str)


def _markdown(result):
    lines = ['# 声/电成像 + 核磁联合解释', '',
             '井：%s；深度点：%d' % (result['well'], result['points']), '']
    nmr, img = result['nmr'], result['imaging']
    lines += ['## 1. 资料与结论口径', '',
              '- 核磁：可动流体指数 MFI=FFI/TCMR；渗透率取 K_SDR（无则 K_Coates），'
              '未用岩心/仪器 KSDR 标定时仅作相对参考。',
              '- 成像：电成像低阻正弦带与声成像低幅度+长传播时间同深度吻合，'
              '判为高置信张开裂缝；单证均标注需排除的假象。',
              '- SHmax = 崩落方位 ± 90°（轴向 0~180°）；崩落沿 Shmin 方向。',
              '- 与常规解释结论只做交叉复核提示，不自动改判流体类型。', '']
    lines += ['## 2. 核磁储层有效性', '',
              '| 项 | 值 |', '| --- | --- |',
              '| 有效点数 | %d |' % nmr['points'],
              '| 总孔隙度中位 (v/v) | %s |' % nmr['phi_median'],
              '| 可动流体指数中位 | %s |' % nmr['mfi_median'],
              '| 渗透率中位 (mD) | %s |' % nmr['k_median_md'],
              '| T2 几何均值中位 (ms) | %s |' % nmr['t2gm_median_ms'],
              '| 孔喉半径中位 (um) | %s |' % nmr['throat_median_um'],
              '| 渗透率模型可用 | %s |' % nmr['permeability_model_available'], '']
    lines += ['分级：' + '、'.join('%s %d 点' % (k, v)
                            for k, v in nmr['class_counts'].items()), '']
    lines += ['## 3. 成像裂缝 / 应力 / 井壁', '',
              '| 项 | 值 |', '| --- | --- |',
              '| 电成像 / 声成像资料 | %s / %s |' %
              (img['electrical_available'], img['acoustic_available']),
              '| 裂缝发育点 / 双证高置信点 | %d / %d |' %
              (img['fracture_points'], img['fracture_high_conf_points']),
              '| 平均地层倾角 (deg) | %s |' % img['dip_mean_deg'],
              '| 倾角方位 / 集中度 | %s / %s |' %
              (img['dip_az_deg'], img['dip_concentration']),
              '| 崩落点数 | %d |' % img['breakout_points'],
              '| SHmax 方位 / 集中度 | %s / %s |' %
              (img['shmax_az_deg'], img['shmax_concentration']),
              '| 扩径点数 | %d |' % img['overgauge_points'], '']
    lines += ['## 4. 解释层段', '',
              '| 顶深(m) | 底深(m) | 厚度(m) | 结论 | MFI | K(mD) | 裂缝分 | 复核提示 |',
              '| --- | --- | --- | --- | --- | --- | --- | --- |']
    for s in result['intervals']:
        lines.append('| %s | %s | %s | %s | %s | %s | %s | %s |' %
                     (s['top_m'], s['bottom_m'], s['thickness_m'], s['conclusion'],
                      s['mfi_mean'], s['k_mean_md'], s['fracture_score_mean'],
                      s['review_note'].replace('|', '/')))
    lines += ['', '## 5. 交叉复核统计', '']
    for k, v in result['cross_checks'].items():
        lines.append('- %s：%d 点' % (k, v))
    return '\n'.join(lines) + '\n'


def run_special_interpretation(well_name, out_dir, processed_data=None,
                               params=None, write=True):
    """主入口：返回解释结果 dict；无专项资料时返回 None（调用方安全跳过）。"""
    df, meta = load_special_data(well_name, out_dir, processed_data)
    if df is None or df.empty:
        return None
    nmr_out, nmr_stats = interpret_nmr(df, params)
    img_out, img_stats = interpret_imaging(df, params)
    chk = cross_check(df, nmr_out, img_out, params)
    out = dict(nmr_out)
    out.update(img_out)
    out.update(chk)
    result = {
        'well': meta['well'], 'points': meta['points'],
        'depth_range_m': [round(float(df['DEPTH'].min()), 2),
                          round(float(df['DEPTH'].max()), 2)],
        'sources': meta['files'], 'columns': meta['columns'],
        'nmr': nmr_stats, 'imaging': img_stats,
        'cross_checks': chk['check_counts'],
        'intervals': segment_intervals(df, out,
                                       (params or {}).get('min_interval_m')),
        'files': {},
    }
    detail = pd.DataFrame({'DEPTH': df['DEPTH'].to_numpy(dtype=float)})
    for key in ('NMR_MFI', 'NMR_BVI_FRAC', 'NMR_K_mD', 'NMR_LONG_FRAC',
                'NMR_PORE_THROAT_UM', 'NMR_RES_CLASS', 'IMG_FRAC_SCORE',
                'IMG_FRAC_CONF', 'IMG_SHMAX_AZ', 'IMG_BREAKOUT_FLAG',
                'IMG_OVERGAUGE', 'SPECIAL_INTERPRETATION', 'CROSS_CHECK'):
        detail[key] = out[key]
    if write:
        d = Path(out_dir or 'output')
        d.mkdir(parents=True, exist_ok=True)
        stem = '%s_special_interpretation' % meta['well']
        csv_p, json_p, md_p = d / (stem + '.csv'), d / (stem + '.json'), d / (stem + '.md')
        detail.to_csv(csv_p, index=False, encoding='utf-8-sig')
        result['files'] = {'csv': str(csv_p), 'json': str(json_p), 'md': str(md_p)}
        _write_json(json_p, result)
        with open(md_p, 'w', encoding='utf-8') as fh:
            fh.write(_markdown(result))
    result['_detail'] = detail       # 供报告/下游复用，不写 JSON
    result['_arrays'] = out
    return result


# ----------------------------------------------------------------- 报告章节

def build_report_section(results):
    """给 logInt.ReportGenerator 用的 HTML 章节；无专项解释时返回空串。"""
    r = (results or {}).get('special_interpretation') if isinstance(results, dict) else None
    if not isinstance(r, dict):
        return ''
    nmr, img = r.get('nmr', {}), r.get('imaging', {})
    src = r.get('sources') or {}
    src_txt = '、'.join({'nmr': '核磁', 'fmi': '电成像', 'ubi': '声成像'}.get(k, k)
                       for k in src) or '主解释曲线集（已并入专项列）'

    def _v(x):
        return '—' if x is None or x == '' else str(x)

    rows = []
    for s in r.get('intervals', [])[:60]:
        rows.append('<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td>'
                    '<td>%s</td><td>%s</td><td>%s</td></tr>' %
                    (s['top_m'], s['bottom_m'], s['thickness_m'], s['conclusion'],
                     _v(s['mfi_mean']), _v(s['k_mean_md']),
                     s['review_note'].replace('<', '&lt;')))
    checks = ''.join('<li>%s：%d 点</li>' % (k, v)
                     for k, v in (r.get('cross_checks') or {}).items()) or '<li>无</li>'
    return """
    <div class="section">
      <h2>声/电成像 + 核磁联合解释</h2>
      <p>资料来源：{src}；深度点 {n}；井段 {d0}–{d1} m。</p>
      <h3>核磁储层有效性</h3>
      <table>
        <tr><th>总孔隙度中位(v/v)</th><th>可动流体指数中位</th>
            <th>渗透率中位(mD)</th><th>T2GM 中位(ms)</th><th>孔喉中位(um)</th></tr>
        <tr><td>{phi}</td><td>{mfi}</td><td>{k}</td><td>{t2}</td><td>{th}</td></tr>
      </table>
      <p>分级：{cls}</p>
      <h3>成像裂缝 / 地应力 / 井壁稳定</h3>
      <table>
        <tr><th>裂缝发育点</th><th>双证高置信点</th><th>平均倾角(°)</th>
            <th>倾角方位(°)</th><th>SHmax 方位(°)</th><th>集中度</th><th>崩落/扩径点</th></tr>
        <tr><td>{fp}</td><td>{hc}</td><td>{dip}</td><td>{dipa}</td>
            <td>{sh}</td><td>{shr}</td><td>{bo}/{og}</td></tr>
      </table>
      <p>SHmax 由崩落方位 ±90° 推得（轴向 0~180°）；电、声成像单证裂缝须排除
         泥质条带/层理与井壁粗糙/扩径假象。渗透率未经岩心或仪器 KSDR 标定时仅作相对参考。</p>
      <h3>解释层段</h3>
      <table><tr><th>顶深(m)</th><th>底深(m)</th><th>厚度(m)</th><th>结论</th>
             <th>MFI</th><th>K(mD)</th><th>复核提示</th></tr>{rows}</table>
      <h3>与常规解释的交叉复核</h3><ul>{checks}</ul>
      <p>以上仅为复核提示，不自动改判流体类型。逐深度明细见 {csv}。</p>
    </div>
    """.format(src=src_txt, n=r.get('points', 0),
               d0=(r.get('depth_range_m') or ['—', '—'])[0],
               d1=(r.get('depth_range_m') or ['—', '—'])[1],
               phi=_v(nmr.get('phi_median')), mfi=_v(nmr.get('mfi_median')),
               k=_v(nmr.get('k_median_md')), t2=_v(nmr.get('t2gm_median_ms')),
               th=_v(nmr.get('throat_median_um')),
               cls='、'.join('%s %d 点' % (a, b)
                            for a, b in (nmr.get('class_counts') or {}).items()) or '无资料',
               fp=img.get('fracture_points', 0),
               hc=img.get('fracture_high_conf_points', 0),
               dip=_v(img.get('dip_mean_deg')), dipa=_v(img.get('dip_az_deg')),
               sh=_v(img.get('shmax_az_deg')), shr=_v(img.get('shmax_concentration')),
               bo=img.get('breakout_points', 0), og=img.get('overgauge_points', 0),
               rows=''.join(rows), checks=checks,
               csv=os.path.basename((r.get('files') or {}).get('csv', '') or '成果 CSV'))
