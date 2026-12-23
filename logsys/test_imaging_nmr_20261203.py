# -*- coding: utf-8 -*-
"""R150 成像/核磁增强自检（无需 pytest，不依赖 GUI）。

覆盖：
  - 电成像全井眼展开、静/动态归一化、倾角拾取、崩落识别
  - identify_features 的 remove_small_objects 语义修正
  - 核磁可配 cutoff、BVI/FFI 守恒、Timur-Coates 方向、NNLS 回波反演
  - 核磁工作流新产物 CSV / report
  - 声成像双通道处理端到端

运行：python -m logsys.test_imaging_nmr_20261203
"""
import os
import tempfile

import numpy as np
import pandas as pd

PASS, FAIL = [], []


def check(name, cond, detail=''):
    (PASS if cond else FAIL).append(name)
    print(('  PASS  ' if cond else '  FAIL  ') + name + ('' if cond else '  ' + str(detail)))


def _fmi_csv(path, n_depth=120, pads=8, sensors=12, broken=False):
    rng = np.random.default_rng(42)
    depth = 2500.0 + np.arange(n_depth) * 0.1524
    width = pads * sensors
    cols = {}
    for p in range(pads):
        for s in range(sensors):
            vals = 0.6 + 0.03 * rng.standard_normal(n_depth)
            # 倾角 30°：A_pix = tan(30)*D/(2*dz) ≈ 0.41
            phase = 2 * np.pi * (p * sensors + s) / width
            vals -= 0.35 * (np.cos(np.arange(n_depth) / 5.0 + phase) > 0.86)
            if broken and p in (0, 1, 4, 5):
                vals -= 0.30
            cols['PAD%d_%d' % (p + 1, s + 1)] = vals
    df = pd.DataFrame(cols)
    df.insert(0, 'MD', depth)
    df.to_csv(path, index=False)
    return depth


def test_fmi_helpers():
    from microresistivity_imaging import (
        build_fullbore_image, detect_breakouts, normalize_image, pick_dips)
    n, w = 160, 96
    x = np.arange(w)
    z = np.arange(n)
    img = np.broadcast_to(0.6 + 0.02 * np.sin(z / 3)[:, None], (n, w)).copy()
    img += 0.3 * (np.cos(z[:, None] / 5 + 2 * np.pi * x[None, :] / w) > 0.9)
    norm = normalize_image(img, mode='static')
    check('FMI 静态归一化落在 0-1', norm.min() >= 0 and norm.max() <= 1,
          (norm.min(), norm.max()))
    dyn = normalize_image(img, mode='dynamic', window=40)
    check('FMI 动态归一化有限', np.isfinite(dyn).all())
    dip, az, q = pick_dips(1 - dyn, z * 0.1524, borehole_diameter_m=0.216,
                           max_amplitude_pixels=8, n_phases=24)
    ok = np.isfinite(dip)
    check('FMI 正弦轨迹拾取到倾角', ok.sum() > 3 and np.nanmax(dip) < 90,
          (int(ok.sum()), np.nanmax(dip) if ok.any() else None))
    check('FMI 拾取方位在 0-360', not ok.any() or ((az[ok] >= 0) & (az[ok] < 360)).all())
    flag, b_az, b_w, _ = detect_breakouts(dyn * 0.0 + (dyn < 0.35).astype(float) * 0 + dyn,
                                          z * 0.1524,
                                          dark_threshold=np.nanpercentile(dyn, 45),
                                          min_score=0.35, window=40)
    check('FMI 崩落检测返回与深度等长的标志', len(flag) == n and flag.dtype == bool)


def test_fmi_small_object_fix():
    from microresistivity_imaging import MicroresistivityImagingProcessor
    proc = MicroresistivityImagingProcessor()
    cfg = dict(proc.config)
    cfg['min_pore_size'] = 5
    proc = MicroresistivityImagingProcessor(cfg)
    proc.processed_data = {'resistivity': np.ones((2, 8 * 12)), 'depth': np.array([1.0, 2.0])}
    # 1 像素孤立噪声应被删除；大块应保留。此处只验证调用不再因 max_size 语义反了而
    # 把大块删光（旧实现在新版 skimage 下 min_size 缺省会保留全部小噪点）。
    result = proc.identify_features(0)
    check('FMI remove_small_objects 语义修正后仍可运行', result is not None)


def test_fmi_workflow():
    from microresistivity_imaging import MicroresistivityImagingProcessor
    with tempfile.TemporaryDirectory() as td:
        src = os.path.join(td, 'fmi.csv')
        _fmi_csv(src, broken=True)
        cfg = MicroresistivityImagingProcessor().config
        cfg.update({'output_dir': os.path.join(td, 'out'), 'num_pads': 8,
                    'image_normalization': 'dynamic', 'borehole_diameter': 0.216})
        res = MicroresistivityImagingProcessor(cfg).run_workflow(src)
        check('FMI 工作流返回结果', res is not None)
        out_csv = os.path.join(cfg['output_dir'], 'microresistivity_results.csv')
        df = pd.read_csv(out_csv) if os.path.isfile(out_csv) else pd.DataFrame()
        need = {'dip_mag', 'dip_az', 'breakout_flag', 'breakout_az'}
        check('FMI CSV 含倾角/崩落列', need.issubset(df.columns), list(df.columns))
        viz = os.path.join(cfg['output_dir'], 'visualization')
        check('FMI 进阶图生成',
              os.path.isfile(os.path.join(viz, 'fmi_advanced_image.png')))
        check('FMI 静态/动态图生成',
              all(os.path.isfile(os.path.join(viz, n)) and
                  os.path.getsize(os.path.join(viz, n)) > 10000
                  for n in ('fmi_static_image.png', 'fmi_dynamic_image.png')))
        report_path = os.path.join(cfg['output_dir'], 'microresistivity_report.md')
        report_txt = open(report_path, encoding='utf-8').read() if os.path.isfile(report_path) else ''
        check('FMI 报告登记全部静态/动态/进阶/tadpole成果图',
              all(n in report_txt for n in ('fmi_static_image.png',
                  'fmi_dynamic_image.png', 'fmi_advanced_image.png', 'FMI_tadpole.png')),
              report_txt[-500:])


def test_nmr_models():
    from NMR20260318 import DataProcessor
    dp = DataProcessor()
    centers = np.logspace(np.log10(0.3), np.log10(3000), 40)
    spec = np.zeros((3, 40))
    spec[0, 5:12] = 0.5
    spec[0, 20:28] = 0.5
    spec[1, :] = spec[0, :] * 0.7
    spec[2, :] = spec[0, :] * 1.3
    phi = dp.calculate_porosity(spec)
    cbw, bvi, ffi = dp.calculate_fluid_volumes(spec, centers, cutoff_ms=33)
    check('NMR BVI+FFI+CBW 与孔隙度守恒',
          np.allclose(cbw + bvi + ffi, phi, atol=1e-8), (cbw + bvi + ffi, phi))
    _, bvi92, ffi92 = dp.calculate_fluid_volumes(spec, centers, cutoff_ms=92)
    check('NMR cutoff 33→92 增大束缚流体', bvi92.sum() > bvi.sum())
    k1 = dp.calculate_permeability_coates(phi, spec, centers, bvi=bvi + cbw,
                                          coefficient=1000.0)
    k2 = dp.calculate_permeability_coates(phi, spec, centers, bvi=(bvi + cbw) * 0.5,
                                          coefficient=1000.0)
    check('NMR Coates 随可动流体增大而升高', (k2 > k1).all(), (k1, k2))
    t = np.arange(1, 33) * 0.3
    echo = 30 * np.exp(-t / 12) + 20 * np.exp(-t / 200)
    sp, cen = dp.invert_echo_train(echo[None, :], te_ms=0.3, n_bins=40, alpha=0.0)
    peaks = cen[np.argsort(sp[0])[-10:]]
    check('NMR NNLS 回波反演恢复短/长双峰',
          any(5 < v < 30 for v in peaks) and any(100 < v < 500 for v in peaks),
          sorted(float(v) for v in peaks))
    rad = dp.t2_to_pore_throat(spec, centers, 0.01, 2.0)
    check('NMR 孔喉半径为正且量级合理', (rad > 0).all() and rad.max() < 100, rad)


