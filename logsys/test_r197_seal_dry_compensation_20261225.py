# -*- coding: utf-8 -*-
"""R197 回归测试（2026-12-25 3-SPS-111D 15/16 号层"掏层"修正 + R197b 模板三原则）：

连续油层被从底部掏出干层岛的根因：旧干层规则按孔隙度带切分
（POR∈[0.06,0.10) 且 Sw<0.65 → DRY），与产能无关。16 号层
(6670.24-6672.00m) PHI 9.1-9.8% 落进孔隙度带、Sw 0.49-0.63 进不了
WATER/OIL 规则 → 逐点判 DRY；该段 C1≈10x 盖层上背景窗、PERM 0.9-5.6mD
比上下油层还好、无电阻率台阶、Sw 不升反降——没有任何流体界面或产能
证据。用户定案："干层要看渗透率很低，出不了油，那就是干层"；
"水层是高SW没错，但高SW也是算出来的，调整要有依据，不能盲目，要建立
油气水的模板，三原则（距离、相似性，反向惩罚）比较，加上约束条件来
解释，每口井解释完必须要有油气水图版"。

修正（全在 logInt.py / logvis.py）：
1. DRY 规则改产能口径：POR>=por_hc 且 PERM<perm_dry_max(默认 0.1mD)；
   Sw 不再进干层判据；PERM 缺测不判干层（老井行为不变）。
2. 水层不加 PERM deny（用户定案：不能盲目）——无产能段由约束1承担。
3. 逐点判别 = 约束条件（产能→DRY；高Sw→WATER）+ 油气水模板三原则
   （classify_by_template：距离/相似性/反向惩罚），未命中不解释（R33）。
4. rejudge_hc_below_seal 只动 WATER 族 + 产能护栏（PERM<perm_dry_max
   的 WATER 点不补偿——气测异常只证明含烃，不能把致密段改成油层）。
5. 油气水交会图叠加深模板锚点（★）与约束线（虚线）= 解释依据图版。

运行：python -m logsys.test_r197_seal_dry_compensation_20261225
"""
import os
import sys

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
    """合成井数据：盖层 6440-6450m，其下储层含 WATER(6460-6470)与
    OIL(6480-6490)段；盖层上留 DRY 段(6410-6420)不动。"""
    md = np.arange(6400.0, 6700.0, 0.076)
    lith = np.where(md < 6440.0, 'limestone',
                    np.where(md < 6450.0, 'anhydrite', 'limestone'))
    itp = np.where(md < 6440.0, 'OIL', '')
    itp = np.where((md >= 6410) & (md < 6420), 'DRY', itp)
    itp = np.where((md >= 6460) & (md < 6470), 'WATER', itp)
    itp = np.where((md >= 6480) & (md < 6490), 'OIL', itp)
    df = pd.DataFrame({
        'MD': md,
        'LITHOLOGY': lith,
        'INTERPRETATION': itp,
        'POR': np.where(md >= 6440, 0.095, 0.02),
        'PERM': np.where(md >= 6440, 1.5, 0.02),
        'Sw': 0.8,
        'RT': 12.0,
    })
    gas = pd.DataFrame({
        'MD': md,
        'TG': np.where(md >= 6440, 2600.0, 400.0),  # 盖层下全部气测异常
    })
    return df, gas


