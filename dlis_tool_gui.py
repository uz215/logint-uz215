"""
dlis_tool_gui.py
DLIS 读取与编辑工具（数据菜单独立功能）：单文件 + 批量，支持任意 DLIS 文件。

【R83】GUI 由 tkinter 迁移到 PyQt5。
【R190】接入主界面「数据」菜单，支持二维通道读取、曲线诊断与统计、
        偏移 / 缩放 / 深度平移 / 替换 / 重命名 / 删除 / 恢复原值，
        另存 DLIS（真实回写，自动备份原文件）或导出 LAS / CSV / XLSX。
"""
import os
import shutil

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QLabel, QPushButton, QLineEdit,
    QComboBox, QListWidget, QTextEdit, QTabWidget, QFrame,
    QVBoxLayout, QHBoxLayout, QGridLayout,
)
from logsys import qtgui as _qg
from logint.dlis_tool import DlisTool


class DlisToolWindow(QMainWindow):
    def __init__(self, parent=None, init_file=''):
        super().__init__(parent)
        self.setWindowTitle('DLIS 读取与编辑 | logint-win-f360')
        self.resize(880, 720)
        self.tool = DlisTool()
        self.in_file = ''
        self.build_ui()
        self.fill_config()
        if init_file and os.path.isfile(init_file):
            self._load_file(init_file, quiet=True)

    def build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)

        top_bar = QHBoxLayout()
        b1 = QPushButton('刷新配置')
        b1.clicked.connect(self.fill_config)
        b2 = QPushButton('保存当前配置')
        b2.clicked.connect(self.save_gui_config)
        top_bar.addWidget(b1)
        top_bar.addWidget(b2)
        top_bar.addStretch(1)
        root.addLayout(top_bar)

        tabs = QTabWidget()
        root.addWidget(tabs, 1)

        # ========== 单文件 ==========
        single = QWidget()
        sl = QVBoxLayout(single)
        top_frame = QHBoxLayout()
        btn_open = QPushButton('打开DLIS')
        btn_open.clicked.connect(self.open_dlis)
        self.file_label = QLabel('未选择文件')
        top_frame.addWidget(btn_open)
        top_frame.addWidget(self.file_label, 1)
        sl.addLayout(top_frame)

        info_frame = QFrame()
        info_frame.setFrameShape(QFrame.StyledPanel)
        il = QVBoxLayout(info_frame)
        il.addWidget(QLabel('井信息 / 读取诊断'))
        self.info_text = QTextEdit()
        self.info_text.setReadOnly(True)
        self.info_text.setMaximumHeight(80)
        il.addWidget(self.info_text)
        self.diag_label = QLabel('未读取文件')
        self.diag_label.setWordWrap(True)
        il.addWidget(self.diag_label)
        sl.addWidget(info_frame)

        curve_frame = QFrame()
        curve_frame.setFrameShape(QFrame.StyledPanel)
        cl = QVBoxLayout(curve_frame)
        cl.addWidget(QLabel('曲线列表（带 [2D] 标记的为零维外多维通道）'))
        self.curve_list = QListWidget()
        self.curve_list.currentItemChanged.connect(self._update_curve_stats)
        cl.addWidget(self.curve_list)
        sl.addWidget(curve_frame, 1)

        mod_frame = QFrame()
        mod_frame.setFrameShape(QFrame.StyledPanel)
        ml = QVBoxLayout(mod_frame)
        row1 = QHBoxLayout()
        row1.addWidget(QLabel('数值：'))
        self.offset_entry = QLineEdit()
        self.offset_entry.setFixedWidth(90)
        self.offset_entry.setPlaceholderText('偏移 / 缩放 / 替换值')
        row1.addWidget(self.offset_entry)
        for text, slot in (('应用偏移(+)', self.apply_offset),
                           ('应用缩放(×)', self.apply_scale),
                           ('替换曲线(=)', self.replace_curve),
                           ('深度平移', self.shift_depth)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row1.addWidget(b)
        row1.addStretch(1)
        ml.addLayout(row1)
        row2 = QHBoxLayout()
        self.rename_entry = QLineEdit()
        self.rename_entry.setFixedWidth(140)
        self.rename_entry.setPlaceholderText('新曲线名')
        row2.addWidget(self.rename_entry)
        for text, slot in (('重命名', self.rename_selected),
                           ('删除曲线', self.delete_selected),
                           ('恢复原值', self.restore_selected),
                           ('重新读取', self.reload_file)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row2.addWidget(b)
        row2.addStretch(1)
        ml.addLayout(row2)
        self.stat_label = QLabel('选中曲线查看统计')
        self.stat_label.setWordWrap(True)
        ml.addWidget(self.stat_label)
        sl.addWidget(mod_frame)

        export_frame = QHBoxLayout()
        for text, slot in (('另存DLIS', self.save_dlis), ('导出LAS', self.export_las),
                           ('导出CSV', self.export_csv), ('导出XLSX', self.export_xlsx)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            export_frame.addWidget(b)
        export_frame.addStretch(1)
        sl.addLayout(export_frame)
        tabs.addTab(single, '单文件处理')

        # ========== 批量 ==========
        batch = QWidget()
        bl = QVBoxLayout(batch)
        g1 = QGridLayout()
        g1.addWidget(QLabel('输入文件夹：'), 0, 0)
        self.batch_in_var = QLineEdit()
        g1.addWidget(self.batch_in_var, 0, 1)
        bi = QPushButton('选择')
        bi.clicked.connect(self.select_batch_in)
        g1.addWidget(bi, 0, 2)
        g1.addWidget(QLabel('输出文件夹：'), 1, 0)
        self.batch_out_var = QLineEdit()
        g1.addWidget(self.batch_out_var, 1, 1)
        bo = QPushButton('选择')
        bo.clicked.connect(self.select_batch_out)
        g1.addWidget(bo, 1, 2)
        bl.addLayout(g1)

        g2 = QGridLayout()
        g2.addWidget(QLabel('输出格式：'), 0, 0)
        self.batch_fmt_combo = QComboBox()
        self.batch_fmt_combo.addItems(['dlis', 'las', 'csv', 'xlsx'])
        g2.addWidget(self.batch_fmt_combo, 0, 1)
        g2.addWidget(QLabel('曲线名(可选)：'), 0, 2)
        self.batch_curve_var = QLineEdit()
        g2.addWidget(self.batch_curve_var, 0, 3)
        g2.addWidget(QLabel('偏移值(可选)：'), 0, 4)
        self.batch_offset_var = QLineEdit()
        g2.addWidget(self.batch_offset_var, 0, 5)
        bl.addLayout(g2)

        btn_run = QPushButton('开始批量转换')
        btn_run.clicked.connect(self.run_batch)
        bl.addWidget(btn_run)

        bl.addWidget(QLabel('批量日志'))
        self.batch_log = QTextEdit()
        self.batch_log.setReadOnly(True)
        bl.addWidget(self.batch_log, 1)
        tabs.addTab(batch, '批量文件夹处理')

    # -- 配置 --------------------------------------------------------------
    def fill_config(self):
        cfg = self.tool.config
        idx = self.batch_fmt_combo.findText(cfg.get('default_format', 'las'))
        if idx >= 0:
            self.batch_fmt_combo.setCurrentIndex(idx)
        self.batch_curve_var.setText(cfg.get('batch_curve', ''))
        off = cfg.get('batch_offset')
        self.batch_offset_var.setText(str(off) if off is not None else '')
        self.batch_in_var.setText(cfg.get('last_in_dir', ''))
        self.batch_out_var.setText(cfg.get('last_out_dir', ''))

    def save_gui_config(self):
        cfg = self.tool.config
        cfg['default_format'] = self.batch_fmt_combo.currentText()
        cfg['batch_curve'] = self.batch_curve_var.text().strip()
        off_str = self.batch_offset_var.text().strip()
        cfg['batch_offset'] = float(off_str) if off_str else None
        cfg['last_in_dir'] = self.batch_in_var.text().strip()
        cfg['last_out_dir'] = self.batch_out_var.text().strip()
        self.tool.save_config()
        _qg.info('配置', '已保存到 dlis_config.json', self)

    # -- 单文件 ------------------------------------------------------------
    def _default_out(self, ext):
        stem = os.path.splitext(os.path.basename(self.in_file))[0] if self.in_file else 'dlis'
        return os.path.dirname(self.in_file), stem + ext

    def _load_file(self, fp, quiet=False):
        df, info = self.tool.load_dlis(fp)
        self.in_file = fp
        self.file_label.setText(fp)
        well = info.get('well') or {}
        self.info_text.setPlainText('\n'.join(
            '%s:%s' % (k, v) for k, v in (well.items() if isinstance(well, dict) else info.items())))
        dg = self.tool.diagnostics or {}
        self.diag_label.setText(
            '读取诊断：逻辑文件 %s / 帧 %s / 成功帧 %s / 二维通道 %s / 帧失败 %s / 曲线 %d'
            % (dg.get('logical_files', '?'), dg.get('frames', '?'),
               dg.get('parsed_frames', '?'), dg.get('array_channels', 0),
               dg.get('frame_failures', 0), len(df.columns)))
        self.curve_list.clear()
        from logint.dlis_tool import _is_array_column
        for c in df.columns:
            tag = ' [2D]' if _is_array_column(df[c]) else ''
            self.curve_list.addItem('%s%s' % (c, tag))
        if len(self.curve_list):
            self.curve_list.setCurrentRow(0)
        if not quiet:
            _qg.info('成功', 'DLIS读取完成：%d 点 × %d 曲线' % df.shape, self)
        return df

    def open_dlis(self):
        fp = _qg.open_file(title='选择 DLIS 文件（任意 DLIS）',
                           filetypes=[('DLIS文件', '*.dlis *.DLIS'), ('所有文件', '*.*')],
                           parent=self)
        if fp:
            try:
                self._load_file(fp)
            except Exception as e:
                _qg.error('读取失败', str(e), self)

    def reload_file(self):
        """放弃未保存的修改，重新从磁盘读取当前 DLIS。"""
        if not self.in_file or not os.path.isfile(self.in_file):
            _qg.warn('提示', '当前没有已打开的 DLIS 文件', self)
            return
        try:
            self._load_file(self.in_file)
            _qg.info('完成', '已重新读取原文件（未保存的修改已放弃）', self)
        except Exception as e:
            _qg.error('错误', str(e), self)

    def _selected_curve(self):
        cur = self.curve_list.currentItem()
        if cur is None:
            _qg.warn('提示', '先在曲线列表选中一条曲线', self)
            return None
        return str(cur.text()).replace(' [2D]', '')

    def _num(self):
        txt = self.offset_entry.text().strip()
        if not txt:
            raise ValueError('请先在「数值」输入框填数字')
        return float(txt)

    def _update_curve_stats(self, *_args):
        cur = self.curve_list.currentItem()
        if cur is None or self.tool.df is None:
            return
        name = str(cur.text()).replace(' [2D]', '')
        try:
            s = self.tool.curve_summary(name)
            self.stat_label.setText(
                '选中：%s [%s]  点数 %d / 有效 %d  范围 %s ~ %s  单位 %s%s'
                % (s['name'], s['kind'], s['rows'], s['valid'], s['min'], s['max'],
                   s['unit'] or '—', ('  维度 %d' % s['dim']) if s['kind'] == '2D'
                   else ('  均值 %s' % s.get('mean'))))
        except Exception:
            self.stat_label.setText('选中：%s' % name)

    def apply_offset(self):
        name = self._selected_curve()
        if name is None:
            return
        try:
            val = self._num()
            self.tool.modify_curve(name, lambda arr: arr + val)
            self._update_curve_stats()
            _qg.info('完成', '%s 偏移 %+g' % (name, val), self)
        except Exception as e:
            _qg.error('错误', str(e), self)

    def apply_scale(self):
        name = self._selected_curve()
        if name is None:
            return
        try:
            val = self._num()
            self.tool.modify_curve(name, lambda arr: arr * val)
            self._update_curve_stats()
            _qg.info('完成', '%s 缩放 ×%g' % (name, val), self)
        except Exception as e:
            _qg.error('错误', str(e), self)

    def replace_curve(self):
        name = self._selected_curve()
        if name is None:
            return
        try:
            val = self._num()
            self.tool.set_curve(name, val)
            self._update_curve_stats()
            _qg.info('完成', '%s 已替换为常数 %g' % (name, val), self)
        except Exception as e:
            _qg.error('错误', str(e), self)

    def shift_depth(self):
        try:
            val = self._num()
            self.tool.depth_shift(val)
            _qg.info('完成', '深度整体平移 %+g' % val, self)
        except Exception as e:
            _qg.error('错误', str(e), self)

    def rename_selected(self):
        name = self._selected_curve()
        if name is None:
            return
        new = self.rename_entry.text().strip()
        if not new:
            _qg.warn('提示', '请在「新曲线名」输入框填写名称', self)
            return
        try:
            self.tool.rename_curve(name, new)
            # 刷新列表但不丢已修改数据
            self.curve_list.clear()
            from logint.dlis_tool import _is_array_column
            for c in self.tool.df.columns:
                self.curve_list.addItem('%s%s' % (c, ' [2D]' if _is_array_column(self.tool.df[c]) else ''))
            self.rename_entry.clear()
            _qg.info('完成', '%s → %s' % (name, new), self)
        except Exception as e:
            _qg.error('错误', str(e), self)

    def delete_selected(self):
        name = self._selected_curve()
        if name is None:
            return
        try:
            self.tool.delete_curve(name)
            self.curve_list.clear()
            from logint.dlis_tool import _is_array_column
            for c in self.tool.df.columns:
                self.curve_list.addItem('%s%s' % (c, ' [2D]' if _is_array_column(self.tool.df[c]) else ''))
            _qg.info('完成', '已删除曲线 %s（另存前可「重新读取」恢复）' % name, self)
        except Exception as e:
            _qg.error('错误', str(e), self)

    def restore_selected(self):
        name = self._selected_curve()
        if name is None:
            return
        try:
            self.tool.restore_curve(name)
            self._update_curve_stats()
            _qg.info('完成', '%s 已恢复原始值' % name, self)
        except Exception as e:
            _qg.error('错误', str(e), self)

    def save_dlis(self):
        d, fn = self._default_out('.dlis')
        fp = _qg.save_file(title='另存 / 覆盖 DLIS', initialdir=d, initialfile=fn,
                           defaultextension='.dlis', filetypes=[('DLIS', '*.dlis')],
                           parent=self)
        if not fp:
            return
        try:
            # 覆盖原文件时先留 .bak 备份，避免改错无法回退
            if self.in_file and os.path.abspath(fp) == os.path.abspath(self.in_file) \
                    and os.path.isfile(self.in_file):
                bak = self.in_file + '.bak'
                if not os.path.isfile(bak):
                    shutil.copy2(self.in_file, bak)
            self.tool.save_dlis(fp)
            self.in_file = fp
            self.file_label.setText(fp)
            _qg.info('完成', 'DLIS 已真实写回（含修改与二维通道）：%s' % fp, self)
        except Exception as e:
            _qg.error('保存失败', str(e), self)

    def _export_to(self, ext, fn_name, tip):
        d, default = self._default_out(ext)
        fp = _qg.save_file(title='导出 %s' % ext.upper(), initialdir=d, initialfile=default,
                           defaultextension=ext,
                           filetypes=[('%s文件' % ext.upper(), '*' + ext)], parent=self)
        if fp:
            try:
                getattr(self.tool, fn_name)(fp)
                _qg.info('完成', tip, self)
            except Exception as e:
                _qg.error('导出失败', str(e), self)

    def export_las(self):
        self._export_to('.las', 'export_las',
                        'LAS 导出完成（LAS 2.0 仅一维曲线，二维通道随 DLIS 保留）')

    def export_csv(self):
        self._export_to('.csv', 'export_csv', 'CSV 导出完成（二维通道存为 JSON 字符串）')

    def export_xlsx(self):
        self._export_to('.xlsx', 'export_xlsx', 'XLSX 导出完成')

    # -- 批量 --------------------------------------------------------------
    def select_batch_in(self):
        d = _qg.select_dir(title='选择DLIS输入文件夹', parent=self)
        if d:
            self.batch_in_var.setText(d)

    def select_batch_out(self):
        d = _qg.select_dir(title='选择输出文件夹', parent=self)
        if d:
            self.batch_out_var.setText(d)

    def run_batch(self):
        in_dir = self.batch_in_var.text().strip()
        out_dir = self.batch_out_var.text().strip()
        fmt = self.batch_fmt_combo.currentText()
        curve = self.batch_curve_var.text().strip()
        offset_str = self.batch_offset_var.text().strip()
        if not in_dir or not out_dir:
            _qg.warn('提示', '请选择输入、输出文件夹', self)
            return
        self.batch_log.clear()
        try:
            off_val = float(offset_str) if offset_str else None
            curve_name = curve if curve else None
            succ, fail = self.tool.batch_convert(in_dir, out_dir, fmt, curve_name, off_val)
            self.batch_log.append('✅ 成功：%d 个\n' % len(succ))
            for s in succ:
                self.batch_log.append('  %s\n' % s)
            if fail:
                self.batch_log.append('\n❌ 失败：%d 个\n' % len(fail))
                for f, err in fail:
                    self.batch_log.append('  %s : %s\n' % (f, err))
            _qg.info('批量结束', '成功%d，失败%d' % (len(succ), len(fail)), self)
        except Exception as e:
            self.batch_log.append('💥 全局异常：%s\n' % str(e))
            _qg.error('批量出错', str(e), self)


if __name__ == '__main__':
    app = QApplication.instance() or QApplication([])
    win = DlisToolWindow()
    win.show()
    app.exec_()