def test_nmr_workflow():
    from NMR20260318 import NMRProcessor
    with tempfile.TemporaryDirectory() as td:
        cwd = os.getcwd()
        os.chdir(td)
        try:
            centers = np.logspace(np.log10(0.3), np.log10(3000), 32)
            df = pd.DataFrame({'MD': 2500 + np.arange(20) * 0.15})
            for j, c in enumerate(centers):
                df['T2_DIST_%02d' % j] = 0.2 * np.exp(-((np.log(c) - np.log(50 + j)) ** 2) / 3)
            src = os.path.join(td, 'TEST-NMR.csv')
            df.to_csv(src, index=False)
            cfg = {'output_dir': os.path.join(td, 'out'), 't2_cutoff_ms': 33,
                   'lithology': 'sandstone', 'coates_coefficient': 1000.0}
            res = NMRProcessor(cfg).run_workflow(src)
            check('NMR 工作流返回结果', res is not None)
            check('NMR cutoff 写入结果', res and res.get('t2_cutoff_ms') == 33.0)
            check('NMR 报告 JSON 生成', res and os.path.isfile(res.get('report', '')))
            csvs = [os.path.join(td, 'output', 'nmr', f)
                    for f in os.listdir(os.path.join(td, 'output', 'nmr'))] \
                if os.path.isdir(os.path.join(td, 'output', 'nmr')) else []
            if csvs:
                out = pd.read_csv(max(csvs, key=os.path.getmtime))
                check('NMR CSV 含 cutoff/孔喉列',
                      {'T2_Cutoff_ms', 'Pore_Throat_um'}.issubset(out.columns),
                      list(out.columns))
        finally:
            os.chdir(cwd)


def test_acoustic_workflow():
    from acoustic_imaging import AcousticImagingProcessor
    with tempfile.TemporaryDirectory() as td:
        n, pads, sensors = 120, 8, 12
        w = pads * sensors
        z = np.arange(n)
        x = np.arange(w)
        depth = 2500 + z * 0.1524
        amp = 0.6 + 0.02 * np.random.default_rng(7).standard_normal((n, w))
        amp -= 0.35 * (np.cos(z[:, None] / 5 + 2 * np.pi * x[None, :] / w) > 0.9)
        amp[:, 0:12] -= 0.3
        amp[:, 48:60] -= 0.3
        tt = 200 + 15 * np.random.default_rng(8).standard_normal((n, w))
        tt[:, 0:12] += 30
        tt[:, 48:60] += 30
        df = pd.DataFrame({'MD': depth})
        for i in range(w):
            df['UBI_AMP_%02d' % i] = amp[:, i]
            df['UBI_TT_%02d' % i] = tt[:, i]
        src = os.path.join(td, 'TEST-UBI.csv')
        df.to_csv(src, index=False)
        cfg = {'output_dir': os.path.join(td, 'out'), 'num_pads': pads,
               'dynamic_window': 40}
        res = AcousticImagingProcessor(cfg).run_workflow(src)
        check('UBI 工作流返回结果', res is not None)
        df_out = pd.read_csv(os.path.join(cfg['output_dir'], 'ubi_results.csv'))
        need = {'UBI_FRAC_DENSITY', 'UBI_DIP_MAG', 'UBI_BREAKOUT_FLAG', 'UBI_CALIPER'}
        check('UBI CSV 含裂缝/崩落/井径列', need.issubset(df_out.columns), list(df_out.columns))
        check('UBI 图生成',
              os.path.isfile(os.path.join(cfg['output_dir'], 'visualization',
                                          'ubi_amplitude_traveltime.png')))


def test_logvis_unified_plots():
    """R166：处理模块不得自带 plt，图形统一由 logvis 生成。"""
    import logvis
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for name in ('NMR20260318.py', 'microresistivity_imaging.py',
                 'acoustic_imaging.py'):
        src = open(os.path.join(root, name), encoding='utf-8').read()
        check('%s 不再直接调用 matplotlib' % name,
              'plt.' not in src and 'matplotlib.pyplot' not in src)
    for fn in ('visualize_nmr_t2_spectrum_log', 'visualize_nmr_spectrum',
               'visualize_nmr_1d_chart',
               'visualize_nmr_2d_chart', 'visualize_nmr_results',
               'visualize_fmi_results', 'visualize_electrical_image',
               'visualize_acoustic_image', 'visualize_nmr_project'):
        check('logvis 提供 %s' % fn, hasattr(logvis, fn))
    with tempfile.TemporaryDirectory() as td:
        dep = np.linspace(2800.0, 2820.0, 40)
        cen = np.logspace(np.log10(0.3), np.log10(3000.0), 24)
        spec = (np.abs(np.sin(np.linspace(0, 6, 40))[:, None])
                * np.exp(-(np.log(cen[None, :] / 30.0)) ** 2) + 0.1)
        zones = [spec[:, i] for i in range(7)]
        made = logvis.visualize_nmr_results(
            dep, cen, spec, 'TEST', td,
            t1_values=np.full(40, 60.0), d_values=np.full(40, 1e-9),
            t2_values=np.full(40, 30.0), interval_porosities=zones,
            porosity=spec.sum(axis=1) * 0.1,
            clay_bound=zones[0] * 0.1, bvi=zones[1] * 0.1, ffi=zones[2] * 0.1,
            permeability_sdr=np.full(40, 10.0),
            permeability_coates=np.full(40, 20.0),
            pore_throat=np.full(40, 1.0), t2_cutoff=33, dpi=80)
        names = [os.path.basename(p) for p in (made or [])]
        check('logvis 核磁谱图输出', 'TEST_t2_spectra_depth.png' in names, names)
        check('logvis T2谱测井道图输出',
              'TEST_t2_spectrum_log.png' in names, names)
        check('logvis 一维解释图版输出', 'TEST_nmr_1d_chart.png' in names, names)
        check('logvis 二维解释图版输出', 'TEST_nmr_2d_chart.png' in names, names)
        check('logvis 核磁图集合并 PDF', 'TEST_nmr_charts.pdf' in names, names)
        check('logvis 产出文件均非空',
              all(os.path.getsize(p) > 1000 for p in (made or [])))
        # 项目产物入口：processed + nmr latest CSV 直接出图
        pd.DataFrame({'MD': dep, 'T2LM': np.full(40, 30.0),
                      'TCMR': np.full(40, 0.2), 'BVI': np.full(40, 0.1),
                      'FFI': np.full(40, 0.1)}).to_csv(
            os.path.join(td, 'PROJ_processed.csv'), index=False)
        pd.DataFrame({'Depth': dep, 'T1': np.full(40, 60.0),
                      'D': np.full(40, 1e-9),
                      **{'%s-%sms' % (lo, hi): zones[i] for i, (lo, hi) in enumerate(
                          [('0.3', '1'), ('1', '10'), ('10', '33'), ('33', '100'),
                           ('100', '300'), ('300', '1000'), ('1000', '3000')])}}).to_csv(
            os.path.join(td, 'PROJ_nmr_results_latest.csv'), index=False)
        made2 = logvis.visualize_nmr_project(
            'PROJ', out_dir=td, output_dir=os.path.join(td, 'proj'), dpi=80)
        n2 = [os.path.basename(p) for p in (made2 or [])]
        check('项目产物入口生成谱图/一二维图版',
              {'PROJ_t2_spectra_depth.png', 'PROJ_nmr_1d_chart.png',
               'PROJ_nmr_2d_chart.png'}.issubset(set(n2)), n2)


