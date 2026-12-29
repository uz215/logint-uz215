"""
dlis_tool_gui.py
DLIS 读写工具（数据菜单独立功能）：单文件 + 批量，支持任意 DLIS 文件。

【R83】GUI 由 tkinter 迁移到 PyQt5。
【R190】接入主界面「数据」菜单，支持二维通道读取、曲线诊断与统计、
        偏移 / 缩放 / 深度平移 / 替换 / 重命名 / 删除 / 恢复原值，
        另存 DLIS（真实回写，自动备份原文件）或导出 LAS / CSV / XLSX。
【R201 2026-12-28】参照斯伦贝谢 DLIS 读取程序升级为"DLIS 读写"：
        页签化（数据编辑 / 文件头 / 曲线信息 / 批量）——文件头
        （FileHeader + Origin 全字段）读取与编辑回写、曲线注释
        （long_name）/单位查看编辑、新增曲线（常量/表达式/复制）、
        曲线排序、Parameter 参数记录回写。
"""
import os
import shutil

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QLabel, QPushButton, QLineEdit,
    QComboBox, QListWidget, QTextEdit, QTabWidget, QFrame, QDialog,
    QDialogButtonBox, QFormLayout, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QHBoxLayout, QGridLayout,
)
from logsys import qtgui as _qg
from logint.dlis_tool import DlisTool, _is_array_column


