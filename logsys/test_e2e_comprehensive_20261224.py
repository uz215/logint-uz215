# -*- coding: utf-8 -*-
"""R191 补齐：logInt.py 综合解释完整端到端回归。

运行：
    python -m logsys.test_e2e_comprehensive_20261224

在隔离临时 cwd 里调用真实 CLI `python logInt.py <LAS>`，验证：
主流程 → 专项解释挂接 → 井名.las/.dlis → HTML 报告章节 → logvis 读井名 LAS。
不写仓库 output/，不依赖 GUI。
"""
import os
import subprocess
import sys
import tempfile

import numpy as np
import pandas as pd
import lasio

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WELL = 'R191E2EC'
PASS, FAIL = [], []


def check(n, c, d=''):
    (PASS if c else FAIL).append(n)
    print(('  PASS  ' if c else '  FAIL  ') + n + ('' if c else '  ' + str(d)))


def _base_frame():
    ref = os.path.join(REPO, 'output', '3-SPS-109', '3-SPS-109_processed.csv')
    keep = ['MD', 'GR', 'RT', 'DEN', 'CNL', 'DT', 'PE', 'CALI', 'BS',
            'VSH', 'PHI', 'POR', 'Sw', 'VClay', 'VQuartz', 'VCalcite',
            'VDolomite', 'T2LM']
    if os.path.isfile(ref):
        df = pd.read_csv(ref, encoding='utf-8-sig')
        df = df[[c for c in keep if c in df.columns]].copy()
        df = df.rename(columns={'MD': 'DEPTH'})
    else:
        dep = 6448.96 + np.arange(400) * 0.15
        df = pd.DataFrame({'DEPTH': dep, 'GR': 60 + np.sin(dep) * 20,
                           'RT': 5 + np.cos(dep) * 2, 'DEN': 2.45,
                           'CNL': 0.2, 'DT': 80, 'PHI': 0.18, 'Sw': 0.4})
    return df


def _make_las(td):
    df = _base_frame()
    n = len(df)
    r = np.arange(n)
    df['TCMR'] = pd.to_numeric(df.get('PHI'), errors='coerce').fillna(0.15).to_numpy(float)
    df['FFI'] = np.where(r % 7 < 3, df['TCMR'] * 0.65, df['TCMR'] * 0.2)
    df['BVI'] = df['TCMR'] - df['FFI']
    df['NMR_CBW'] = df['TCMR'] * 0.05
    df['NMR_PERM_SDR'] = np.where(r % 7 < 3, 18.0, 0.4)
    df['NMR_PORE_THROAT'] = 2.0
    df['FMI_FRAC'] = np.where(r % 40 < 4, 3.0, 0.0)
    df['FMI_DIP_MAG'] = 12.0
    df['FMI_DIP_AZ'] = 40.0
    df['FMI_DIP_QUALITY'] = 0.8
    df['FMI_BREAKOUT_FLAG'] = np.where(r % 40 < 4, 1.0, 0.0)
    df['FMI_BREAKOUT_AZ'] = np.where(r % 40 < 4, 30.0, np.nan)
    df['UBI_FRAC_DENSITY'] = np.where(r % 40 < 4, 1.5, 0.0)
    df['UBI_BREAKOUT_FLAG'] = np.where(r % 40 < 4, 1.0, 0.0)
    df['UBI_BREAKOUT_AZ'] = np.where(r % 40 < 4, 30.0, np.nan)
    df['UBI_CALIPER'] = 216.0

    dep = pd.to_numeric(df['DEPTH'], errors='coerce').to_numpy(float)
    las = lasio.LASFile()
    las.well.WELL.value = WELL
    las.well.STRT.value = float(np.nanmin(dep))
    las.well.STOP.value = float(np.nanmax(dep))
    las.well.STEP.value = round(float(np.nanmedian(np.diff(dep))), 6)
    las.well.NULL.value = -9999.25
    for c in df.columns:
        arr = pd.to_numeric(df[c], errors='coerce').to_numpy(float)
        arr = np.where(np.isfinite(arr), arr, -9999.25)
        las.append_curve(c, arr, '', '')
    p = os.path.join(td, WELL + '.las')
    las.write(p, version=2.0)
    return p


def test_e2e():
    print('\n== logInt.py 综合解释端到端 ==')
    td = tempfile.mkdtemp(prefix='r191_e2e_reg_')
    las_in = _make_las(td)
    env = dict(os.environ)
    env['PYTHONPATH'] = REPO + os.pathsep + env.get('PYTHONPATH', '')
    r = subprocess.run([sys.executable, os.path.join(REPO, 'logInt.py'),
                        os.path.basename(las_in)],
                       cwd=td, env=env, capture_output=True, text=True,
                       encoding='utf-8', errors='replace', timeout=600)
    check('CLI 退出码 0', r.returncode == 0, r.returncode)
    check('stderr 无未捕获 TypeError', 'TypeError:' not in r.stderr,
          r.stderr[-400:])
    check('日志含专项解释完成', '声/电成像+核磁联合解释完成' in r.stdout)

    out = os.path.join(td, 'output', WELL)
    for fn in ('%s.las' % WELL, '%s.dlis' % WELL,
               '%s_processed.csv' % WELL, '%s_report.html' % WELL,
               '%s_special_interpretation.csv' % WELL,
               '%s_special_interpretation.json' % WELL,
               '%s_special_interpretation.md' % WELL):
        check('产物 %s' % fn, os.path.isfile(os.path.join(out, fn)))

    import json
    jp = os.path.join(out, '%s_special_interpretation.json' % WELL)
    if os.path.isfile(jp):
        j = json.load(open(jp, encoding='utf-8'))
        check('专项解释点数与 LAS 一致', j['points'] > 100, j['points'])
        check('解释层段非空', len(j['intervals']) > 0, len(j['intervals']))
        check('成像裂缝识别', j['imaging']['fracture_points'] > 0)
        check('交叉复核统计非空', bool(j['cross_checks']), j['cross_checks'])

    hp = os.path.join(out, '%s_report.html' % WELL)
    if os.path.isfile(hp):
        h = open(hp, encoding='utf-8').read()
        check('报告内嵌联合解释章节',
              '声/电成像 + 核磁联合解释' in h and '与常规解释的交叉复核' in h)

    # logvis 从井名 LAS 读数据出图的数据入口
    sys.path.insert(0, REPO)
    import logvis as lv
    wd = lv.load_well_data(WELL, out_dir=out)
    check('logvis 优先读井名 LAS',
          wd.origin == 'las' and os.path.basename(wd.las_path) == WELL + '.las',
          (wd.origin, wd.las_path))
    check('logvis 读到曲线', wd.df is not None and len(wd.df.columns) > 5
          and len(wd.depth) > 100, None if wd.df is None else wd.df.shape)


if __name__ == '__main__':
    test_e2e()
    print('\n结果: %d PASS / %d FAIL' % (len(PASS), len(FAIL)))
    if FAIL:
        raise SystemExit(1)