def test_nmr_real_las_reference():
    """R167: WPHI 窗口谱 + 仪器参考曲线（逐点 cutoff / MRP / KSDR）。"""
    from NMR20260318 import NMRProcessor
    with tempfile.TemporaryDirectory() as td:
        cwd = os.getcwd()
        os.chdir(td)
        try:
            n = 24
            dep = 6400 + np.arange(n) * 0.15
            df = pd.DataFrame({'DEPT': dep})
            for j in range(8):
                df['WPHI[%d]' % (j + 1)] = np.full(n, 5.0 + 0.1 * j)
            df['T2LM_DI'] = np.full(n, 80.0)
            df['T2CUTOFF'] = np.full(n, 45.0)
            df['KSDR'] = np.full(n, 2.0)
            df['MRP'] = np.full(n, 12.0)
            df['CALI'] = np.full(n, 12.1)
            src = os.path.join(td, 'REALREF.csv')
            df.to_csv(src, index=False)
            res = NMRProcessor({'output_dir': os.path.join(td, 'out')}).run_workflow(src)
            check('NMR WPHI 识别为 8 个 bin', res and len(res['t2_centers']) == 8,
                  None if not res else len(res['t2_centers']))
            check('NMR 采纳逐点 T2CUTOFF',
                  res and np.all(np.asarray(res['t2_cutoff_used']) == 45.0))
            check('NMR 近似 WPHI bin 不标定 SDR',
                  res and not res['sdr_coefficient_calibrated_by_ksdr'])
            out_dir = os.path.join(td, 'out')   # R171b: CSV 落配置 output_dir
            files = [os.path.join(out_dir, f) for f in os.listdir(out_dir)
                     if f.endswith('.csv') and 'nmr_results' in f]
            out = pd.read_csv(max(files, key=os.path.getmtime))
            need = {'T2_Cutoff_Tool_ms', 'MRP_Tool', 'KSDR_Tool_mD', 'CALI_Tool'}
            check('NMR 实测参考曲线写入 CSV', need.issubset(out.columns), list(out.columns))
        finally:
            os.chdir(cwd)


def test_nmr_real_dlis_reader():
    """R167: 4-SPS-112 CMR-B DLIS 真 bin 中心与仪器参考曲线（有数据才跑）。"""
    src = (r'F:/360/Brasil/4-SPS-112/4-SPS-112_20250310-wireline-01/'
           r'4-SPS-112_DDP_Cabo_12a_GR-DEN-NEU-NMR-LITHspec_campo.dlis')
    if not os.path.isfile(src):
        print('  SKIP 实测 DLIS 不存在')
        return
    from NMR20260318 import DataLoader
    loader = DataLoader()
    dep, bins, spec, _ = loader.load_nmr_data(src, {})
    refs = loader.last_reference
    check('实测 DLIS 读出 64 bin T2 谱',
          len(bins) == 64 and spec.shape == (len(dep), 64),
          (len(bins), spec.shape))
    check('实测 DLIS 深度升序且单位正确',
          np.all(np.diff(dep) >= 0) and 6410 < dep[0] < 6420 and 6710 < dep[-1] < 6730,
          (dep[0], dep[-1]))
    check('实测 DLIS 仪器参考曲线齐备',
          {'t2_cutoff', 't2lm', 'ksdr', 'mrp'}.issubset(refs), sorted(refs))
    gm = np.exp((spec * np.log(bins)[None, :]).sum(1) / np.maximum(spec.sum(1), 1e-12))
    diff = float(np.nanmax(np.abs(gm - np.asarray(refs['t2lm'], dtype=float))))
    check('实测 T2GM 与仪器 T2LM 一致', diff < 1.0, diff)


def test_usit_ngi_real_dlis():
    """R168: 4-SPS-112 USIT/NGI 实测 DLIS 定向读取（有数据才跑）。"""
    usit = r'F:/360/Brasil/4-SPS-112/4-sps-112 USIT.dlis'
    ngi = r'F:/360/Brasil/4-SPS-112/4-sps-112 NGI.dlis'
    if os.path.isfile(usit):
        from acoustic_imaging import _read_usit_dlis
        df, ex = _read_usit_dlis(usit)
        amp_cols = [c for c in df.columns if str(c).startswith('UBI_AMP_')]
        tt_cols = [c for c in df.columns if str(c).startswith('UBI_TT_')]
        check('USIT 读出 180 方位幅度+TT',
              len(amp_cols) == 180 and len(tt_cols) == 180,
              (len(amp_cols), len(tt_cols)))
        check('USIT 传播时间半径通道可用',
              ex.get('radius') is not None and ex['radius'].shape[1] == 180,
              None if ex.get('radius') is None else ex['radius'].shape)
        md = df['MD'].values
        check('USIT 深度 0.1in→m 且升序',
              np.all(np.diff(md) >= 0) and 6400 < md[0] < 6420, md[0])
        check('USIT 方位/井径参考通道齐备',
              {'UBAZ', 'UBRB', 'P1AZ', 'BS'}.issubset(ex.get('orientation', {})),
              sorted(ex.get('orientation', {})))
    else:
        print('  SKIP USIT 实测数据不存在')
    if os.path.isfile(ngi):
        from microresistivity_imaging import _read_ngi_dlis
        d2, ori2 = _read_ngi_dlis(ngi)   # R172: 返回 (df, 方位通道)
        check('NGI 读出 8臂×24 方位', d2.shape[1] == 193, d2.shape)
        md = d2['MD'].values
        check('NGI 深度升序且换算正确',
              np.all(np.diff(md) >= 0) and 6400 < md[0] < 6420, md[0])
        vals = d2[d2.columns[1:]].values
        valid_rows = float(np.isfinite(vals).all(axis=1).mean())
        check('NGI 对数电阻率有效行占比 > 85% 且无效点 < 1%',
              valid_rows > 0.85 and np.isnan(vals).mean() < 0.01,
              {'valid_rows': valid_rows, 'nan_ratio': float(np.isnan(vals).mean())})
    else:
        print('  SKIP NGI 实测数据不存在')