class DlisToolWindow(QMainWindow):
    def __init__(self, parent=None, init_file=''):
        super().__init__(parent)
        self.setWindowTitle('DLIS 读写 | logint-win-f360')
        self.resize(960, 760)
        self.tool = DlisTool()
        self.in_file = ''
        self._well_updating = False
        self._ch_updating = False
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

        self.tabs = QTabWidget()   # R201：挂到 self，供测试/冒烟访问页签
        root.addWidget(self.tabs, 1)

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
                           ('新增曲线', self.add_curve_dialog),
                           ('上移', self._move_up),
                           ('下移', self._move_down),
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
        self.tabs.addTab(single, '数据编辑')

        # ========== 文件头（R201）==========
        hdr = QWidget()
        hl = QVBoxLayout(hdr)
        hl.addWidget(QLabel(
            '文件头 / Origin 全字段（双击"值"列编辑，另存 DLIS 时写盘）'))
        self.well_table = QTableWidget(0, 2)
        self.well_table.setHorizontalHeaderLabels(['字段', '值'])
        self.well_table.horizontalHeader().setStretchLastSection(True)
        self.well_table.setColumnWidth(0, 200)
        self.well_table.itemChanged.connect(self._on_well_item_changed)
        hl.addWidget(self.well_table, 1)
        hb = QHBoxLayout()
        hb.addWidget(QLabel(
            '支持：fh_id / fh_sequence_number / fh_identifier（文件头）与 '
            'well_id、well_name、field_name、company、producer_name、'
            'run_nr、order_number、creation_time 等 Origin 字段'))
        hb.addStretch(1)
        hl.addLayout(hb)
        self.tabs.addTab(hdr, '文件头')

        # ========== 曲线信息（R201）==========
        chinfo = QWidget()
        cil = QVBoxLayout(chinfo)
        cil.addWidget(QLabel(
            '曲线信息（双击"单位/注释"列编辑——注释写 long_name，'
            '助记符限 8 字符全名进注释）'))
        self.channel_table = QTableWidget(0, 4)
        self.channel_table.setHorizontalHeaderLabels(
            ['曲线名', '单位', '注释（long_name）', '维度'])
        self.channel_table.horizontalHeader().setStretchLastSection(True)
        self.channel_table.setColumnWidth(0, 160)
        self.channel_table.setColumnWidth(1, 110)
        self.channel_table.itemChanged.connect(self._on_channel_item_changed)
        cil.addWidget(self.channel_table, 1)
        self.tabs.addTab(chinfo, '曲线信息')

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
        self.tabs.addTab(batch, '批量文件夹处理')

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
        self._refresh_curve_list()
        self._refresh_well_table()
        self._refresh_channel_table()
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
            self._refresh_curve_list(select=new)
            self.rename_entry.clear()
            _qg.info('完成', '%s → %s' % (name, new), self)
        except Exception as e:
            _qg.error('错误', str(e), self)

    def _refresh_curve_list(self, select=''):
        """刷新曲线列表（保留已修改数据）并同步统计标签。"""
        from logint.dlis_tool import _is_array_column
        self.curve_list.clear()
        for c in self.tool.df.columns:
            self.curve_list.addItem('%s%s' % (c, ' [2D]' if _is_array_column(self.tool.df[c]) else ''))
        if select:
            for i in range(self.curve_list.count()):
                if self.curve_list.item(i).text().startswith(select):
                    self.curve_list.setCurrentRow(i)
                    break
        elif self.curve_list.count():
            self.curve_list.setCurrentRow(0)
        self._update_curve_stats()

    def delete_selected(self):
        name = self._selected_curve()
        if name is None:
            return
        try:
            self.tool.delete_curve(name)
            self._refresh_curve_list()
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

    # -- 文件头 / 曲线信息（R201）------------------------------------------
    def _refresh_well_table(self):
        """文件头页签：字段/值表格，值列可编辑。"""
        self._well_updating = True
        try:
            well = (self.tool.info or {}).get('well') or {}
            self.well_table.setRowCount(len(well))
            for r, (k, v) in enumerate(sorted(well.items())):
                ki = QTableWidgetItem(str(k))
                ki.setFlags(Qt.ItemIsSelectable | Qt.ItemIsEnabled)
                vi = QTableWidgetItem('' if v is None else str(v))
                self.well_table.setItem(r, 0, ki)
                self.well_table.setItem(r, 1, vi)
        finally:
            self._well_updating = False

    def _on_well_item_changed(self, item):
        if self._well_updating or item.column() != 1 or self.tool.df is None:
            return
        key = self.well_table.item(item.row(), 0)
        if key is None:
            return
        try:
            self.tool.set_well_info(key.text(), item.text())
        except Exception as e:
            _qg.error('错误', str(e), self)

    def _refresh_channel_table(self):
        """曲线信息页签：曲线名/单位/注释/维度，单位与注释列可编辑。"""
        self._ch_updating = True
        try:
            df = self.tool.df
            ch = ((self.tool.info or {}).get('parameter') or {}) \
                .get('channel_info') or {}
            if df is None:
                self.channel_table.setRowCount(0)
                return
            self.channel_table.setRowCount(len(df.columns))
            for r, c in enumerate(df.columns):
                meta = ch.get(c) or {}
                ni = QTableWidgetItem(str(c))
                ni.setFlags(Qt.ItemIsSelectable | Qt.ItemIsEnabled)
                ui = QTableWidgetItem(str(meta.get('unit') or ''))
                di = QTableWidgetItem(str(meta.get('description') or ''))
                try:
                    dim = str(meta.get('dimension') or
                              (2 if _is_array_column(df[c]) else 1))
                except Exception:
                    dim = '1'
                ti = QTableWidgetItem(dim)
                ti.setFlags(Qt.ItemIsSelectable | Qt.ItemIsEnabled)
                self.channel_table.setItem(r, 0, ni)
                self.channel_table.setItem(r, 1, ui)
                self.channel_table.setItem(r, 2, di)
                self.channel_table.setItem(r, 3, ti)
        finally:
            self._ch_updating = False

    def _on_channel_item_changed(self, item):
        if self._ch_updating or item.column() not in (1, 2) or self.tool.df is None:
            return
        ni = self.channel_table.item(item.row(), 0)
        if ni is None:
            return
        try:
            if item.column() == 1:
                self.tool.set_channel_info(ni.text(), unit=item.text())
            else:
                self.tool.set_channel_info(ni.text(), description=item.text())
        except Exception as e:
            _qg.error('错误', str(e), self)

    def add_curve_dialog(self):
        """新增曲线：常量 / 表达式（pandas eval，反引号引用列名）/ 复制现有。"""
        if self.tool.df is None:
            _qg.warn('提示', '请先打开 DLIS 文件', self)
            return
        dlg = QDialog(self)
        dlg.setWindowTitle('新增曲线')
        form = QFormLayout(dlg)
        name_e = QLineEdit()
        form.addRow('曲线名：', name_e)
        mode_c = QComboBox()
        mode_c.addItems(['常量', '表达式（如 RT*2 / (RT+GR)/2）', '复制现有曲线'])
        form.addRow('方式：', mode_c)
        val_e = QLineEdit()
        val_e.setPlaceholderText('常量值 / 表达式（列名可用反引号包裹）')
        form.addRow('值 / 表达式：', val_e)
        src_c = QComboBox()
        src_c.addItems([str(c) for c in self.tool.df.columns])
        form.addRow('源曲线（复制时用）：', src_c)
        unit_e = QLineEdit()
        form.addRow('单位：', unit_e)
        desc_e = QLineEdit()
        form.addRow('注释（long_name）：', desc_e)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        if dlg.exec_() != QDialog.Accepted:
            return
        name = name_e.text().strip()
        if not name:
            _qg.warn('提示', '曲线名不能为空', self)
            return
        try:
            mode = mode_c.currentText()
            if mode.startswith('常量'):
                self.tool.add_curve(name, float(val_e.text().strip()),
                                    unit_e.text(), desc_e.text())
            elif mode.startswith('复制'):
                src = src_c.currentText()
                self.tool.add_curve(name, self.tool.df[src].to_numpy(float),
                                    unit_e.text(), desc_e.text())
            else:
                expr = val_e.text().strip()
                if not expr:
                    raise ValueError('表达式不能为空')
                res = self.tool.df.eval(expr)
                self.tool.add_curve(name, res.to_numpy(float),
                                    unit_e.text(), desc_e.text())
            self._refresh_curve_list(select=name)
            self._refresh_channel_table()
            _qg.info('完成', '已新增曲线 %s' % name, self)
        except Exception as e:
            _qg.error('新增失败', str(e), self)

    def _move_selected(self, delta):
        name = self._selected_curve()
        if name is None:
            return
        try:
            self.tool.move_curve(name, delta)
            self._refresh_curve_list(select=name)
            self._refresh_channel_table()
        except Exception as e:
            _qg.error('错误', str(e), self)

    def _move_up(self):
        self._move_selected(-1)

    def _move_down(self):
        self._move_selected(1)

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
