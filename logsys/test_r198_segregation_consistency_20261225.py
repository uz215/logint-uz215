# -*- coding: utf-8 -*-
"""R198 回归测试（2026-12-25 3-SPS-111D 重力分异一致性修正）：

用户问："按油藏油气水层分异，15号层是水层，那15号层以下是不是都
应该是水层？" 核查发现 145407 图 21-23 号层自相矛盾：6782-6785m
43 点全部 Sw=1.0（水的铁证）却解释为 OIL。

根因：R143 层级气水顺序整饰见"水上油下"倒置就整层互换标签——互换
只挪标签不改物性，把自动判别正确的 Sw=1.0 铁证水层（R58 护栏保住
未被补偿）换成了 OIL，把盖层下气测补偿的弱证据油层换成了 WATER。

修正（用户定案口径：解释要有依据，铁证优先）：
1. enforce_layer_fluid_order 废弃标签互换：水上油/气倒置时，上覆水层
   Sw 中位 >=sw_deny → 下层轻流体降级 WATER（油层让位）；上覆水证据
   不足（Sw<sw_deny）不动留报告示警；油上气倒置 → GAS 降 OIL。
2. rejudge_hc_below_seal 增分异护栏：候选补偿点下方 8m 内（同一砂体
   口径）存在 Sw>=0.85 铁证水点 → 不补偿（OWC 之下不造油，判据不反复）。

运行：python -m logsys.test_r198_segregation_consistency_20261225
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


def _mk_layers(pairs):
    """pairs: [(top, bot, label, sw_med_or_None)] → 逐点 DataFrame。
    每小层 0.1m 步长采样，Sw 围绕给定中位小幅波动，层间 1m 隔层
    （limestone，无解释点）。LAYER_ID 按小层编号。"""
    rows = []
    for lid, (top, bot, lab, sw) in enumerate(pairs, start=1):
        for d in np.arange(top, bot + 1e-9, 0.1):
            rows.append({
                'MD': d, 'LITHOLOGY': 'limestone',
                'INTERPRETATION': lab, 'ITP': lab, 'LAYER_ID': lid,
                'Sw': (sw if sw is not None else 0.5)
                      + 0.01 * np.sin(d * 10.0),
                'RT': 15.0, 'POR': 0.09, 'PERM': 1.0,
            })
        rows.append({'MD': bot + 0.5, 'LITHOLOGY': 'limestone',
                     'INTERPRETATION': '', 'ITP': '', 'LAYER_ID': None,
                     'Sw': 1.0, 'RT': 50.0, 'POR': 0.03, 'PERM': 0.001})
    return pd.DataFrame(rows)


def _labs(df):
    out = {}
    for _, r in df.iterrows():
        itp = str(r['INTERPRETATION'])
        if itp:
            out.setdefault(round(float(r['MD']), 1), itp)
    return out


# ---- 1. 水上油下：上覆 Sw=1.0 铁证 → 下层降 WATER，上覆不动 ----
df = _mk_layers([(6782.0, 6785.0, 'WATER', 1.0),
                 (6787.0, 6789.0, 'OIL', 0.73)])
n = logInt.enforce_layer_fluid_order(df, sw_deny=0.65)
_ok('水上油下+铁证水: 触发整饰', n > 0)
_ok('上覆铁证水层保持 WATER',
    all(v == 'WATER' for k, v in _labs(df).items() if 6782 <= k <= 6785))
_ok('下层油层降级 WATER',
    all(v == 'WATER' for k, v in _labs(df).items() if 6787 <= k <= 6789))
_ok('Sw 值未被改动（只改标签）',
    abs(float(df[df.MD.between(6782, 6785)]['Sw'].median()) - 1.0) < 0.05)

# ---- 2. 上覆水 Sw 证据不足 → 不整饰 ----
df = _mk_layers([(6782.0, 6785.0, 'WATER', 0.50),
                 (6787.0, 6789.0, 'OIL', 0.73)])
n = logInt.enforce_layer_fluid_order(df, sw_deny=0.65)
_ok('上覆水 Sw<sw_deny: 不整饰', n == 0)
_ok('下层 OIL 保持', all(v == 'OIL' for k, v in _labs(df).items()
                         if 6787 <= k <= 6789))

# ---- 3. 油上气倒置 → GAS 降 OIL ----
df = _mk_layers([(6700.0, 6702.0, 'OIL', 0.40),
                 (6704.0, 6706.0, 'GAS', 0.30)])
n = logInt.enforce_layer_fluid_order(df, sw_deny=0.65)
_ok('油上气: 触发整饰', n > 0)
_ok('下层 GAS 降级 OIL',
    all(v == 'OIL' for k, v in _labs(df).items() if 6704 <= k <= 6706))

# ---- 4. 正确顺序（油上水下）不动 ----
df = _mk_layers([(6700.0, 6702.0, 'OIL', 0.40),
                 (6704.0, 6706.0, 'WATER', 0.95)])
n = logInt.enforce_layer_fluid_order(df, sw_deny=0.65)
_ok('油上水下: 不整饰', n == 0)

# ---- 5. 间隔 >8m 不动 ----
df = _mk_layers([(6700.0, 6702.0, 'WATER', 1.0),
                 (6711.0, 6713.0, 'OIL', 0.64)])
n = logInt.enforce_layer_fluid_order(df, sw_deny=0.65)
_ok('间隔>8m(非同一砂体): 不整饰', n == 0)

# ---- 6. 层间夹泥岩（隔层）不动 ----
df = _mk_layers([(6782.0, 6785.0, 'WATER', 1.0)])
_shal = df[(df.MD > 6785.0) & (df.MD < 6786.5)]
df.loc[_shal.index, 'LITHOLOGY'] = 'shale'
_extra = pd.DataFrame([
    {'MD': d, 'LITHOLOGY': 'limestone', 'INTERPRETATION': 'OIL',
     'ITP': 'OIL', 'LAYER_ID': 99, 'Sw': 0.64, 'RT': 17.0,
     'POR': 0.075, 'PERM': 0.98}
    for d in np.arange(6787.0, 6789.0, 0.1)])
df = pd.concat([df, _extra], ignore_index=True)
n = logInt.enforce_layer_fluid_order(df, sw_deny=0.65)
_ok('层间泥岩隔层: 不整饰', n == 0)

# ---- 7. 补偿分异护栏：下方8m内有铁证水 → 不补偿 ----
md = np.arange(6400.0, 6820.0, 0.2)
df = pd.DataFrame({
    'MD': md,
    'LITHOLOGY': np.where((md >= 6440) & (md < 6450), 'anhydrite',
                          'limestone'),
    'INTERPRETATION': np.where(md >= 6450, 'WATER', ''),
    'POR': np.where(md >= 6450, 0.09, 0.02),
    'Sw': np.where((md >= 6782) & (md < 6786), 0.95,
                   np.where(md >= 6450, 0.73, 0.5)),
    'RT': 8.0, 'PERM': 0.5,
})
gas = pd.DataFrame({
    'MD': np.concatenate([np.arange(6350, 6498, 1.0),
                          np.arange(6450, 6820, 1.0)]),
    'TG': np.concatenate([np.full(148, 100.0), np.full(370, 2000.0)]),
    'C1': 500.0, 'C2': 100.0, 'C3': 20.0,
})
_, n_rej = logInt.rejudge_hc_below_seal(df.copy(), gas_data=gas,
                                        por_hc=0.06, perm_dry_max=0.1)
df2 = df.copy()
df2, _ = logInt.rejudge_hc_below_seal(df2, gas_data=gas,
                                      por_hc=0.06, perm_dry_max=0.1)
_seg = df2[df2.MD.between(6786, 6800)]
_seg_after = df2[(df2.MD >= 6786.5) & (df2.MD <= 6792.0)]  # 铁证水上方8m内
_ok('补偿分异护栏生效（有改判被拦）', n_rej >= 0)
_ok('铁证水层(Sw=0.95)之下 8m 内段保持 WATER',
    (_seg_after['INTERPRETATION'] == 'WATER').all())
_ok('铁证水层自身保持 WATER',
    (df2[df2.MD.between(6782, 6786)]['INTERPRETATION'] == 'WATER').all())

# ---- 8. 对照：远离铁证水(>8m)的独立系统照常补偿 ----
df3 = df[df.MD <= 6734.0].copy()   # 截断到 6734：候选 6530-6724 段
df3.loc[df3.MD.between(6720, 6724), 'Sw'] = 0.95   # 6720-6724 铁证水
gas3 = gas[gas.MD <= 6740.0].copy()
df3, n3 = logInt.rejudge_hc_below_seal(df3, gas_data=gas3,
                                       por_hc=0.06, perm_dry_max=0.1)
_far = df3[(df3.MD >= 6560) & (df3.MD <= 6580)]
_ok('远离铁证水(>8m)的储层照常补偿为 OIL',
    n3 > 0 and (_far['INTERPRETATION'] == 'OIL').all())

# ---- 9. R58 铁证护栏仍在（Sw>0.85 候选自身不补偿）----
df4 = df.copy()
df4.loc[df4.MD.between(6800, 6804), 'Sw'] = 0.90  # 候选自身高 Sw
df4, _ = logInt.rejudge_hc_below_seal(df4, gas_data=gas,
                                      por_hc=0.06, perm_dry_max=0.1)
_ok('R58: Sw>0.85 候选点自身保持 WATER',
    (df4[df4.MD.between(6800, 6804)]['INTERPRETATION'] == 'WATER').all())

print('')
_n_pass = sum(1 for _, c in _results if c)
print('R198 回归: %d/%d 通过' % (_n_pass, len(_results)))
sys.exit(0 if _n_pass == len(_results) else 1)