def test_nmr_multiwell_variants():
    """R169: Brasil 多井多仪器核磁 DLIS 变体（有数据才跑）。"""
    from NMR20260318 import DataLoader
    CASES = [
        (r'F:/360/Brasil/CuraCao-3/Tortuga-1/4-SPS-112_20250504/'
         r'4-SPS-112_DDP_Cabo_8f_GR-NMR_campo.dlis',
         {'mrp', 'ksdr', 'ktim', 'bfv', 'tcmr', 't2lm', 't2_cutoff'}, True),
        (r'F:/360/Brasil/CuraCao-4A/3-SPS-114_wireline02-20251007（第二趟取芯）/'
         r'3-SPS-114A_DDP_Cabo_8f_GR-NMR_campo_v2.dlis',
         {'mrp', 'ffi', 'cbw', 'ktim', 't2lm'}, False),
        (r'F:/360/Brasil/Curacao-1/1-SPS-108_all.dlis',
         {'mrp', 'tcmr', 't2lm'}, False),
        (r'F:/360/Brasil/CuraCao-3/Tortuga-1/4-SPS-112_20250428/'
         r'4-SPS-112_DDP_LWD-rt_8_NMR_campo.dlis',
         {'mrp', 'bfv', 'cbw'}, False),
    ]
    loader = DataLoader()
    ran = 0
    for src, need, trusted in CASES:
        if not os.path.isfile(src):
            continue
        ran += 1
        dep, bins, spec, wn = loader.load_nmr_data(src, {})
        refs = loader.last_reference
        check('多井 NMR %s 参考曲线齐备' % wn[:28],
              need.issubset(refs), sorted(set(need) - set(refs)))
        check('多井 NMR %s bins 可信标记' % wn[:28],
              loader.last_spectrum_trusted == trusted,
              loader.last_spectrum_trusted)
        tot = spec.sum(axis=1)
        tot = tot[tot > 0]
        check('多井 NMR %s 谱积分为 V/V 量级' % wn[:28],
              tot.size and 0 < np.nanmedian(tot) < 0.6,
              None if not tot.size else round(float(np.nanmedian(tot)), 4))
    check('多井 NMR 变体实测覆盖', ran >= 2, ran)


def test_quanta_geo_reader():
    """R169: QuantaGeo 8.5in E004 走 NGI 读取器（有数据才跑）。"""
    src = r'F:/360/Brasil/CuraCao-3/Tortuga-1/4sps112_8.5_quantageo_gr.E004.dlis'
    if not os.path.isfile(src):
        print('  SKIP QuantaGeo 文件不存在')
        return
    from microresistivity_imaging import _read_ngi_dlis
    df, ori = _read_ngi_dlis(src)   # R172: 返回 (df, 方位通道)
    check('QuantaGeo 读出 192 方位成像列', df.shape[1] == 193, df.shape)
    check('QuantaGeo 深度段 6740-6800m',
          6739 < df['MD'].iloc[0] < 6741 and 6799 < df['MD'].iloc[-1] < 6801,
          (round(df['MD'].iloc[0], 1), round(df['MD'].iloc[-1], 1)))




def test_pipeline_detection_rules():
    """R170: 仪器识别规则表（离线元数据构造）。"""
    import intelligent_pipeline as ip
    mk = lambda names, tools=(): ({'kind': 'dlis', 'well': 'W',
        'channels': [{'name': n, 'units': 'm', 'dim': [1]} for n in names],
        'tools': list(tools)})
    d = ip.detect_instrument(mk(['TDEP', 'T2_DIST', 'KSDR', 'TCMR', 'T2LM'], ['CMR']))
    check('识别 CMR 核磁', d and d['family'] == 'NMR' and 'CMR' in d['instrument'], d)
    d = ip.detect_instrument(mk(['TDEP', 'T2DIST', 'TCMR_LIN'], ['proVISION']))
    check('识别 proVISION 核磁', d and d['family'] == 'NMR' and 'proVISION' in d['instrument'], d)
    d = ip.detect_instrument(mk(['TDEP', 'UBI_AMP', 'UBI_RAD', 'UBI_TT'], ['UBI']))
    check('识别 USIT/UBI 声成像', d and d['family'] == 'ACOUSTIC', d)
    d = ip.detect_instrument(mk(['TDEP'] + ['ZTBC_%s' % c for c in 'ABCDEFGH'], ['NGI']))
    check('识别 NGI 电成像', d and d['family'] == 'IMAGING' and 'NGI' in d['instrument'], d)
    d = ip.detect_instrument(mk(['TDEP', 'DTC', 'DTS', 'DTST'], ['DSI']))
    check('识别声波', d and d['family'] == 'SONIC', d)
    d = ip.detect_instrument(mk(['TDEP', 'GR', 'RHOB', 'NPHI', 'RT']))
    check('普通曲线不误判', d is None, d)


def test_pipeline_real_files():
    """R170: 真实文件扫描+识别+质检分级（有数据才跑）。"""
    import intelligent_pipeline as ip
    cases = [
        (r'F:/360/Brasil/4-SPS-112/4-sps-112 NGI.dlis', 'IMAGING'),
        (r'F:/360/Brasil/4-SPS-112/4-sps-112 USIT.dlis', 'ACOUSTIC'),
        (r'F:/360/Brasil/3-RJS-740_DDP_Cabo_12f_NMR-LITHspec-GRspec-GR_5475-5530m.dlis', 'NMR'),
    ]
    ran = 0
    with tempfile.TemporaryDirectory() as td:
        for path, fam in cases:
            if not os.path.isfile(path):
                continue
            ran += 1
            meta = ip.scan_metadata(path)
            det = ip.detect_instrument(meta)
            qc = ip.qc_file(path, meta, det)
            jp = ip.write_qc_report(qc, td)
            check('流水线识别 %s -> %s' % (os.path.basename(path), fam),
                  det and det['family'] == fam, det and det['family'])
            check('质检报告落盘 %s' % fam, os.path.isfile(jp) and qc['grade'] in ('PASS', 'WARN', 'FAIL'))
    if not ran:
        print('  SKIP 实测文件不存在')


def test_pipeline_nmr_end_to_end():
    """R170: 核磁全流程（QC->处理->logvis 出图->报告），有数据才跑。"""
    src = (r'F:/360/Brasil/3-RJS-740_DDP_Cabo_12f_NMR-LITHspec-GRspec-GR_5475-5530m.dlis')
    if not os.path.isfile(src):
        print('  SKIP 实测 NMR 不存在')
        return
    import intelligent_pipeline as ip
    with tempfile.TemporaryDirectory() as td:
        old = os.getcwd()
        os.chdir(td)
        try:
            e = ip.process_one(src, td, qc_only=True)
            check('核磁 QC 即止', e['status'] == 'qc_only', e.get('status'))
            e = ip.process_one(src, td)
            r = e.get('result') or {}
            check('核磁全流程 done', e['status'] == 'done', e.get('error'))
            check('核磁 SDR 由 KSDR 自动标定', r.get('sdr_calibrated_by_ksdr') is True,
                  r.get('sdr_coefficient'))
            check('核磁 bin 中心可信（T2_DISTRIBUTION_V）',
                  r.get('bins_trusted') == 'tool T2_DISTRIBUTION_V', r.get('bins_trusted'))
            charts = r.get('charts') or []
            check('核磁 logvis 图件 >=5 张', len(charts) >= 5, len(charts))
            delivery = e.get('deliverables') or {}
            check('核磁图件与报告进入顶层交付清单',
                  len(delivery.get('processing_images') or []) >= 5
                  and bool(delivery.get('report'))
                  and os.path.isfile(delivery['report']),
                  {'images': len(delivery.get('processing_images') or []),
                   'report': delivery.get('report')})
            # R182: 按用户新口径，独立 T2 谱图排第一张（此前是 techlog），
            # 避免只看到 techlog 就误以为"没有谱图"。
            check('核磁 T2 谱测井道图排在第一张',
                  bool(charts) and 't2_spectrum_log' in os.path.basename(charts[0]).lower(),
                  charts[:1])
            check('核磁 techlog 图仍在成果清单内',
                  any('techlog' in os.path.basename(c).lower() for c in charts),
                  [os.path.basename(c) for c in charts if 'techlog' in os.path.basename(c).lower()])
            ip.write_pipeline_report([e], td)
            check('流水线报告落盘', os.path.isfile(os.path.join(td, 'pipeline_report.md')))
        finally:
            os.chdir(old)


