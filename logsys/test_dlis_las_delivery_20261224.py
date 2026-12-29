# -*- coding: utf-8 -*-
"""R190 任意 DLIS 读取编辑 + 井名 LAS/DLIS 产物 + logvis 读 LAS 出图自检。

运行：python -m logsys.test_dlis_las_delivery_20261224
"""
import os
import sys
import tempfile

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

PASS, FAIL = [], []


def check(name, cond, detail=''):
    (PASS if cond else FAIL).append(name)
    print(('  PASS  ' if cond else '  FAIL  ') + name + ('' if cond else '  ' + str(detail)))


def _make_dlis(path, n=20):
    import dliswriter
    d = dliswriter.DLISFile()
    lf = d.add_logical_file()
    lf.add_origin('ORIGIN', well_name='R190W', field_name='FIELD')
    dep = 100.0 + np.arange(n) * 0.15
    c1 = lf.add_channel('DEPTH', data=dep, units='m')
    c2 = lf.add_channel('GR', data=50.0 + np.arange(n) * 0.3, units='gAPI')
    c3 = lf.add_channel('RT', data=1.0 + np.arange(n) * 0.05, units='ohm.m')
    c4 = lf.add_channel('T2_DIST', data=np.tile(np.linspace(0.3, 3000, 8), (n, 1)),
                        units='ms')
    lf.add_frame('FRAME', channels=[c1, c2, c3, c4],
                 index_type='BOREHOLE-DEPTH', spacing=0.15)
    d.write(path)
    return path


def test_dlis_reader_editor():
    from logint.dlis_tool import DlisTool
    with tempfile.TemporaryDirectory() as td:
        src = _make_dlis(os.path.join(td, 'ANY.dlis'))
        t = DlisTool()
        df, info = t.load_dlis(src)
        check('R190 任意 DLIS 读取含 1D + 2D 通道',
              {'DEPTH', 'GR', 'RT', 'T2_DIST'}.issubset(df.columns)
              and t.diagnostics['frame_failures'] == 0
              and t.diagnostics['array_channels'] == 1, t.diagnostics)
        s1, s2 = t.curve_summary('GR'), t.curve_summary('T2_DIST')
        check('R190 曲线统计含单位与维度',
              s1['unit'] == 'gAPI' and s1['kind'] == '1D'
              and s2['unit'] == 'ms' and s2['kind'] == '2D' and s2['dim'] == 8,
              (s1, s2))
        gr0 = float(df['GR'].iloc[0])
        t2_0 = np.asarray(df['T2_DIST'].iloc[0], dtype=float).copy()
        t.modify_curve('GR', lambda a: a + 7.5)
        t.modify_curve('T2_DIST', lambda a: a * 2.0)
        t.depth_shift(0.05)
        t.rename_curve('GR', 'GR_CORR')
        t.set_curve('RT', 12.5)
        check('R190 曲线编辑（1D/2D/深度/重命名/替换）生效',
              abs(float(t.df['GR_CORR'].iloc[0]) - (gr0 + 7.5)) < 1e-6
              and np.allclose(np.asarray(t.df['T2_DIST'].iloc[0]), t2_0 * 2.0)
              and abs(float(t.df['DEPTH'].iloc[0]) - 100.05) < 1e-6
              and (t.df['RT'] == 12.5).all())
        t.restore_curve('RT')
        check('R190 曲线可恢复原值', float(t.df['RT'].iloc[0]) != 12.5)
        t.delete_curve('RT')
        check('R190 删除曲线且深度列受保护',
              'RT' not in t.df.columns and 'DEPTH' in t.df.columns)
        dst = os.path.join(td, 'ANY_mod.dlis')
        t.save_dlis(dst)
        t2 = DlisTool()
        df2, _ = t2.load_dlis(dst)
        check('R190 DLIS 真实回写保留修改与二维通道',
              'GR_CORR' in df2.columns and 'T2_DIST' in df2.columns
              and abs(float(df2['GR_CORR'].iloc[0]) - (gr0 + 7.5)) < 1e-6
              and np.allclose(np.asarray(df2['T2_DIST'].iloc[0]), t2_0 * 2.0)
              and t2.diagnostics['frame_failures'] == 0, t2.diagnostics)
        las_p, csv_p, xlsx_p = (os.path.join(td, 'o' + e)
                                for e in ('.las', '.csv', '.xlsx'))
        t.export_las(las_p)
        txt = open(las_p, encoding='utf-8', errors='replace').read()
        check('R190 LAS 导出跳过二维通道并保留曲线单位',
              'GR_CORR' in txt and 'T2_DIST' not in txt and 'gAPI' in txt)
        t.export_csv(csv_p)
        t.export_xlsx(xlsx_p)
        cdf = pd.read_csv(csv_p)
        check('R190 CSV/XLSX 二维通道序列化为 JSON 字符串',
              cdf['T2_DIST'].astype(str).str.startswith('[').all()
              and os.path.getsize(xlsx_p) > 1000)
        # 缺 dliswriter 时不能静默退化成原文件副本
        import builtins
        real_import = builtins.__import__
        def _no_writer(name, *a, **kw):
            if name == 'dliswriter':
                raise ImportError('mocked')
            return real_import(name, *a, **kw)
        builtins.__import__ = _no_writer
        try:
            failed = False
            try:
                t.save_dlis(os.path.join(td, 'should_not_exist.dlis'))
            except RuntimeError:
                failed = True
            check('R190 缺 dliswriter 时明确报错且不写未修改副本', failed)
        finally:
            builtins.__import__ = real_import