def main():
    print('== R197b 模板三原则（classify_by_template） ==')
    tpl = logInt.build_fluid_templates(None)
    # 16 号层现场值：PHI 0.0957 / PERM 1.0-5.6 / Sw 0.504 / RT 17.13
    r16 = logInt.classify_by_template(0.504, 0.0957, 17.13, perm_v=1.0,
                                      templates=tpl)
    _ok('16 号层参数 → 模板判 OIL（不再 DRY）',
        r16 is not None and r16[0] == 'OIL')
    rtight = logInt.classify_by_template(0.504, 0.0957, 17.13, perm_v=0.05,
                                         templates=tpl)
    _ok('PERM 0.05mD(无产能) → 油气模板反向惩罚，无有效候选或归非油气',
        rtight is None or rtight[0] in ('DRY', 'WATER'))
    rgas = logInt.classify_by_template(0.29, 0.10, 103.0, perm_v=2.0,
                                       templates=tpl)
    _ok('低 Sw 高 RT(103) → GAS（RT>rt_gas 约束满足）',
        rgas is not None and rgas[0] == 'GAS')
    rgas2 = logInt.classify_by_template(0.29, 0.10, 40.0, perm_v=2.0,
                                        templates=tpl)
    _ok('RT 40(<rt_gas=50) 不允许模板顺带成气',
        rgas2 is None or rgas2[0] != 'GAS')
    rpen = logInt.classify_by_template(0.80, 0.095, 30.0, perm_v=2.0,
                                       templates=tpl)
    _ok('Sw 0.80 距 OIL 锚点近但反向惩罚 → 不判油气',
        rpen is None or rpen[0] in ('WATER', 'DRY'))
    rnone = logInt.classify_by_template(np.nan, 0.10, 30.0, perm_v=2.0,
                                        templates=tpl)
    _ok('Sw 缺测 → None（依据不足，R33）', rnone is None)

    print('== R197 干层产能口径（规则表=约束口径文档） ==')
    rules = logInt.build_interpretation_rules(None)
    rtight2 = logInt.match_interpretation_rules(0.504, 0.0957, 17.13,
                                                perm_v=0.05, rules=rules)
    _ok('POR 0.096 但 PERM 0.05mD → 规则表 DRY（产能口径）',
        rtight2 is not None and rtight2[0] == 'DRY')
    rwt = logInt.match_interpretation_rules(0.80, 0.095, 12.0,
                                            perm_v=2.0, rules=rules)
    _ok('高 Sw 有产能 → WATER（R84，无盲目 deny）',
        rwt is not None and rwt[0] == 'WATER')
    ro = logInt.match_interpretation_rules(0.30, 0.10, 40.0,
                                           perm_v=2.0, rules=rules)
    _ok('低 Sw 高 RT → OIL（R196 前回归）',
        ro is not None and ro[0] == 'OIL')

    print('== R197 盖层下油气补偿（WATER 族 + 产能护栏） ==')
    df, gas = _mk_data()
    out, n = logInt.rejudge_hc_below_seal(df, gas_data=gas, por_hc=None,
                                          perm_dry_max=None)
    itp = out['INTERPRETATION'].astype(str).str.upper().str.strip()
    md = out['MD'].astype(float)
    _ok('盖层下有产能 WATER 段改判 OIL', n > 0 and
        (itp[(md >= 6460) & (md < 6470)] == 'OIL').all())
    _ok('盖层上 DRY 不受影响',
        (itp[(md >= 6410) & (md < 6420)] == 'DRY').all())

    df2, _ = _mk_data()
    df2.loc[(df2['MD'] >= 6460) & (df2['MD'] < 6470), 'PERM'] = 0.05
    out2, n2 = logInt.rejudge_hc_below_seal(df2, gas_data=gas, por_hc=None,
                                            perm_dry_max=None)
    itp2 = out2['INTERPRETATION'].astype(str).str.upper().str.strip()
    md2 = out2['MD'].astype(float)
    _ok('PERM<0.1 的 WATER 点不补偿（无产能致密段保持原判）',
        (itp2[(md2 >= 6460) & (md2 < 6470)] == 'WATER').all())

    df3, _ = _mk_data()
    gas3 = gas.copy()
    gas3['TG'] = 400.0  # 全井无气测异常
    out3, n3 = logInt.rejudge_hc_below_seal(df3, gas_data=gas3, por_hc=None,
                                            perm_dry_max=None)
    _ok('无气测异常 → 零改判', n3 == 0)

    df4, _ = _mk_data()
    df4.loc[(df4['MD'] >= 6460) & (df4['MD'] < 6470), 'RT'] = 0.5
    out4, n4 = logInt.rejudge_hc_below_seal(df4, gas_data=gas, por_hc=None,
                                            perm_dry_max=None)
    itp4 = out4['INTERPRETATION'].astype(str).str.upper().str.strip()
    md4 = out4['MD'].astype(float)
    _ok('RT<1.0（水的铁证）保持 WATER（R58 回归）',
        (itp4[(md4 >= 6460) & (md4 < 6470)] == 'WATER').all())

    print('== R197 截止值与模板链路 ==')
    cut = logInt._norm_cutoffs({'perm_dry_max': 0.2, 'por_dry_max': ''})
    _ok('perm_dry_max 井级覆盖生效', cut.get('perm_dry_max') == 0.2)
    r20 = logInt.build_interpretation_rules(cut)
    _pd = [r for r in r20 if r['key'] == 'DRY'][0]
    _thr = [t for c, o, t in _pd['must'] if c == 'PERM']
    _ok('规则表 PERM 阈值随井级截止值替换', _thr == [0.2])
    tpl2 = logInt.build_fluid_templates({'OIL': {'RT': 45.0}})
    _ok('模板 info.json 覆盖生效（OIL RT 45）',
        tpl2['OIL']['RT'] == 45.0 and tpl2['GAS']['RT'] == 50.0)

    n_pass = sum(1 for _n, _c in _results if _c)
    print('== R197 完成: %d/%d 通过 ==' % (n_pass, len(_results)))
    return 0 if n_pass == len(_results) else 1


if __name__ == '__main__':
    sys.exit(main())