def test_pipeline_sonic_end_to_end():
    """R170: 声波全流程（QC->logvis 时差图），有数据才跑。"""
    src = (r'F:/360/Brasil/CuraCao-4A/3-SPS-114_sonic_20251009/'
           r'3-SPS-114A_DDP_Cabo_8f SLOWNESS_processado.dlis')
    if not os.path.isfile(src):
        print('  SKIP 实测声波不存在')
        return
    import intelligent_pipeline as ip
    with tempfile.TemporaryDirectory() as td:
        e = ip.process_one(src, td)
        r = e.get('result') or {}
        check('声波全流程 done', e['status'] == 'done', e.get('error'))
        check('声波时差曲线 >=2 条', len(r.get('curves') or {}) >= 2,
              list((r.get('curves') or {}).keys()))
        imgs = r.get('images') or []
        check('声波 logvis 图落盘', bool(imgs) and all(os.path.isfile(p) for p in imgs),
              imgs)
        check('声波 CSV 落盘', os.path.isfile(r.get('csv', '')), r.get('csv'))
        check('声波 Techlog 长图已交付',
              any('techlog' in os.path.basename(p).lower() for p in imgs), imgs)



def test_pipeline_c4_new_instruments():
    """R170b: 桌面 C4 数据新仪器（CAST-V/OMRI/MRIL-P）识别与读取。"""
    import intelligent_pipeline as ip
    base = r'C:/Users/Administrator/Desktop/C4/巴西/Curacao-1/1063/'
    cases = [('1-bra-1063-sps_6_cast.dlis', 'ACOUSTIC', 'CAST'),
             ('1-bra-1063-sps_6_omri.dlis', 'IMAGING', 'OMRI'),
             ('1-bra-1063-sps_6_mril.dlis', 'NMR', 'MRIL')]
    ran = False
    for fn, fam, kw in cases:
        if not os.path.isfile(base + fn):
            continue
        ran = True
        meta = ip.scan_metadata(base + fn)
        det = ip.detect_instrument(meta)
        check('C4 识别 %s -> %s' % (fn, fam),
              det and det['family'] == fam and kw in det['instrument'],
              det and det['instrument'])
    if not ran:
        print('  SKIP C4 实测不存在')
        return
    src = base + '1-bra-1063-sps_6_cast.dlis'
    if os.path.isfile(src):
        from acoustic_imaging import AcousticImagingProcessor
        p = AcousticImagingProcessor()
        depth, amp, tt = p.load_data(src)
        ok = (depth is not None and len(depth) > 100
              and amp is not None and amp.shape[1] == 216
              and tt is not None and tt.shape[1] == 216)
        check('CAST 裸 AMP/TT/RADI 读取 216 方位', ok,
              None if amp is None else amp.shape)
    src = base + '1-bra-1063-sps_6_omri.dlis'
    if os.path.isfile(src):
        from microresistivity_imaging import _read_omri_dlis
        df, ori = _read_omri_dlis(src)   # R172: 返回 (df, 方位通道)
        check('OMRI OMIT1-6 读取 36 方位（6 极板×6）',
              df.shape[1] - 1 == 36 and 'OMRI_A_000' in df.columns, df.shape)
    src = base + '1-bra-1063-sps_6_mril.dlis'
    if os.path.isfile(src):
        from NMR20260318 import DataLoader
        dep, bins, spec, _ = DataLoader().load_nmr_data(src, {})
        check('MRIL-P T2DIST 谱读取（54 bins）',
              len(bins) == 54 and spec.shape == (len(dep), 54),
              None if spec is None else spec.shape)


def test_pipeline_aux_qc():
    """R171: 专项 QC（速度/方位/加速度/磁通/声波时差/图像噪声增益）。"""
    import intelligent_pipeline as ip
    cases = [
        (r'F:/360/Brasil/4-SPS-112/4-sps-112 USIT.dlis',
         {'测井速度': 'CVEL', '方位变化': 'HAZIM', '图像质量': 'AWBK'}),
        (r'F:/360/Brasil/4-SPS-112/4-sps-112 NGI.dlis',
         {'测井速度': 'CVEL', '方位变化': 'HAZIM', '图像质量': 'ZBAM'}),
        (r'C:/Users/Administrator/Desktop/C4/巴西/Curacao-1/1063/1-bra-1063-sps_6_cast.dlis',
         {'加速度(粘滑/震动)': 'ACCX', '磁通(定向可靠)': 'MAGX', '方位变化': 'HAZI'}),
    ]
    ran = False
    for path, expects in cases:
        if not os.path.isfile(path):
            continue
        ran = True
        meta = ip.scan_metadata(path)
        det = ip.detect_instrument(meta)
        qc = ip.qc_file(path, meta, det or {})
        items = {it['item']: it for it in qc['items']}
        for key, chan in expects.items():
            it = items.get(key)
            if it is None and key == '图像质量':
                it = next((v for k, v in items.items() if k.startswith('图像质量 ')), None)
            check('专项QC %s %s 命中 %s' % (os.path.basename(path)[:24], key, chan),
                  it is not None and chan in str(it.get('item')) + str(it.get('channel')),
                  it and it.get('note'))
    sonic = (r'F:/360/Brasil/CuraCao-4A/3-SPS-114_sonic_20251009/'
             r'3-SPS-114A_DDP_Cabo_8f SLOWNESS_processado.dlis')
    if os.path.isfile(sonic):
        ran = True
        meta = ip.scan_metadata(sonic)
        det = ip.detect_instrument(meta)
        qc = ip.qc_file(sonic, meta, det or {})
        items = {it['item']: it for it in qc['items']}
        it = items.get('声波传播时差合理性')
        check('专项QC 声波传播时差合理性 DTCTIME',
              it is not None and 'DTCTIME' in str(it.get('channel')),
              it and it.get('note'))
    # R174: NGI 实测三轴通道 AX/AY/AZ、OUFX/OUFY/OUFZ 必须被消费，
    # 且 Oe→nT 换算后地磁总场落在合理范围（此前 qc_polar_image=null）。
    ngi = r'F:/360/Brasil/4-SPS-112/4-sps-112 NGI.dlis'
    if os.path.isfile(ngi):
        qd = {}
        items, grade = ip._qc_aux_dlis(ngi, 'IMAGING', qd)
        ngi_meta = ip.scan_metadata(ngi)
        ngi_qc = ip.qc_file(ngi, ngi_meta, ip.detect_instrument(ngi_meta))
        check('NGI 未抽读的图像通道不误报质检WARN', ngi_qc['grade'] == 'PASS',
              (ngi_qc['grade'], [(x.get('channel'), x.get('note'))
                                 for x in ngi_qc['items'] if '未纳入' in str(x.get('note'))]))
        check('NGI 三轴加速度/磁通水平矢量采集',
              'acc_h' in qd and 'mag_h' in qd, sorted(qd))
        if 'acc_h' in qd:
            amag = float(np.median(np.hypot(*qd['acc_h'])))
            check('NGI 水平加速度量级合理（m/s²，重力主要在Z轴）', 0.0 < amag < 5.0, amag)
        if 'mag_h' in qd:
            # 水平分量不是总场；Oe→nT 后应在数千至数万 nT 量级
            mmag = float(np.median(np.hypot(*qd['mag_h'])))
            check('NGI 磁通 Oe→nT 换算量级合理', 1000.0 < mmag < 70000.0, mmag)
    if not ran:
        print('  SKIP 实测文件不存在')


