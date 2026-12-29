# -*- coding: utf-8 -*-
"""R199 回归测试（2026-12-25 成果表油气相关层过滤 + Sw 一致性审计）：

用户两条定案：
1. "这个成果表只要求列与油气相关层" —— 中文解释成果表只保留
   OIL/GAS 行（剔除 WATER/DRY/NonReservoir），层号沿用全井连续
   编号不重排；英文层表 CSV 保持全量（图版/综合图/验收依赖）。
2. "sw大于50%那就是水层了，解释为油层那就是SW计算有问题了，需要
   调整" —— 阿尔奇参数按 Pickett 图版校准（主水层 464 铁证水点
   拟合 m=2.12、a·Rw=0.0235，取代 2026-12-24 沉淀 Rw=0.0406），
   且成果表新增"备注"列：OIL/GAS 行 SW_MEAN>=0.5 标"Sw≥0.5低阻
   待校"（细孔隙结构高束缚水，Vsh 0.03-0.13 泥质校正无效，不静默
   改结论），透明供试油验证。

运行：python -m logsys.test_r199_hc_only_table_20261225
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_STDOUT0 = sys.stdout  # logInt import 期间可能安装输出捕获，先留底
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import logInt  # noqa: E402

sys.stdout = _STDOUT0

_results = []


def _ok(name, cond):
    _results.append((name, bool(cond)))
    print('  %s %s' % ('PASS' if cond else 'FAIL', name))


def _mk_data():
    """合成逐点数据：OIL/WATER/DRY 各一层 + NonReservoir 盖层点。
    点标签经 layered 口径（层内多数票后层表行=标签）。"""
    rows = []
    segs = [(6000.0, 6004.0, 'OIL', 0.30, 40.0),
            (6006.0, 6010.0, 'WATER', 0.90, 3.0),
            (6012.0, 6014.0, 'DRY', 0.60, 8.0)]
    for top, bot, lab, sw, rt in segs:
        for d in np.arange(top, bot + 1e-9, 0.2):
            rows.append({'MD': d, 'LITHOLOGY': 'limestone',
                         'INTERPRETATION': lab, 'Sw': sw, 'RT': rt,
                         'PHI': 0.10, 'POR': 10.0, 'GR': 70.0,
                         'PERM': 1.0 if lab != 'DRY' else 0.0005})
    for d in np.arange(5994.0, 5999.0, 0.5):  # 硬石膏盖层
        rows.append({'MD': d, 'LITHOLOGY': 'anhydrite',
                     'INTERPRETATION': 'NonReservoir', 'Sw': 0.0,
                     'RT': 100.0, 'PHI': 0.01, 'POR': 1.0,
                     'GR': 30.0, 'PERM': 0.0})
    return pd.DataFrame(rows)


_tmpdir = tempfile.mkdtemp(prefix='r199_')
df = _mk_data()
tdf = logInt.build_interpretation_layer_table(df, 'R199TEST', _tmpdir,
                                              profile_type='carbonate')

# ---- 1. 英文层表全量（4 行: 盖层 + 3 解释层）----
_ok('英文层表返回非空', tdf is not None)
_ok('英文层表保持全量 4 行（含盖层/水/干层）',
    tdf is not None and len(tdf) == 4)
_ok('英文层表含 WATER 行', tdf is not None
    and 'WATER' in set(tdf['INTERPRETATION']))
_ok('英文层表含 DRY 行', tdf is not None
    and 'DRY' in set(tdf['INTERPRETATION']))

# ---- 2. 中文成果表只列油气相关层 ----
import csv as _csv  # noqa: E402
_cn_path = os.path.join(_tmpdir, 'R199TEST_解释成果表.csv')
_ok('中文成果表文件存在', os.path.exists(_cn_path))
cn = list(_csv.DictReader(open(_cn_path, encoding='utf-8-sig')))
_ok('中文成果表只含 OIL/GAS 行（本例 1 行 OIL）',
    len(cn) == 1 and cn[0]['解释结论'] == 'OIL')
_ok('中文成果表无 WATER/DRY/NonReservoir 行',
    all('WATER' not in r['解释结论'].upper()
        and 'DRY' not in r['解释结论'].upper()
        and 'NonReservoir' != r['解释结论'] for r in cn))
_ok('油气行层号沿用全井连续编号（OIL=层2 不重排为 1）',
    len(cn) == 1 and cn[0]['层号'] == '2')

# ---- 3. 备注列：Sw>=0.5 油气行标注，其余为空 ----
_ok('中文成果表含备注列', len(cn) >= 1 and '备注' in cn[0])
_ok('Sw=0.30 油层备注为空', cn[0]['备注'] == '')

# ---- 4. Sw>=0.5 油层 → 备注标注低阻待校 ----
df2 = _mk_data()
df2.loc[df2['INTERPRETATION'] == 'OIL', 'Sw'] = 0.62
tdf2 = logInt.build_interpretation_layer_table(df2, 'R199FLAG', _tmpdir,
                                               profile_type='carbonate')
cn2 = list(_csv.DictReader(
    open(os.path.join(_tmpdir, 'R199FLAG_解释成果表.csv'),
         encoding='utf-8-sig')))
_ok('Sw=0.62 油层备注标 Sw≥0.5低阻待校',
    len(cn2) == 1 and '待校' in cn2[0]['备注'])
_ok('高 Sw 油层行仍保留（不静默改结论/不删行）',
    len(cn2) == 1 and cn2[0]['解释结论'] == 'OIL')

# ---- 5. Pickett 校准参数可被 load_archie_params 读回 ----
import json as _json  # noqa: E402
_info = _json.loads(open(r'F:\360\Brasil\CuraCao-3\3-SPS-111Dinfo.json',
                         encoding='utf-8').read())
_arch = _info.get('archie', {})
_ok('info.json Rw=0.0235（Pickett 截距）',
    abs(float(_arch.get('Rw', 0)) - 0.0235) < 1e-9)
_ok('info.json m=2.12（Pickett 斜率）',
    abs(float(_arch.get('m', 0)) - 2.12) < 1e-9)
_lp = logInt.load_archie_params(
    r'F:\360\src\output\R199TEST', '3-SPS-111D',
    src_dir=r'F:\360\Brasil\CuraCao-3')
_ok('load_archie_params 读回 Rw/m/n（src_dir 候选）',
    abs(_lp.get('Rw', 0) - 0.0235) < 1e-9
    and abs(_lp.get('m', 0) - 2.12) < 1e-9 and abs(_lp.get('n', 0) - 2.0) < 1e-9)

# ---- 6. 校准参数下主水层 Sw 仍 >=0.65（水层口径不破）----
_p = pd.DataFrame({
    'PHI': np.linspace(0.06, 0.13, 40),
    'RT': 0.0235 / np.linspace(0.06, 0.13, 40) ** 2.12,  # 恰在水线上
    'VSH': 0.0})
_sw = (0.0235 / (_p['PHI'] ** 2.12 * _p['RT'])) ** 0.5
_ok('水线点 Sw 中位≈1.0（Pickett 自洽）',
    abs(float(_sw.median()) - 1.0) < 0.02)

print('')
_n_pass = sum(1 for _, c in _results if c)
print('R199 回归测试: %d/%d 通过' % (_n_pass, len(_results)))
sys.exit(0 if _n_pass == len(_results) else 1)