def test_well_named_delivery():
    from logsys import data_ops
    with tempfile.TemporaryDirectory() as td:
        src = os.path.join(td, 'src.csv')
        pd.DataFrame({'DEPTH': [100.0, 100.15, 100.3],
                      'GR': [30.0, 40.0, 50.0],
                      'T2': [[0.3, 1.0], [0.3, 1.0], [0.3, 1.0]]}).to_csv(src, index=False)
        r_las = data_ops.export_curves(src, td, 'R190W', fmt='las')
        r_dlis = data_ops.export_curves(src, td, 'R190W', fmt='dlis')
        check('R190 导出 LAS 按井名命名 <井名>.las',
              r_las['ok'] and os.path.basename(r_las['file']) == 'R190W.las',
              r_las)
        check('R190 导出 DLIS 按井名命名 <井名>.dlis',
              r_dlis['ok'] and os.path.basename(r_dlis['file']) == 'R190W.dlis',
              r_dlis)
        from logint.dlis_tool import DlisTool
        df, _ = DlisTool().load_dlis(r_dlis['file'])
        check('R190 井名 DLIS 可回读且保留二维数组列',
              'T2' in df.columns and 'GR' in df.columns, list(df.columns))


def test_logvis_from_las():
    import logvis as lv
    with tempfile.TemporaryDirectory() as td:
        w = 'R190W'
        las_txt = """~VERSION INFORMATION
 VERS.                  2.0: CWLS LOG ASCII STANDARD - VERSION 2.0
 WRAP.                  NO: ONE LINE PER DEPTH STEP
~WELL INFORMATION BLOCK
 WELL. %s                : WELL
 STRT.M 100.00000        : START
 STOP.M 102.00000        : STOP
 STEP.M 1.00000          : STEP
 NULL. -999.25           : NULL
~CURVE INFORMATION BLOCK
 DEPTH.M                 : DEPTH
 GR.GAPI                 : GAMMA RAY
 RT.OHMM                 : RESISTIVITY
~A  DEPTH
100.0 20.0 1.0
101.0 30.0 2.0
102.0 40.0 3.0
""" % w
        with open(os.path.join(td, w + '.las'), 'w', encoding='utf-8') as f:
            f.write(las_txt)
        with open(os.path.join(td, w + '_processed.csv'), 'w', encoding='utf-8') as f:
            f.write('MD,GR,RT\n100,99,9\n101,99,9\n102,99,9\n')
        check('R190 find_well_las 优先井名 LAS',
              os.path.basename(lv.find_well_las(td, w)) == w + '.las')
        wd = lv.load_well_data(w, out_dir=td)
        check('R190 logvis 从井名 LAS 读曲线出图',
              wd.origin == 'las' and wd.las_path.endswith(w + '.las')
              and wd.df['GR'].tolist() == [20.0, 30.0, 40.0]
              and list(wd.depth) == [100.0, 101.0, 102.0], wd.note)
        wd2 = lv.load_well_data(w, out_dir=td, prefer_las=False)
        check('R190 prefer_las=False 可回退 CSV',
              wd2.origin == 'processed' and wd2.df['GR'].tolist() == [99, 99, 99])
        # 只有 _interpreted.LAS 时兼容回退
        os.rename(os.path.join(td, w + '.las'), os.path.join(td, w + '_interpreted.LAS'))
        wd3 = lv.load_well_data(w, out_dir=td)
        check('R190 兼容 _interpreted.LAS',
              wd3.origin == 'las' and wd3.df['GR'].tolist() == [20.0, 30.0, 40.0])


def test_menu_and_gui_hook():
    src = open(os.path.join(ROOT, 'logsys', 'project_browser.py'),
               encoding='utf-8').read()
    check('R190 数据菜单 DLIS 独立入口（R201 改名 DLIS 读写）',
          'DLIS 读写…' in src and 'def _menu_dlis_tool' in src)
    check('R190 交互绘图传入井名成果 LAS',
          'find_well_las(out_dir, w.name)' in src)
    gui = open(os.path.join(ROOT, 'dlis_tool_gui.py'), encoding='utf-8').read()
    check('R190 DLIS 窗口支持编辑与回写',
          all(k in gui for k in ('apply_scale', 'replace_curve', 'shift_depth',
                                 'rename_selected', 'delete_selected',
                                 'restore_selected', 'reload_file',
                                 'self.tool.save_dlis(fp)')))


def main():
    for fn in (test_dlis_reader_editor, test_well_named_delivery,
               test_logvis_from_las, test_menu_and_gui_hook):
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