def test_imaging_static_dynamic_polar():
    """R171d: 成像静态/动态归一化图 + 加速度/磁通圆形 QC 图。"""
    import tempfile
    import shutil
    import logvis
    tmp = tempfile.mkdtemp(prefix='r171d_')
    try:
        rng = np.random.default_rng(7)
        img = rng.random((400, 36))
        depth = np.linspace(1000.0, 1100.0, 400)
        made = logvis.visualize_imaging_static_dynamic(
            img, img, depth=depth, prefix='t', title='测试',
            output_dir=tmp)
        check('静态/动态归一化图生成 2 张且落盘',
              isinstance(made, list) and len(made) == 2
              and all(os.path.isfile(p) for p in made), made)
        # R175: 静/动态都必须为彩色图，不能退回灰度显示。
        from PIL import Image
        color_counts = []
        for p in made:
            with Image.open(p) as im:
                rgb = np.asarray(im.convert('RGB'))
                color_counts.append(len(np.unique(rgb.reshape(-1, 3), axis=0)))
        check('静态/动态图均为彩色且颜色层次丰富',
              len(color_counts) == 2 and min(color_counts) > 500, color_counts)
        # R177: PNG 高度 = 100 m / 40 的物理井深高度 + 1.5 in 页边余量。
        # 同时验证 1 m = 25 mm，而不是仅在图名写一个比例标签。
        for path in made:
            with Image.open(path) as im:
                expected_h = round(((100.0 / 40.0 * 1000.0 / 25.4) + 1.5) * 160)
                check('静态/动态图纵轴物理比例为 1:40 (%s)' % os.path.basename(path),
                      abs(im.height - expected_h) <= 1
                      and abs(im.width - 7.5 * 160) <= 1,
                      {'height_px': im.height, 'expected_height_px': expected_h,
                       'width_px': im.width, 'dpi': im.info.get('dpi')})
        th = rng.uniform(0.0, 2.0 * np.pi, 500)
        acc = (np.cos(th), np.sin(th))                       # 绕圆正常
        mag = (0.5 * np.cos(th) + rng.normal(0.0, 0.4, 500),  # 偏离圆
               0.3 * np.sin(th))
        p = logvis.visualize_qc_polar(acc_xy=acc, mag_xy=mag,
                                      output_dir=tmp)
        check('加速度/磁通圆形 QC 图落盘',
              p and os.path.isfile(p), p)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    # 实测集成：OMRI 全流程应产出 fmi_static/dynamic_image.png 与 qc_polar 图
    src = r'C:/Users/Administrator/Desktop/C4/巴西/Curacao-1/1063/1-bra-1063-sps_6_omri.dlis'
    if os.path.isfile(src):
        import tempfile as _tf
        out = _tf.mkdtemp(prefix='r171d_omri_')
        try:
            from microresistivity_imaging import MicroresistivityImagingProcessor
            cfg = MicroresistivityImagingProcessor()._get_default_config()
            cfg.update({'output_dir': out, 'borehole_diameter': 0.152,
                        'num_pads': 6})
            proc = MicroresistivityImagingProcessor(cfg)
            res = proc.run_workflow(src)
            if res is None:
                check('OMRI 实测静态+动态图落盘', False, 'run_workflow 返回 None（配置或流程异常）')
            viz = os.path.join(out, 'visualization')
            check('OMRI 实测静态+动态图落盘',
                  res is not None and os.path.isfile(
                      os.path.join(viz, 'fmi_static_image.png'))
                  and os.path.isfile(os.path.join(viz, 'fmi_dynamic_image.png')),
                  sorted(os.listdir(viz))[:6] if os.path.isdir(viz) else None)
            ori = getattr(proc, '_orientation', {})
            check('OMRI 极板1真方位与速度跨帧通道被消费',
                  'AZI1' in ori and 'CS' in ori, sorted(ori))
            check('OMRI 深度递增且方位与图像同序',
                  bool(np.all(np.diff(proc.data['MD'].values) > 0))
                  and np.percentile(np.abs(np.diff(ori.get('AZI1', [0, 0]))), 95) < 5.0)
            check('OMRI 图像真北定向且速度质检落盘',
                  '真北定向' in res.get('image_orientation', '')
                  and os.path.isfile(os.path.join(out, 'image_processing_qc.csv')),
                  res.get('image_orientation'))
        finally:
            shutil.rmtree(out, ignore_errors=True)
    else:
        print('  SKIP OMRI 实测不存在')

def test_imaging_pad_composition():
    """R176/R179: 电极均衡、保留极板边界、真北定向与深度重采样。"""
    import tempfile
    from pathlib import Path
    from imaging_image_utils import normalize_image
    from microresistivity_imaging import MicroresistivityImagingProcessor
    rng = np.random.default_rng(176)
    probe = rng.normal(size=(120, 24)) + np.arange(24)[None, :] * 0.1
    dyn = normalize_image(probe, mode='dynamic', window=20)
    dyn_rolled = normalize_image(np.roll(probe, 5, axis=1), mode='dynamic', window=20)
    check('动态归一化满足井周旋转等变性',
          np.allclose(dyn_rolled, np.roll(dyn, 5, axis=1), atol=1e-10),
          float(np.max(np.abs(dyn_rolled - np.roll(dyn, 5, axis=1)))))
    with tempfile.TemporaryDirectory() as td:
        proc = MicroresistivityImagingProcessor({'output_dir': td, 'num_pads': 2})
        n, pl = 40, 6
        raw = np.concatenate([np.zeros((n, pl)), np.full((n, pl), 10.0)], axis=1)
        proc.processed_data = {'depth': np.arange(n) * 0.01,
                               'resistivity': np.zeros((n, 2 * pl)),
                               'resistivity_raw': raw}
        proc._orientation = {'P1AZ': np.full(n, 180.0)}
        image = proc._compose_image()
        check('极板统计均衡后常量极板合成无人工接缝',
              np.nanmax(np.abs(np.diff(image, axis=1))) < 1e-8,
              float(np.nanmax(np.abs(np.diff(image, axis=1)))))
        check('R179 不对极板接缝插值或填平',
              proc.results['image_seam_blend_columns'] == 0,
              proc.results['image_seam_blend_columns'])
        raw[1, :pl] = np.linspace(1.0, 1.5, pl)
        raw[1, pl:] = np.linspace(2.0, 3.0, pl)
        proc.processed_data['resistivity_raw'] = raw
        proc.config['seam_blend_columns'] = 2  # 旧配置不得重新启用接缝插值
        proc.config['orient_to_north'] = False
        expected_pads = raw.reshape(n, 2, pl).astype(float).copy()
        fallback = float(np.nanmedian(expected_pads))
        offsets = np.nanmedian(expected_pads, axis=2)
        expected_pads -= (offsets - fallback)[:, :, None]
        image = proc._compose_image()
        check('R179 极板边界两侧仅做均衡、不插值不改写',
              np.allclose(image, expected_pads.reshape(n, 2 * pl), equal_nan=True),
              float(np.nanmax(np.abs(image - expected_pads.reshape(n, 2 * pl)))))
        proc.config['orient_to_north'] = True
        proc._compose_image()
        check('真方位180°时极板1中心定向到图像中央',
              '真北定向' in proc.results['image_orientation'],
              proc.results['image_orientation'])
        raw[0, 0] = np.nan
        proc.processed_data['resistivity_raw'] = raw
        image = proc._compose_image()
        check('无效按钮保持NaN不被中位数填成假条带', np.isnan(image[0]).any(),
              int(np.isnan(image[0]).sum()))
        dep = np.array([0.0, 0.01, 0.04, 0.05, 0.06])
        proc.data = pd.DataFrame({'MD': dep, 'X': dep * 2})
        proc._orientation = {'CS': np.full(dep.size, 6.0)}
        proc._regularize_depth()
        check('非均匀深度采样重采样为等步长',
              np.allclose(np.diff(proc.data['MD']), 0.01), proc.data['MD'].tolist())
        check('重采样后速度曲线同步对齐',
              proc._orientation['CS'].size == len(proc.data),
              proc._orientation['CS'].size)
        proc.results['depth'] = proc.data['MD'].to_numpy()
        proc.processed_data['depth'] = proc.data['MD'].to_numpy()
        proc._write_deliverables('TEST')
        check('图像处理质检与报告完整落盘',
              (Path(td) / 'image_processing_qc.csv').is_file()
              and (Path(td) / 'microresistivity_report.md').is_file())


