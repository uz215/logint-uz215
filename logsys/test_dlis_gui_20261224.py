# -*- coding: utf-8 -*-
"""R190 补齐：DLIS 工具窗 GUI 与数据菜单入口实测自检。

运行（无头桌面均可）：
    QT_QPA_PLATFORM=offscreen python -m logsys.test_dlis_gui_20261224

注意：必须先 import logsys.qtgui 触发 fitz 预加载，再创建 QApplication；
否则 onnxruntime C 扩展与 Qt DLL 冲突导致 access violation。
"""
import os
import sys
import tempfile

import numpy as np
import dliswriter

from logsys import qtgui as _qg
_app = _qg.get_app()
_qg.info = lambda *a, **k: None
_qg.warn = lambda *a, **k: None
_qg.error = lambda *a, **k: print('GUI_ERR', a)

import dlis_tool_gui as g
from logint.dlis_tool import DlisTool

PASS, FAIL = [], []


def check(n, c, d=''):
    (PASS if c else FAIL).append(n)
    print(('  PASS  ' if c else '  FAIL  ') + n + ('' if c else '  ' + str(d)))


def _make_dlis(path):
    d = dliswriter.DLISFile()
    lf = d.add_logical_file()
    lf.add_origin('ORIGIN', well_name='ANY-WELL', field_name='FIELD')
    dep = 100.0 + np.arange(20) * 0.15
    c1 = lf.add_channel('DEPTH', data=dep, units='m')
    c2 = lf.add_channel('GR', data=50.0 + np.arange(20) * 0.3, units='gAPI')
    c3 = lf.add_channel('T2_DIST',
                        data=np.tile(np.linspace(0.3, 3000, 8), (20, 1)),
                        units='ms')
    lf.add_frame('FRAME', channels=[c1, c2, c3],
                 index_type='BOREHOLE-DEPTH', spacing=0.15)
    d.write(path)


def _curves(w):
    return [w.curve_list.item(i).text() for i in range(w.curve_list.count())]


def _sel(w, name):
    for i in range(w.curve_list.count()):
        if w.curve_list.item(i).text().startswith(name):
            w.curve_list.setCurrentRow(i)
            return True
    return False


def test_window():
    print('\n== DLIS 工具窗：任意文件读取 / 编辑 / 回写 ==')
    td = tempfile.mkdtemp(prefix='r190_gui_test_')
    src = os.path.join(td, 'ANY-WELL.dlis')
    _make_dlis(src)
    w = g.DlisToolWindow(init_file=src)
    check('预填任意 DLIS', w.in_file == src)
    check('二维通道标记', _curves(w) == ['DEPTH', 'GR', 'T2_DIST [2D]'], _curves(w))
    check('读取诊断含帧/二维通道',
          '二维通道 1' in w.diag_label.text() and '帧失败 0' in w.diag_label.text(),
          w.diag_label.text())
    check('井信息展示', 'ANY-WELL' in w.info_text.toPlainText())

    _sel(w, 'GR')
    w.offset_entry.setText('7.5')
    w.apply_offset()
    check('应用偏移', abs(w.tool.df['GR'].iloc[0] - 57.5) < 1e-6)
    check('统计标签同步', 'GR [1D]' in w.stat_label.text() and 'gAPI' in w.stat_label.text())

    w.offset_entry.setText('2')
    w.apply_scale()
    check('应用缩放', abs(w.tool.df['GR'].iloc[0] - 115.0) < 1e-6)

    w.offset_entry.setText('9')
    w.replace_curve()
    check('替换曲线', abs(w.tool.df['GR'].iloc[0] - 9.0) < 1e-6)

    w.offset_entry.setText('0.05')
    w.shift_depth()
    check('深度平移', abs(w.tool.df['DEPTH'].iloc[0] - 100.05) < 1e-6)

    w.rename_entry.setText('GR_CORR')
    w.rename_selected()
    check('重命名并刷新列表', _curves(w) == ['DEPTH', 'GR_CORR', 'T2_DIST [2D]'], _curves(w))
    check('重命名后统计同步', 'GR_CORR [1D]' in w.stat_label.text())

    _sel(w, 'GR_CORR')
    w.restore_selected()
    check('重命名后恢复原值', abs(w.tool.df['GR_CORR'].iloc[0] - 50.0) < 1e-6,
          w.tool.df['GR_CORR'].iloc[0])

    _sel(w, 'T2_DIST')
    w.offset_entry.setText('3')
    w.apply_scale()
    check('二维通道缩放', '维度 8' in w.stat_label.text(), w.stat_label.text())
    check('二维通道值已改',
          abs(np.asarray(w.tool.df['T2_DIST'].iloc[0])[0] - 0.9) < 1e-6)

    _sel(w, 'T2_DIST')
    w.delete_selected()
    check('删除曲线', _curves(w) == ['DEPTH', 'GR_CORR'], _curves(w))
    w.reload_file()
    check('重新读取恢复原文件', _curves(w) == ['DEPTH', 'GR', 'T2_DIST [2D]'], _curves(w))

    _sel(w, 'GR')
    w.offset_entry.setText('7.5')
    w.apply_offset()
    w.offset_entry.setText('0.05')
    w.shift_depth()
    dst = os.path.join(td, 'ANY-WELL_mod.dlis')
    w.tool.save_dlis(dst)
    t2 = DlisTool()
    df2, _ = t2.load_dlis(dst)
    check('DLIS 真实回写含修改',
          list(df2.columns) == ['DEPTH', 'GR', 'T2_DIST']
          and abs(df2['GR'].iloc[0] - 57.5) < 1e-6
          and abs(df2['DEPTH'].iloc[0] - 100.05) < 1e-6,
          (list(df2.columns), df2['GR'].iloc[0], df2['DEPTH'].iloc[0]))
    check('回写保留二维通道',
          np.asarray(df2['T2_DIST'].iloc[0]).shape == (8,)
          and abs(np.asarray(df2['T2_DIST'].iloc[0])[0] - 0.3) < 1e-6)


def test_data_menu():
    print('\n== 数据菜单入口 ==')
    from PyQt5.QtWidgets import QAction
    from logsys import project_browser as pb
    td = tempfile.mkdtemp(prefix='r190_menu_test_')
    saved_out, saved_err = sys.stdout, sys.stderr
    try:
        b = pb.ProjectBrowser(td)
        acts = [a.text() for a in b.win.findChildren(QAction)]
        check('数据菜单含「DLIS 读写…」（R201 改名）',
              any('DLIS 读写' in a for a in acts))
        b._menu_dlis_tool()
        check('回调打开独立工具窗',
              hasattr(b, '_dlis_tool_win') and b._dlis_tool_win is not None)
    finally:
        sys.stdout, sys.stderr = saved_out, saved_err


if __name__ == '__main__':
    test_window()
    test_data_menu()
    print('\n结果: %d PASS / %d FAIL' % (len(PASS), len(FAIL)))
    if FAIL:
        raise SystemExit(1)
