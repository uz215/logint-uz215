# -*- coding: utf-8 -*-
"""智能测井资料处理流水线（R170）。

参照 Techlog 的工作流组织（Load -> QC -> Process -> Plot -> Report），按
仪器族自动识别输入数据，串接既有处理模块，实现
「加载 -> 质检 -> 处理 -> logvis 出图 -> 流水线报告」一键化：

    python intelligent_pipeline.py <文件或目录> [-o 输出根目录]
                                   [--params params.json] [--param 族.键=值]
                                   [--instruments NMR,SONIC] [--qc-only]

支持仪器族与处理引擎：
- NMR        核磁（CMR-8f / proVISION / MR Scanner）-> NMR20260318.NMRProcessor
- ACOUSTIC   声成像（USIT/UBI，幅度+传播时间）      -> acoustic_imaging.AcousticImagingProcessor
- IMAGING    电成像（NGI/QuantaGeo/FMI）            -> microresistivity_imaging.MicroresistivityImagingProcessor
- SONIC      常规/偶极声波（纵横波时差、各向异性）  -> 内置读取 + logvis.visualize_sonic_slowness

仪器识别只读 DLIS/LAS 元数据（通道助记符 + 仪器串），不改数据；质检对关键
通道做覆盖率/死值/单位检查并给 PASS/WARN/FAIL 分级，全部落盘
<输出>/qc/<文件>_qc.md 与 <输出>/pipeline_report.md。

dlisio 纪律：懒加载句柄随 with 退出关闭，任何 curves() 必须在块内完成。
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

logger = logging.getLogger('intelligent_pipeline')

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

# --------------------------------------------------------------------------
# 仪器识别规则表（顺序即优先级；助记符与仪器串双重匹配）
# --------------------------------------------------------------------------
INSTRUMENT_RULES = [
    {
        'family': 'NMR', 'instrument': 'CMR-8f',
        'channels': (r'^KSDR', r'^TCMR', r'^T2LM', r'^T2_DISTRIBUTION_V',
                     r'^CMR_?POR', r'^FFV', r'^BFV', r'^CBW'),
        'tools': ('CMR', 'CMB'),
    },
    {
        'family': 'NMR', 'instrument': 'proVISION(LWD)',
        'channels': (r'^T2DIST', r'^T2_DISTRIBUTION$', r'^TCMR_', r'^KSDR_',
                     r'^MPHS', r'^T2DIST_[A-Z]'),
        'tools': ('proVISION', 'MPR'),
    },
    {
        'family': 'NMR', 'instrument': 'MR-Scanner/MRIL',
        'channels': (r'^MTDISTCX', r'^T2W', r'^MTWB', r'^MTPHE', r'^MPHI',
                     r'^MRF_'),
        'tools': ('MRS', 'MRSC', 'MRIL'),
    },
    {
        'family': 'ACOUSTIC', 'instrument': 'USIT/UBI(声成像)',
        'channels': (r'^UBI_?AMP', r'^UBI_?RAD', r'^UBI_?TT', r'^UBI_?DYN',
                     r'^USIT'),
        'tools': ('USIT', 'UBI', 'USTB'),
    },
    {
        'family': 'ACOUSTIC', 'instrument': 'CAST-V(声成像)',
        'channels': (r'^AMP$', r'^FTT$', r'^TT$', r'^RADI$', r'^AVTT$'),
        'tools': ('CAST',),
    },
    {
        'family': 'IMAGING', 'instrument': 'NGI/QuantaGeo(电成像)',
        'channels': (r'^ZTBC_[A-H]', r'^ZBAM_[A-H]', r'^ZTBQ_', r'^ZBQ'),
        'tools': ('NGI', 'QG', 'QUANTAGEO'),
    },
    {
        'family': 'IMAGING', 'instrument': 'OMRI(油基电成像)',
        'channels': (r'^OMIT[1-6]', r'^RAD[1-6]$', r'^EDD[1-6]'),
        'tools': ('OMRI',),
    },
    {
        'family': 'IMAGING', 'instrument': 'FMI/FMS(电成像)',
        'channels': (r'^FMI', r'^FMS', r'^PASY', r'^PINC', r'^PDIT',
                     r'^FBIA', r'^FBU_', r'^BCEG[A-D][1-4]', r'^FC[A-D][1-4]'),
        'tools': ('FMI', 'FMS'),
    },
    {
        'family': 'SONIC', 'instrument': '偶极/单极声波',
        'channels': (r'^DTC[A-Z0-9_]*$', r'^DTS[A-Z0-9_]*$', r'^DTST',
                     r'^DTCO', r'^DTSM', r'^DT1P?$', r'^DT2P?$',
                     r'^DTCP', r'^DTS4', r'^DTC4', r'^PSAN', r'^PSAZ',
                     r'^DTSC', r'^DTSH'),
        'tools': ('DSI', 'XMAC', 'SONIC', 'SSONIC', 'DIPAC', 'MSIP'),
    },
]

_DEPTH_RE = re.compile(r'^(TDEP|DEPT|DEPTH|MD|TVD)$', re.I)
_DEAD_VALUES = (-999.25, -999.0, -998.0, 9999.0, -9999.0, -9999.25, -999.8)

_DEFAULT_PARAMS = {
    'nmr': {
        'lithology': 'sandstone',       # sandstone=33ms / carbonate=92ms / 显式 t2_cutoff_ms 覆盖
        't2_cutoff_ms': None,           # 显式给定则优先于岩性默认
        'sdr_coefficient': 'auto',       # 'auto'=仪器 KSDR 存在且 bins 可信时自动标定；显式数值则固定
        'porosity_max': 0.4,
        'coates_coefficient': 1000.0,
        'surface_relaxivity_um_per_ms': 0.01,
        'pore_shape_factor': 2.0,
        'clay_cutoff_ms': 1.0,
        't2_spectrum_log': True,          # R185: Techlog 式 T2 谱测井道图
        't2_spectrum_depth_scale': 200.0, # R185: 1:200 物理比例
    },
    'acoustic': {
        'borehole_diameter': 0.216,     # m，井径刻度基准（应按钻头尺寸给定）
        'azimuth_offset_deg': 0.0,
        'image_normalization': 'dynamic',
        'dynamic_window': 80,
        'dip_min_quality': 1.25,
        'breakout_dark_threshold': 0.45,
        'breakout_min_score': 0.45,
        'fracture_density_window_m': 1.0,
    },
    'imaging': {
        'threshold_percentile': 15,     # 逐行分位阈值（R168 实测口径）
        'num_pads': 8,
        'pad_gap': 0,
        'borehole_diameter': 0.216,
        'azimuth_offset_deg': 0.0,
        'image_normalization': 'dynamic',
        'dynamic_window': 80,
        'dip_min_quality': 1.25,
        'breakout_dark_threshold': 0.3,
        'breakout_min_score': 0.45,
        'image_depth_step': 0.1524,
    },
    'sonic': {
        'max_curves': 4,                # 出图曲线数上限
        'dt_min_usft': 30.0,            # 合理性窗（us/ft），越界计 WARN
        'dt_max_usft': 300.0,
    },
}


# --------------------------------------------------------------------------
# 元数据扫描（只读，不取全量曲线）
# --------------------------------------------------------------------------
def scan_dlis_metadata(path):
    """扫描 DLIS：通道(名/单位/维数)、仪器串、井名。with 块内完成。"""
    from dlisio import dlis
    channels, tools, well = [], [], ''
    with dlis.load(str(path)) as files:
        for logical in files:
            try:
                obj = logical.object('WELL', '', '', '')
                well = str(getattr(obj, 'name', '') or well) or well
            except Exception:
                pass
            try:
                tools.extend(str(getattr(t, 'name', '') or '') for t in logical.tools)
            except Exception:
                pass
            for ch in logical.channels:
                try:
                    dim = list(ch.dimension) if ch.dimension is not None else [1]
                except Exception:
                    dim = [1]
                channels.append({
                    'name': str(ch.name),
                    'units': str(ch.units or ''),
                    'dim': dim,
                })
    return {'kind': 'dlis', 'well': well, 'channels': channels,
            'tools': tools}


def _las_curves_fallback(path):
    """lasio 解析失败时，正则提取 ~C(URVE)? 段的助记符与单位（容错头格式）。"""
    channels = []
    in_curve = False
    pat = re.compile(r'^\.\s*([^\.\s]\S*)\s*\.\s*(\S*)\s*(.*)$')
    for raw in Path(path).read_text(errors='replace').splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith('~'):
            in_curve = bool(re.match(r'^~\s*C(URVE)?\b', line, re.I))
            continue
        if not in_curve or line.startswith('#'):
            continue
        m = pat.match(line)
        if m:
            channels.append({'name': m.group(1), 'units': m.group(2) or '',
                             'dim': [1]})
    return channels


def scan_las_metadata(path):
    """扫描 LAS：井名、曲线（名/单位）。头格式异常时降级正则解析。"""
    try:
        import lasio
        las = lasio.read(str(path), ignore_data=True)
        well = ''
        try:
            well = str(las.well.WELL.value or '')
        except Exception:
            pass
        channels = [{'name': str(c.mnemonic), 'units': str(c.unit or ''), 'dim': [1]}
                    for c in las.curves]
        return {'kind': 'las', 'well': well, 'channels': channels, 'tools': []}
    except Exception as exc:
        logger.warning('lasio 解析失败，降级正则提取曲线名：%s（%s）', path, exc)
        return {'kind': 'las', 'well': '',
                'channels': _las_curves_fallback(path), 'tools': []}


def scan_metadata(path):
    p = Path(path)
    ext = p.suffix.lower()
    if ext == '.dlis':
        return scan_dlis_metadata(p)
    if ext == '.las':
        return scan_las_metadata(p)
    raise ValueError('不支持的文件类型：%s（仅 .dlis/.las）' % ext)


def detect_instrument(meta):
    """按规则表识别仪器族。返回 (family, instrument, 匹配通道名列表, 置信分)。"""
    names = [c['name'] for c in meta['channels']]
    tool_text = ' '.join(t.upper() for t in meta['tools'])
    best = None
    for rule in INSTRUMENT_RULES:
        matched = []
        for pat in rule['channels']:
            matched.extend(n for n in names if re.search(pat, n, re.I))
        score = len(matched)
        tool_hit = any(t in tool_text for t in rule['tools']) if tool_text else False
        if tool_hit:
            score += 2
        if score > 0 and (best is None or score > best[3]):
            best = (rule['family'], rule['instrument'], matched, score)
    if best is None:
        return None
    family, instrument, matched, score = best
    # 电成像/声成像按仪器串细分命名
    if family == 'IMAGING' and 'QUANTAGEO' in tool_text:
        instrument = 'QuantaGeo(电成像)'
    elif family == 'IMAGING' and 'NGI' in tool_text:
        instrument = 'NGI(电成像)'
    return {'family': family, 'instrument': instrument,
            'matched_channels': matched, 'score': score}


# --------------------------------------------------------------------------
# 质检
# --------------------------------------------------------------------------
def _dead_mask(values):
    m = ~np.isfinite(values)
    for dv in _DEAD_VALUES:
        m |= (values == dv)
    return m


def _channel_values_dlis(path, target_names, max_dim_total=256):
    """块内读取指定通道原始值。返回 {名: np.ndarray(2D 或 1D)}。"""
    from dlisio import dlis
    out = {}
    want = {n.upper(): n for n in target_names}
    with dlis.load(str(path)) as files:
        for logical in files:
            for ch in logical.channels:
                nm = str(ch.name).upper()
                if nm not in want or nm in out:
                    continue
                try:
                    dim = list(ch.dimension) if ch.dimension is not None else [1]
                except Exception:
                    dim = [1]
                total = int(np.prod(dim)) if dim else 1
                if total > max_dim_total:
                    continue  # 超大谱/图像通道不整读，覆盖率用抽样
                try:
                    out[str(ch.name)] = np.asarray(ch.curves())
                except Exception as exc:
                    logger.warning('通道 %s 读取失败：%s', ch.name, exc)
        if out:
            return out
        # 目标通道可能维数超限（如整幅图像），抽样读取
        with dlis.load(str(path)) as files2:
            for logical in files2:
                for ch in logical.channels:
                    nm = str(ch.name).upper()
                    if nm in want and nm not in out:
                        try:
                            out[str(ch.name)] = np.asarray(ch.curves())
                        except Exception as exc:
                            logger.warning('通道 %s 抽样读取失败：%s', ch.name, exc)
    return out


def _channel_values_las(path, target_names):
    import lasio
    las = lasio.read(str(path))
    out = {}
    for c in las.curves:
        if str(c.mnemonic) in target_names:
            out[str(c.mnemonic)] = np.asarray(c.data)
    return out


def qc_file(path, meta, det, qc_data=None):
    """关键通道覆盖率/死值/单位/深度检查，返回 QC 报告 dict。"""
    items = []
    names = [c['name'] for c in meta['channels']]
    depth_names = [n for n in names if _DEPTH_RE.match(n)]
    key = [n for n in (det.get('matched_channels') or [])][:8] if det else []
    primary = key[:1] if key else []

    values = {}
    try:
        if meta['kind'] == 'dlis':
            values = _channel_values_dlis(path, depth_names[:2] + primary + key[:3])
        else:
            values = _channel_values_las(path, depth_names[:2] + primary + key[:3])
    except Exception as exc:
        logger.warning('QC 取值失败，仅输出元数据级质检：%s（%s）', path, exc)
        items.append({'item': '数据读取', 'channel': '-', 'unit': '-',
                      'points': None, 'coverage': None, 'dead_ratio': None,
                      'note': '取数失败：%s' % exc})
        grade = 'WARN'

    grade = 'PASS'
    # 深度检查
    for dn in depth_names[:2]:
        if dn not in values:
            continue
        dep = np.ravel(values[dn]).astype(float)
        unit = next((c['units'] for c in meta['channels'] if c['name'] == dn), '')
        items.append({'item': '深度 %s' % dn, 'channel': dn, 'unit': unit,
                      'points': int(dep.size),
                      'range_m': _range_m(dep, unit),
                      'coverage': 1.0,
                      'dead_ratio': float(_dead_mask(dep).mean()),
                      'note': '步长中位 %.3f m，%s' % (
                          float(np.median(np.abs(np.diff(dep))) * 0.1 * 0.0254
                                if '0.1' in unit.upper() else
                                (np.median(np.abs(np.diff(dep))) * 0.3048
                                 if 'FT' in unit.upper() else
                                 np.median(np.abs(np.diff(dep)))) * (0.0254 if 'IN' in unit.upper() else 1.0)),
                          '单调递增' if np.all(np.diff(dep) >= 0) else '非单调（注意拼接/回放）')})
    # 关键通道覆盖率
    def _dim_total(cn):
        for c in meta['channels']:
            if c['name'] == cn:
                d = c.get('dim') or [1]
                try:
                    return int(np.prod(d))
                except Exception:
                    return 1
        return 1
    for cn in key[:6]:
        if cn not in values:
            note = '维数过大未整读（覆盖率由处理模块统计）' \
                if _dim_total(cn) > 256 else '未纳入基础QC抽样（处理模块读取）'
            items.append({'item': '关键通道 %s' % cn, 'channel': cn,
                          'unit': next((c['units'] for c in meta['channels']
                                        if c['name'] == cn), ''),
                          'points': None, 'coverage': None,
                          'dead_ratio': None,
                          'note': note})
            # R174c: 基础QC只抽读 key[:3]，D/E/F 等未抽读≠缺失，
            # 不得据此把实际可处理的 NGI 数据误判为 WARN。
            continue
        arr = np.asarray(values[cn], dtype=float)
        flat = np.ravel(arr)
        cov = float((~_dead_mask(flat)).mean())
        dead = float(_dead_mask(flat).mean())
        unit = next((c['units'] for c in meta['channels'] if c['name'] == cn), '')
        note = []
        if cov < 0.3:
            note.append('覆盖率过低')
            grade = 'FAIL'
        elif cov < 0.7:
            note.append('覆盖率偏低')
            grade = 'WARN'
        if dead > 0.2:
            note.append('死值占比 %.0f%%' % (dead * 100))
            grade = 'WARN' if grade == 'PASS' else grade
        items.append({'item': '关键通道 %s' % cn, 'channel': cn, 'unit': unit,
                      'points': int(flat.size), 'coverage': cov,
                      'dead_ratio': dead, 'note': '；'.join(note) or '正常'})
    # 单位提示
    for cn in primary:
        unit = next((c['units'] for c in meta['channels'] if c['name'] == cn), '')
        if unit and any(u in unit.upper() for u in ('%', 'PU')):
            items.append({'item': '单位提示 %s' % cn, 'channel': cn,
                          'unit': unit, 'points': None, 'coverage': None,
                          'dead_ratio': None,
                          'note': '百分数单位，处理前将归一为 V/V'})
    # R171 专项 QC：速度/方位/加速度/磁通/声波频率/图像噪声增益
    if meta['kind'] == 'dlis' and (det or {}).get('family'):
        try:
            aux_items, aux_grade = _qc_aux_dlis(path, det['family'],
                                                qc_data=qc_data)
            items.extend(aux_items)
            if aux_grade == 'WARN' and grade == 'PASS':
                grade = 'WARN'
        except Exception as exc:
            logger.warning('专项 QC 失败（不影响基础质检）：%s（%s）', path, exc)
            items.append({'item': '专项质检', 'channel': '-', 'unit': '-',
                          'points': None, 'coverage': None, 'dead_ratio': None,
                          'note': '执行失败：%s' % exc})
    return {'file': str(path), 'kind': meta['kind'], 'well': meta['well'],
            'family': (det or {}).get('family'), 'instrument': (det or {}).get('instrument'),
            'grade': grade, 'items': items,
            'n_channels': len(meta['channels']), 'tools': meta['tools']}


# R171: 专项 QC —— 测井速度 / 方位变化 / 加速度(粘滑) / 磁通(磁干扰) /
# 声波频率与采样密度 / 图像噪声与增益。候选通道按仪器实测清单收录。
_AUX_CANDIDATES = {
    'speed':   ('CVEL', 'TOOL_VELOCITY_S', 'CLSP', 'CSPD'),
    # R174: NGI/OMRI 实测通道——AX/AY/AZ 加速度、FX/FY/FZ 磁通；
    # 校正版 FCAX/FCOUAX、OUFX 优先（仪器已完成校正）。
    'acc':     ('FCAX', 'FCAY', 'FCAZ', 'FCOUAX', 'FCOUAY', 'FCOUAZ',
                'ACCX', 'ACCY', 'ACCZ', 'ACCQ', 'ZACC', 'TOOL_ACCELERATION_S',
                'AX', 'AY', 'AZ'),
    'mag':     ('OUFX', 'OUFY', 'OUFZ', 'RCFX', 'RCFY', 'RCFZ',
                'MAGX', 'MAGY', 'MAGZ', 'MAGQ', 'FX', 'FY', 'FZ'),
    'azimuth': ('HAZI', 'HAZIM', 'RB', 'DEVIM', 'DEVI'),
    'tension': ('TENS',),
    'time':    ('TIME', 'TIM', 'DATIME'),
    'sonic_tt': ('DTCTIME', 'DTRSTIME', 'DTXXTIME', 'DTYYTIME', 'DTSTTIME'),
}
# 成套三轴通道优先级：必须选同一套，禁止把多套分量平方和混在一起
_ACC_TRIPLETS = (('FCAX', 'FCAY', 'FCAZ'), ('FCOUAX', 'FCOUAY', 'FCOUAZ'),
                 ('ACCX', 'ACCY', 'ACCZ'), ('AX', 'AY', 'AZ'))
_MAG_TRIPLETS = (('OUFX', 'OUFY', 'OUFZ'), ('RCFX', 'RCFY', 'RCFZ'),
                 ('MAGX', 'MAGY', 'MAGZ'), ('FX', 'FY', 'FZ'))


def _aux_triplet(got, triplets):
    """从已读通道中选第一套完整三轴（返回通道名列表及转换到 SI 的系数）。"""
    for trip in triplets:
        if all(n in got for n in trip):
            units = [str(got[n][1]).upper() for n in trip]
            if all(n.startswith(('FC', 'OU', 'RC')) for n in trip):
                kind = 'mag'
            else:
                kind = 'mag' if trip[0].startswith(('MAG', 'FX')) else 'acc'
            if kind == 'mag':
                facs = [100000.0 if ('OE' in u or 'G' == u.strip()) else 1.0 for u in units]  # 1 Oe≈1 G=1e5 nT
            else:
                facs = [9.80665 if u in ('G', 'G0', 'G-FORCE') else 1.0 for u in units]
            return list(trip), facs
    return None, None
_SPEED_TO_MMIN = {'FT/H': 0.3048 / 60.0, 'M/S': 60.0, 'M/MIN': 1.0,
                  'FT/MIN': 0.3048, 'M/MIN': 1.0, 'FTH': 0.3048 / 60.0}
# 速度上限（m/min）：成像类对速度敏感（方位采样/图像质量），其余放宽
_SPEED_LIMIT_MMIN = {'ACOUSTIC': 10.0, 'IMAGING': 10.0, 'NMR': 20.0, 'SONIC': 40.0}
_MAG_RANGE_NT = (20000.0, 70000.0)   # 地磁总场合理范围


def _clean_aux(arr):
    a = np.ravel(np.asarray(arr, dtype=float))
    a = a[~_dead_mask(a)]
    a = a[np.isfinite(a)]
    # 残余哨兵值（如 -99999 等）一并剔除
    return a[a > -9000.0]


def _wrap180(d):
    return (np.asarray(d, dtype=float) + 180.0) % 360.0 - 180.0


def _az_clean(a):
    """方位值清洗：剔哨兵后限制在 [-10, 370]°。"""
    a = _clean_aux(a)
    return a[(a >= -10.0) & (a <= 370.0)]


def _qc_image_texture(arr2d, name):
    """图像块质量：噪声比（高频差分/信号）、增益动态范围、饱和与死道占比。"""
    a = np.asarray(arr2d, dtype=float)
    if a.ndim < 2 or a.shape[0] < 8 or a.shape[1] < 8:
        return None
    flat = a.ravel()
    flat = flat[~_dead_mask(flat)]
    if flat.size < 256:
        return None
    vmin, vmax = float(np.percentile(flat, 1)), float(np.percentile(flat, 99))
    span = vmax - vmin
    if span <= 0:
        return {'item': '图像质量 %s' % name, 'channel': name, 'unit': '-',
                'points': int(flat.size), 'coverage': None, 'dead_ratio': None,
                'note': '动态范围为 0（恒定值，图像无效）'}
    # 高频噪声：相邻行差分中位绝对值 / 信号幅度（去低频后的纹理水平）
    rowdiff = np.abs(np.diff(a[:min(len(a), 512)], axis=0))
    rowdiff = rowdiff[~_dead_mask(rowdiff)]
    noise_ratio = float(np.median(rowdiff) / span)
    sat_lo = float((flat <= vmin + 0.01 * span).mean())
    sat_hi = float((flat >= vmax - 0.01 * span).mean())
    # 死列（全缺测的方位道）
    dead_cols = float(np.mean(np.all(_dead_mask(a), axis=0)))
    note = []
    if noise_ratio > 0.25:
        note.append('行间高频噪声比 %.2f 偏大（建议检查增益/滤波）' % noise_ratio)
    elif noise_ratio > 0.12:
        note.append('噪声比 %.2f 中等' % noise_ratio)
    else:
        note.append('噪声比 %.2f 良好' % noise_ratio)
    if sat_hi > 0.10 or sat_lo > 0.10:
        note.append('饱和占比 高%.0f%%/低%.0f%%（增益设置不当或存在死值）'
                    % (sat_hi * 100, sat_lo * 100))
    if dead_cols > 0.05:
        note.append('死道占比 %.0f%%' % (dead_cols * 100))
    return {'item': '图像质量 %s' % name, 'channel': name, 'unit': '-',
            'points': int(flat.size), 'coverage': None,
            'dead_ratio': dead_cols, 'note': '；'.join(note)}


_IMAGE_NAME_PAT = re.compile(r'(AMP|AWBK|AWCN|ZBAM|IMG|OMIT|TTBK|RADI|FMI|UBI)', re.I)
_IMAGE_NAME_TIER0 = re.compile(r'(UBI_AMP|AWBK|ZBAM|^AMP$|OMIT|^IMG|FMI)', re.I)


def _qc_aux_dlis(path, family, qc_data=None):
    """专项 QC：在 dlisio with 块内读取辅助通道并逐项检查。

    qc_data（可选 dict）：传出加速度/磁通水平分量矢量 (x, y)，供圆形 QC 图。
    """
    from dlisio import dlis
    items = []
    grade = 'PASS'

    def _warn(msg):
        nonlocal grade
        grade = 'WARN'
        return msg

    want = []
    for group, cands in _AUX_CANDIDATES.items():
        if group == 'sonic_tt' and family != 'SONIC':
            continue
        want.extend(cands)
    got = {}          # name -> (values, unit)
    img_cands = []    # (tier, -dim, name, channel) 跨帧收集，最后统一选最优
    with dlis.load(str(path)) as files:
        for lf in files:
            for fr in lf.frames:
                chs = {c.name: c for c in fr.channels}
                # 辅助标量通道
                for w in want:
                    if w in got:
                        continue
                    c = chs.get(w)
                    if c is None or (c.dimension and len(c.dimension) > 1):
                        continue
                    try:
                        got[w] = (c.curves(), str(c.units or ''))
                    except Exception:
                        pass
                # 图像候选收集（延后读值，仍在 with 块内读）
                for c in fr.channels:
                    if c.dimension and len(c.dimension) == 1 \
                            and c.dimension[0] >= 16:
                        n0 = c.name
                        tier = 0 if _IMAGE_NAME_TIER0.search(n0) else (
                            1 if _IMAGE_NAME_PAT.search(n0) else 2)
                        img_cands.append((tier, -c.dimension[0], n0, c))
        img_cands.sort(key=lambda t: (t[0], t[1]))
        image_chs = []
        tried = set()
        for _, _, nm, c in img_cands:
            if nm in tried:
                continue
            tried.add(nm)
            if len(tried) > 6:
                break
            try:
                cu = c.curves()
                dim0 = c.dimension[0]
                if cu.ndim == 2:
                    rows = cu
                elif dim0 and len(cu) % dim0 == 0:
                    rows = np.reshape(cu, (-1, dim0))
                else:
                    rows = np.reshape(cu, (len(cu), -1))
                if len(rows) >= 32:
                    image_chs.append((nm, rows[:512]))
                    break
            except Exception:
                pass

    # ---- 测井速度 ----
    spd = unit = None
    for cand in _AUX_CANDIDATES['speed']:
        if cand in got:
            spd, unit = got[cand]
            break
    if spd is not None:
        a = _clean_aux(spd)
        conv = _SPEED_TO_MMIN.get(str(unit).upper(), 0.3048 / 60.0)
        vm = np.abs(a) * conv
        med = float(np.median(vm)) if vm.size else 0.0
        limit = _SPEED_LIMIT_MMIN.get(family, 40.0)
        note = ['中位 %.1f m/min，最大 %.1f' % (med, float(vm.max()) if vm.size else 0)]
        if med > limit:
            note.append(_warn('超 %s 类上限 %.0f m/min，方位采样/图像将降质' % (family, limit)))
        if vm.size and med > 0 and float(np.percentile(vm, 95)) / max(med, 1e-6) > 2.5:
            note.append(_warn('速度波动大（P95/中位 %.1f），疑似粘滑' %
                              (float(np.percentile(vm, 95)) / max(med, 1e-6))))
        items.append({'item': '测井速度', 'channel': cand, 'unit': '%s→m/min' % unit,
                      'points': int(a.size), 'coverage': None,
                      'dead_ratio': None, 'note': '；'.join(note)})
    else:
        items.append({'item': '测井速度', 'channel': '-', 'unit': '-',
                      'points': None, 'coverage': None, 'dead_ratio': None,
                      'note': '无速度通道（CVEL 等），速度需由深度-时间或加速度核查'})

    # ---- 加速度（粘滑/震动）----
    acc, acc_fac = _aux_triplet(got, _ACC_TRIPLETS)
    if acc:
        vals = [_clean_aux(got[n][0]) * f for n, f in zip(acc, acc_fac)]
        npts = min(len(v) for v in vals)
        norm = np.sqrt(sum(v[:npts] ** 2 for v in vals))
        if norm.size > 10:
            grav = float(np.median(norm))
            jerk = np.abs(np.diff(norm))   # 颠簸/粘滑：合加速度的抖动
            p95j = float(np.percentile(jerk, 95))
            note = ['合加速度基线 %.1f m/s²（含重力），抖动 P95 %.2f m/s²' % (grav, p95j)]
            if grav < 0.5:
                note.append('基线近零，加速度通道可能缺测/恒零')
            if p95j > 3.0:
                note.append(_warn('颠簸/粘滑风险（抖动 P95>3 m/s²），深度-速度-方位联动失真'))
            items.append({'item': '加速度(粘滑/震动)', 'channel': '+'.join(acc[:3]),
                          'unit': 'm/s²', 'points': int(npts), 'coverage': None,
                          'dead_ratio': None, 'note': '；'.join(note)})
        else:
            items.append({'item': '加速度(粘滑/震动)', 'channel': '+'.join(acc[:3]),
                          'unit': 'm/s²', 'points': int(npts), 'coverage': None,
                          'dead_ratio': None, 'note': '有效点不足，不可评估'})
    else:
        items.append({'item': '加速度(粘滑/震动)', 'channel': '-', 'unit': '-',
                      'points': None, 'coverage': None, 'dead_ratio': None,
                      'note': '无加速度通道，粘滑不可评估'})

    # ---- 磁通（磁干扰/定向可靠性）----
    mag, mag_fac = _aux_triplet(got, _MAG_TRIPLETS)
    if mag:
        vals = [_clean_aux(got[n][0]) * f for n, f in zip(mag, mag_fac)]
        npts = min(len(v) for v in vals)
        b = np.sqrt(sum(v[:npts] ** 2 for v in vals))
        b_all = b[b > 0] if b.size else b
        b = b[b > 5000.0]          # <5000 nT 视为无效（掉电/未初始化）
        drop_pct = (1.0 - b.size / b_all.size) * 100.0 if b_all.size else 0.0
        med = float(np.median(b)) if b.size else 0.0
        lo, hi = _MAG_RANGE_NT
        # 稳健波动：截尾后 std/中位，避免孤立尖峰抬高 CV
        bb = b[(b >= np.percentile(b, 1)) & (b <= np.percentile(b, 99))] \
            if b.size else b
        cv = float(np.std(bb) / med) if med > 0 and bb.size else 0.0
        note = ['地磁总场中位 %.0f nT，波动 CV=%.2f' % (med, cv)]
        if drop_pct > 1.0:
            note.append('%.0f%% 点总场<5000nT 视为无效' % drop_pct)
        if not (lo <= med <= hi):
            note.append(_warn('超出地磁范围 %.0f-%.0f nT，磁干扰或未校准，方位不可靠' % (lo, hi)))
        if cv > 0.10:
            note.append(_warn('总场波动大（截尾 CV），局部磁异常，方位逐点可靠性下降'))
        items.append({'item': '磁通(定向可靠)', 'channel': '+'.join(mag), 'unit': 'nT',
                      'points': int(npts), 'coverage': None,
                      'dead_ratio': None, 'note': '；'.join(note)})
    else:
        items.append({'item': '磁通(定向可靠)', 'channel': '-',
                      'unit': 'nT', 'points': None, 'coverage': None,
                      'dead_ratio': None,
                      'note': '无三轴磁通通道，方位质量依赖 RB/HAZI 一致性'})

    # ---- 方位变化 ----
    az_done = False
    for n in ['HAZIM', 'HAZI', 'RB']:   # DEVI/DEVIM 是井斜角，不参与方位变化评估
        if n not in got:
            continue
        a = _az_clean(got[n][0])
        if a.size < 10:
            continue
        jumps = _wrap180(np.diff(a))
        jump_ratio = float((np.abs(jumps) > 90.0).mean())
        span = float(np.percentile(a, 95) - np.percentile(a, 5))
        note = ['%s：覆盖 %.0f-%.0f°，P5-P95 跨 %.0f°' % (
            n, np.percentile(a, 1), np.percentile(a, 99), span)]
        if span < 5.0:
            note.append(_warn('方位几乎无变化（跨 %.1f°），定向定位可能失效' % span))
        if jump_ratio > 0.05:
            note.append(_warn('跳变占比 %.0f%%（>90°/点），存在回绕或干扰' % (jump_ratio * 100)))
        items.append({'item': '方位变化', 'channel': n, 'unit': 'deg',
                      'points': int(a.size), 'coverage': None,
                      'dead_ratio': None, 'note': '；'.join(note)})
        az_done = True
        break
    if not az_done:
        items.append({'item': '方位变化', 'channel': '-', 'unit': '-',
                      'points': None, 'coverage': None, 'dead_ratio': None,
                      'note': '无方位通道或有效点不足，成像/各向异性成果无法定向'})

    # ---- 张力（卡片/遇阻）----
    if 'TENS' in got:
        a = _clean_aux(got['TENS'][0])
        if a.size:
            note = ['张力 %.0f-%.0f %s' % (a.min(), a.max(), got['TENS'][1])]
            if float(np.percentile(a, 1)) <= 0:
                note.append(_warn('存在零/负张力段，疑似遇阻或数据异常'))
            items.append({'item': '电缆张力', 'channel': 'TENS',
                          'unit': got['TENS'][1], 'points': int(a.size),
                          'coverage': None, 'dead_ratio': None,
                          'note': '；'.join(note)})

    # ---- 声波频率/传播时间（SONIC 专项）----
    if family == 'SONIC':
        tt = [n for n, (v, u) in got.items()
              if 'US' in u.upper() and 'TIME' in n.upper()]
        if tt:
            a = _clean_aux(got[tt[0]][0])
            note = []
            if a.size:
                med = float(np.median(a))
                note.append('%s 中位 %.1f us（总传播时间或首波到达）' % (tt[0], med))
                if not (30.0 <= med <= 2000.0):
                    note.append(_warn('超出 30-2000us 物理范围，需人工确认通道含义'))
            items.append({'item': '声波传播时差合理性', 'channel': tt[0],
                          'unit': 'us', 'points': int(a.size), 'coverage': None,
                          'dead_ratio': None, 'note': '；'.join(note) or '缺测'})
        else:
            items.append({'item': '声波传播时差合理性', 'channel': '-',
                          'unit': 'us', 'points': None, 'coverage': None,
                          'dead_ratio': None, 'note': '无传播时间通道（处理后成果，频率原属采集端参数）'})

    # ---- 图像噪声/增益（成像与声成像专项）----
    if family in ('ACOUSTIC', 'IMAGING'):
        if image_chs:
            r = _qc_image_texture(image_chs[0][1], image_chs[0][0])
            if r:
                if '图像无效' in r['note'] or '饱和' in r['note'] or '偏大' in r['note']:
                    grade = 'WARN' if grade == 'PASS' else grade
                items.append(r)
            else:
                items.append({'item': '图像质量', 'channel': image_chs[0][0],
                              'unit': '-', 'points': None, 'coverage': None,
                              'dead_ratio': None,
                              'note': '抽样块不足（行/列<8），无法评估噪声与增益'})
        else:
            items.append({'item': '图像质量', 'channel': '-', 'unit': '-',
                          'points': None, 'coverage': None, 'dead_ratio': None,
                          'note': '未找到高维图像通道'})
    # R171d: 传出加速度/磁通水平分量矢量（圆形 QC 图数据源）
    if isinstance(qc_data, dict):
        def _hpair(trip, facs):
            if not trip:
                return None
            a = _clean_aux(got[trip[0]][0]) * facs[0]
            b = _clean_aux(got[trip[1]][0]) * facs[1]
            n = min(a.size, b.size)
            return (a[:n], b[:n]) if n >= 10 else None
        for k, v in (('acc_h', _hpair(acc, acc_fac)),
                     ('mag_h', _hpair(mag, mag_fac))):
            if v is not None:
                qc_data[k] = v
    return items, grade


def _range_m(dep, unit):
    u = str(unit or '').upper()
    f = 1.0
    if 'FT' in u:
        f = 0.3048
    elif '0.1' in u and 'IN' in u:
        f = 0.1 * 0.0254
    elif 'IN' in u:
        f = 0.0254
    return [round(float(np.nanmin(dep)) * f, 2), round(float(np.nanmax(dep)) * f, 2)]


def write_qc_report(qc, out_dir):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = Path(qc['file']).stem
    lines = [
        '# 质检报告：%s' % stem,
        '',
        '- 文件：%s' % qc['file'],
        '- 格式：%s　井名：%s' % (qc['kind'], qc['well'] or '(未记录)'),
        '- 识别：**%s / %s**（通道 %d 条，仪器串 %s）' % (
            qc['family'] or '未识别', qc['instrument'] or '-',
            qc['n_channels'], '、'.join(qc['tools']) or '-'),
        '- 质检结论：**%s**' % qc['grade'],
        '',
        '| 项目 | 通道 | 单位 | 点数 | 覆盖率 | 死值比 | 备注 |',
        '|---|---|---|---|---|---|---|',
    ]
    for it in qc['items']:
        lines.append('| %s | %s | %s | %s | %s | %s | %s |' % (
            it['item'], it['channel'], it['unit'],
            it['points'] if it['points'] is not None else '-',
            ('%.1f%%' % (it['coverage'] * 100)) if it['coverage'] is not None else '-',
            ('%.1f%%' % (it['dead_ratio'] * 100)) if it['dead_ratio'] is not None else '-',
            it['note']))
    (out_dir / ('%s_qc.md' % stem)).write_text('\n'.join(lines), encoding='utf-8')
    json_path = out_dir / ('%s_qc.json' % stem)
    json_path.write_text(json.dumps(qc, ensure_ascii=False, indent=2,
                                    default=str), encoding='utf-8')
    return str(json_path)


# --------------------------------------------------------------------------
# 各族处理引擎
# --------------------------------------------------------------------------
def _merge_params(base, override):
    cfg = dict(base)
    for k, v in (override or {}).items():
        if v is not None:
            cfg[k] = v
    return cfg


def run_nmr(path, out_root, params):
    from NMR20260318 import NMRProcessor
    inst_dir = Path(out_root) / 'nmr' / Path(path).stem
    cfg = _merge_params(_DEFAULT_PARAMS['nmr'], params.get('nmr'))
    if cfg.get('sdr_coefficient') in (None, 'auto'):
        cfg.pop('sdr_coefficient', None)   # 不显式传入，允许 KSDR 自动标定
    cfg['output_dir'] = str(inst_dir)
    # NMR 的成果 CSV 固定写 CWD/output/nmr，故临时切换 CWD 到输出根
    old_cwd = os.getcwd()
    os.chdir(str(out_root))
    try:
        res = NMRProcessor(cfg).run_workflow(str(path))
    finally:
        os.chdir(old_cwd)
    if not res:
        raise RuntimeError('NMR 工作流返回空结果')
    rep = res.get('report')
    rep_data = {}
    if rep and Path(rep).exists():
        rep_data = json.loads(Path(rep).read_text(encoding='utf-8'))
    # R182: 全井 T2 谱图排首位——核磁成果第一张就是独立、来源清楚的 T2 谱；
    # 其后依次 techlog 长图、其它解释图版。避免只看到一张 techlog 而误以为"没有谱图"。
    _chart_rank = lambda p: (
        0 if 't2_spectrum_log' in p.lower() else
        1 if 't2_spectra_depth' in p.lower() else
        2 if 'techlog' in p.lower() else 3, p)
    charts = sorted((str(p) for p in inst_dir.glob('*.png')), key=_chart_rank)
    summary = {
        'well': res['well_name'], 'rows': int(len(res['depth'])),
        't2_bins': int(len(res['t2_centers'])),
        't2_cutoff_ms': res['t2_cutoff_ms'],
        'sdr_coefficient': res['sdr_coefficient'],
        'sdr_calibrated_by_ksdr': res['sdr_coefficient_calibrated_by_ksdr'],
        'results_csv': rep_data.get('csv'),
        'bins_trusted': rep_data.get('t2_centers_source'),
        'report_json': str(rep) if rep else None,
        'charts': charts, 'images': charts,
        'las': rep_data.get('las'), 'report': rep_data.get('report_md'),
        'out_dir': str(inst_dir),
    }
    return summary


def run_acoustic(path, out_root, params):
    from acoustic_imaging import AcousticImagingProcessor
    inst_dir = Path(out_root) / 'acoustic' / Path(path).stem
    cfg = _merge_params(AcousticImagingProcessor()._get_default_config(),
                        _DEFAULT_PARAMS['acoustic'])
    cfg = _merge_params(cfg, params.get('acoustic'))
    cfg['output_dir'] = str(inst_dir)
    res = AcousticImagingProcessor(cfg).run_workflow(str(path))
    if not res:
        raise RuntimeError('声成像工作流返回空结果（详见日志）')
    # R181: 声成像成果图清单/报告/LAS 一并上送，顶层交付与电成像/核磁同口径；
    # 新图（Techlog 单张长图）由 acoustic_imaging 追加进 res['images']。
    return {'well': res['well'], 'rows': res['rows'],
            'dips': int(np.isfinite(np.asarray(res['dip'])).sum()),
            'breakouts': int(np.asarray(res['breakout_flag']).sum()),
            'caliper_source': res['caliper_source'], 'csv': res['csv'],
            'image': res['image'], 'out_dir': str(inst_dir),
            'images': res.get('images', []), 'report': res.get('report'),
            'las': res.get('las')}


def run_imaging(path, out_root, params, det=None):
    from microresistivity_imaging import MicroresistivityImagingProcessor
    inst_dir = Path(out_root) / 'imaging' / Path(path).stem
    cfg = _merge_params(MicroresistivityImagingProcessor()._get_default_config(),
                        _DEFAULT_PARAMS['imaging'])
    cfg = _merge_params(cfg, params.get('imaging'))
    if det and 'OMRI' in str(det.get('instrument', '')):
        cfg['num_pads'] = 6     # R170b: OMRI 6 极板×6 方位
        cfg['pad_gap'] = 0
    cfg['output_dir'] = str(inst_dir)
    res = MicroresistivityImagingProcessor(cfg).run_workflow(str(path))
    if not res:
        raise RuntimeError('电成像工作流返回空结果（详见日志）')
    out = {'well': res.get('well', Path(path).stem),
           'out_dir': str(inst_dir)}
    # R174: 只传可序列化标量/路径；禁止把 image 原始二维数组塞进 JSON
    for k in ('csv', 'image_path', 'rows', 'breakouts', 'las', 'las_curves',
              'summary_csv', 'report', 'azimuth_source'):
        if k in res and not isinstance(res[k], (dict, list, np.ndarray)):
            out[k] = res[k]
    res_csv = inst_dir / 'microresistivity_results.csv'
    if res_csv.exists():
        rdf = pd.read_csv(res_csv)
        out['results_csv'] = str(res_csv)
        out['rows'] = out.get('rows', int(len(rdf)))
        out['mean_porosity'] = round(float(rdf['Porosity'].mean()), 4) \
            if 'Porosity' in rdf.columns else None
        out['dips'] = int(rdf['dip_quality'].notna().sum()) \
            if 'dip_quality' in rdf.columns else None
        out['breakouts'] = int(rdf['breakout_flag'].sum()) \
            if 'breakout_flag' in rdf.columns else None
        out['fractures'] = int(rdf['Fracture_Count'].sum()) \
            if 'Fracture_Count' in rdf.columns else None
    viz = inst_dir / 'visualization'
    if viz.exists():
        # R174: 提交顺序——静态→动态→产状/组合→孔隙度→孔缝→样本切片。
        # 禁止 sorted() 字母序（会把 advanced 排到第一张，用户看不到静/动图）。
        priority = ['fmi_techlog_image.png', 'fmi_static_image.png', 'fmi_dynamic_image.png',
                    'fmi_fracture_marked.png', 'fmi_advanced_image.png', 'FMI_tadpole.png',
                    'porosity_depth.png', 'pore_fracture_count.png']
        rank = {n: i for i, n in enumerate(priority)}
        pics = list(viz.glob('*.png')) + list(inst_dir.glob('*_tadpole.png'))
        pics.sort(key=lambda x: (rank.get(x.name, 100), x.name))
        out['images'] = [str(x) for x in pics]
        out['deliverable_order'] = priority + ['sample_*.png（代表深度原图/孔缝识别）']
    return out


_SONIC_UNIT_TO_USFT = {'US/M': 0.3048, 'US/FT': 1.0, 'US/F': 1.0,
                       'USPF': 1.0, 'USPM': 0.3048, 'USFT': 1.0,
                       'S/M': 0.3048, 'S/FT': 1.0, 'S/F': 1.0,
                       'MS/M': 304.8, 'MS/FT': 1000.0}


def run_sonic(path, out_root, params, meta=None):
    """声波完整处理链（R172）：SonicProcessor 独立复算 VPVS/泊松比/动态弹性模量/
    声波孔隙度/横波各向异性，产出 成果CSV+LAS+成果图+交会图+处理报告；
    完整链失败时回退 _run_sonic_basic 简单出图。"""
    cfg = _merge_params(_DEFAULT_PARAMS['sonic'], params.get('sonic'))
    from sonic_processing import SonicProcessor
    sp_cfg = {k: cfg[k] for k in ('dt_min_usft', 'dt_max_usft') if k in cfg}
    sp_cfg['output_dir'] = str(Path(out_root) / 'sonic' / Path(path).stem)
    try:
        sp = SonicProcessor(sp_cfg)
        res = sp.run_workflow(path)
        res['fallback'] = False
        return res
    except Exception as exc:
        logger.warning('声波完整处理链失败，回退简单出图：%s', exc)
        res = _run_sonic_basic(path, out_root, params, meta)
        if res is not None:
            res['fallback'] = True
        return res


def _run_sonic_basic(path, out_root, params, meta=None):
    """常规声波（回退口径）：读取纵横波时差 + 各向异性通道，QC 后由 logvis 出图。"""
    cfg = _merge_params(_DEFAULT_PARAMS['sonic'], params.get('sonic'))
    meta = meta or scan_metadata(path)
    det = detect_instrument(meta)
    names = [c['name'] for c in meta['channels']]
    units = {c['name']: c['units'] for c in meta['channels']}
    slowness = [n for n in names if re.match(r'^DT[CS1-9T]', n, re.I)
                and n.upper() not in ('DTS_OFFSET',)]
    # 单位为时差的通道优先出图（如 DTC/DTS uspf），时间类通道靠后
    def _is_slow_unit(n):
        return 'US' in str(units.get(n, '')).upper() or 'S/' in str(units.get(n, '')).upper()
    slowness = sorted(slowness, key=lambda n: (not _is_slow_unit(n), n))
    aniso = [n for n in names if re.match(r'^PSA[NZ]', n, re.I)]
    depth_name = next((n for n in names if _DEPTH_RE.match(n)), None)
    if meta['kind'] == 'dlis':
        values = _channel_values_dlis(path, [depth_name] + slowness[:8] + aniso[:2])
    else:
        values = _channel_values_las(path, [depth_name] + slowness[:8] + aniso[:2])
    if depth_name not in values or not slowness:
        raise RuntimeError('声波通道缺失：depth=%s slowness=%s' % (depth_name, slowness[:5]))
    dep = np.ravel(values[depth_name]).astype(float)
    unit_dep = units.get(depth_name, '')
    f = 1.0
    if 'FT' in unit_dep.upper():
        f = 0.3048
    elif '0.1' in unit_dep.upper():
        f = 0.1 * 0.0254
    elif 'IN' in unit_dep.upper():
        f = 0.0254
    depth_m = dep * f

    curves = {}
    warns = []
    for n in slowness[:cfg['max_curves']]:
        if n not in values:
            continue
        arr = np.ravel(values[n]).astype(float)
        u = str(units.get(n, '')).upper()
        factor = _SONIC_UNIT_TO_USFT.get(u, 1.0)
        v = arr * factor
        v[_dead_mask(arr)] = np.nan
        cov = float(np.isfinite(v).mean())
        out_of_range = float(np.mean((v < cfg['dt_min_usft']) | (v > cfg['dt_max_usft']))
                             if np.any(np.isfinite(v)) else 1.0)
        note = '单位 %s -> us/ft' % (u or '(缺)')
        if cov < 0.5 or out_of_range > 0.3:
            warns.append('%s 覆盖 %.0f%% 越界 %.0f%%' % (n, cov * 100, out_of_range * 100))
        curves[n] = {'values': v, 'coverage': cov,
                     'out_of_range': out_of_range, 'unit': u, 'note': note}

    inst_dir = Path(out_root) / 'sonic' / Path(path).stem
    inst_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({'MD_m': depth_m,
                  **{n: c['values'] for n, c in curves.items()}
                  }).to_csv(inst_dir / 'sonic_slowness.csv',
                            index=False, encoding='utf-8-sig')

    import logvis
    img = logvis.visualize_sonic_slowness(
        depth_m, {n: c['values'] for n, c in curves.items()},
        well_name=meta['well'] or Path(path).stem,
        output_dir=str(inst_dir))
    az = None
    for n in aniso[:1]:
        if n in values:
            az = np.ravel(values[n]).astype(float)
    if az is not None:
        try:
            img2 = logvis.visualize_sonic_slowness(
                depth_m, {}, well_name=meta['well'] or Path(path).stem,
                output_dir=str(inst_dir), azimuth=az, azimuth_label=n)
        except Exception as exc:
            logger.warning('声波各向异性方位图失败：%s', exc)
            img2 = None
        if img2:
            img = img if isinstance(img, list) else [img]
            img.append(img2)
    grade = 'WARN' if warns else 'PASS'
    return {'well': meta['well'] or Path(path).stem,
            'depth_range_m': [round(float(np.nanmin(depth_m)), 1),
                              round(float(np.nanmax(depth_m)), 1)],
            'curves': {n: {k2: c[k2] for k2 in ('coverage', 'unit', 'note')}
                       for n, c in curves.items()},
            'warnings': warns, 'grade': grade,
            'images': img if isinstance(img, list) else ([img] if img else []),
            'csv': str(inst_dir / 'sonic_slowness.csv'),
            'out_dir': str(inst_dir)}


# --------------------------------------------------------------------------
# 单文件流水线
# --------------------------------------------------------------------------
def process_one(path, out_root, params=None, qc_only=False,
                only_families=None):
    params = params or {}
    p = Path(path)
    try:
        meta = scan_metadata(p)
    except Exception as exc:
        logger.exception('元数据扫描失败：%s', p)
        return {'file': str(p), 'status': 'error', 'error': '扫描失败：%s' % exc,
                'qc_grade': '-'}
    det = detect_instrument(meta)
    qc_data = {}                     # R171d: 加速度/磁通水平矢量（圆形 QC 图）
    qc = qc_file(p, meta, det, qc_data=qc_data)
    qc_json = write_qc_report(qc, Path(out_root) / 'qc')
    qc_polar_image = None
    if qc_data:
        try:
            import logvis
            qc_polar_image = logvis.visualize_qc_polar(
                acc_xy=qc_data.get('acc_h'), mag_xy=qc_data.get('mag_h'),
                well_name=meta.get('well') or Path(p).stem,
                output_dir=str(Path(out_root) / 'qc'))
        except Exception as exc:
            logger.warning('加速度/磁通圆形 QC 图生成失败：%s', exc)
    entry = {'file': str(p), 'family': (det or {}).get('family'),
             'instrument': (det or {}).get('instrument'),
             'well': meta['well'], 'qc_grade': qc['grade'],
             'qc_report': qc_json,
             'qc_polar_image': qc_polar_image}
    if det is None:
        entry['status'] = 'skip'
        entry['reason'] = '未匹配目标仪器通道'
        return entry
    if only_families and det['family'] not in only_families:
        entry['status'] = 'skip'
        entry['reason'] = '按 --instruments 过滤跳过'
        return entry
    if qc['grade'] == 'FAIL' and not qc_only:
        entry['status'] = 'skip'
        entry['reason'] = '质检 FAIL（关键通道覆盖率过低），不进入处理'
        return entry
    if qc_only:
        entry['status'] = 'qc_only'
        return entry
    try:
        family = det['family']
        if family == 'NMR':
            entry['result'] = run_nmr(p, out_root, params)
        elif family == 'ACOUSTIC':
            entry['result'] = run_acoustic(p, out_root, params)
        elif family == 'IMAGING':
            entry['result'] = run_imaging(p, out_root, params, det)
        elif family == 'SONIC':
            entry['result'] = run_sonic(p, out_root, params, meta)
        entry['status'] = 'done'
        # R174: 顶层交付入口——圆形 QC 图 + 处理成果图 + 数据/报告
        rr = entry.get('result') or {}
        entry['deliverables'] = {
            'qc_images': [qc_polar_image] if qc_polar_image else [],
            'processing_images': rr.get('images', []),
            'data': [rr[k] for k in ('csv', 'results_csv', 'las', 'summary_csv')
                     if rr.get(k)],
            'report': rr.get('report'),
        }
    except Exception as exc:
        logger.exception('处理失败：%s', p)
        entry['status'] = 'error'
        entry['error'] = str(exc)
    return entry


def write_pipeline_report(entries, out_root):
    out_root = Path(out_root)
    lines = [
        '# 智能流水线处理报告',
        '',
        '- 生成时间：%s' % datetime.now().isoformat(timespec='seconds'),
        '- 文件数：%d　完成 %d　质检即止 %d　跳过 %d　失败 %d' % (
            len(entries),
            sum(1 for e in entries if e['status'] == 'done'),
            sum(1 for e in entries if e['status'] == 'qc_only'),
            sum(1 for e in entries if e['status'] == 'skip'),
            sum(1 for e in entries if e['status'] == 'error')),
        '',
    ]
    for e in entries:
        lines.append('## %s' % Path(e['file']).name)
        lines.append('')
        lines.append('- 仪器：**%s / %s**　井：%s　质检：**%s**' % (
            e.get('family') or '-', e.get('instrument') or '-',
            e.get('well') or '-', e.get('qc_grade', '-')))
        lines.append('- 状态：%s%s' % (
            e['status'], ('（%s）' % e['reason']) if e.get('reason') else ''))
        if e.get('error'):
            lines.append('- 错误：`%s`' % e['error'])
        r = e.get('result') or {}
        for k, v in r.items():
            if isinstance(v, (str, int, float, bool)) and v is not None:
                lines.append('- %s：%s' % (k, v))
        if e.get('qc_polar_image'):
            lines.append('- 质检圆形图：`%s`' % e['qc_polar_image'])
        imgs = r.get('images') or []
        if imgs:
            lines.append('- 成果图（提交顺序）：')
            for i, img in enumerate(imgs, 1):
                lines.append('  %d. `%s`' % (i, img))
        lines.append('')
    report = out_root / 'pipeline_report.md'
    report.write_text('\n'.join(lines), encoding='utf-8')
    (out_root / 'pipeline_result.json').write_text(
        json.dumps(entries, ensure_ascii=False, indent=2, default=str),
        encoding='utf-8')
    return str(report)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def _parse_kv(text):
    m = re.match(r'^(\w+)\.([\w.]+)=(.*)$', text)
    if not m:
        raise argparse.ArgumentTypeError('--param 需要 族.键=值 形式')
    sec, key, val = m.group(1), m.group(2), m.group(3)
    try:
        val = json.loads(val)
    except Exception:
        pass
    return sec, key, val


def main(argv=None):
    ap = argparse.ArgumentParser(
        description='声波/核磁/电成像 智能加载-质检-处理-出图流水线')
    ap.add_argument('input', help='DLIS/LAS 文件或目录')
    ap.add_argument('-o', '--out', default='output/smart_pipeline',
                    help='输出根目录（默认 output/smart_pipeline）')
    ap.add_argument('--params', help='参数 JSON（{"nmr":{},"acoustic":{},"imaging":{},"sonic":{}}）')
    ap.add_argument('--param', action='append', default=[],
                    type=_parse_kv, metavar='族.键=值')
    ap.add_argument('--instruments', help='限定仪器族，逗号分隔（NMR,ACOUSTIC,IMAGING,SONIC）')
    ap.add_argument('--qc-only', action='store_true', help='只做识别+质检，不处理')
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO,
                        format='%(asctime)s %(levelname)s %(name)s %(message)s')
    params = json.loads(Path(args.params).read_text(encoding='utf-8')) if args.params else {}
    for sec, key, val in args.param:
        params.setdefault(sec, {})[key] = val
    only_families = set(args.instruments.split(',')) if args.instruments else None

    p = Path(args.input)
    files = ([p] if p.is_file()
             else sorted(list(p.glob('*.dlis')) + list(p.glob('*.las'))))
    if not files:
        raise SystemExit('未找到 .dlis/.las 输入：%s' % p)
    out_root = Path(args.out)
    out_root.mkdir(parents=True, exist_ok=True)

    entries = []
    for f in files:
        logger.info('==== %s ====', f)
        entries.append(process_one(str(f), str(out_root), params,
                                   qc_only=args.qc_only,
                                   only_families=only_families))
    report = write_pipeline_report(entries, out_root)
    logger.info('流水线报告：%s', report)
    print(report)
    return entries


if __name__ == '__main__':
    main()
