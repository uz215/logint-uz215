# -*- coding: utf-8 -*-
"""R188 声/电成像 + 核磁联合解释自检（无需 pytest，不依赖 GUI）。

覆盖：
  - 主曲线集与三份专项 CSV 的深度对齐（不外推）
  - 核磁可动流体/渗透率分级方向、束缚水、长 T2 组分
  - 电/声裂缝双证与单证、崩落 → SHmax 正交、井径扩径
  - 与常规解释结论的交叉复核提示（不改判）
  - 层段化、CSV/JSON/MD 落盘、HTML 报告章节
  - 无专项资料安全跳过、logInt 主流程与报告挂接

运行：python -m logsys.test_special_interpretation_20261224
"""
import os
import tempfile

import numpy as np
import pandas as pd

import special_interpretation as si

PASS, FAIL = [], []


def check(name, cond, detail=''):
    (PASS if cond else FAIL).append(name)
    print(('  PASS  ' if cond else '  FAIL  ') + name + ('' if cond else '  ' + str(detail)))


def _synthetic(n=200, with_itp=True):
    i = np.arange(n)
    dep = 6400.0 + i * 0.15
    d = {
        'DEPTH': dep, 'PHI': 0.18, 'SW': 0.35,
        'TCMR': 0.18,
        'FFI': np.where(i < n // 2, 0.12, 0.03),
        'BVI': 0.05, 'NMR_CBW': 0.01, 'T2LM': 120.0,
        'NMR_PERM_SDR': np.where(i < n // 2, 25.0, 0.2),
        'NMR_PERM_COATES': np.where(i < n // 2, 22.0, 0.18),
        'NMR_PORE_THROAT': 2.0,
        'FMI_FRAC': np.where(i % 50 < 10, 3, 0),
        'FMI_DIP_MAG': 12.0, 'FMI_DIP_AZ': 40.0, 'FMI_DIP_QUALITY': 0.8,
        'FMI_BREAKOUT_FLAG': np.where(i % 50 < 10, 1, 0),
        'FMI_BREAKOUT_AZ': 20.0,
        'UBI_FRAC_DENSITY': np.where(i % 50 < 10, 1.5, 0.0),
        'UBI_BREAKOUT_FLAG': np.where(i % 50 < 10, 1, 0),
        'UBI_BREAKOUT_AZ': 20.0, 'UBI_CALIPER': 216.0,
    }
    if with_itp:
        d['INTERPRETATION'] = ['OIL'] * n
    return pd.DataFrame(d)


def test_nmr_interpretation():
    out, st = si.interpret_nmr(_synthetic())
    mfi, k, cls = out['NMR_MFI'], out['NMR_K_mD'], out['NMR_RES_CLASS']
    check('R188 MFI = FFI/TCMR 且落在 0-1',
          np.isfinite(mfi).all() and mfi.min() >= 0 and mfi.max() <= 1
          and abs(mfi[0] - 0.12 / 0.18) < 1e-9, (mfi[0], mfi[-1]))
    check('R188 高可动流体段 MFI/K 均高于高束缚水段',
          mfi[0] > mfi[-1] and k[0] > k[-1], (mfi[0], mfi[-1], k[0], k[-1]))
    check('R188 分级含好储层与低效储层',
          st['class_counts'].get('有效储层（好）', 0) == 100
          and st['class_counts'].get('低效/致密', 0) == 100, st['class_counts'])
    check('R188 束缚水占比 + 可动流体占比 ≈ 1（±CBW/孔隙度口径）',
          abs(float(out['NMR_BVI_FRAC'][0] + mfi[0]) - 1.0) < 0.12,
          float(out['NMR_BVI_FRAC'][0] + mfi[0]))
    # 未标定 K 时按可动流体单独分级，不冒充 mD
    d2 = _synthetic(40).drop(columns=['NMR_PERM_SDR', 'NMR_PERM_COATES'])
    _, st2 = si.interpret_nmr(d2)
    check('R188 无渗透率模型时不做 mD 分级',
          st2['permeability_model_available'] is False
          and any('未标定' in s for s in st2['class_counts']), st2['class_counts'])
    ch = si.cross_check(_synthetic(), out, si.interpret_imaging(_synthetic())[0])
    check('R188 油气层低可动流体/低渗透率触发复核',
          '油气层但可动流体偏低' in ch['check_counts']
          and '油气层但渗透率过低' in ch['check_counts'], ch['check_counts'])


def test_imaging_interpretation():
    df = _synthetic()
    out, st = si.interpret_imaging(df)
    conf = out['IMG_FRAC_CONF']
    check('R188 电+声同深度命中判双证高置信',
          st['fracture_high_conf_points'] == 40
          and conf[0] == '双证（张开裂缝高置信）', st['confidence_counts'])
    only_fmi = df.drop(columns=[c for c in df.columns if c.startswith('UBI_')])
    o3, s3 = si.interpret_imaging(only_fmi)
    check('R188 单证标注需排除的假象',
          any('单证（电成像' in str(x) for x in o3['IMG_FRAC_CONF']),
          s3['confidence_counts'])
    check('R188 SHmax = 崩落方位 + 90°（轴向）',
          abs((st['shmax_az_deg'] or 0) - 110.0) < 0.1
          and np.allclose(out['IMG_SHMAX_AZ'][:10], 110.0), st['shmax_az_deg'])
    check('R188 轴向方位圆形平均集中度合理',
          0.0 <= st['shmax_concentration'] <= 1.0 and st['shmax_concentration'] > 0.9,
          st['shmax_concentration'])
    check('R188 平均倾角/方位来自质量合格点',
          abs((st['dip_mean_deg'] or 0) - 12.0) < 0.1
          and abs((st['dip_az_deg'] or 0) - 40.0) < 0.1, st)
    # 扩径：井径超中位 10%
    d2 = _synthetic(40)
    d2.loc[0:5, 'UBI_CALIPER'] = 250.0
    o2, s2 = si.interpret_imaging(d2)
    check('R188 扩径段识别且触发井壁稳定复核',
          s2['overgauge_points'] >= 6 and int(o2['IMG_OVERGAUGE'][0]) == 1,
          s2['overgauge_points'])
    ch = si.cross_check(df, si.interpret_nmr(df)[0], out)
    check('R188 油气层 + 双证裂缝触发裂缝型储层提示',
          ch['check_counts'].get('裂缝型油气层', 0) == 40
          and (ch['SPECIAL_INTERPRETATION'][:10] == '裂缝型有效储层').all(),
          ch['check_counts'])


def test_alignment_and_outputs():
    with tempfile.TemporaryDirectory() as td:
        well = 'R188W'
        base = _synthetic()
        # 主曲线集只留常规列；专项成果放三份独立 CSV（深度网格更粗）
        base[['DEPTH', 'PHI', 'SW', 'INTERPRETATION']].to_csv(
            os.path.join(td, well + '_processed.csv'), index=False, encoding='utf-8-sig')
        nmr = base[['DEPTH', 'TCMR', 'FFI', 'BVI', 'NMR_CBW', 'T2LM',
                    'NMR_PERM_SDR', 'NMR_PORE_THROAT']].iloc[::2].reset_index(drop=True)
        nmr.to_csv(os.path.join(td, well + '_nmr_results_latest.csv'),
                   index=False, encoding='utf-8-sig')
        fmi = base[['DEPTH', 'FMI_FRAC', 'FMI_DIP_MAG', 'FMI_DIP_AZ',
                    'FMI_DIP_QUALITY', 'FMI_BREAKOUT_FLAG', 'FMI_BREAKOUT_AZ']] \
            .iloc[::4].reset_index(drop=True)
        fmi = fmi.rename(columns={'FMI_FRAC': 'Fracture_Count',
                                  'FMI_DIP_MAG': 'dip_mag',
                                  'FMI_BREAKOUT_AZ': 'breakout_az'})
        fmi.to_csv(os.path.join(td, well + '_fmi_results.csv'),
                   index=False, encoding='utf-8-sig')
        ubi = base[['DEPTH', 'UBI_FRAC_DENSITY', 'UBI_BREAKOUT_FLAG',
                    'UBI_BREAKOUT_AZ', 'UBI_CALIPER']].iloc[::3].reset_index(drop=True)
        ubi.to_csv(os.path.join(td, well + '_ubi_results.csv'),
                   index=False, encoding='utf-8-sig')
        r = si.run_special_interpretation(well, td)
        check('R188 三份专项 CSV 按主深度网格对齐',
              r is not None and r['points'] == 200
              and {'nmr', 'fmi', 'ubi'}.issubset(r['sources']),
              None if r is None else r['sources'])
        check('R188 定性列 INTERPRETATION 未被数值化丢弃',
              r and r['cross_checks'].get('油气层但可动流体偏低', 0) > 0,
              None if r is None else r['cross_checks'])
        check('R188 双证裂缝仍能从异构列名还原',
              r and r['imaging']['fracture_high_conf_points'] >= 30,
              None if r is None else r['imaging']['fracture_high_conf_points'])
        check('R188 解释层段含顶底深与结论',
              bool(r['intervals']) and all(
                  s['bottom_m'] > s['top_m'] and s['conclusion']
                  for s in r['intervals']), r['intervals'][:2])
        check('R188 CSV/JSON/MD 三份成果落盘',
              all(os.path.isfile(p) and os.path.getsize(p) > 200
                  for p in r['files'].values()), r['files'])
        detail = pd.read_csv(r['files']['csv'], encoding='utf-8-sig')
        need = {'NMR_MFI', 'NMR_K_mD', 'NMR_RES_CLASS', 'IMG_FRAC_SCORE',
                'IMG_FRAC_CONF', 'IMG_SHMAX_AZ', 'SPECIAL_INTERPRETATION',
                'CROSS_CHECK'}
        check('R188 逐深度明细列齐备', need.issubset(detail.columns), list(detail.columns))
        html = si.build_report_section({'special_interpretation': r})
        check('R188 报告章节含核磁/裂缝/SHmax/交叉复核',
              all(k in html for k in ('声/电成像 + 核磁联合解释', '核磁储层有效性',
                                      'SHmax', '解释层段', '交叉复核')), html[:200])
        check('R188 报告章节在无专项结果时为空',
              si.build_report_section({}) == '' and
              si.build_report_section({'special_interpretation': None}) == '')


def test_skip_and_hook():
    import inspect
    with tempfile.TemporaryDirectory() as td:
        # 只有常规曲线 / 只有 T2LM 参考曲线 → 安全跳过
        pd.DataFrame({'DEPTH': np.arange(50) * 0.15, 'PHI': 0.1,
                      'INTERPRETATION': ['WATER'] * 50}).to_csv(
            os.path.join(td, 'N_processed.csv'), index=False)
        check('R188 无专项资料返回 None',
              si.run_special_interpretation('N', td) is None)
        pd.DataFrame({'DEPTH': np.arange(50) * 0.15, 'T2LM': 80.0}).to_csv(
            os.path.join(td, 'T_processed.csv'), index=False)
        check('R188 仅 T2LM 参考曲线不触发空解释章节',
              si.run_special_interpretation('T', td) is None)
        check('R188 无资料时不落盘空成果',
              not any('special_interpretation' in f for f in os.listdir(td)))
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = open(os.path.join(root, 'logInt.py'), encoding='utf-8').read()
    check('R188 logInt 主工作流挂接联合解释',
          'run_special_interpretation' in src and
          "self.results['special_interpretation'] = _si" in src)
    check('R188 报告生成器挂接解释章节',
          'build_report_section' in src and '{_special_html}' in src)
    check('R188 解释模块不依赖 GUI/matplotlib',
          all(k not in open(os.path.join(root, 'special_interpretation.py'),
                            encoding='utf-8').read()
              for k in ('matplotlib.pyplot', 'PyQt', 'tkinter')))


def main():
    for fn in (test_nmr_interpretation, test_imaging_interpretation,
               test_alignment_and_outputs, test_skip_and_hook):
        print('\n==', fn.__name__, '==')
        try:
            fn()
        except Exception as exc:
            import traceback
            check(fn.__name__ + ' 未抛异常', False,
                  '%s: %s' % (type(exc).__name__, exc))
            traceback.print_exc()
    print('\n%d PASS / %d FAIL' % (len(PASS), len(FAIL)))
    return 1 if FAIL else 0


if __name__ == '__main__':
    raise SystemExit(main())