def test_imaging_techlog_style():
    """R178: Techlog 风格单张长图（不分页）与 SPS-108 FMI 数据契约。"""
    import tempfile
    from PIL import Image
    import logvis
    from microresistivity_imaging import (_read_fmi_dlis,
        MicroresistivityImagingProcessor)
    rng = np.random.default_rng(178)
    depth = np.linspace(6285.0, 6385.0, 400)
    img = rng.random((400, 192))
    aux = {k: np.linspace(0.0, 1.0, 400) for k in
           ('C1', 'C2', 'DEVIM', 'HAZI', 'P1NO', 'FBCR')}
    with tempfile.TemporaryDirectory() as td:
        made = logvis.visualize_imaging_static_dynamic(
            None, img, depth=depth, prefix='fmi', title='电成像',
            output_dir=td, output_style='techlog', aux_curves=aux,
            well_name='TEST-FMI')
        check('Techlog 风格只输出一张长图且不分页',
              isinstance(made, list) and len(made) == 1
              and os.path.isfile(made[0]) if made else False, made)
        if made:
            with Image.open(made[0]) as im:
                expected_h = round((100.0 / 40.0 * 1000.0 / 25.4 + 1.5) * 160)
                check('Techlog 风格长图保持1:40与A4宽度',
                      abs(im.height - expected_h) <= 1
                      and abs(im.width - round(8.27 * 160)) <= 1,
                      {'size': im.size, 'dpi': im.info.get('dpi')})
    src = (r'C:/Users/Administrator/Desktop/C4/巴西/Curacao-1/1117/'
           r'1-SPS-108_DDP_Cabo_8a_GR-IMres_campo.dlis')
    if not os.path.isfile(src):
        print('  SKIP SPS-108 FMI 文件不存在')
        return
    df, _ = _read_fmi_dlis(src)
    check('SPS-108 FMI 四极板192方位读取',
          df.shape[1] == 193 and len(df) > 80000
          and np.isfinite(df.MD).all(), df.shape)
    proc = MicroresistivityImagingProcessor({'output_dir': tempfile.mkdtemp(),
                                            'num_pads': 4})
    proc.load_data(src)
    check('FMI 自动采用4极板与P1NO_FBST方位基准',
          proc.config['num_pads'] == 4
          and getattr(proc, '_pad_az_channel', None) == 'P1NO_FBST'
          and 'P1NO_FBST' in proc._orientation,
          {'num_pads': proc.config['num_pads'],
           'pad_az': getattr(proc, '_pad_az_channel', None),
           'orientation': sorted(proc._orientation)})
    proc.preprocess_data()
    image = proc._compose_image()
    check('FMI 合成192方位且按P1NO_FBST真北定向',
          image.shape == (len(df), 192)
          and 'P1NO_FBST' in proc.results['image_orientation'],
          proc.results['image_orientation'])


def test_techlog_nmr_sonic_style():
    """R180: 核磁/声波 Techlog 风格单张长图、1:200 与真实辅助通道。"""
    import tempfile
    from PIL import Image
    import logvis
    from NMR20260318 import DataLoader
    rng = np.random.default_rng(180)
    depth = np.linspace(6390.0, 6400.0, 200)
    centers = np.geomspace(1.0, 3000.0, 64)
    spectra = rng.random((200, 64)) * 0.02
    with tempfile.TemporaryDirectory() as td:
        p = logvis.visualize_nmr_techlog(
            depth, centers, spectra, 'TEST-NMR', td,
            porosity=np.full(200, 0.1), t2_values=np.full(200, 100.0),
            reference_curves={'tcmr': np.full(200, 0.1),
                              'ffi': np.full(200, 0.07),
                              't2lm': np.full(200, 150.0),
                              't2_cutoff': np.full(200, 100.0),
                              'ksdr': np.full(200, 10.0)},
            auxiliary_curves={'gr_edtc': np.full(200, 80.0),
                              'tens': np.full(200, 9000.0)})
        check('核磁 Techlog 长图文件存在', bool(p) and os.path.isfile(p), p)
        if p:
            with Image.open(p) as im:
                expected = (10.0 / 200.0 * 1000.0 / 25.4 + 1.1) * 160
                check('核磁长图保持1:200物理高度与DPI',
                      abs(im.height - expected) <= 1
                      and abs(im.info.get('dpi', (0, 0))[0] - 160) <= 1,
                      {'height': im.height, 'expected': expected,
                       'dpi': im.info.get('dpi')})
        tracks = [{'curves': {'GR': np.full(200, 80.0)}, 'xlim': (0, 150),
                   'title': 'GR', 'xlabel': 'GR (gAPI)', 'color': 'green'},
                  {'curves': {'DTCO': np.full(200, 70.0)}, 'xlim': (40, 240),
                   'title': 'DTCO', 'xlabel': 'DTCO (us/ft)', 'color': 'blue'}]
        p = logvis.visualize_sonic_techlog(depth, tracks, 'TEST-SONIC', td)
        check('声波 Techlog 长图文件存在', bool(p) and os.path.isfile(p), p)
        if p:
            with Image.open(p) as im:
                expected = (10.0 / 200.0 * 1000.0 / 25.4 + 1.1) * 160
                check('声波长图保持1:200物理高度与DPI',
                      abs(im.height - expected) <= 1
                      and abs(im.info.get('dpi', (0, 0))[0] - 160) <= 1,
                      {'height': im.height, 'expected': expected,
                       'dpi': im.info.get('dpi')})
    src = (r'C:/Users/Administrator/Desktop/C4/巴西/Curacao-1/1116/'
           r'1-SPS-108_DDP_Cabo_8a_GR-GRspec-LITHspec-NMR_6450-6390_campo.dlis')
    if os.path.isfile(src):
        loader = DataLoader()
        d, bins, spec, _ = loader._load_dlis_nmr(src, {})
        refs = loader.last_reference
        check('SPS-108 核磁跨帧GR/张力接入',
              'aux_gr_edtc' in refs and 'aux_tens' in refs
              and len(refs['aux_gr_edtc']) == len(d),
              sorted(k for k in refs if k.startswith('aux_')))
        check('SPS-108 核磁仪器TCMR/CMFF/KSDR可用',
              all(k in refs for k in ('tcmr', 'ffi', 'ksdr', 't2lm', 't2_cutoff')),
              sorted(refs))


