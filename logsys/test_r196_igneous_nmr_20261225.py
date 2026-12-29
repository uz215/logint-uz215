# -*- coding: utf-8 -*-
"""R196 回归测试（2026-12-25 3-SPS-111D 综合解释修正）：

1. 无效曲线剔除不再误删矿物体积证据列（VOL_*）：VOL_BASALT 这类
   "信号只集中在短井段"（全井 P5=P95=0）的列曾被"直线"判据整列删除，
   导致 6912m 以下火成岩证据丢失、被元素主控误判灰岩并解释出 3 层假 OIL。
2. 曲线语义纠偏：VOL_BASALT 交付描述误标 "Monazite Volume Fraction"
   （独居石）时按助记符改回玄武岩语义。
3. 综合图核磁道：has_nmr=True 时 cmpt 布局含 NMR 道，False 时无。

运行：python -m logsys.test_r196_igneous_nmr_20261225
"""
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_STDOUT0 = sys.stdout  # logInt import 期间可能安装输出捕获，先留底
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import logInt  # noqa: E402
import logvis  # noqa: E402

sys.stdout = _STDOUT0

_results = []


def _ok(name, cond):
    _results.append((name, bool(cond)))
    print('  %s %s' % ('PASS' if cond else 'FAIL', name))


def main():
    print('== R196 无效曲线剔除保护 VOL_* ==')
    n = 5000
    rng = np.random.default_rng(7)
    md = 6239.0 + np.arange(n) * 0.076
    df = pd.DataFrame({
        'MD': md,
        'GR': rng.uniform(30, 120, n),
        # 玄武岩证据：全井 96% 为 0，仅最后 4% 有值 → P5=P95=0（旧判据误删）
        'VOL_BASALT': np.concatenate([np.zeros(int(n * 0.96)),
                                      np.full(n - int(n * 0.96), 0.7)]),
        # 真直线列：应照删
        'TPOR': np.zeros(n),
    })
    out = logInt.drop_invalid_curves(df)
    _dropped = dict(getattr(out, 'attrs', {}).get('dropped_curves') or {})
    _ok('VOL_BASALT（尾部信号）不再被直线判据删除',
        'VOL_BASALT' not in _dropped and 'VOL_BASALT' in out.columns)
    _ok('真直线列 TPOR 照常删除', 'TPOR' in _dropped)

    print('== R196 曲线语义纠偏（Monazite → 玄武岩） ==')
    dl = logInt.DataLoader.__new__(logInt.DataLoader)
    fake_las = types.SimpleNamespace(curves=[
        types.SimpleNamespace(mnemonic='VOL_BASALT', unit='V/V',
                              descr='Monazite Volume Fraction'),
        types.SimpleNamespace(mnemonic='MBVM', unit='PU',
                              descr='MR moveable fluids'),
    ])
    sem = dl._mine_curve_semantics(fake_las)
    _bas = str(sem.get('VOL_BASALT', {}).get('desc', ''))
    _ok('VOL_BASALT 描述已纠偏为玄武岩',
        '玄武岩' in _bas and 'monazite' not in _bas.lower())
    _ok('MBVM 识别出核磁语义', 'nmr' in sem.get('MBVM', {}).get('tags', []))

    print('== R196 综合图核磁道布局 ==')
    tpl = logvis.load_plot_template('cmpt') or {}
    base = {'has_res_trad': True, 'has_res_array': False, 'has_gas': False,
            'has_calib': False}
    ids_on = [t for t, _ in logvis.resolve_track_layout(
        tpl, 'cmpt', dict(base, has_nmr=True), gas_track_width=1.0)[0]]
    ids_off = [t for t, _ in logvis.resolve_track_layout(
        tpl, 'cmpt', dict(base, has_nmr=False), gas_track_width=1.0)[0]]
    _ok('has_nmr=True 布局含 NMR 道且位于 SWPOR 之后', 'NMR' in ids_on
        and ids_on.index('NMR') == ids_on.index('SWPOR') + 1)
    _ok('has_nmr=False 布局不含 NMR 道', 'NMR' not in ids_off)

    n_pass = sum(1 for _, ok in _results if ok)
    print('结果: %d 通过, %d 失败' % (n_pass, len(_results) - n_pass))
    return 0 if n_pass == len(_results) else 1


if __name__ == '__main__':
    sys.exit(main())