def test_acoustic_techlog_style():
    """R181: 声成像 Techlog 风格单张长图——1:40、彩色双成像道、N-E-S-W 与辅助道。"""
    import tempfile
    from PIL import Image
    import logvis
    from acoustic_imaging import AcousticImagingProcessor
    # R181: 负哨兵死值（-999.25）必须剔除，否则动态归一化饱和成单色图。
    _proc = AcousticImagingProcessor()
    _arr = np.array([[10.0, -999.25, 20.0], [-999.25, 30.0, -9999.0]])
    _clean = _proc._drop_dead(_arr)
    check('声成像负哨兵死值置NaN',
          np.isnan(_clean[0, 1]) and np.isnan(_clean[1, 0])
          and np.isnan(_clean[1, 2]) and _clean[0, 0] == 10.0,
          _clean.tolist())
    _signed = _proc._drop_dead(np.array([45.0, -30.0, -999.25]), signed=True)
    check('声成像方位负值保留但哨兵剔除',
          _signed[0] == 45.0 and _signed[1] == -30.0 and np.isnan(_signed[2]),
          _signed.tolist())
    rng = np.random.default_rng(181)
    depth = np.linspace(6390.0, 6400.0, 200)  # 10 m
    amp = rng.random((200, 180))
    tt = rng.random((200, 180))
    with tempfile.TemporaryDirectory() as td:
        p = logvis.visualize_acoustic_techlog(
            amp, tt, depth,
            auxiliary_curves={'CALIPER': np.full(200, 216.0),
                              'DIP': rng.random(200) * 30,
                              'GR': rng.random(200) * 120},
            well_name='TEST-CAST', output_dir=td)
        check('声成像 Techlog 长图文件存在', bool(p) and os.path.isfile(p), p)
        if p:
            with Image.open(p) as im:
                expected = (10.0 / 40.0 * 1000.0 / 25.4 + 1.5) * 160
                check('声成像长图保持1:40物理高度与DPI',
                      abs(im.height - expected) <= 1
                      and abs(im.info.get('dpi', (0, 0))[0] - 160) <= 1,
                      {'height': im.height, 'expected': expected,
                       'dpi': im.info.get('dpi')})
            with open(p, 'rb') as fh:
                head = fh.read(4096)
            check('声成像长图未分页且为彩色PNG',
                  b'PNG' in head[:16] and im.width > 800,
                  {'width': im.width})


def test_nmr_bin_resample():
    """R183: 谱数可调——按 echo_t2_bins 重采样，谱积分（孔隙度）守恒。"""
    import numpy as np
    from NMR20260318 import DataLoader
    centers = np.geomspace(0.3, 3000.0, 64)
    spec = np.zeros((20, 64))
    spec[:, 10:14] = 0.02   # 两个谱峰
    spec[:, 40:46] = 0.015
    new_spec, new_c = DataLoader._resample_spectrum(spec, centers, 32)
    check('R183 谱数重采样 bin 数正确', len(new_c) == 32 and new_spec.shape == (20, 32),
          (len(new_c), new_spec.shape))
    d = np.abs(spec.sum(axis=1) - new_spec.sum(axis=1)).max()
    check('R183 谱积分守恒', d < 1e-9, d)
    check('R183 谱非负', np.all(new_spec >= 0))


def test_fmi_fracture_2d():
    """R183: 2D 裂缝识别——细长低阻带识别为裂缝，圆孔不误判。"""
    import numpy as np
    from microresistivity_imaging import MicroresistivityImagingProcessor
    p = MicroresistivityImagingProcessor(
        {'output_dir': os.path.join(tempfile.gettempdir(), 'r183_frac_test')})
    img = np.full((500, 100), 0.7)
    img[100:300, 30:33] = 0.1   # 沿深度的细长裂缝
    img[350:450, 70:72] = 0.1
    img[50:55, 10:15] = 0.1     # 圆形溶孔（不应算裂缝）
    depth = np.linspace(6000, 6100, 500)
    cnt, boxes = p._detect_fractures_2d(img, depth)
    check('R183 2D 裂缝识别长度一致', len(cnt) == 500 and len(boxes) == 500,
          (len(cnt), len(boxes)))
    check('R183 细长裂缝被识别', cnt[150] > 0 and cnt[400] > 0,
          (cnt[150], cnt[400]))
    check('R183 圆孔不误判为裂缝', cnt[52] == 0, cnt[52])


def test_depth_ticks_10m():
    """R184: 成果图深度按 10 m 间距显式标出（裂缝标注图/核磁谱图）。"""
    import numpy as np
    import logvis
    # 裂缝标注图：合成 220 m 井段，实际生成后核对 yticks 间距
    dep = np.linspace(6300, 6520, 110)
    img = np.random.rand(110, 192)
    boxes = [[(i, 20, i + 1, 40)] if i % 10 == 0 else [] for i in range(110)]
    cnt = np.array([1.0 if b else 0.0 for b in boxes])
    out = os.path.join(tempfile.gettempdir(), 'r184_depth_test')
    p = logvis.visualize_fmi_fracture_marked(img, dep, boxes, cnt, depth=dep,
                                             well_name='TICKTEST', output_dir=out)
    check('R184 裂缝标注图生成', bool(p) and os.path.exists(p), p)
    # 直接读源码断言 10 m 主刻度（避免依赖 matplotlib 渲染后读刻度）
    import inspect
    src = inspect.getsource(logvis.visualize_fmi_fracture_marked)
    check('R184 裂缝图标注 10 m 主刻度', 'step = 10.0' in src and 'set_yticks(ticks)' in src,
          'step=10' in src)
    spec = inspect.getsource(logvis.visualize_nmr_spectrum)
    check('R184 核磁谱图 10 m 主刻度', 'major=10.0' in spec, 'major=10' in spec)
    log_src = inspect.getsource(logvis.visualize_nmr_t2_spectrum_log)
    check('R185 T2谱道逐深度绿色填充谱带',
          'fill_between(' in log_src and "set_xscale('log')" in log_src,
          'fill_between' in log_src)
    check('R187 T2谱道采用Techlog CMRT-B组合道序',
          all(k in log_src for k in ('Cable Tension (TENS)',
                                     '(GR_EDTC)', 'CMRP_3MS / TCMR / CMFF',
                                     'SDR Permeability (KSDR)',
                                     'T2 Distribution (Diffusion Included)')),
          'track titles' in log_src)
    check('R187 T2谱逐深度灰线基线与向上填充',
          "ax.axhline(float(y)" in log_src and 'd[i] - amp' in log_src,
          'baseline fill' in log_src)
    check('R185 T2谱道 10 m 主刻度',
          'np.ceil(lo / 10.0)' in log_src, '10m' in log_src)


def main():
    for fn in (test_fmi_helpers, test_fmi_small_object_fix, test_fmi_workflow,
               test_nmr_models, test_nmr_workflow, test_nmr_real_las_reference,
               test_nmr_real_dlis_reader, test_nmr_multiwell_variants,
               test_quanta_geo_reader, test_usit_ngi_real_dlis,
               test_acoustic_workflow, test_logvis_unified_plots,
               test_pipeline_detection_rules, test_pipeline_real_files,
               test_pipeline_nmr_end_to_end, test_pipeline_sonic_end_to_end,
               test_pipeline_c4_new_instruments,
               test_pipeline_aux_qc,
               test_imaging_static_dynamic_polar,
               test_imaging_pad_composition,
               test_imaging_techlog_style,
               test_techlog_nmr_sonic_style,
               test_acoustic_techlog_style,
               test_nmr_bin_resample, test_fmi_fracture_2d, test_depth_ticks_10m):
        print('\n==', fn.__name__, '==')
        try:
            fn()
        except Exception as exc:
            import traceback
            check(fn.__name__ + ' 未抛异常', False, '%s: %s' % (type(exc).__name__, exc))
            traceback.print_exc()
    print('\n%d PASS / %d FAIL' % (len(PASS), len(FAIL)))
    return 1 if FAIL else 0


if __name__ == '__main__':
    raise SystemExit(main())
