# -*- coding: utf-8 -*-
"""项目工作台 GUI（唯一入口）：Project → Well → Dataset → Variable 四层树。

借鉴 Techlog 的窗口分区范式，R86 起整理为：

  顶部功能区             —— 数据功能（加载/清洗/质检/导入/导出）、
                             解释处理（快速/综合/气测/核磁/电成像/交互绘图）、项目级批量
  左侧 Project browser   —— 四层树 + 过滤 + 分组 + 搜索
  右侧 Properties/功能   —— 属性页（选中对象）+ 功能页（各功能独立面板与输入行）
  底部 Output window     —— 作业日志、数据操作结果与错误

所有处理作业的输入都在「功能」页内完成（下拉来自数据加载扫描，或直接粘贴路径），
不再弹文件对话框；气测/核磁/电成像走独立子进程 CLI，见 logsys/process_cli.py。

Techlog 语义对齐：
  - 数据集图标区分类型（连续曲线集/层段表/成果LAS/图件/元信息）；
  - 变量三色：黑=族+单位齐备、灰=缺其一、红=两者皆缺；
  - 过滤实时生效（Apply filter dynamically）；
  - 右键菜单含条件选择、打开产物、定位文件。

【2026-11-11 项目在前】**作业在项目里做**：
  QuickLook / 综合解释不再是顶层并列任务，而是**项目内针对某口井的作业**
  （右键井 → 快速解释图 / 综合解释）。理由：
  - 作业需要"原始井目录"（原始 LAS + 地质资料 + 甲方格式），而项目树
    扫的是产物目录 —— 只有在项目语境里，才能把"产物"和"源"挂到同一口井上；
  - 作业产物直接落回项目树（output/<井名>/），跑完刷新即可看到新数据集；
  - 批量处理天然是项目级操作（多选井 → 批量 QuickLook）。

用法：
    python -m logsys.project_browser --root D:\\360\\src\\output
    python logInt.py --project              # 启动后选择项目根
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time

# 【R92】进程最早处预导入 PyMuPDF：必须在 PyQt5 / matplotlib 之前加载，
# 否则 onnxruntime C 扩展与 Qt DLL 冲突会 access violation（见 fitz_safe）。
# logInt.py 入口已预加载，这里再兜一层，保证 `python -m logsys.project_browser`
# 直接启动也不会崩。
try:
    from logsys.fitz_safe import preload as _fitz_preload  # noqa: E402
    _fitz_preload()
except Exception:
    pass

from PyQt5.QtCore import Qt, QTimer, QMimeData
from PyQt5.QtGui import QColor, QCursor, QFont, QKeySequence, QDrag
from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QFrame, QLabel, QPushButton,
    QLineEdit, QComboBox, QCheckBox, QVBoxLayout, QHBoxLayout,
    QMenu, QAction, QListWidget, QListWidgetItem, QAbstractItemView,
    QTextEdit, QShortcut, QTabWidget, QSizePolicy, QToolButton,
    QStackedWidget, QTableWidget, QTableWidgetItem, QHeaderView,
    QDialog, QMessageBox, QColorDialog, QFormLayout, QSpinBox,
    QDoubleSpinBox, QScrollArea, QSplitter,
)

from logsys import qtgui as _qg
from logsys import qtcompat as _qc
from logsys import project_config as pcfg
from logsys import project_job as pjob
from logsys import project_model as pm
from logsys import data_ops as dop
from logsys import variable_catalog as vc

# 配色（与 logInt 现有界面一致：主色 #1a5c9e）
C_BG = '#f5f6f8'
C_PANEL = '#ffffff'
C_ACCENT = '#1a5c9e'
C_TEXT = '#222222'
C_MUTED = '#777777'
C_OK = '#1d7a3e'
C_WARN = '#b8860b'
C_ERROR = '#b00020'
C_LINE = '#d8dce3'

COLOR_MAP = {'ok': C_OK, 'warn': C_WARN, 'error': C_ERROR, 'muted': C_MUTED}

F_MAIN = ('Microsoft YaHei', 9)
F_BOLD = ('Microsoft YaHei', 9, 'bold')
F_TITLE = ('Microsoft YaHei', 13, 'bold')
F_SUB = ('Microsoft YaHei', 8)
F_MONO = ('Consolas', 9)

#: 数据集图标（用 Unicode 符号，避免外部资源依赖）
ICON_MAP = {
    'curve':    '▤',   # 连续曲线集
    'interval': '▥',   # 顶底边界层集
    'point':    '▪',   # 点数据集
    'log':      '▦',   # 成果 LAS
    'source':   '⊞',   # 原始测井 LAS（源）
    'gas':      '◈',   # 气测原始数据（GasAv / GasConv / 气测表）
    'masterlog': '☷',  # 录井图（唯一）
    'test':     '⚑',   # 测试 / 试油数据（唯一）
    'nmr':      '≋',   # 核磁数据
    'fmi':      '▩',   # 电成像
    'config':   '⚙',   # 出图配置
    'doc':      '📄',  # 基础资料（可多条）
    'table':    '▥',   # 层段表
    'meta':     '☰',   # 元信息
    'image':    '▣',   # 图件
    'report':   '✎',   # 报告
}

#: 「曲线」汇总节点最多列出的变量条数（超出只提示，不逐条插入，防刷新卡顿）
BASKET_CAP = 400

#: 井状态图标（Techlog 用图标区分井状态）
STATUS_ICON = {'complete': '✓', 'partial': '◐', 'pending': '◔', 'empty': '○'}

#: 源资料未关联时的附加标记（叠在井节点上）
NO_SOURCE_MARK = ' ⚠'

#: 状态 → 树节点标签色（浅色主题）
STATUS_TAG = {'ok': '#1d7a3e', 'warn': '#b8860b', 'error': '#b00020', 'muted': '#8a8f98'}


class _StreamToLog:
    """【R90】Python 级 stdout/stderr → 界面输出区。

    项目工作台是唯一界面：主进程内一切执行信息（print、logging 控制台流、
    库警告）都改道这里，经作业队列交给 GUI 线程写入 Output window，
    控制台不再出现执行信息。任意线程可安全调用 write()。
    """

    #: 测试/冒烟需要看控制台时置 True（把内容同时镜像回原控制台流）
    mirror_console = False

    def __init__(self, browser: 'ProjectBrowser', stream=None):
        self._browser = browser
        self._stream = stream          # 原流，仅用于 flush 透传 / 恢复 / 镜像
        self._buf = ''
        self._guard = False

    def write(self, text):
        if not text:
            return 0
        if self._guard:
            # 输出区自身触发打印（理论上不该发生）时直接丢弃，防递归
            return len(text)
        self._buf += text
        lines = self._split_lines()   # 完整行弹出，不完整行留在缓冲区
        if self._stream is not None and _StreamToLog.mirror_console:
            try:
                self._stream.write(text)
            except Exception:
                pass
        for ln in lines:
            ln = ln.strip()
            if ln:
                self._browser.post_log(ln)
        return len(text)

    def _split_lines(self):
        """弹出缓冲区里的完整行，返回行列表；不完整行留在缓冲区。"""
        out = []
        while '\n' in self._buf:
            ln, self._buf = self._buf.split('\n', 1)
            out.append(ln)
        return out

    def flush(self):
        try:
            if self._stream is not None:
                self._stream.flush()
        except Exception:
            pass

    def isatty(self):
        return False

    # 供 print 的 file= 参数与个别库探测兼容的最小属性集
    @property
    def encoding(self):
        return getattr(self._stream, 'encoding', 'utf-8')

    @property
    def name(self):
        return '<gui-output>'

    def fileno(self):
        raise IOError('GUI 输出流没有底层文件描述符')


def _fmt_num(v) -> str:
    """数值 → 表格显示串（0.5 → '0.5'，100 → '100'）。"""
    try:
        return '%g' % float(v)
    except (TypeError, ValueError):
        return str(v if v is not None else '')


def _num_or_none(s):
    """表格串 → 数值或 None（空 / 非法一律 None）。"""
    t = str(s or '').strip().replace('，', ',')
    if not t:
        return None
    try:
        f = float(t)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float('inf'), float('-inf')) else None


class _EditInfoDialog(QDialog):
    """【R97】井信息编辑器：直接改 ``<井名>info.json``（图头/井信息同一份源）。

    表格三列 = 分组 / 字段 / 值，对应 json 的 ``{分组: {字段: 值}}``。
    `_meta` 段不参与编辑（保留原样）；值能解析成数字/布尔/数组就按原类型写回。
    """

    def __init__(self, parent, path: str, well: str, template: str = ''):
        super().__init__(parent)
        self.setWindowTitle('编辑井信息 —— %s' % well)
        self.resize(760, 560)
        self.path = path
        self.well = well
        self._raw: dict = {}

        lay = QVBoxLayout(self)
        tip = QLabel('文件：%s' % (path or '（未定）'))
        tip.setStyleSheet('color: #666; font-size: 9pt;')
        tip.setWordWrap(True)
        lay.addWidget(tip)
        lay.addWidget(QLabel('分组 / 字段 / 值 —— 保存后即写回该井 info.json，图头与井信息页同步生效'))

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(['分组（如 井信息 / 图表标题）', '字段', '值'])
        self.table.horizontalHeader().setStretchLastSection(True)
        lay.addWidget(self.table, 1)

        row = QHBoxLayout()
        for label, slot in (('新增行', self.add_row), ('删除选中行', self.del_row)):
            b = QPushButton(label)
            b.clicked.connect(slot)
            row.addWidget(b)
        row.addStretch(1)
        b_ok = QPushButton('保存并写回')
        b_ok.clicked.connect(self._save)
        b_cancel = QPushButton('取消')
        b_cancel.clicked.connect(self.reject)
        row.addWidget(b_ok)
        row.addWidget(b_cancel)
        lay.addLayout(row)

        self._load(template)

    def _load(self, template: str):
        src = self.path if self.path and os.path.isfile(self.path) else template
        self._from_template = bool(src) and src != self.path
        if src and os.path.isfile(src):
            try:
                self._raw = json.load(open(src, encoding='utf-8'))
            except Exception as e:
                self._raw = {}
                print('井信息读取失败：%s' % e)
        if not isinstance(self._raw, dict):
            self._raw = {}
        self._raw.setdefault('_meta', {'well': self.well})
        for section, val in list(self._raw.items()):
            if section.startswith('_') or not isinstance(val, dict):
                continue
            for k, v in val.items():
                self._append(section, k, v)

    def _append(self, section: str, key: str, value):
        r = self.table.rowCount()
        self.table.insertRow(r)
        self.table.setItem(r, 0, QTableWidgetItem(str(section)))
        self.table.setItem(r, 1, QTableWidgetItem(str(key)))
        if isinstance(value, str):
            text = value
        else:
            text = json.dumps(value, ensure_ascii=False)
        self.table.setItem(r, 2, QTableWidgetItem(text))

    def add_row(self):
        r = self.table.rowCount()
        self.table.insertRow(r)
        for c in range(3):
            self.table.setItem(r, c, QTableWidgetItem(''))
        self.table.setCurrentCell(r, 0)

    def del_row(self):
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        for r in rows:
            self.table.removeRow(r)

    @staticmethod
    def _coerce(text: str):
        """值字符串 → 尽量还原原始类型。"""
        t = str(text or '').strip()
        if not t:
            return ''
        try:
            return json.loads(t)
        except Exception:
            return str(text)

    def _save(self):
        if not self.path:
            QMessageBox.warning(self, '保存失败', '该井没有产物目录，无法写回 info.json')
            return
        raw = dict(self._raw)
        for section in [s for s in raw if not s.startswith('_')]:
            raw.pop(section, None)
        meta = raw.get('_meta')
        if not isinstance(meta, dict):
            meta = {}
        meta.setdefault('well', self.well)
        meta['well'] = self.well    # 井名以本井节点为准（模板/复制来的文件也能纠正）
        raw['_meta'] = meta
        for r in range(self.table.rowCount()):
            section = (self.table.item(r, 0).text() if self.table.item(r, 0) else '').strip()
            key = (self.table.item(r, 1).text() if self.table.item(r, 1) else '').strip()
            if not section or not key:
                continue
            raw.setdefault(section, {})
            if not isinstance(raw[section], dict):
                raw[section] = {}
            raw[section][key] = self._coerce(
                self.table.item(r, 2).text() if self.table.item(r, 2) else '')
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        if os.path.isfile(self.path):
            try:
                stamp = time.strftime('%Y%m%d_%H%M%S')
                shutil.copy2(self.path, self.path + '.bak-%s' % stamp)
            except Exception as e:
                print('井信息备份失败（继续保存）：%s' % e)
        try:
            with open(self.path, 'w', encoding='utf-8') as f:
                json.dump(raw, f, ensure_ascii=False, indent=2)
                f.write('\n')
        except Exception as e:
            QMessageBox.critical(self, '保存失败', str(e))
            return
        self.accept()


#: 【R150】设置中心：模板文件与 logint.json 的读写辅助
_SETTINGS_TEMPLATES = ('qlpt.json', 'cmpt.json')
_SETTINGS_DEAD_PREFIXES = ('visualization', 'formation_age')


def _settings_repo_root() -> str:
    """仓库根目录（本文件位于 <repo>/logsys/）。"""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read_json_dict(path: str) -> dict:
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_json_dict_atomic(path: str, data: dict):
    """原子写回 JSON，保留原文件的缩进风格；失败抛异常。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write('\n')
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


def _settings_template_path(repo_root: str, name: str) -> str:
    return os.path.join(repo_root, 'templates', name)


def _read_pdf_mode(repo_root: str = '') -> str:
    """读 qlpt/cmpt 的 figure.pdf_mode（qlpt 优先；默认 vector）。"""
    root = repo_root or _settings_repo_root()
    for name in _SETTINGS_TEMPLATES:
        cfg = _read_json_dict(_settings_template_path(root, name))
        mode = str(((cfg.get('figure') or {}).get('pdf_mode')) or '').strip().lower()
        if mode in ('vector', 'raster'):
            return mode
    return 'vector'


def _write_pdf_mode(repo_root: str, mode: str):
    """把 PDF 输出模式写入两个图版；返回成功写入的文件名列表。"""
    mode = 'raster' if str(mode).lower() == 'raster' else 'vector'
    changed = []
    for name in _SETTINGS_TEMPLATES:
        path = _settings_template_path(repo_root, name)
        cfg = _read_json_dict(path)
        cfg.setdefault('figure', {})['pdf_mode'] = mode
        _write_json_dict_atomic(path, cfg)
        changed.append(name)
    return changed


def _flatten_mapping(mapping: dict, prefix: str = '', skip_paths=(),
                     skip_prefixes=()) -> dict:
    """把嵌套 dict 展平成“点路径 → 值”，跳过注释键和指定分支。"""
    out = {}
    for key, val in (mapping or {}).items():
        key = str(key)
        if key.startswith('_'):
            continue
        path = ('%s.%s' % (prefix, key)) if prefix else key
        if path in skip_paths:
            continue
        if any(path == p or path.startswith(p + '.') for p in skip_prefixes):
            continue
        if isinstance(val, dict):
            out.update(_flatten_mapping(val, path, skip_paths, skip_prefixes))
        else:
            out[path] = val
    return out


def _set_nested_value(mapping: dict, path: str, value):
    """按点路径写入嵌套 dict；中间层不存在则创建。"""
    parts = [p for p in str(path or '').split('.') if p]
    if not parts:
        return
    node = mapping
    for part in parts[:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            child = {}
            node[part] = child
        node = child
    node[parts[-1]] = value


def _cfg_get(mapping: dict, path: str, default=None):
    node = mapping
    for part in [p for p in str(path or '').split('.') if p]:
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def _coerce_json_text(text: str):
    """表格文本 → JSON 原类型；无法解析时按普通字符串保存。

    以 ``[`` / ``{`` 开头的值必须是合法 JSON —— 否则静默存成字符串会让
    下游把“列表/对象”当字符串读，属于隐性坏配置。
    """
    t = str(text or '').strip()
    if not t:
        return ''
    try:
        return json.loads(t)
    except Exception:
        if t[:1] in ('[', '{'):
            raise ValueError('不是合法 JSON：%s' % t[:80])
        return str(text)


class _SettingsDialog(QDialog):
    """【R150】文件 → 设置：解释前置条件的唯一集中入口。

    设计口径：
      - 不再用独立的“设置”顶级菜单；本对话框由“文件 → 设置…”打开。
      - 高频解释前置条件做成表单，写回 ``logint.json``。
      - 图版（PDF 模式、比例尺、图幅）写回 ``templates/qlpt.json`` /
        ``templates/cmpt.json``，与 logvis 现有读取路径一致。
      - 知识库闸门写回 ``logint.json`` 的 ``kb_framework``，由 logInt 的
        ``kb_cfg()`` / ``kb_gate()`` 直接读取。
      - “高级参数”表列出 ``logint.json`` 中未被上面各页收编的全部键，
        保证算法级门槛也能在这里改，不另建第二套配置。
      - 项目候选源根写回 ``project.json``；井级资料指定仍留在井右键，
        不把“某口井的主 LAS”误做成全局默认。
    """

    def __init__(self, parent=None, project_root: str = '', repo_root: str = ''):
        super().__init__(parent)
        self.setWindowTitle('设置 —— 解释前置条件与系统基础参数')
        self.resize(880, 660)
        self.project_root = os.path.abspath(project_root) if project_root else ''
        self.repo_root = os.path.abspath(repo_root) if repo_root else _settings_repo_root()
        self.logint_path = os.path.join(self.repo_root, 'logint.json')
        self.cfg = _read_json_dict(self.logint_path)
        self.qlpt = _read_json_dict(_settings_template_path(self.repo_root, 'qlpt.json'))
        self.cmpt = _read_json_dict(_settings_template_path(self.repo_root, 'cmpt.json'))
        self.project_cfg = (pcfg.load_config(self.project_root)
                            if self.project_root else
                            {'version': 1, 'source_roots': [], 'wells': {}})
        self._fields = []          # [(path, widget, kind)]
        self._managed_paths = set()
        self.saved_message = ''

        lay = QVBoxLayout(self)
        head = QLabel('设置入口：文件 → 设置…　|　保存即写入 logint.json 与图版；下次解释/出图生效')
        head.setStyleSheet('color: #555; font-size: 9pt;')
        head.setWordWrap(True)
        lay.addWidget(head)

        self.tabs = QTabWidget()
        lay.addWidget(self.tabs, 1)
        self._build_preconditions_tab()
        self._build_knowledge_tab()
        self._build_drawing_tab()
        self._build_project_tab()
        self._build_advanced_tab()

        btn_row = QHBoxLayout()
        btn_check = QPushButton('检查配置')
        btn_check.clicked.connect(self._check_config)
        btn_row.addWidget(btn_check)
        btn_row.addStretch(1)
        btn_save = QPushButton('保存设置')
        btn_save.clicked.connect(self._on_save)
        btn_cancel = QPushButton('取消')
        btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(btn_save)
        btn_row.addWidget(btn_cancel)
        lay.addLayout(btn_row)

    # ------------------------------------------------------------ 表单构件
    def _form_tab(self, title: str, note: str = ''):
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(8, 8, 8, 8)
        if note:
            lab = QLabel(note)
            lab.setWordWrap(True)
            lab.setStyleSheet('color: #666; font-size: 9pt;')
            outer.addWidget(lab)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        inner = QWidget()
        form = QFormLayout(inner)
        form.setContentsMargins(4, 4, 10, 4)
        form.setVerticalSpacing(7)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        scroll.setWidget(inner)
        outer.addWidget(scroll, 1)
        self.tabs.addTab(page, title)
        return form, outer

    def _add_double(self, form, label, path, default=0.0, lo=0.0, hi=1.0,
                    decimals=3, step=0.01, suffix=''):
        w = QDoubleSpinBox()
        w.setDecimals(decimals)
        w.setRange(float(lo), float(hi))
        w.setSingleStep(float(step))
        if suffix:
            w.setSuffix(suffix)
        raw = _cfg_get(self.cfg, path, None)
        if raw is None or raw == '':
            raw = default
        try:
            val = float(raw)
        except Exception:
            val = float(default)
        w.setValue(val)
        form.addRow(label, w)
        self._fields.append((path, w, 'double'))
        self._managed_paths.add(path)
        return w

    def _add_int(self, form, label, path, default=0, lo=0, hi=100000, suffix=''):
        w = QSpinBox()
        w.setRange(int(lo), int(hi))
        if suffix:
            w.setSuffix(suffix)
        raw = _cfg_get(self.cfg, path, None)
        if raw is None or raw == '':
            raw = default
        try:
            val = int(raw)
        except Exception:
            val = int(default)
        w.setValue(val)
        form.addRow(label, w)
        self._fields.append((path, w, 'int'))
        self._managed_paths.add(path)
        return w

    def _add_check(self, form, label, path, default=False):
        w = QCheckBox()
        val = _cfg_get(self.cfg, path, default)
        w.setChecked(bool(val) if val is not None else bool(default))
        form.addRow(label, w)
        self._fields.append((path, w, 'check'))
        self._managed_paths.add(path)
        return w

    def _add_combo(self, form, label, path, items, default=''):
        w = QComboBox()
        for text, data in items:
            w.addItem(text, data)
        idx = w.findData(_cfg_get(self.cfg, path, default))
        w.setCurrentIndex(idx if idx >= 0 else 0)
        form.addRow(label, w)
        self._fields.append((path, w, 'combo'))
        self._managed_paths.add(path)
        return w

    @staticmethod
    def _note(text: str) -> QLabel:
        lab = QLabel(text)
        lab.setWordWrap(True)
        lab.setStyleSheet('color: #666; font-size: 8.5pt;')
        return lab

    # ------------------------------------------------------------ 解释前置
    def _build_preconditions_tab(self):
        form, _ = self._form_tab(
            '解释前置',
            '这些是每次快速解释/综合解释都会先读的门槛。剖面类型留“自动判定”时由曲线形态分段识别；'
            '砂泥岩与碳酸盐岩混互剖面不要强行钉死。')

        self._add_combo(form, '剖面类型', 'profile_type', (
            ('自动判定（推荐）', ''),
            ('砂泥岩剖面', 'sand_shale'),
            ('碳酸盐岩剖面', 'carbonate'),
        ), '')
        self._add_combo(form, '泥质含量方法', 'vsh_method', (
            ('两者结合（推荐，3）', 3),
            ('仅 GR 法（1）', 1),
            ('仅密度-中子交汇（2）', 2),
            ('元素/综合标定（6，按结合法执行）', 6),
        ), 3)
        self._add_double(form, '泥岩判定下限 VSH ≥', 'vsh_threshold.shale_min',
                         0.6, 0.0, 1.0, 3, 0.01)
        self._add_double(form, '砂岩判定上限 VSH <', 'vsh_threshold.sand_max',
                         0.3, 0.0, 1.0, 3, 0.01)
        self._add_double(form, '孔隙度解释下限 φ', 'porosity_threshold',
                         0.05, 0.0, 0.5, 3, 0.005)
        self._add_double(form, '剖面判定电阻率基线 Rt', 'resistivity_threshold',
                         20.0, 0.0, 100000.0, 1, 1.0, ' Ω·m')

        form.addRow(self._note('阿尔奇参数：Rw 是区域/分井决策，换井必须复核；a/m/n 默认 1/2/2。'))
        self._add_double(form, '阿尔奇 a', 'archie.a', 1.0, 0.1, 5.0, 3, 0.01)
        self._add_double(form, '阿尔奇 m', 'archie.m', 2.0, 0.5, 5.0, 3, 0.01)
        self._add_double(form, '阿尔奇 n', 'archie.n', 2.0, 0.5, 5.0, 3, 0.01)
        self._add_double(form, '地层水电阻率 Rw', 'archie.Rw',
                         0.05, 0.0001, 100.0, 4, 0.001, ' Ω·m')
        self._add_double(form, '泥岩电阻率 Rsh', 'archie.Rsh',
                         2.0, 0.01, 100.0, 3, 0.01, ' Ω·m')

        form.addRow(self._note('流体结论门槛：先满足孔隙度/泥质，再看 Sw 与 Rt；气层与油层分别设门槛。'))
        self._add_double(form, '最小解释孔隙度', 'interpretation.min_porosity',
                         0.08, 0.0, 0.5, 3, 0.005)
        self._add_double(form, '油气层最大 VSH', 'interpretation.max_vsh_for_oil_gas',
                         0.5, 0.0, 1.0, 3, 0.01)
        self._add_double(form, '水层最小 Sw', 'interpretation.min_sw_for_water',
                         0.6, 0.0, 1.0, 3, 0.01)
        self._add_double(form, '油层最大 Sw', 'interpretation.max_sw_for_oil',
                         0.5, 0.0, 1.0, 3, 0.01)
        self._add_double(form, '气层最大 Sw', 'interpretation.max_sw_for_gas',
                         0.4, 0.0, 1.0, 3, 0.01)
        self._add_double(form, '油层最小 Rt', 'interpretation.min_resistivity_for_oil',
                         20.0, 0.0, 100000.0, 1, 1.0, ' Ω·m')
        self._add_double(form, '气层最小 Rt', 'interpretation.min_resistivity_for_gas',
                         50.0, 0.0, 100000.0, 1, 1.0, ' Ω·m')
        self._add_double(form, '水层最小 Rt', 'interpretation.min_resistivity_for_water',
                         10.0, 0.0, 100000.0, 1, 1.0, ' Ω·m')
        self._add_double(form, '相似度阈值', 'interpretation.similarity_threshold',
                         0.5, 0.0, 1.0, 3, 0.01)

    # ------------------------------------------------------------ 知识库
    def _build_knowledge_tab(self):
        form, outer = self._form_tab(
            '知识库（logknow）',
            '知识闸门决定“证据够不够解释”：区域标定、机读条款、邻井案例、可校正判据、本井分类知识五项加权，'
            '低于阈值只报缺口、不硬出结论。')

        self._add_check(form, '启用知识闸门', 'kb_framework.enabled', True)
        self._add_int(form, '放行阈值（满分 100）', 'kb_framework.gate_min',
                      55, 0, 100, ' 分')
        self._add_int(form, '区域标定权重', 'kb_framework.weights.region', 30, 0, 100)
        self._add_int(form, '机读条款权重', 'kb_framework.weights.clause', 25, 0, 100)
        self._add_int(form, '邻井案例权重', 'kb_framework.weights.cases', 20, 0, 100)
        self._add_int(form, '可校正判据权重', 'kb_framework.weights.entry', 15, 0, 100)
        self._add_int(form, '本井分类知识权重', 'kb_framework.weights.well', 10, 0, 100)

        self.weights_total = QLabel('')
        self.weights_total.setStyleSheet('color: #1a5c9e; font-weight: bold;')
        form.addRow('权重合计', self.weights_total)

        self.core_cats_edit = QLineEdit(
            ','.join(str(x) for x in (_cfg_get(self.cfg, 'kb_framework.core_categories',
                                               []) or [])))
        self.core_cats_edit.setPlaceholderText('basic_data,lithology,log_interpretation,testing')
        form.addRow('解释必需分类', self.core_cats_edit)
        self._managed_paths.add('kb_framework.core_categories')

        db_path = os.path.join(self.repo_root, 'data', 'kb', 'kb.db')
        wk_dir = os.path.join(self.repo_root, 'data', 'kb', 'well_knowledge')
        state = '存在' if os.path.isfile(db_path) else '未找到（可先建库/入库）'
        form.addRow('知识库文件', self._note('%s（%s）' % (db_path, state)))
        form.addRow('井知识目录', self._note(wk_dir))
        form.addRow('知识条目目录', self._note(os.path.join(self.repo_root, 'knowledge', 'entries')))

        btn_open = QPushButton('打开知识库目录')
        btn_open.clicked.connect(lambda: self._open_path(os.path.dirname(db_path)))
        form.addRow('', btn_open)

        for path, w, kind in self._fields:
            if path.startswith('kb_framework.weights.') and kind == 'int':
                w.valueChanged.connect(self._refresh_weights_total)
        self._refresh_weights_total()

    def _refresh_weights_total(self):
        total = 0
        for path, w, kind in self._fields:
            if path.startswith('kb_framework.weights.') and kind == 'int':
                total += int(w.value())
        self.weights_total.setText('%d / 100' % total)
        self.weights_total.setStyleSheet(
            'color: %s; font-weight: bold;' %
            ('#1d7a3e' if total == 100 else '#b00020'))

    def _open_path(self, path: str):
        try:
            os.startfile(path)  # noqa: S606
        except Exception as e:
            QMessageBox.warning(self, '打开失败', str(e))

    # ------------------------------------------------------------ 绘图
    def _build_drawing_tab(self):
        form, _ = self._form_tab(
            '绘图（logvis）',
            '快速解释图与综合图共用 template 设置；PDF 默认矢量，保证岩性纹理不失真。')

        self.pdf_mode_combo = QComboBox()
        self.pdf_mode_combo.addItem('矢量（默认，纹理不失真）', 'vector')
        self.pdf_mode_combo.addItem('位图（兼容旧版，文件更小、速度快）', 'raster')
        idx = self.pdf_mode_combo.findData(_read_pdf_mode(self.repo_root))
        self.pdf_mode_combo.setCurrentIndex(idx if idx >= 0 else 0)
        form.addRow('PDF 输出模式', self.pdf_mode_combo)

        self.depth_unit_combo = QComboBox()
        for text, data in (('自动（按 LAS 单位）', 'auto'),
                           ('米制 m', 'm'), ('英制 ft', 'ft')):
            self.depth_unit_combo.addItem(text, data)
        unit = str(_cfg_get(self.qlpt, 'depth_scale.unit',
                            _cfg_get(self.cmpt, 'depth_scale.unit', 'auto')) or 'auto')
        j = self.depth_unit_combo.findData(unit)
        self.depth_unit_combo.setCurrentIndex(j if j >= 0 else 0)
        form.addRow('深度单位', self.depth_unit_combo)

        den_m, den_ft = self._template_scale_defaults()
        self.den_m_spin = QSpinBox()
        self.den_m_spin.setRange(50, 2000)
        self.den_m_spin.setValue(den_m)
        self.den_m_spin.setSuffix('（1:N）')
        form.addRow('米制比例尺', self.den_m_spin)
        self.den_ft_spin = QSpinBox()
        self.den_ft_spin.setRange(50, 2000)
        self.den_ft_spin.setValue(den_ft)
        self.den_ft_spin.setSuffix('（1:N）')
        form.addRow('英制比例尺', self.den_ft_spin)

        self.figwidth_spin = QDoubleSpinBox()
        self.figwidth_spin.setDecimals(1)
        self.figwidth_spin.setRange(8.0, 60.0)
        self.figwidth_spin.setSingleStep(1.0)
        self.figwidth_spin.setValue(float(_cfg_get(self.qlpt, 'figure.figwidth_inch',
                                                   _cfg_get(self.cmpt, 'figure.figwidth_inch', 24.0)) or 24.0))
        self.figwidth_spin.setSuffix(' in')
        form.addRow('图幅宽度', self.figwidth_spin)

        self.title_h_spin = QDoubleSpinBox()
        self.title_h_spin.setDecimals(1)
        self.title_h_spin.setRange(0.5, 10.0)
        self.title_h_spin.setSingleStep(0.5)
        self.title_h_spin.setValue(float(_cfg_get(self.qlpt, 'figure.title_height_cm',
                                                   _cfg_get(self.cmpt, 'figure.title_height_cm', 2.0)) or 2.0))
        self.title_h_spin.setSuffix(' cm')
        form.addRow('图名区高度', self.title_h_spin)

        form.addRow(self._note('综合图绘制范围：默认从“有效曲线数 > 门槛”的首个深度开始，'
                               '避免导管/未测段占用图幅。'))
        self._add_check(form, '启用有效曲线起点裁剪', 'plot_range.enabled', True)
        self._add_int(form, '起点最少有效曲线数', 'plot_range.start_min_valid_curves',
                      3, 1, 20, ' 条')
        self._add_check(form, '同时裁掉底部无效段', 'plot_range.crop_bottom', False)

    def _template_scale_defaults(self):
        den_m, den_ft = 200, 240
        q = _cfg_get(self.qlpt, 'figure.curve_scale_den', None)
        if isinstance(q, dict):
            den_m = int(q.get('m') or den_m)
            den_ft = int(q.get('ft') or den_ft)
        else:
            v = _cfg_get(self.qlpt, 'figure.curve_scale.m', '')
            if isinstance(v, str) and ':' in v:
                try:
                    den_m = int(v.split(':')[1])
                except Exception:
                    pass
        c = self.cmpt.get('figure') or {}
        legacy = c.get('curve_scale_den')
        if isinstance(legacy, (int, float)):
            den_ft = int(legacy)
        cs = str(c.get('curve_scale') or '')
        if ':' in cs:
            try:
                den_m = int(cs.split(':')[1])
            except Exception:
                pass
        return den_m, den_ft

    # ------------------------------------------------------------ 项目资料
    def _build_project_tab(self):
        form, _ = self._form_tab(
            '项目资料',
            '全局设置只管“解释参数”；每口井的主 LAS、气测、录井图、核磁、电成像仍在该井右键指定，'
            '避免把一口井的资料误套到别的井。')

        form.addRow('当前项目根', self._note(self.project_root or '（未打开项目）'))
        form.addRow('项目配置文件', self._note(
            pcfg.config_path(self.project_root) if self.project_root else '（未打开项目）'))

        self.source_roots_edit = QTextEdit()
        self.source_roots_edit.setPlaceholderText('每行一个候选原始资料根目录，例如 D:\\360\\Brasil')
        self.source_roots_edit.setFixedHeight(120)
        roots = list((self.project_cfg or {}).get('source_roots') or [])
        self.source_roots_edit.setPlainText('\n'.join(roots))
        form.addRow('候选原始资料根', self.source_roots_edit)

        form.addRow('井级资料指定', self._note(
            '主 LAS / 气测 / 甲方出图格式 / 录井图 / 核磁 / 电成像：项目树右键井 → “编辑井信息/资料指定”。'
            '这些是井级事实，不放在全局设置里。'))
        form.addRow('区域知识', self._note(
            '区域流体类型（油/气/油气）、无水层、煤层/碳质泥岩等也按井写在该井 info.json 的“区域知识”组；'
            '全局设置不做“一刀切”的流体类型，避免 TITAS-31 气田被别的油井口径带偏。'))
        form.addRow('批量作业', self._note(
            '项目 → 批量快速解释 / 批量综合解释；作业串行执行，产物落回 output/<井名>/。'))

    # ------------------------------------------------------------ 高级参数
    def _build_advanced_tab(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(8, 8, 8, 8)
        note = self._note(
            '这里列出 logint.json 中未被前面各页收编的全部参数（井筒校正、特殊岩性、成层性、'
            '流体一致性等）。值按 JSON 语法解析：数字、true/false、null、数组、对象；'
            '普通字符串直接写。改这里等于改解释算法门槛，建议改前先备份/检查。')
        lay.addWidget(note)

        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel('过滤：'))
        self.adv_filter = QLineEdit()
        self.adv_filter.setPlaceholderText('输入参数路径关键词，如 casing / seal / gas')
        self.adv_filter.textChanged.connect(self._filter_advanced)
        filter_row.addWidget(self.adv_filter, 1)
        lay.addLayout(filter_row)

        self.adv_table = QTableWidget(0, 2)
        self.adv_table.setHorizontalHeaderLabels(['参数路径', '值'])
        self.adv_table.horizontalHeader().setStretchLastSection(True)
        self.adv_table.verticalHeader().setVisible(False)
        self.adv_table.setColumnWidth(0, 330)
        lay.addWidget(self.adv_table, 1)
        self.tabs.addTab(page, '高级参数')

        flat = _flatten_mapping(self.cfg, skip_paths=self._managed_paths,
                                skip_prefixes=_SETTINGS_DEAD_PREFIXES)
        for path in sorted(flat):
            self._append_advanced_row(path, flat[path])

    def _append_advanced_row(self, path: str, value):
        r = self.adv_table.rowCount()
        self.adv_table.insertRow(r)
        item_path = QTableWidgetItem(path)
        item_path.setFlags(item_path.flags() & ~Qt.ItemIsEditable)
        self.adv_table.setItem(r, 0, item_path)
        if isinstance(value, (dict, list)):
            text = json.dumps(value, ensure_ascii=False)
        elif isinstance(value, bool):
            text = 'true' if value else 'false'
        elif value is None:
            text = 'null'
        else:
            text = str(value)
        self.adv_table.setItem(r, 1, QTableWidgetItem(text))

    def _filter_advanced(self, text: str):
        needle = str(text or '').strip().lower()
        for r in range(self.adv_table.rowCount()):
            item = self.adv_table.item(r, 0)
            path = item.text().lower() if item else ''
            self.adv_table.setRowHidden(r, bool(needle) and needle not in path)

    # ------------------------------------------------------------ 取值/写回
    def _collect_fields(self, cfg: dict):
        for path, w, kind in self._fields:
            if kind == 'double':
                val = float(w.value())
            elif kind == 'int':
                val = int(w.value())
            elif kind == 'check':
                val = bool(w.isChecked())
            elif kind == 'combo':
                val = w.currentData()
                if val is None:
                    val = ''
            else:
                val = w.text()
            _set_nested_value(cfg, path, val)

    def _field_value(self, path: str, default=None):
        for p, w, kind in self._fields:
            if p != path:
                continue
            if kind == 'double':
                return float(w.value())
            if kind == 'int':
                return int(w.value())
            if kind == 'check':
                return bool(w.isChecked())
            if kind == 'combo':
                return w.currentData()
            return w.text()
        return default

    def _collect_advanced(self, cfg: dict):
        for r in range(self.adv_table.rowCount()):
            item_path = self.adv_table.item(r, 0)
            item_val = self.adv_table.item(r, 1)
            path = item_path.text().strip() if item_path else ''
            if not path:
                continue
            try:
                val = _coerce_json_text(item_val.text() if item_val else '')
            except Exception as e:
                raise ValueError('高级参数 %s：%s' % (path, e))
            _set_nested_value(cfg, path, val)

    def _collect_plot_templates(self):
        qlpt = json.loads(json.dumps(self.qlpt, ensure_ascii=False))
        cmpt = json.loads(json.dumps(self.cmpt, ensure_ascii=False))
        mode = self.pdf_mode_combo.currentData() or 'vector'
        mode = 'raster' if str(mode).lower() == 'raster' else 'vector'
        den_m = int(self.den_m_spin.value())
        den_ft = int(self.den_ft_spin.value())
        unit = self.depth_unit_combo.currentData() or 'auto'
        width = float(self.figwidth_spin.value())
        title_h = float(self.title_h_spin.value())

        for tpl, is_ql in ((qlpt, True), (cmpt, False)):
            tpl.setdefault('figure', {})['pdf_mode'] = mode
            tpl['figure']['figwidth_inch'] = width
            tpl['figure']['title_height_cm'] = title_h
            tpl.setdefault('depth_scale', {})['unit'] = unit
            if is_ql:
                tpl['figure']['curve_scale_den'] = {'m': den_m, 'ft': den_ft}
                tpl['figure']['curve_scale'] = {'m': '1:%d' % den_m,
                                                'ft': '1:%d' % den_ft}
            else:
                # cmpt 的旧单值形态：curve_scale 是米制分母，curve_scale_den 是英制分母
                tpl['figure']['curve_scale'] = '1:%d' % den_m
                tpl['figure']['curve_scale_den'] = den_ft
        return qlpt, cmpt, mode

    def _collect_project_cfg(self):
        cfg = dict(self.project_cfg or {})
        roots = []
        for line in str(self.source_roots_edit.toPlainText() or '').splitlines():
            p = line.strip().strip('"').strip("'")
            if p:
                roots.append(os.path.abspath(p))
        cfg['source_roots'] = roots
        return cfg

    def apply(self):
        """写回全部配置；返回 (ok, message)。供保存按钮和测试共用。"""
        try:
            cfg = json.loads(json.dumps(self.cfg, ensure_ascii=False))
            self._collect_fields(cfg)
            self._collect_advanced(cfg)
            core = [x.strip() for x in str(self.core_cats_edit.text() or '').replace('，', ',').split(',') if x.strip()]
            _set_nested_value(cfg, 'kb_framework.core_categories', core)
            qlpt, cmpt, mode = self._collect_plot_templates()
            proj = self._collect_project_cfg() if self.project_root else None

            _write_json_dict_atomic(self.logint_path, cfg)
            _write_json_dict_atomic(_settings_template_path(self.repo_root, 'qlpt.json'), qlpt)
            _write_json_dict_atomic(_settings_template_path(self.repo_root, 'cmpt.json'), cmpt)
            if proj is not None:
                if not pcfg.save_config(self.project_root, proj):
                    return False, '项目配置写入失败：%s' % pcfg.config_path(self.project_root)

            self.cfg = cfg
            self.qlpt = qlpt
            self.cmpt = cmpt
            if proj is not None:
                self.project_cfg = proj
        except Exception as e:
            return False, '设置保存失败：%s' % e

        self.saved_message = ('设置已保存：解释前置/知识库/绘图参数 → %s；'
                              'PDF=%s；项目源根 %d 个。' %
                              (os.path.basename(self.logint_path),
                               '矢量' if mode == 'vector' else '位图',
                               len((self.project_cfg or {}).get('source_roots') or [])))
        return True, self.saved_message

    def _check_config(self):
        issues, notes = [], []
        try:
            core = [x.strip() for x in str(self.core_cats_edit.text() or '').replace('，', ',').split(',') if x.strip()]
            if not core:
                issues.append('解释必需分类为空。')
            total = sum(int(w.value()) for path, w, kind in self._fields
                        if path.startswith('kb_framework.weights.') and kind == 'int')
            if total != 100:
                issues.append('知识闸门权重合计 %d，应为 100。' % total)
            shale = float(self._field_value('vsh_threshold.shale_min', 0.6))
            sand = float(self._field_value('vsh_threshold.sand_max', 0.3))
            if shale <= sand:
                issues.append('泥岩下限应大于砂岩上限（当前 %.2f / %.2f）。' % (shale, sand))
            if float(self._field_value('archie.Rw', 0.05) or 0.05) <= 0:
                issues.append('Rw 必须大于 0。')
            roots = [ln.strip() for ln in str(self.source_roots_edit.toPlainText() or '').splitlines() if ln.strip()]
            for p in roots:
                if not os.path.isdir(os.path.expanduser(p)):
                    notes.append('源根不存在（保存后仍可使用，但扫描会跳过）：%s' % p)
            bad = []
            for r in range(self.adv_table.rowCount()):
                ip, iv = self.adv_table.item(r, 0), self.adv_table.item(r, 1)
                if not ip or not ip.text().strip():
                    continue
                try:
                    _coerce_json_text(iv.text() if iv else '')
                except Exception:
                    bad.append(ip.text().strip())
            if bad:
                issues.append('高级参数 JSON 语法错误：%s' % '、'.join(bad[:5]))
            notes.append('PDF 模式：%s' % ('矢量' if (self.pdf_mode_combo.currentData() or 'vector') == 'vector' else '位图'))
            notes.append('项目源根：%d 个' % len(roots))
        except Exception as e:
            issues.append(str(e))
        text = []
        if issues:
            text.append('需要修正：\n- ' + '\n- '.join(issues))
        if notes:
            text.append('提示：\n- ' + '\n- '.join(notes))
        QMessageBox.information(self, '配置检查', '\n\n'.join(text) or '未发现问题。')

    def _on_save(self):
        ok, msg = self.apply()
        if not ok:
            QMessageBox.critical(self, '设置保存失败', msg)
            return
        QMessageBox.information(self, '设置已保存', msg)
        self.accept()



#: 【R91】曲线节点在树项里的 UserRole 槽位（存列名，供拖拽 / 双击取用）
TREE_COLUMN_ROLE = Qt.UserRole + 200
#: 【R94】数据集节点槽位（存 JSON：{well, path, dtype, columns}，供整份数据拖入绘图）
TREE_DATASET_ROLE = Qt.UserRole + 201


class _ProjectTree(_qc.TreeViewCompat):
    """项目树：支持把「曲线」节点以 logvis 协议拖进交互绘图窗口（R91）。

    只有挂了 TREE_COLUMN_ROLE（列名）的节点可拖；mime 载荷与
    logvis._CurveTreeWidget / TrackCanvas 的约定完全一致
    （``application/x-logvis-curve`` = 列名 utf-8），因此拖进
    交互绘图画布即自动按族成图（数值曲线 / 岩性色块道 / 二维谱）。

    【R94】**数据集节点**（测井 LAS / 气测 / 录井图…）也可拖：
    载荷 ``application/x-logint-dataset`` = JSON，画布收到后若该文件通道
    不在已载入数据里，会自动读该文件并按深度插值合并，再逐条加入道。
    """

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.setDragEnabled(True)
        # 【R151】项目树同时接收外部文件拖入：拖 LAS / 气测 / 资料到树上
        #   即按井名直接建井并入项目，不再要求先右键“添加井”再加载。
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDrop)
        self.setDefaultDropAction(Qt.CopyAction)

    def dragEnterEvent(self, event):
        """外部文件拖入项目树：接收；树内曲线/数据集拖拽仍走原协议。"""
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event):
        """拖入的文件直接加载：LAS 头井名定井，无井名则新建。"""
        if event.mimeData().hasUrls():
            paths = []
            for u in event.mimeData().urls():
                p = u.toLocalFile()
                if p and os.path.isfile(p):
                    paths.append(p)
            if paths:
                browser = getattr(self, 'browser', None)
                if browser is not None:
                    browser._direct_load_paths(paths)
            event.acceptProposedAction()
            return
        super().dropEvent(event)

    def startDrag(self, supportedActions):
        item = self.currentItem()
        if item is None:
            return
        col = item.data(0, TREE_COLUMN_ROLE)
        ds_json = item.data(0, TREE_DATASET_ROLE)
        if col:
            md = QMimeData()
            md.setData('application/x-logvis-curve', str(col).encode('utf-8'))
            drag = QDrag(self)
            drag.setMimeData(md)
            drag.exec(Qt.CopyAction)
            return
        if ds_json:
            md = QMimeData()
            md.setText(str(ds_json))
            md.setData('application/x-logint-dataset', str(ds_json).encode('utf-8'))
            drag = QDrag(self)
            drag.setMimeData(md)
            drag.exec(Qt.CopyAction)


class _ColorCell(QPushButton):
    """【R114】变量库颜色单元格：点开系统色板（QColorDialog）选色，不写代码。"""

    def __init__(self, color: str = '#1f77b4', parent=None):
        super().__init__(parent)
        self._color = str(color or '#1f77b4')
        self.setFixedHeight(24)
        self.setCursor(Qt.PointingHandCursor)
        self.clicked.connect(self._pick)
        self._apply()

    def _apply(self):
        c = self._color
        try:
            q = QColor(c)
            lum = (q.red() * 299 + q.green() * 587 + q.blue() * 114) / 1000.0
            fg = '#111111' if lum > 145 else '#ffffff'
        except Exception:
            fg = '#111111'
        self.setText(c)
        self.setStyleSheet('QPushButton{background:%s;color:%s;border:1px solid #b9c2cc;'
                           'border-radius:3px;font-family:Consolas;font-size:8.5pt;}'
                           'QPushButton:hover{border:1px solid #1a5c9e;}' % (c, fg))
        self.setToolTip('单击打开色板选择颜色')

    def color(self) -> str:
        return self._color

    def set_color(self, color: str):
        if color:
            self._color = str(color)
            self._apply()

    def _pick(self):
        c = QColorDialog.getColor(QColor(self._color), self, '选择分支变量颜色')
        if c.isValid():
            self._color = c.name()
            self._apply()


class ProjectBrowser:
    """项目浏览器主窗口。

    左树 = Project browser；右侧 = Properties window；底部 = Output window。
    """

    def __init__(self, root_dir: str, source_root: str = '',
                 on_open_well=None, parent=None):
        self.root_dir = os.path.abspath(root_dir)
        self.source_root = source_root or ''
        self.on_open_well = on_open_well
        self.project = pm.scan_project(self.root_dir, self.source_root,
                                       file_map=pcfg.wells_with_files(self.root_dir))
        self._wells_by_iid: dict[str, pm.Well] = {}
        self._ds_by_iid: dict[str, pm.Dataset] = {}
        self._root_iid = ''
        self._filter_timer = None
        self._job_queue: queue.Queue = queue.Queue()
        self._job_running = False
        self._job_runner: pjob.JobRunner | None = None
        self._batch_queue: list = []
        self._batch_job: str = ''
        self._open_logview_windows: list = []   # R85: 保持交互绘图窗口引用，防 Qt GC
        self._last_source_dir = ''              # 【R92】浏览到的数据源目录（井目录）
        self._shutting_down = False             # 【R121】防止 closeEvent 重入

        # Qt 要求先有 QApplication 才能创建任何 QWidget
        _qg.get_app()
        self.win = QMainWindow(parent)
        # 【R92】产品名只出现一次（页头大标题）；标题栏只显示项目名，避免重复。
        self.win.setWindowTitle('智能测井解释系统 · 项目工作台')
        self.win.resize(1280, 780)
        self.win.setMinimumSize(1024, 620)
        self.win.setStyleSheet('QWidget { background: %s; color: %s; }' % (C_BG, C_TEXT))

        self._init_style()
        self._build_header()
        self._build_body()
        self._build_output()
        # 【R90】启动静默直出界面：主进程 stdout/stderr/logging 全部改道
        # 界面输出区，执行信息不再出现在控制台。必须在 refresh 之前装，
        # 这样刷新等动作产生的 print 也能进输出区。
        self._stdout_orig = sys.stdout
        self._stderr_orig = sys.stderr
        self._install_output_redirect()
        self.refresh()
        self._bind_keys()
        self._poll_job_queue()
        # 【R89】多项目支持：菜单栏 + 窗口标题带项目名 + 记录最近项目
        self._build_menubar()
        self._update_title()
        self._recent_record(self.root_dir)
        # 【R121】主窗口关闭 = 整个程序收尾：关掉所有交互绘图图窗、终止作业子进程
        self.win.closeEvent = self._on_window_close

    # ---------------- 作业（QuickLook / 综合解释） ----------------

    def _on_job_log(self, msg: str):
        """来自作业线程的日志 → 排队（GUI 线程统一消费，线程安全）。"""
        self._job_queue.put(('log', msg))

    def post_log(self, msg: str):
        """【R90】任意线程把一行执行信息送进输出区（stdout 重定向入口）。"""
        self._job_queue.put(('log', msg))

    def _install_output_redirect(self):
        """接管主进程 stdout/stderr 与 logging 控制台流 → 界面输出区。"""
        self._out_stream = _StreamToLog(self, self._stdout_orig)
        self._err_stream = _StreamToLog(self, self._stderr_orig)
        sys.stdout = self._out_stream
        sys.stderr = self._err_stream
        # logging 的控制台 handler 在本模块导入前就已绑定真 stdout 对象，
        # 这里一并改道，logger.info 等也进输出区（文件日志不受影响）。
        try:
            import logging
            for h in logging.getLogger().handlers:
                if isinstance(h, logging.StreamHandler) \
                        and not isinstance(h, logging.FileHandler):
                    h.stream = self._out_stream
        except Exception:
            pass

    def restore_streams(self):
        """恢复原 stdout/stderr（GUI 退出后控制台恢复正常，错误可见）。"""
        try:
            if self._out_stream is not None and self._out_stream._buf:
                self._out_stream._browser.post_log(self._out_stream._buf.strip())
                self._out_stream._buf = ''
        except Exception:
            pass
        sys.stdout = self._stdout_orig
        sys.stderr = self._stderr_orig

    def _on_job_done(self, code: int, label: str):
        self._job_queue.put(('done', (code, label)))

    def _poll_job_queue(self):
        """在 GUI 线程消费作业消息（避免跨线程操作 tk）。"""
        try:
            while True:
                kind, payload = self._job_queue.get_nowait()
                if kind == 'log':
                    self._log(payload)
                else:
                    code, label = payload
                    self._job_running = False
                    self._log('── %s 结束（退出码 %s）──' % (label, code))
                    self.refresh()
                    # 批量队列续跑（项目级作业的串行执行）
                    if getattr(self, '_batch_queue', None):
                        self._start_next_batch()
        except queue.Empty:
            pass
        try:
            QTimer.singleShot(200, self._poll_job_queue)
        except Exception:
            pass

    # ---------------- 界面骨架 ----------------

    # ---------------- 界面骨架 ----------------

    def _init_style(self):
        # Qt 下用样式表统一配色（tkinter 的 ttk.Style 概念不再需要）
        self.win.setStyleSheet("""
            QTreeWidget { background: %s; border: 1px solid %s; }
            QTreeWidget::item { height: 22px; }
            QTreeWidget::item:selected { background: #d6e4f5; color: %s; }
            QHeaderView::section { background: #e9ecf1; color: %s;
                                  border: none; padding: 3px; }
            QTabWidget::pane { border: 1px solid %s; background: %s; }
            QPushButton { padding: 3px 8px; }
            QLabel { background: transparent; }
        """ % (C_PANEL, C_LINE, C_TEXT, C_TEXT, C_LINE, C_PANEL))

    def _mk_button(self, parent, text, slot):
        b = QPushButton(text)
        b.clicked.connect(slot)
        return b

    def _mk_label(self, text, bold=False, small=False, muted=False, parent=None):
        lab = QLabel(text)
        if bold:
            lab.setStyleSheet('font-weight: bold;')
        if small or muted:
            lab.setStyleSheet('color: %s; font-size: 8pt;' % C_MUTED)
        return lab

    def _mk_tile(self, text, tip, slot):
        """功能区按钮（Techlog ribbon 风格：短标签 + 悬浮说明）。"""
        b = QPushButton(text)
        b.setFixedSize(88, 32)
        b.setToolTip(tip)
        b.setStyleSheet(
            'QPushButton { background: #eef3f9; border: 1px solid %s; '
            'border-radius: 3px; color: %s; font-size: 9pt; }'
            'QPushButton:hover { background: #dce9f7; }' % (C_LINE, C_ACCENT))
        b.clicked.connect(slot)
        if text == '交互绘图':
            # 兼容 R85 冒烟/脚本对按钮的引用
            self.btn_logview = b
        return b

    def _ribbon_group(self, title, tiles):
        """一个功能分组：标题 + 一行按钮。"""
        frame = QFrame()
        frame.setStyleSheet('background: transparent;')
        vl = QVBoxLayout(frame)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(1)
        cap = self._mk_label(title, bold=True, small=True)
        cap.setStyleSheet('color: %s; font-size: 8pt; font-weight: bold;' % C_MUTED)
        vl.addWidget(cap)
        hl = QHBoxLayout()
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(3)
        for text, tip, slot in tiles:
            hl.addWidget(self._mk_tile(text, tip, slot))
        vl.addLayout(hl)
        return frame

    def _build_header(self):
        central = QWidget()
        self.win.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(2)

        # 顶栏
        hdr = QFrame()
        hdr.setStyleSheet('background: %s;' % C_PANEL)
        hl = QHBoxLayout(hdr)
        hl.setContentsMargins(10, 6, 10, 6)

        # 【R95】品牌名与「项目工作台」都只在窗口标题栏显示，界面内不再重复。
        # 顶栏只放当前项目路径与刷新按钮。
        # 顶栏不再显示「项目工作台」文字（已并入窗口标题）
        self.path_var = _qc.Var()
        self.lbl_path = self._mk_label('', small=True, muted=True)
        self.path_var.bind_label(self.lbl_path)
        hl.addWidget(self.lbl_path, 1)
        # 【R92】主界面不再提供「项目根设置」：项目根由 project.json /
        # 最近项目清单（文件里已记录）决定，界面只读展示当前项目。
        hl.addWidget(self._mk_button(hdr, '刷新', self.refresh))
        root.addWidget(hdr)

        # 【R95】原来的"功能区"（数据功能/解释处理/项目级 三组按钮）已改为
        # 菜单栏同级菜单：文件 | 数据 | 解释处理 | 项目 —— 入口唯一、层级一致，
        # 界面上不再有一排重复的按钮。

        # 过滤条（实时生效 + 防抖）
        flt = QWidget()
        fl = QHBoxLayout(flt)
        fl.setContentsMargins(10, 4, 10, 2)
        fl.addWidget(self._mk_label('过滤', bold=True))
        self.search_var = _qc.Var()
        self.le_search = QLineEdit()
        self.le_search.setFixedWidth(220)
        self.le_search.textChanged.connect(lambda t: self.search_var.set(t))
        self.search_var.trace_add('write', lambda *a: self._schedule_filter())
        fl.addWidget(self.le_search)

        fl.addWidget(self._mk_label('状态', small=True, muted=True))
        self.status_var = _qc.Var('全部')
        self.cmb_status = QComboBox()
        self.cmb_status.setFixedWidth(110)
        self.cmb_status.addItems(['全部'] + [v[0] for v in pm.WELL_STATUS.values()])
        self.cmb_status.currentTextChanged.connect(lambda t: (self.status_var.set(t), self.refresh()))
        fl.addWidget(self.cmb_status)

        fl.addWidget(self._mk_label('分组', small=True, muted=True))
        self.group_var = _qc.Var('不分组')
        self.cmb_group = QComboBox()
        self.cmb_group.setFixedWidth(110)
        self.cmb_group.addItems(['不分组', '按状态', '按国别', '按区块'])
        self.cmb_group.currentTextChanged.connect(lambda t: (self.group_var.set(t), self.refresh()))
        fl.addWidget(self.cmb_group)

        self.show_vars = _qc.Var(False)
        self.chk_expand = QCheckBox('展开全部变量')
        self.chk_expand.stateChanged.connect(
            lambda s: (self.show_vars.set(s == Qt.Checked), self.refresh()))
        fl.addWidget(self.chk_expand)

        fl.addWidget(self._vline())
        fl.addWidget(self._mk_label('数据源', small=True, muted=True))
        self.src_var = _qc.Var('（未选择数据源目录）')
        self.lbl_src = self._mk_label('', small=True, muted=True)
        self.src_var.bind_label(self.lbl_src)
        self.lbl_src.setMaximumWidth(320)
        fl.addWidget(self.lbl_src)
        # 【R94/R95/R110】数据源显示：该井已加载的资料文件（同类可多份，按数据集名区分）；
        # 加载入口只在「数据」菜单里，过滤条不再放重复按钮。

        fl.addStretch(1)
        self._member_var = _qc.Var('成员 0（已登记 0）')
        self.lbl_member = self._mk_label('', small=True, muted=True)
        self._member_var.bind_label(self.lbl_member)
        fl.addWidget(self.lbl_member)
        self.stat_var = _qc.Var()
        self.lbl_stat = self._mk_label('', small=True, muted=True)
        self.stat_var.bind_label(self.lbl_stat)
        fl.addWidget(self.lbl_stat)
        root.addWidget(flt)

        # 主体区（树 + 属性）由 _build_body 追加到 root
        self._root_layout = root

    def _vline(self):
        ln = QFrame()
        ln.setFrameShape(QFrame.VLine)
        ln.setFrameShadow(QFrame.Sunken)
        return ln

    def _build_body(self):
        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(10, 4, 10, 4)
        bl.setSpacing(0)
        # 【R185】左树 / 右侧绘图之间用可拖动分隔条：两个面板都能拉大拉小
        self._body_splitter = QSplitter(Qt.Horizontal)
        self._body_splitter.setHandleWidth(6)
        self._body_splitter.setChildrenCollapsible(False)
        self._body_splitter.setStyleSheet(
            'QSplitter::handle { background: #d9dde3; }'
            'QSplitter::handle:hover { background: %s; }' % C_ACCENT)

        # ---- 左：项目浏览器 ----
        left = QFrame()
        left.setFrameShape(QFrame.StyledPanel)
        ll = QVBoxLayout(left)
        ll.setContentsMargins(4, 4, 4, 4)
        cap = self._mk_label('项目浏览器', bold=True)
        cap.setToolTip('可直接把 LAS / 气测 / 资料文件拖进树：按井名自动建井并加载')
        ll.addWidget(cap)
        tag_colors = dict(COLOR_MAP)
        tag_colors.update(STATUS_TAG)
        self.tree = _ProjectTree(left, columns=('type', 'detail'),
                                 tag_colors=tag_colors)
        self.tree.browser = self
        self.tree.setAlternatingRowColors(False)
        ll.addWidget(self.tree, 1)
        left.setMinimumWidth(220)
        self._body_splitter.addWidget(left)

        # 右键菜单（作业入口挂在井节点上）
        self.menu = QMenu(self.win)
        for label, slot in (
                ('快速解释图（Quick Look）', self._menu_quicklook),
                ('综合解释', self._menu_comprehensive),
                ('气测解释', self._menu_gas),
                ('核磁处理', self._menu_nmr),
                ('电成像处理', self._menu_fmi),
                ('交互绘图（logvis）…', self._menu_logview),
                (None, None),
                ('清除资料指定', self._menu_clear_inputs),
                (None, None),
                ('打开该井解释', self._menu_open_well),
                ('打开产物目录', self._menu_open_dir),
                ('打开源资料目录', self._menu_open_source),
                ('编辑井信息（info.json）…', self._menu_edit_info),
                ('复制路径', self._menu_copy_path),
                (None, None),
                ('追加资料文件（不复制）', self._menu_bind_source),
                ('重命名井…', self._menu_rename_well),
                ('从项目移除', self._menu_remove_well),
                ('按此条件选择变量…', self._menu_conditional)):
            if label is None:
                self.menu.addSeparator()
            else:
                act = QAction(label, self.win)
                act.triggered.connect(slot)
                self.menu.addAction(act)
        self.menu_project = QMenu(self.win)
        for label, slot in (
                ('批量快速解释图（待解释井）', lambda: self._run_batch('quicklook')),
                ('批量综合解释（待解释井）', lambda: self._run_batch('comprehensive')),
                (None, None),
                ('气测解释（选中井）', self._menu_gas),
                ('核磁处理（选中井）', self._menu_nmr),
                ('电成像处理（选中井）', self._menu_fmi),
                (None, None),
                ('刷新', self.refresh)):
            if label is None:
                self.menu_project.addSeparator()
            else:
                act = QAction(label, self.win)
                act.triggered.connect(slot)
                self.menu_project.addAction(act)

        # ---- 右：属性 / 功能（Techlog Properties window + Process panel） ----
        right = QFrame()
        right.setFrameShape(QFrame.StyledPanel)
        rl = QVBoxLayout(right)
        rl.setContentsMargins(4, 3, 4, 3)
        self.right_nb = QTabWidget()
        rl.addWidget(self.right_nb, 1)

        # 属性页（原 Properties window，保持原有六个分页）
        prop_page = QWidget()
        pl = QVBoxLayout(prop_page)
        pl.setContentsMargins(4, 2, 4, 2)
        self.prop_title = self._mk_label('（未选择对象）', bold=True)
        self.prop_title.setStyleSheet('color: %s; font-weight: bold;' % C_ACCENT)
        pl.addWidget(self.prop_title)
        self.prop_type = self._mk_label('', small=True, muted=True)
        pl.addWidget(self.prop_type)
        # 【R97】属性页里的井信息编辑入口：选中井才出现，与右键「编辑井信息」同一动作
        self.row_edit_info = QWidget()
        rh = QHBoxLayout(self.row_edit_info)
        rh.setContentsMargins(0, 0, 0, 0)
        self.btn_edit_info = QPushButton('编辑井信息（info.json）…')
        self.btn_edit_info.setToolTip('直接改 <井名>info.json：图头、井信息页与出图文字同源')
        self.btn_edit_info.clicked.connect(lambda: self._menu_edit_info())
        rh.addWidget(self.btn_edit_info)
        rh.addStretch(1)
        self.row_edit_info.setVisible(False)
        pl.addWidget(self.row_edit_info)
        self.nb = QTabWidget()
        pl.addWidget(self.nb, 1)
        self._tabs: dict = {}
        for key in ('概览', '井信息', '数据集', '变量', '资料', '原始'):
            txt = _qc.TextCompat(prop_page)
            txt.setStyleSheet('font-family: Consolas; font-size: 9pt;')
            self.nb.addTab(txt, key)
            self._tabs[key] = txt
        self.right_nb.addTab(prop_page, '属性')

        # 功能页（每个功能区按钮各自一套说明 + 动作）
        func_page = QWidget()
        fl2 = QVBoxLayout(func_page)
        fl2.setContentsMargins(4, 4, 4, 4)
        self.func_title = self._mk_label('（未选择功能）', bold=True)
        self.func_title.setStyleSheet('color: %s; font-weight: bold; font-size: 11pt;' % C_ACCENT)
        fl2.addWidget(self.func_title)
        self.func_text = _qc.TextCompat(func_page)
        self.func_text.setReadOnly(True)
        self.func_text.setStyleSheet('font-family: Consolas; font-size: 9pt;')
        # 【R87】功能页两页：普通功能说明 / 变量字典库编辑器（表格增删改）
        self.func_stack = QStackedWidget()
        self.func_stack.addWidget(self.func_text)                 # index 0
        self.catalog_page = self._build_catalog_page()            # index 1
        self.func_stack.addWidget(self.catalog_page)
        self.conditional_page = self._build_conditional_page()    # index 2
        self.func_stack.addWidget(self.conditional_page)
        # 【R92】「候选源根管理」页取消（源目录改为添加井/数据加载时按文件夹绑定）
        self.batch_page = self._build_batch_add_page()            # index 3
        self.func_stack.addWidget(self.batch_page)
        # 【R89】项目管理（新建 / 打开 / 保存 / 最近项目）
        self.project_page = self._build_project_page()            # index 4
        self.func_stack.addWidget(self.project_page)
        fl2.addWidget(self.func_stack, 1)
        # 输入行：与「数据加载」共用扫描结果，下拉可选/可直接粘贴路径，无文件对话框
        self.func_input_row = QHBoxLayout()
        self.func_input_row.setContentsMargins(0, 2, 0, 2)
        self.func_input_lab = self._mk_label('输入数据', small=True, muted=True)
        self.func_input_type = QComboBox()
        for k in pcfg.WELL_OPTIONS:
            self.func_input_type.addItem(pcfg.WELL_OPTION_LABELS.get(k, k), k)
        self.func_input_type.addItem('原始资料目录', 'source_dir')
        self.func_input_type.setFixedWidth(120)
        self.func_input_type.currentIndexChanged.connect(
            lambda: self._fill_func_input(getattr(self, '_func_input_kind', '')))
        self.func_input_combo = QComboBox()
        self.func_input_combo.setEditable(True)
        self.func_input_combo.setMinimumWidth(360)
        self.func_input_apply = QPushButton('应用输入')
        self.func_input_apply.clicked.connect(self._apply_func_input)
        self.func_input_row.addWidget(self.func_input_lab)
        self.func_input_row.addWidget(self.func_input_type)
        self.func_input_row.addWidget(self.func_input_combo, 1)
        self.func_input_row.addWidget(self.func_input_apply)
        fl2.addLayout(self.func_input_row)
        self.func_actions = QHBoxLayout()
        self.func_actions.setContentsMargins(0, 2, 0, 0)
        fl2.addLayout(self.func_actions)
        self.right_nb.addTab(func_page, '功能')
        # 【R178】右侧改为「属性/功能」与「嵌入 logvis」两页：
        #   选井 → 交互绘图即在右侧原地打开，左树仍可见（系统只有一个主窗口）
        self.right_host = QStackedWidget()
        self.right_host.addWidget(right)                 # index 0：属性 / 功能
        self.logview_page = QWidget()
        lvp = QVBoxLayout(self.logview_page)
        lvp.setContentsMargins(2, 2, 2, 2)
        lvp.setSpacing(2)
        hdr = QHBoxLayout()
        hdr.setContentsMargins(2, 0, 2, 0)
        self.logview_title = self._mk_label('交互绘图（logvis）', bold=True)
        self.logview_title.setStyleSheet('color: %s; font-weight: bold;' % C_ACCENT)
        btn_back = QPushButton('返回属性')
        btn_back.setToolTip('收起交互绘图，回到属性 / 功能页（图与布局已自动保存）')
        btn_back.clicked.connect(self._leave_logview)
        hdr.addWidget(self.logview_title)
        hdr.addStretch(1)
        hdr.addWidget(btn_back)
        lvp.addLayout(hdr)
        self.logview_host = QWidget()
        self.logview_layout = QVBoxLayout(self.logview_host)
        self.logview_layout.setContentsMargins(0, 0, 0, 0)
        self.logview_layout.setSpacing(0)
        lvp.addWidget(self.logview_host, 1)
        self.right_host.addWidget(self.logview_page)     # index 1：logvis
        self._lv_pane = None                             # 当前嵌入的 logvis 控件
        self._lv_menus: list = []                        # 已挂到系统菜单的 logvis 菜单
        self._lv_menu_root = None
        self.right_host.setMinimumWidth(360)
        self._body_splitter.addWidget(self.right_host)
        self._body_splitter.setStretchFactor(0, 3)
        self._body_splitter.setStretchFactor(1, 2)
        self._body_splitter.setSizes([400, 1100])
        # 用户手动拖过分隔条后，打开/收起绘图不再自动改比例
        self._body_split_dragged = False
        self._body_splitter.splitterMoved.connect(
            lambda *_a: setattr(self, '_body_split_dragged', True))
        bl.addWidget(self._body_splitter, 1)
        self._body_layout = bl
        self._root_layout.addWidget(body, 1)
        # 上次拖动的比例（重启后保持）
        try:
            from PyQt5.QtCore import QSettings
            s = QSettings('logInt', 'project_browser')
            val = s.value('body_split')
            if val:
                sizes = [int(x) for x in str(val).split(',') if str(x).strip()]
                if len(sizes) == 2 and sizes[0] > 60 and sizes[1] > 120:
                    self._body_splitter.setSizes(sizes)
        except Exception:
            pass

    def _set_body_ratio(self, a: int, b: int):
        """按比例设左右宽度（用户拖动过的以当前拖动结果为准，仅在切换时给建议值）。"""
        sp = getattr(self, '_body_splitter', None)
        if sp is None:
            return
        tot = sp.width() or 1600
        if tot <= 200:
            tot = 1600
        sp.setSizes([max(120, int(tot * a / float(a + b))),
                     max(240, int(tot * b / float(a + b)))])

    def _build_output(self):
        out = QFrame()
        out.setFrameShape(QFrame.StyledPanel)
        ol = QVBoxLayout(out)
        ol.setContentsMargins(4, 4, 4, 4)
        cap = self._mk_label('输出', bold=True)
        ol.addWidget(cap)
        self.out_txt = _qc.TextCompat(out)
        self.out_txt.setMaximumHeight(160)   # 【R90】执行信息都在这里，调大便于查看
        self.out_txt.setStyleSheet('font-family: Consolas; font-size: 9pt;')
        ol.addWidget(self.out_txt)
        self._root_layout.addWidget(out)

    def _bind_keys(self):
        QShortcut(QKeySequence('F5'), self.win, activated=self.refresh)
        QShortcut(QKeySequence('Escape'), self.win, activated=self._close)
        QShortcut(QKeySequence('Ctrl+F'), self.win, activated=self.focus_search)
        # 【R85】双击井节点 = 直接打开交互绘图（选中态由 QTreeWidget 自身处理）
        self.tree.bind('<Double-1>', self._on_tree_double)

    def _on_tree_double(self, _evt=None):
        """双击处理：井节点 = 打开该井交互绘图；曲线节点 = 加入绘图当前道（R91）。"""
        sel = self.tree.selection()
        if not sel:
            return
        iid = sel[0]
        w = self._wells_by_iid.get(iid)
        if w is not None:
            self._menu_logview()
            return
        # 【R91】双击「曲线」节点 → 加入该井交互绘图窗口当前道（窗口没开则先开）
        col = self._tree_column(iid)
        if col:
            w2 = self._well_of_curve_node(iid)
            if w2 is None:
                return
            win = self._ensure_logview_window(w2)
            if win is not None:
                win.add_column(col)
                self._log(f'已把「{col}」加入 {w2.name} 的交互绘图当前道')

    def _tree_column(self, iid: str) -> str:
        """树节点存的曲线列名（TREE_COLUMN_ROLE；非曲线节点返回空）。"""
        it = self.tree.qt_item(iid)
        return str(it.data(0, TREE_COLUMN_ROLE) or '') if it is not None else ''

    def _well_of_curve_node(self, iid: str) -> pm.Well | None:
        """曲线节点 → 所属井（沿父链回溯，分组树同样适用）。"""
        cur = iid
        for _ in range(6):
            cur = self.tree.parent(cur)
            if not cur:
                return None
            w = self._wells_by_iid.get(cur)
            if w is not None:
                return w
        return None

    def focus_search(self):
        try:
            self.le_search.setFocus()
            self.le_search.selectAll()
        except Exception:
            pass

    def _schedule_filter(self):
        """过滤防抖：连续输入只在停顿后触发一次重扫。"""
        if self._filter_timer is not None:
            try:
                self._filter_timer.stop()
            except Exception:
                pass
        self._filter_timer = QTimer.singleShot(250, self._do_filter)

    def _do_filter(self):
        self._filter_timer = None
        self.refresh()

    def refresh(self):
        """重建树（过滤/分组实时生效）。"""
        # 重建前记住选中井：界面内应用输入/作业完成后刷新不应丢掉当前井，
        # 否则紧接着的「对选中井执行」会变成"请先选择一口井"。
        prev_sel = self.tree.selection()
        prev_well = ''
        if prev_sel and prev_sel[0] in self._wells_by_iid:
            prev_well = self._wells_by_iid[prev_sel[0]].name
        elif prev_sel and prev_sel[0] in self._ds_by_iid:
            for w in self.project.wells:
                if any(ds is self._ds_by_iid[prev_sel[0]] for ds in w.datasets + w.source_datasets):
                    prev_well = w.name
                    break
        # 项目成员 = 已登记的井 ∪ 产物目录子目录。
        # source_map 传 None 时自动取全部成员，确保"刚添加进项目、尚无产物"
        # 的井也能拿到源目录（否则它永远进不了项目树）。
        _smap = pcfg.source_map(self.root_dir)
        if self.source_root:
            for n in pcfg.project_member_names(self.root_dir):
                if n not in _smap:
                    _c = os.path.join(self.source_root, n)
                    if os.path.isdir(_c):
                        _smap[n] = _c
        _reg = {k: str(v.get('source_dir') or '')
                for k, v in pcfg.registered_wells(self.root_dir).items()}
        self.project = pm.scan_project(self.root_dir, self.source_root,
                                       source_map=_smap, registered=_reg,
                                       file_map=pcfg.wells_with_files(self.root_dir))
        self.path_var.set(self.root_dir)
        st_label = self.status_var.get()
        status = '' if st_label == '全部' else st_label
        status = next((k for k, v in pm.WELL_STATUS.items() if v[0] == status), '')

        wells = pm.filter_wells(self.project, self.search_var.get(), status=status)
        self.tree.delete(*self.tree.get_children())
        self._wells_by_iid.clear()
        self._ds_by_iid.clear()

        root_iid = self.tree.insert('', 'end', text='%s  %s' % (
            self.project.name, self.project.path), open=True,
            values=('项目', '%d 口井' % len(wells)), tags=('project',))
        self.tree.item(root_iid, image=None)
        self._root_iid = root_iid

        groups = None
        if self.group_var.get() != '不分组':
            key = {'按状态': 'status', '按国别': 'country', '按区块': 'field'}[self.group_var.get()]
            groups = pm.group_wells(wells, key)

        if groups:
            for gname, gw in sorted(groups.items()):
                giid = self.tree.insert(root_iid, 'end', text='%s  (%d)' % (gname, len(gw)),
                                        open=True, values=('分组', ''), tags=('group',))
                for w in gw:
                    self._insert_well(giid, w)
        else:
            for w in wells:
                self._insert_well(root_iid, w)

        if prev_well:
            for iid, w in self._wells_by_iid.items():
                if w.name == prev_well:
                    self.tree.selection_set(iid)
                    break

        s = pm.summarize(self.project)
        self.stat_var.set('项目 %s ｜ 井 %d ｜ 数据集 %d ｜ 源 %d ｜ 变量 %d ｜ 层 %d ｜ 已关联源 %d ｜ 当前筛选 %d' % (
            s['project'], s['wells'], s['datasets'], s['source_datasets'],
            s['variables'], s['layers'], s['ready'], len(wells)))
        self._member_var.set('成员 %d（已登记 %d）' % (s['wells'], len(_reg)))
        # 【R92】数据源显示：只显示当前井绑定的数据源目录（源根管理已取消）
        try:
            _w = self._selected_well()
            if _w is not None and getattr(_w, 'source_dir', ''):
                self.src_var.set(_w.source_dir)
            elif getattr(self, '_last_source_dir', ''):
                self.src_var.set(self._last_source_dir)
            else:
                self.src_var.set('（未选择数据源目录）')
        except Exception:
            try:
                self.src_var.set('')
            except Exception:
                pass
        # 输出区只保留最近一条刷新摘要（连续刷新不刷屏）
        self._log('刷新：%d 口井（筛选后 %d）｜ 数据集 %d ｜ 源 %d ｜ 变量 %d ｜ 层 %d ｜ 已关联源 %d' % (
            s['wells'], len(wells), s['datasets'], s['source_datasets'],
            s['variables'], s['layers'], s['ready']))
        self._refresh_func_panel()

    def _refresh_func_panel(self):
        """刷新后同步功能面板（作业完成即可看到新产物计数）。"""
        try:
            if getattr(self, 'right_nb', None) is None or self.right_nb.currentIndex() != 1:
                return
            title = self.func_title.text()
            table = {'数据加载': self._show_func_load, '数据清洗': self._show_func_clean,
                     '数据质检': self._show_func_qc, '数据导入': self._show_func_import,
                     '数据导出': self._show_func_export,
                     '快速解释图': lambda: self._show_func_job('quicklook'),
                     '综合解释': lambda: self._show_func_job('comprehensive'),
                     '气测解释': lambda: self._show_func_job('gas'),
                     '核磁处理': lambda: self._show_func_job('nmr'),
                     '电成像处理': lambda: self._show_func_job('fmi'),
                     '变量字典库': self._show_func_catalog,
                     '条件选择变量': self._show_func_conditional,
                     '项目根设置': self._show_func_root,
                     '交互绘图': self._show_func_logview}
            for prefix, slot in table.items():
                if title.startswith(prefix):
                    slot()
                    return
        except Exception:
            pass

    def _insert_well(self, parent: str, w: pm.Well):
        icon = STATUS_ICON.get(w.status, '○')
        detail = '数据集 %d' % len(w.datasets)
        if w.source_datasets:
            detail += ' ｜ 源 %d' % len(w.source_datasets)
        detail += ' ｜ 层 %d' % w.layer_count
        if w.last_run:
            detail += ' ｜ %s' % w.last_run
        # 未关联源资料的井加警示标记（可在项目里做作业的前提）
        mark = '' if w.has_source else NO_SOURCE_MARK
        # 井节点：展开全部变量时直接展开井节点，层级才可见
        iid = self.tree.insert(parent, 'end',
                               text='%s %s%s' % (icon, w.name, mark),
                               values=(w.status_label, detail),
                               tags=(w.status_color,),
                               open=bool(self.show_vars.get()))
        self._wells_by_iid[iid] = w
        # 【R93】源资料按类别分组挂在井下：数据加载 / 数据导入后自动出现，
        # 「测井原始资料」与「气测数据」分开列，十几条平铺也看得清结构。
        _prio = {'source': 0, 'gas': 1, 'masterlog': 2, 'test': 3,
                 'nmr': 4, 'fmi': 5, 'config': 6, 'doc': 7, 'meta': 8,
                 'report': 9, 'image': 10}
        _labels = (('source', '测井数据'), ('gas', '气测数据'),
                   ('masterlog', '录井图'), ('test', '测试数据'),
                   ('nmr', '核磁数据'), ('fmi', '电成像数据'),
                   ('config', '出图配置'), ('doc', '基础资料'),
                   ('meta', '井元信息'), ('report', '报告 / 表'), ('image', '图件'))
        _known = dict(_labels)
        _srcs = sorted(w.source_datasets,
                       key=lambda d: (_prio.get(d.dtype, 9), d.name, d.path))
        # 【R94】已按文件登记（每类唯一）时不再套分组：一个类别就是一个节点，
        # 测井/气测/录井图/测试数据缺哪类一眼看出；老井目录扫描时仍按类别收进组里。
        if len(_srcs) >= 4 and not getattr(w, 'registered_files', None):
            _buckets: dict[str, list] = {}
            for d in _srcs:
                _buckets.setdefault(d.dtype, []).append(d)
            for dtype in list(_known) + [k for k in _buckets if k not in _known]:
                sub = _buckets.get(dtype) or []
                if not sub:
                    continue
                label = _known.get(dtype, '其它资料')
                giid = self.tree.insert(
                    iid, 'end',
                    text='%s %s（%d）' % (ICON_MAP.get(dtype, '▤'), label, len(sub)),
                    values=('原始资料', '%d 条' % len(sub)),
                    tags=('group',))
                for ds in sub:
                    self._insert_dataset(giid, ds, source=True)
        else:
            for ds in _srcs:
                self._insert_dataset(iid, ds, source=True)
        for ds in w.datasets:
            self._insert_dataset(iid, ds)
        # 【R91】井下的「曲线」汇总节点（下拉符）：展开列出该井全部曲线变量，
        # 拖进交互绘图画布即自动按族成图（数值曲线 / 岩性色块道 / 二维谱）。
        self._insert_curve_basket(iid, w)
        return iid

    def _insert_curve_basket(self, well_iid: str, w: pm.Well):
        """井下挂「曲线（N）」汇总节点：全部变量扁平列出、可拖拽（R91）。"""
        vars_all: dict[str, pm.Variable] = {}
        for ds in list(w.source_datasets) + list(w.datasets):
            for v in ds.variables:
                vars_all.setdefault(v.name, v)
        if not vars_all:
            return
        ciid = self.tree.insert(well_iid, 'end',
                                text='▤ 曲线（%d）' % len(vars_all),
                                values=('拖入交互绘图', '展开后拖曲线到绘图区即自动成图'),
                                tags=('dataset',),
                                open=bool(self.show_vars.get()))
        # 【R93】上限：一口井挂多支 LAS 时变量可达上千条，全量插入会拖慢
        # 每次 refresh（筛选输入实时刷新）；超出部分提示用筛选/按族精确定位。
        items = sorted(vars_all.items())
        _showed = items[:BASKET_CAP]
        for name, v in _showed:
            origin = '解释' if v.origin == 'interpretation' else '输入'
            sub = '%s ｜ %s ｜ %s' % (v.unit or '（无单位）', v.draw_mode or 'linear', origin)
            tag_iid = self.tree.insert(ciid, 'end',
                                       text='  %s' % name,
                                       values=(v.family or name, sub),
                                       tags=(v.color,))
            it = self.tree.qt_item(tag_iid)
            if it is not None:
                it.setData(0, TREE_COLUMN_ROLE, name)
        if len(items) > BASKET_CAP:
            self.tree.insert(ciid, 'end',
                             text='  … 其余 %d 条（用上方筛选或按族查看）' % (len(items) - BASKET_CAP),
                             values=('截断', '避免一次插入上千节点拖慢界面'),
                             tags=('muted',))
        return ciid

    def _insert_dataset(self, parent: str, ds: pm.Dataset, source: bool = False):
        icon = ICON_MAP.get(ds.icon, '▤')
        detail = '%d 变量' % len(ds.variables) if ds.variables else ''
        if ds.n_rows:
            detail += ' ｜ %d 行' % ds.n_rows
        if ds.depth_min is not None:
            detail += ' ｜ %.1f-%.1f m' % (ds.depth_min, ds.depth_max or ds.depth_min)
        iid = self.tree.insert(parent, 'end', text='%s %s' % (icon, ds.name),
                               values=(pm.DATASET_TYPES.get(ds.dtype, ('', ''))[0], detail),
                               tags=('source' if source else 'dataset',))
        self._ds_by_iid[iid] = ds
        # 【R94】给数据集节点挂拖拽载荷：整份数据可直接拖进交互绘图成图
        try:
            payload = json.dumps({'path': ds.path, 'dtype': ds.dtype,
                                  'columns': [v.name for v in (ds.variables or [])]},
                                 ensure_ascii=False)
            it = self.tree.qt_item(iid)
            if it is not None:
                it.setData(0, TREE_DATASET_ROLE, payload)
        except Exception:
            pass
        if self.show_vars.get():
            self.tree.item(iid, open=True)
            # 【R87】Techlog 式「族 → 分支变量」两级：变量挂在输入 LAS/DLIS 数据集下
            for gname, vs in pm.group_variables(ds.variables):
                mode = (vs[0].draw_mode if vs else '') or 'linear'
                legend = (vs[0].legend_id if vs else '') or ''
                detail = '%d 变量 ｜ %s' % (len(vs), mode)
                if legend:
                    detail += ' ｜ 图例 %s' % legend
                giid = self.tree.insert(iid, 'end',
                                        text='▣ %s（%d）' % (gname, len(vs)),
                                        values=('族', detail),
                                        tags=('dataset',), open=True)
                for v in vs:
                    origin = '解释' if v.origin == 'interpretation' else '输入'
                    self.tree.insert(giid, 'end', text='  %s' % v.name,
                                     values=(v.family or '（无分支）',
                                             '%s ｜ %s ｜ %s' % (
                                                 v.unit or '（无单位）', origin,
                                                 v.draw_mode or 'linear')),
                                     tags=(v.color,))
        return iid

    # ---------------- 属性面板 ----------------

    # ---------------- 功能面板（R86：数据功能 / 解释处理各归一处） ----------------

    def _well_out_dir(self, w) -> str:
        """【R183】处理结果目录：已有的结果目录优先（可能挂着原始井名），
        没有就落在 `<处理结果根>/<井名>`。源只认井目录，结果只认 output。"""
        if not w:
            return ''
        try:
            from logvis import find_output_dir
            d = find_output_dir(self.root_dir, w.name)
            if d:
                return d
        except Exception:
            pass
        return pcfg.well_output_dir(self.root_dir, w.name)

    def _processed_csv(self, w) -> str:
        if not w:
            return ''
        p = os.path.join(self._well_out_dir(w), '%s_processed.csv' % w.name)
        return p if os.path.isfile(p) else ''

    # ---------------- 【R87】变量字典库编辑器（界面内增删改，无弹窗） ----------------

    _CAT_HEADERS = {
        'groups': (['族 id', '族名', '绘图方式', '默认单位', '图例', '顺序', '说明'],
                   '族决定绘图方式：定性族（岩性/解释结论）会调用对应图例；族名、单位可直接改。'),
        'variables': (['曲线名', '分支显示名', '所属族', '单位', '刻度', '图例',
                       '颜色', '别名(逗号分隔)', '左刻度', '右刻度', '说明'],
                      '改「所属族」改变分组与绘图方式；「左刻度/右刻度」即该分支变量在'
                      '道头与交互绘图中的横轴左右端点（留空=按分位数自动）。'),
        'legend_codes': (['图例 id', '代码(可含 | 别名)', '中文标签', '颜色'],
                         '岩性族 / 解释结论族绘制时按「代码 → 标签 + 颜色」调用图例。'),
        'prefix_rules': (['前缀', '分支显示名', '所属族', '单位', '刻度', '图例'],
                         '未精确登记的曲线按前缀归族（长前缀优先）。'),
    }

    def _build_catalog_page(self):
        """变量库编辑器：一张可编辑表格 + 表类型下拉（四张逻辑表共用）。"""
        page = QWidget()
        vl = QVBoxLayout(page)
        vl.setContentsMargins(2, 2, 2, 2)
        top = QHBoxLayout()
        top.addWidget(self._mk_label('变量字典库', bold=True))
        top.addWidget(self._mk_label('表：', small=True, muted=True))
        self.cat_kind = QComboBox()
        for key, label in (('groups', '族'), ('variables', '分支变量'),
                           ('legend_codes', '图例代码'), ('prefix_rules', '前缀规则')):
            self.cat_kind.addItem(label, key)
        self.cat_kind.setFixedWidth(130)
        self.cat_kind.currentIndexChanged.connect(lambda *_: self._cat_reload())
        top.addWidget(self.cat_kind)
        top.addStretch(1)
        self.cat_hint = self._mk_label('', small=True, muted=True)
        top.addWidget(self.cat_hint)
        vl.addLayout(top)
        self.cat_table = QTableWidget()
        self.cat_table.setAlternatingRowColors(True)
        self.cat_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.cat_table.setStyleSheet('font-size: 9pt;')
        self.cat_table.horizontalHeader().setStretchLastSection(True)
        # 【R96】右键：增加 / 复制 / 删除记录（变量或其它表记录），并可直接保存
        self.cat_table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.cat_table.customContextMenuRequested.connect(self._cat_menu)
        vl.addWidget(self.cat_table, 1)
        return page

    def _cat_menu(self, pos):
        """变量库表格右键菜单。"""
        menu = QMenu(self.cat_table)
        act_add = menu.addAction('增加记录（行）')
        act_dup = menu.addAction('复制选中记录')
        act_del = menu.addAction('删除选中记录（并保存）')
        menu.addSeparator()
        act_save = menu.addAction('保存到变量库')
        act_reload = menu.addAction('重新载入')
        chosen = menu.exec_(self.cat_table.viewport().mapToGlobal(pos))
        if chosen is act_add:
            self._cat_add_row()
        elif chosen is act_dup:
            self._cat_dup_row()
        elif chosen is act_del:
            self._cat_del_row(save=True)
        elif chosen is act_save:
            self._cat_save()
        elif chosen is act_reload:
            self._cat_reload()

    def _cat_dup_row(self):
        r = self.cat_table.currentRow()
        if r < 0:
            self._log('请先选中一行再复制')
            return
        row = []
        for c in range(self.cat_table.columnCount()):
            row.append(self._cat_cell(r, c))
        nr = r + 1
        self.cat_table.insertRow(nr)
        kind = self.cat_kind.currentData() or 'groups'
        cols = self._cat_combo_cols(kind)
        for c in range(self.cat_table.columnCount()):
            val = row[c] if c < len(row) else ''
            self._cat_set_cell(kind, nr, c, val, cols)
        self._log('已复制第 %d 行 → 第 %d 行（改曲线名后点「保存到变量库」）' % (r + 1, nr + 1))

    def _cat_options(self):
        cat = vc.as_dict()
        return {
            'legend': [('（无）', '')] + [
                ('%s · %s' % (lg.get('id'), lg.get('name', '')), lg.get('id'))
                for lg in cat.get('legends', [])],
            'group': [('（未分类）', 'unclassified')] + [
                ('%s · %s' % (g.get('id'), g.get('name', '')), g.get('id'))
                for g in cat.get('groups', [])],
            'mode': [(m, m) for m in vc.DRAW_MODES],
            'scale': [(s, s) for s in vc.SCALES],
        }

    def _cat_combo(self, options, current):
        cb = QComboBox()
        for label, value in options:
            cb.addItem(str(label), value)
        idx = cb.findData(current)
        if idx >= 0:
            cb.setCurrentIndex(idx)
        elif current:
            cb.insertItem(0, str(current), current)
            cb.setCurrentIndex(0)
        return cb

    def _cat_combo_cols(self, kind):
        opts = self._cat_options()
        if kind == 'groups':
            return {2: opts['mode'], 4: opts['legend']}
        if kind == 'variables':
            return {2: opts['group'], 4: opts['scale'], 5: opts['legend']}
        if kind == 'legend_codes':
            return {0: [(lg['id'], lg['id']) for lg in vc.legends()]}
        return {2: opts['group'], 4: opts['scale'], 5: opts['legend']}

    def _cat_reload(self):
        kind = self.cat_kind.currentData() or 'groups'
        headers, hint = self._CAT_HEADERS[kind]
        cat = vc.as_dict()
        rows: list[list[str]] = []
        if kind == 'groups':
            for g in cat.get('groups', []):
                rows.append([g.get('id', ''), g.get('name', ''), g.get('draw_mode', ''),
                             g.get('unit_default', ''), g.get('legend_id', ''),
                             str(g.get('order', '')), g.get('note', '')])
        elif kind == 'variables':
            for v in cat.get('variables', []):
                rows.append([v.get('key', ''), v.get('name', ''), v.get('group_id', ''),
                             v.get('unit', ''), v.get('scale', ''), v.get('legend_id', ''),
                             v.get('color', ''), ','.join(v.get('aliases') or []),
                             '' if v.get('xmin') is None else _fmt_num(v.get('xmin')),
                             '' if v.get('xmax') is None else _fmt_num(v.get('xmax')),
                             v.get('note', '')])
        elif kind == 'legend_codes':
            for lg in cat.get('legends', []):
                for c in lg.get('codes') or []:
                    rows.append([lg.get('id', ''), c[0] if len(c) > 0 else '',
                                 c[1] if len(c) > 1 else '',
                                 c[2] if len(c) > 2 else ''])
        else:
            for r in cat.get('prefix_rules', []):
                rows.append([r.get('prefix', ''), r.get('name', ''), r.get('group_id', ''),
                             r.get('unit', ''), r.get('scale', ''), r.get('legend_id', '')])
        cols = self._cat_combo_cols(kind)
        self.cat_table.blockSignals(True)
        # 【R114】切表前先清空：只 setRowCount 会保留旧表的单元格控件，
        # 四表来回切换后会出现「主键属于新表、其余列还是旧表」的错位。
        self.cat_table.setRowCount(0)
        self.cat_table.clearContents()
        self.cat_table.setColumnCount(len(headers))
        self.cat_table.setHorizontalHeaderLabels(headers)
        self.cat_table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, val in enumerate(row):
                self._cat_set_cell(kind, r, c, val, cols)
        self.cat_table.resizeColumnsToContents()
        self.cat_table.horizontalHeader().setStretchLastSection(True)
        self.cat_table.blockSignals(False)
        self.cat_hint.setText(hint)

    def _cat_set_cell(self, kind, r, c, val, cols=None):
        """按表类型写一格：下拉 / 颜色色板 / 普通文本。"""
        cols = cols if cols is not None else self._cat_combo_cols(kind)
        if c in cols:
            self.cat_table.setCellWidget(r, c, self._cat_combo(cols[c], str(val)))
        elif kind == 'variables' and c == 6:
            self.cat_table.setCellWidget(r, c, _ColorCell(str(val) or '#1f77b4'))
        else:
            self.cat_table.setItem(r, c, QTableWidgetItem(str(val)))

    def _cat_cell(self, r, c) -> str:
        w = self.cat_table.cellWidget(r, c)
        if isinstance(w, _ColorCell):
            return w.color()
        if isinstance(w, QComboBox):
            return str(w.currentData() or '')
        it = self.cat_table.item(r, c)
        return it.text().strip() if it else ''

    def _cat_row(self, r) -> list[str]:
        return [self._cat_cell(r, c) for c in range(self.cat_table.columnCount())]

    def _cat_add_row(self):
        r = self.cat_table.rowCount()
        self.cat_table.insertRow(r)
        kind = self.cat_kind.currentData() or 'groups'
        cols = self._cat_combo_cols(kind)
        for c in range(self.cat_table.columnCount()):
            self._cat_set_cell(kind, r, c, '', cols)
        self._log('已新增一行 —— 填好后点「保存到变量库」')

    def _cat_del_row(self, save: bool = False):
        rows = sorted({i.row() for i in self.cat_table.selectedIndexes()}, reverse=True)
        if not rows:
            self._log('请先选中要删除的记录')
            return
        for r in rows:
            self.cat_table.removeRow(r)
        self._log('已删除 %d 行' % len(rows) + ('（已写入变量库）' if save else
                                              '（点「保存到变量库」后生效）'))
        if save:
            self._cat_save()

    def _cat_save(self):
        """把当前表格整表写回变量库（含新增/删除/改名），随后刷新项目树。"""
        kind = self.cat_kind.currentData() or 'groups'
        cat = vc.as_dict()
        rows = [self._cat_row(r) for r in range(self.cat_table.rowCount())]
        if kind == 'groups':
            keys = ('id', 'name', 'draw_mode', 'unit_default', 'legend_id',
                    'order', 'note')
            cat['groups'] = [dict(zip(keys, row)) for row in rows
                             if row and row[0] and row[1]]
            for g in cat['groups']:
                g['id'] = str(g.get('id') or '').lower()
                try:
                    g['order'] = int(g['order'] or 99)
                except (ValueError, TypeError):
                    g['order'] = 99
        elif kind == 'variables':
            cat['variables'] = []
            for row in rows:
                if not row or not row[0]:
                    continue
                cat['variables'].append({
                    'key': row[0], 'name': row[1] or row[0],
                    'group_id': (row[2] or 'unclassified').lower(), 'unit': row[3],
                    'scale': row[4] or 'linear', 'legend_id': row[5],
                    'color': row[6] or '#1f77b4',           # 【R114】分支颜色
                    'aliases': [a.strip() for a in row[7].replace('，', ',').split(',')
                                if a.strip()],
                    # 【R96】刻度范围：留空 = None（绘图按分位数自动）
                    'xmin': _num_or_none(row[8] if len(row) > 8 else ''),
                    'xmax': _num_or_none(row[9] if len(row) > 9 else ''),
                    'note': row[10] if len(row) > 10 else ''})
        elif kind == 'legend_codes':
            old = {lg['id']: lg for lg in cat.get('legends', [])}
            buckets = {}
            for row in rows:
                if len(row) < 4 or not row[0] or not row[1]:
                    continue
                d = buckets.setdefault(row[0], {
                    'id': row[0], 'name': old.get(row[0], {}).get('name', row[0]),
                    'note': old.get(row[0], {}).get('note', ''), 'codes': []})
                d['codes'].append([row[1], row[2] or row[1], row[3] or '#b0bec5'])
            cat['legends'] = list(buckets.values())
            for lid, lg in old.items():        # 空图例也保留，避免误删整个图例
                if lid not in buckets:
                    cat['legends'].append(dict(lg, codes=[]))
        else:
            keys = ('prefix', 'name', 'group_id', 'unit', 'scale', 'legend_id')
            cat['prefix_rules'] = [dict(zip(keys, row)) for row in rows
                                  if row and row[0]]
            for r in cat['prefix_rules']:
                r['prefix'] = r['prefix'].upper()
            cat['prefix_rules'].sort(key=lambda r: -len(r['prefix']))
        if vc.import_dict(cat):
            self._log('变量库已保存：%s（%d 行）→ %s' % (
                self.cat_kind.currentText(), len(rows), vc.CATALOG_PATH))
            self.refresh()
            self._cat_reload()
        else:
            self._log('变量库保存失败：数据结构无效')

    def _cat_reset(self):
        vc.reset_defaults()
        self._log('变量库已恢复出厂默认（%d 族 / %d 变量 / %d 图例）' % (
            len(vc.groups()), len(vc.variables()), len(vc.legends())))
        self.refresh()
        self._cat_reload()

    def _show_func_catalog(self):
        """【R87】变量字典库：族 → 分支变量 → 图例 的唯一编辑入口。"""
        self.func_title.setText('变量字典库')
        self.func_stack.setCurrentIndex(1)
        self._func_key = 'catalog'
        self._func_input_kind = ''
        self._fill_func_input('')
        while self.func_actions.count():
            item = self.func_actions.takeAt(0)
            wd = item.widget()
            if wd is not None:
                wd.deleteLater()
        for label, slot in (('保存到变量库', self._cat_save),
                            ('新增行', self._cat_add_row),
                            ('删除选中行', self._cat_del_row),
                            ('恢复默认', self._cat_reset),
                            ('刷新表', self._cat_reload)):
            b = self._mk_button(None, label, slot)
            b.setMaximumWidth(120)
            self.func_actions.addWidget(b)
        self.func_actions.addStretch(1)
        self._cat_reload()
        self.right_nb.setCurrentIndex(1)

    # ---------------- 【R87】条件选择：改为功能页，界面内完成，不弹窗 ----------------

    def _build_conditional_page(self):
        page = QWidget()
        vl = QVBoxLayout(page)
        vl.setContentsMargins(2, 2, 2, 2)
        vl.addWidget(self._mk_label(
            '条件选择变量（Techlog Conditional selection）｜留空 = 不过滤', bold=True))
        form = QHBoxLayout()
        specs = []
        for attr, width in (('cond_group', 140), ('cond_family', 140),
                            ('cond_unit', 110), ('cond_kind', 100)):
            cb = QComboBox()
            cb.setEditable(True)
            cb.setFixedWidth(width)
            setattr(self, attr, cb)
            specs.append(cb)
        for label, cb in zip(('族', '分支', '单位', '类型'), specs):
            form.addWidget(self._mk_label(label, small=True, muted=True))
            form.addWidget(cb)
        form.addStretch(1)
        vl.addLayout(form)
        self.cond_result = _qc.TextCompat(page)
        self.cond_result.setReadOnly(True)
        self.cond_result.setStyleSheet('font-family: Consolas; font-size: 9pt;')
        vl.addWidget(self.cond_result, 1)
        return page

    # ---------------- 【R92】数据源：浏览文件夹 → 绑定到井 ----------------

    def _browse_source_dir(self) -> str:
        """浏览文件夹选择数据源（井目录 = 原始 LAS + 基础资料/图头所在目录）。

        【R92】只记录数据源、不立即绑定：点「启动数据加载」才把 LAS 复制进
        ``sources/<井名>`` 并绑定（入库）。需要"直接指向原目录、不复制"时用
        右键「关联原始资料目录（浏览文件夹）」。
        """
        start = getattr(self, '_last_source_dir', '') or self.root_dir
        d = _qg.select_dir(title='选择数据源目录（井目录）', initialdir=start,
                           parent=self.win)
        if not d:
            return ''
        self._last_source_dir = os.path.abspath(d)
        self.src_var.set(self._last_source_dir)
        w = self._selected_well()
        try:
            self.func_input_combo.setEditText(self._last_source_dir)
        except Exception:
            pass
        if w is not None:
            self._log('已选择数据源：%s（点「启动数据加载」把 LAS 复制进 sources/%s）'
                      % (self._last_source_dir, w.name))
            self._show_func_load()
        else:
            self._log('已选择数据源目录：%s（选中井后点「启动数据加载」，或直接用「添加井」）'
                      % self._last_source_dir)
        return self._last_source_dir

    def _menu_bind_source(self):
        """右键「追加资料文件（不复制）」：选文件 → 直接登记进该井。

        与「数据加载」的区别只有一条：不做复制，登记的是磁盘上的原文件。
        同一类别仍只保留一个（后选替换先选），避免一井多源冲突。
        """
        w = self._selected_well()
        if not w:
            self._log('请先选中一口井')
            return
        start = getattr(self, '_last_pick_dir', '') or self.root_dir
        paths = _qg.open_files(title='追加资料文件（不复制，直接登记到 %s）' % w.name,
                               initialdir=start, filetypes=self._LOAD_FILETYPES,
                               parent=self.win)
        if not paths:
            return
        self._last_pick_dir = os.path.dirname(os.path.abspath(paths[0]))
        ok = 0
        for p in paths:
            r = pcfg.add_well_file(self.root_dir, w.name, p, origin=p)
            if r.get('ok'):
                ok += 1
                if r.get('replaced'):
                    self._log('  槽位替换 %s ← %s（旧：%s）'
                              % (pcfg.FILE_ROLE_LABELS.get(r['role'], r['role']),
                                 os.path.basename(p), os.path.basename(r['replaced'])))
        self._log('已登记 %d / %d 个文件到 %s（未复制）' % (ok, len(paths), w.name))
        self.refresh()
        self._select_well(w.name)

    def _menu_add_well(self):
        """兼容旧入口：等同于“加载数据”。"""
        self._menu_load_to_project()

    def _menu_load_to_project(self, force_well: str = ''):
        """【R151】数据 → 加载数据：选文件后**一次完成**建井+加载。

        与旧流程的区别：旧流程要先在属性/项目树“添加井”，再切到数据加载页
        二次点“启动数据加载”；这里选完文件即按 LAS 头井名（或当前选中井）
        直接写入 ``sources/<井名>`` 并登记，井不存在就新建，全程只一次操作。
        """
        start = (getattr(self, '_last_pick_dir', '')
                 or getattr(self, '_last_source_dir', '') or self.root_dir)
        paths = _qg.open_files(
            title='选择要加载的数据文件（可多选、可多井）',
            initialdir=start, filetypes=self._LOAD_FILETYPES, parent=self.win)
        if not paths:
            return
        self._last_pick_dir = os.path.dirname(os.path.abspath(paths[0]))
        self._direct_load_paths(paths, force_well=force_well)

    def _menu_load_into_selected_well(self):
        """井右键：把所选文件直接加载进当前选中井（不新建同名井）。"""
        w = self._selected_well()
        if w is None:
            self._menu_load_to_project()
            return
        self._menu_load_to_project(force_well=w.name)

    def _menu_import_files(self):
        """数据导入：选文件后直接复制并登记到当前井/当前项目，不再填输入行。"""
        w = self._selected_well()
        if w is None:
            self._menu_load_to_project()
            return
        self._menu_load_to_project(force_well=w.name)

    def _group_direct_paths(self, paths: list[str], force_well: str = ''):
        """把一次选中的文件分成 {井名: [文件]}，用于直接建井/入井。

        规则（与多井加载同一口径，但更偏向“一次选齐一口井的资料”）：
          - 指定 force_well → 全部进该井；
          - 只有一个 LAS 井名 → 本次选中的气测/资料/PDF 全部归该井；
          - 多个 LAS 井名 → 每个 LAS 按头井名，非 LAS 按所在目录/选中井归组；
          - 没有 LAS → 当前选中井；否则按目录名。
        """
        if force_well:
            return {force_well: list(paths)}
        las_name: dict[str, str] = {}
        dir_names: dict[str, set[str]] = {}
        for p in paths:
            if os.path.splitext(p)[1].lower() not in ('.las', '.las2'):
                continue
            try:
                n = pm.las_well_name(p) or ''
            except Exception:
                n = ''
            if n:
                las_name[p] = n
                dir_names.setdefault(os.path.dirname(os.path.abspath(p)), set()).add(n)
        uniq = {n.lower(): n for n in las_name.values()}
        if len(uniq) == 1:
            return {next(iter(uniq.values())): list(paths)}
        w = self._selected_well()
        groups: dict[str, list[str]] = {}
        for p in paths:
            if p in las_name:
                name = las_name[p]
            else:
                d = os.path.dirname(os.path.abspath(p))
                names = dir_names.get(d, set())
                if len(names) == 1:
                    name = next(iter(names))
                elif w is not None:
                    name = w.name
                else:
                    name = self._well_name_of_file(p)
            groups.setdefault(name, []).append(p)
        # 已登记井名大小写对齐，避免同一口井出现两个条目
        known = {k.lower(): k for k in pcfg.registered_wells(self.root_dir)}
        return {known.get(k.lower(), k): v for k, v in groups.items()}

    def _direct_load_paths(self, paths: list[str], force_well: str = ''):
        """选完文件立即建井/加载并刷新树（无二次确认、无中间属性页）。"""
        paths = [os.path.abspath(p) for p in paths if os.path.isfile(p)]
        if not paths:
            self._log('没有可加载的文件')
            return
        groups = self._group_direct_paths(paths, force_well=force_well)
        self._log('加载数据：%d 个文件 → %d 口井' % (len(paths), len(groups)))
        total_ok = total_rep = total_fail = 0
        loaded_names = []
        for name, files in sorted(groups.items()):
            if not name:
                name = 'WELL'
            self._log('  %s ← %d 个文件（%s）' % (
                name, len(files),
                '；'.join('%s/%s' % (
                    pcfg.FILE_ROLE_LABELS.get(pcfg.file_role(f), '?'),
                    os.path.basename(f)) for f in files[:4])
                + ('…' if len(files) > 4 else '')))
            ok_n, rep_n, fails = self._load_files_into_well(name, files)
            self._bind_auto_source(name, os.path.join(self.root_dir, 'sources', name))
            total_ok += ok_n
            total_rep += rep_n
            total_fail += len(fails)
            if ok_n:
                loaded_names.append(name)
                self._log('    已登记 %d 个（替换 %d）%s' % (
                    ok_n, rep_n, ('，失败 %d' % len(fails)) if fails else ''))
            else:
                self._log('    无一成功%s' % (
                    ('：' + '；'.join(fails[:3])) if fails else ''))
        self.refresh()
        if len(loaded_names) == 1:
            self._select_well(loaded_names[0])
        self._log('加载完成：成功 %d 个文件（替换 %d），失败 %d 个'
                  % (total_ok, total_rep, total_fail))

    def _menu_add_wells_batch(self):
        """批量加载多井：选文件后直接按 LAS 头井名分井建井/加载，无中间页。"""
        self._menu_load_to_project()

    def _roots_reload(self):
        """【R92】源根管理已取消，保留空实现仅为兼容旧调用。"""
        return None

    # ---------------- 【R92】添加井 / 批量添加井：浏览文件夹 ----------------

    def _build_batch_add_page(self):
        page = QWidget()
        vl = QVBoxLayout(page)
        vl.setContentsMargins(2, 2, 2, 2)
        self.batch_path_lab = self._mk_label(
            '（未选择文件 —— 点「浏览文件…」选 LAS / 气测表 / DLIS / 资料）', small=True, muted=True)
        vl.addWidget(self.batch_path_lab)
        vl.addWidget(self._mk_label(
            '待加载文件（角色自动判定；双击可移除）—— 井名可用下方输入框改',
            small=True, muted=True))
        self.batch_list = QListWidget(page)
        self.batch_list.setStyleSheet('font-family: Consolas; font-size: 9pt;')
        self.batch_list.itemDoubleClicked.connect(lambda it: self._batch_remove())
        vl.addWidget(self.batch_list, 1)
        row = QHBoxLayout()
        row.addWidget(self._mk_label('井名', small=True, muted=True))
        self.batch_name_edit = QLineEdit()
        self.batch_name_edit.setPlaceholderText('留空 = 用选中井 / LAS 头井名')
        row.addWidget(self.batch_name_edit, 1)
        vl.addLayout(row)
        self._batch_cands: list[dict] = []
        self._batch_cands_path = ''
        self._batch_files: list[str] = []
        return page

    _LOAD_FILETYPES = [('测井与资料',
                        '*.las *.las2 *.dlis *.xlsx *.xls *.csv *.txt *.dat *.prn '
                        '*.doc *.docx *.pdf *.json *.md'),
                       ('测井 LAS / DLIS', '*.las *.las2 *.dlis'),
                       ('表格 / 气测', '*.xlsx *.xls *.csv *.txt *.dat *.prn'),
                       ('所有文件', '*')]

    def _batch_browse(self):
        """【R94】浏览**文件**（可多选）：LAS / 气测表 / DLIS / 基础资料。

        目录扫描只留给"快速解释读井目录基础资料"用，界面上的加载一律按
        文件精确选择 —— 一口井的每个角色（测井/气测/核磁/成像）只有一个
        来源，解释结果才不会因输入不同而漂移。
        """
        start = (getattr(self, '_last_pick_dir', '')
                 or getattr(self, '_last_source_dir', '') or self.root_dir)
        paths = _qg.open_files(title='选择要加载的数据文件（Ctrl/Shift 可多选）',
                               initialdir=start, filetypes=self._LOAD_FILETYPES,
                               parent=self.win)
        if not paths:
            return
        self._last_pick_dir = os.path.dirname(os.path.abspath(paths[0]))
        known = {os.path.normcase(p) for p in self._batch_files}
        for p in paths:
            p = os.path.abspath(p)
            if not os.path.isfile(p) or os.path.normcase(p) in known:
                continue
            self._batch_files.append(p)
            known.add(os.path.normcase(p))
        if not self.batch_name_edit.text().strip():
            guess = self._pick_guess_well()
            if guess:
                self.batch_name_edit.setText(guess)
        self._pick_reload_list()
        self._log('已选择 %d 个文件（点「启动数据加载」复制进 sources/<井名>）'
                  % len(self._batch_files))

    def _pick_reload_list(self):
        self.batch_list.clear()
        for p in self._batch_files:
            if not os.path.isfile(p):
                continue
            role = pcfg.file_role(p)
            label = pcfg.FILE_ROLE_LABELS.get(role, role)
            it = QListWidgetItem('%-9s %8.1f KB  %s'
                                 % ('[%s]' % label, os.path.getsize(p) / 1024.0, p))
            it.setData(Qt.UserRole, p)
            self.batch_list.addItem(it)
        self.batch_path_lab.setText(
            '已选 %d 个文件 ｜ 目标井：%s'
            % (len(self._batch_files), self.batch_name_edit.text().strip() or '（未定）'))

    def _pick_guess_well(self) -> str:
        """井名推断：优先 LAS 头井名，其次当前选中井。"""
        for p in self._batch_files:
            if os.path.splitext(p)[1].lower() in ('.las', '.las2'):
                try:
                    wn = pm.las_well_name(p)
                except Exception:
                    wn = ''
                if wn:
                    return wn
        w = self._selected_well()
        return w.name if w is not None else ''

    def _batch_remove(self):
        it = self.batch_list.currentItem()
        if it is None:
            return
        p = str(it.data(Qt.UserRole) or '')
        self._batch_files = [x for x in self._batch_files
                             if os.path.normcase(x) != os.path.normcase(p)]
        self._pick_reload_list()

    def _load_files_into_well(self, name: str, files=None) -> tuple[int, int, list[str]]:
        """复制已选文件进 ``sources/<井名>`` 并登记（**同类别可多条，数据集名唯一**）。

        ``files`` 为空时沿用 ``self._batch_files``（兼容原“功能页”批处理）；
        ``_direct_load_paths`` 直接传入本次选中的文件，避免污染界面列表。
        返回 ``(登记成功数, 同名替换数, 失败说明)``。
        【R110】同一口井下允许同类多份数据（两趟测井、多份录井图…），
        数据集名默认取文件名主干；重名同类别按"更新那份数据"替换旧条目，
        重名但不同文件则自动加序号，保证井内数据集名不冲突。
        """
        dest = os.path.join(self.root_dir, 'sources', name)
        os.makedirs(dest, exist_ok=True)
        ok_n, rep_n, fails = 0, 0, []
        _files = list(self._batch_files if files is None else files)
        for src in _files:
            if not os.path.isfile(src):
                fails.append('%s（文件不存在）' % os.path.basename(src))
                continue
            base = os.path.basename(src)
            role = pcfg.file_role(src)
            dst = os.path.join(dest, base)
            r = dop.import_files([src], dest, overwrite=False)
            if r.get('error'):
                fails.append('%s（复制失败：%s）' % (base, r['error']))
                continue
            if not os.path.isfile(dst):
                fails.append('%s（复制后未找到目标文件）' % base)
                continue
            # 同名但源文件更新过 → 刷新一份
            try:
                if os.path.getmtime(src) > os.path.getmtime(dst) + 1:
                    dop.import_files([src], dest, overwrite=True)
            except Exception:
                pass
            reg = pcfg.add_well_file(self.root_dir, name, dst, role, origin=src)
            if not reg.get('ok'):
                fails.append('%s（登记失败）' % base)
                continue
            ok_n += 1
            if reg.get('replaced'):
                rep_n += 1
                self._log('  同名数据集替换 %s「%s」：%s（旧：%s）'
                          % (pcfg.FILE_ROLE_LABELS.get(role, role),
                             reg.get('dataset', ''),
                             base, os.path.basename(reg['replaced'])))
            elif reg.get('renamed'):
                self._log('  数据集重名 → 自动命名为「%s」' % reg.get('dataset', ''))
        return ok_n, rep_n, fails

    def _bind_auto_source(self, name: str, dest: str):
        """【R98】绑定原始资料目录：已有自动关联（用户选文件所在原目录）就不覆盖。

        只有该井从未关联过源目录时，才退回项目内的 ``sources/<井名>`` 副本目录。
        """
        cur = (pcfg.registered_wells(self.root_dir).get(name) or {}).get('source_dir') or ''
        if cur and os.path.isdir(cur):
            self._log('  原始资料目录（QuickLook 扫描目录）：%s' % cur)
            return
        pcfg.bind_well(self.root_dir, name, dest)

    def _batch_apply(self, create_new: bool = False):
        """启动数据加载 / 添加井：把已选文件写进 ``sources/<井名>`` 并登记（同井多数据集、名字唯一）。"""
        if not self._batch_files:
            self._log('请先点「浏览文件…」选择要加载的数据文件')
            return
        name = self.batch_name_edit.text().strip()
        if not name:
            w = self._selected_well()
            name = w.name if w is not None else ''
        if not name:
            name = self._pick_guess_well()
        if not name:
            self._log('未确定井名：请在下方填写井名，或先选中一口井')
            return
        dest = os.path.join(self.root_dir, 'sources', name)
        self._log('%s：%s ← %d 个文件'
                  % ('添加井并加载' if create_new else '数据加载', name, len(self._batch_files)))
        ok_n, rep_n, fails = self._load_files_into_well(name)
        self._bind_auto_source(name, dest)
        self._log('  已登记 %d 个文件（同名数据集替换 %d）→ %s' % (ok_n, rep_n, dest))
        for f in fails:
            self._log('  失败：%s' % f)
        if ok_n:
            self._batch_files = []
            self.batch_list.clear()
            self.batch_path_lab.setText('（已加载 %d 个文件到 %s —— 可继续选下一批）'
                                        % (ok_n, name))
            self.refresh()
            self._select_well(name)
            self._show_func_load()
        else:
            self._log('  没有文件加载成功，请检查上面列出的原因')

    def _show_func_batch_add(self):
        self.func_title.setText('加载数据（浏览文件 → 选 LAS / 气测 / 资料 → 一次建井并加载）')
        self.func_stack.setCurrentIndex(3)
        self._func_key = 'batch_add'
        self._func_input_kind = 'batch_add'
        self._pick_reload_list()
        self._rebuild_func_actions([
            ('浏览文件…', self._batch_browse),
            ('加载', lambda: self._batch_apply(create_new=True)),
            ('移除所选文件', self._batch_remove),
            ('清空列表', self._batch_clear),
        ])
        self.right_nb.setCurrentIndex(1)

    def _batch_clear(self):
        self._batch_files = []
        self.batch_list.clear()
        self.batch_name_edit.clear()
        self.batch_path_lab.setText('（未选择文件 —— 点「浏览文件…」选 LAS / 气测表 / DLIS / 资料）')

    # ---------------- 【R89】项目管理：新建 / 打开 / 保存 / 最近项目 ----------------
    # 支持多项目：项目根 = 一个独立目录（含 project.json），可随时新建、切换。

    _RECENT_MAX = 10

    @staticmethod
    def _recent_file() -> str:
        """最近项目清单（全局，跨项目共享）：~/.logint_projects.json。"""
        return os.path.join(os.path.expanduser('~'), '.logint_projects.json')

    def _recent_load(self) -> list[str]:
        try:
            with open(self._recent_file(), 'r', encoding='utf-8') as f:
                items = json.load(f)
            out = []
            for p in items if isinstance(items, list) else []:
                p = str(p).strip()
                if p and os.path.isdir(p) and p not in out:
                    out.append(p)
            return out
        except Exception:
            return []

    def _recent_record(self, root: str):
        """登记最近项目（去重置顶，最多 10 条），并刷新菜单与输入行候选。"""
        try:
            items = [root] + [p for p in self._recent_load() if p != root]
            with open(self._recent_file(), 'w', encoding='utf-8') as f:
                json.dump(items[:self._RECENT_MAX], f, ensure_ascii=False, indent=2)
        except Exception as e:
            self._log('最近项目清单写入失败：%s' % e)
        self._fill_recent_menu()

    def _fill_recent_menu(self):
        """把最近项目填进「文件 → 最近项目」子菜单。"""
        menu = getattr(self, '_recent_menu', None)
        if menu is None:
            return
        menu.clear()
        items = self._recent_load()
        if not items:
            act = menu.addAction('（暂无 —— 打开项目后自动记录）')
            act.setEnabled(False)
            return
        for p in items:
            act = menu.addAction('%s  (%s)' % (os.path.basename(p) or p, p))
            act.triggered.connect(lambda _c=False, d=p: self._apply_root(d))

    def _build_project_page(self):
        page = QWidget()
        vl = QVBoxLayout(page)
        vl.setContentsMargins(2, 2, 2, 2)
        self.proj_cur_lab = self._mk_label('', bold=True)
        vl.addWidget(self.proj_cur_lab)
        vl.addWidget(self._mk_label('最近项目（双击切换；也可在下方输入行粘贴路径）',
                                    small=True, muted=True))
        self.project_list = QListWidget(page)
        self.project_list.setStyleSheet('font-family: Consolas; font-size: 9pt;')
        self.project_list.itemDoubleClicked.connect(
            lambda it: self._apply_root(it.data(Qt.UserRole)))
        vl.addWidget(self.project_list, 1)
        vl.addWidget(self._mk_label(
            '新建：输入行填一个新目录路径 → 「创建新项目」（自动初始化 project.json）\n'
            '打开：输入行填已有项目根路径 → 「打开项目」；「保存项目」写回 project.json',
            small=True, muted=True))
        return page

    def _project_reload_list(self):
        self.proj_cur_lab.setText('当前项目：%s' % self.root_dir)
        self.project_list.clear()
        for p in self._recent_load():
            if os.path.abspath(p) == os.path.abspath(self.root_dir):
                continue
            it = QListWidgetItem('%s  —  %s' % (os.path.basename(p) or p, p))
            it.setData(Qt.UserRole, p)
            self.project_list.addItem(it)

    def _project_create(self, path: str):
        """新建项目：建目录 + 初始化 project.json，然后切换过去。"""
        d = str(path or '').strip().strip('"').strip("'")
        if not d:
            self._log('请先在输入行填写新项目的目录绝对路径')
            return
        d = os.path.abspath(d)
        if os.path.isfile(d):
            self._log('路径已是文件，不能作为项目根：%s' % d)
            return
        try:
            os.makedirs(d, exist_ok=True)
        except Exception as e:
            self._log('创建项目目录失败：%s' % e)
            return
        # project.json 由 save_config 统一创建
        cfg = pcfg.load_config(d)
        pcfg.save_config(d, cfg)
        self._log('新项目已创建：%s' % d)
        self._apply_root(d)

    def _project_save(self):
        """保存项目：把当前内存配置写回 project.json（平时改动即自动保存）。"""
        cfg = pcfg.load_config(self.root_dir)
        if cfg is None:
            self._log('保存失败：当前项目配置不可读')
            return
        if pcfg.save_config(self.root_dir, cfg):
            self._log('项目已保存：%s' % pcfg.config_path(self.root_dir))
        else:
            self._log('保存失败：无法写 %s' % pcfg.config_path(self.root_dir))

    def _show_func_project(self, mode: str = 'open'):
        self._project_mode = mode
        self.func_title.setText('项目管理')
        self.func_stack.setCurrentIndex(4)
        self._func_key = 'project'
        self._func_input_kind = 'project'
        self._fill_func_input('project')
        self._rebuild_func_actions([
            ('创建新项目', lambda: self._project_create(
                self.func_input_combo.currentText())),
            ('打开项目', lambda: self._apply_root(
                self.func_input_combo.currentText())),
            ('保存项目', self._project_save),
            ('刷新列表', self._show_func_project),
        ])
        self._project_reload_list()
        self.right_nb.setCurrentIndex(1)

    def _menu_new_project(self):
        self._show_func_project('new')

    def _menu_open_project(self):
        self._show_func_project('open')

    def _menu_save_project(self):
        self._project_save()

    def _build_menubar(self):
        """【R89/R95/R102/R150】菜单栏：文件 / 数据 / 解释处理 / 交互绘图 / 项目 —— 五个同级菜单。

        R150 用户定案：取消顶级“设置”菜单，改为“文件 → 设置…”一个选项；
        解释前置条件、知识库闸门、绘图图版、项目资料与全部高级参数集中在该对话框。
          文件   新建/打开/保存项目、最近项目、设置…、退出
          数据   加载数据（单井/多文件/多井自动建井）、清洗、质检、导入、导出、变量库
          解释处理 快速解释、综合解释、气测解释、核磁处理、电成像处理
          交互绘图 打开交互绘图（当前井/选井）、已开图窗列表
          项目   批量添加井、批量快速解释、批量综合解释
        """
        mb = self.win.menuBar()
        mfile = mb.addMenu('文件(&F)')
        act_new = QAction('新建项目…', self.win)
        act_new.triggered.connect(self._menu_new_project)
        mfile.addAction(act_new)
        act_open = QAction('打开项目…', self.win)
        act_open.triggered.connect(self._menu_open_project)
        mfile.addAction(act_open)
        act_save = QAction('保存项目', self.win)
        act_save.triggered.connect(self._menu_save_project)
        mfile.addAction(act_save)
        self._recent_menu = mfile.addMenu('最近项目')
        self._fill_recent_menu()
        mfile.addSeparator()
        act_settings = QAction('设置…', self.win)
        act_settings.setStatusTip('解释前置条件、知识库闸门、绘图图版、项目资料与全部高级参数')
        act_settings.triggered.connect(self._menu_settings)
        self._act_settings = act_settings
        mfile.addAction(act_settings)
        mfile.addSeparator()
        act_quit = QAction('退出', self.win)
        act_quit.triggered.connect(self._close)
        mfile.addAction(act_quit)

        # ---- 数据（含单井 / 多井加载、添加井）----
        mdata = mb.addMenu('数据(&D)')
        for label, tip, slot in (
                ('加载数据…', '浏览文件直接加载：LAS 头井名定井，不存在自动新建；'
                 '可多选，多口井自动分井', self._menu_load_to_project),
                (None, '', None),
                ('数据清洗', '单位归一 + 缺测/非法值 + 深度整理', self._show_func_clean),
                ('数据质检', '深度/曲线/值域检查并出报告', self._show_func_qc),
                ('数据导出', '曲线集导出 CSV / XLSX / LAS / DLIS', self._show_func_export),
                ('DLIS 读写…',
                 '独立打开任意 DLIS 文件：二维通道 / 曲线编辑 / 文件头与曲线注释编辑 / 真实回写 / 导出 LAS',
                 self._menu_dlis_tool),
                ('变量库', '族 → 分支变量 → 图例：增删改与绘图方式',
                 self._show_func_catalog)):
            if label is None:
                mdata.addSeparator()
                continue
            act = QAction(label, self.win)
            act.setStatusTip(tip)
            act.triggered.connect(lambda _c=False, f=slot: f())
            mdata.addAction(act)

        # ---- 解释处理 ----
        # 【R110】菜单点即执行：选中井/数据集后点作业名直接开跑，不再落到
        #   功能页里要求"对选中井执行"再点一下。参数微调仍可右键井设置。
        mproc = mb.addMenu('解释处理(&I)')
        for label, tip, slot in (
                ('快速解释（QuickLook）', '选中井/数据集 → 立即出图',
                 lambda: self._run_job('quicklook')),
                ('综合解释', '选中井/数据集 → 立即执行完整解释',
                 lambda: self._run_job('comprehensive')),
                ('气测解释', '图版法 ITP + 相对异常曲线',
                 lambda: self._run_job('gas')),
                ('核磁处理', 'T2 谱 / 孔隙度 / 渗透率',
                 lambda: self._run_job('nmr')),
                ('电成像处理', '归一化 / 倾角 / 裂缝 / 崩落',
                 lambda: self._run_job('fmi')),
                ('声成像处理', 'UBI 幅度 / 传播时间 / 裂缝 / 崩落',
                 lambda: self._run_job('ubi'))):
            act = QAction(label, self.win)
            act.setStatusTip(tip)
            act.triggered.connect(lambda _c=False, f=slot: f())
            mproc.addAction(act)

        # ---- 交互绘图（独立模块 logvis，与文件/数据/解释处理同级）----
        # 【R103 用户定案】交互绘图原本挂在"解释处理"里，但它不是解释作业，
        # 是独立作图工具，因此提为与文件同级的顶级菜单。
        mvis = mb.addMenu('交互绘图(&V)')
        for label, tip, slot in (
                ('打开交互绘图（当前井）…', '读该井产物/原始 LAS/源资料成图，可拖曲线继续改',
                 self._menu_logview),
                ('打开交互绘图（指定数据文件）…', '直接选 LAS/CSV/XLSX 成图，不经过解释流程',
                 self._menu_logview_file),
                ('已开图窗列表…', '列出本会话已打开的绘图窗口',
                 self._menu_logview_list)):
            act = QAction(label, self.win)
            act.setStatusTip(tip)
            act.triggered.connect(lambda _c=False, f=slot: f())
            mvis.addAction(act)

        # ---- 项目（批量）----
        mproj = mb.addMenu('项目(&P)')
        for label, tip, slot in (
                ('批量快速解释', '对待解释井批量 QuickLook',
                 lambda: self._run_batch('quicklook')),
                ('批量综合解释', '对待解释井批量综合解释',
                 lambda: self._run_batch('comprehensive'))):
            act = QAction(label, self.win)
            act.setStatusTip(tip)
            act.triggered.connect(lambda _c=False, f=slot: f())
            mproj.addAction(act)

    def _pdf_output_mode(self):
        """读模板里的 PDF 输出模式（qlpt 优先，cmpt 兜底；默认 vector）。"""
        return _read_pdf_mode()

    def _pdf_output_mode_cn(self):
        return '矢量' if self._pdf_output_mode() == 'vector' else '位图'

    def _menu_settings(self):
        """文件 → 设置：解释前置/知识库/绘图/项目资料/高级参数集中入口。"""
        dlg = _SettingsDialog(self.win, project_root=self.root_dir)
        if dlg.exec_() != QDialog.Accepted:
            return
        self._log(dlg.saved_message or '设置已保存')
        # 源根可能变化：刷新项目树让新增资料根的井立即可见；解释参数下次作业生效。
        try:
            self.refresh()
        except Exception as e:
            self._log('刷新项目树失败（设置已保存）：%s' % e)

    def _menu_open_root_dir(self):
        try:
            os.startfile(self.root_dir)  # noqa: S606
            self._log('已打开项目根：%s' % self.root_dir)
        except Exception as e:
            self._log('打开项目根失败：%s' % e)

    def _update_title(self):
        # 【R95】品牌名只出现在窗口标题栏，界面内（含页头、文件菜单）不再重复。
        self.win.setWindowTitle('智能测井解释系统 · 项目工作台　[%s]'
                               % (os.path.basename(self.root_dir) or self.root_dir))


    def _cond_refresh_options(self, w):
        all_ds = list(w.datasets) + list(w.source_datasets)
        fams = sorted({v.family for d in all_ds for v in d.variables if v.family})
        units = sorted({v.unit for d in all_ds for v in d.variables if v.unit})
        kinds = sorted({v.kind for d in all_ds for v in d.variables})
        for cb, vals in ((self.cond_group, vc.all_group_names()),
                         (self.cond_family, fams), (self.cond_unit, units),
                         (self.cond_kind, kinds)):
            cur = cb.currentText()
            cb.blockSignals(True)
            cb.clear()
            cb.addItem('')
            cb.addItems([str(x) for x in vals])
            if cur:
                cb.setEditText(cur)
            cb.blockSignals(False)

    def _cond_run(self):
        w = self._selected_well()
        if not w:
            self._log('请先选中一口井')
            return
        sel = pm.conditional_select(
            pm.Project(self.project.name, self.project.path, [w]),
            group=self.cond_group.currentText().strip(),
            family=self.cond_family.currentText().strip(),
            unit=self.cond_unit.currentText().strip(),
            kind=self.cond_kind.currentText().strip())
        lines = []
        for well, dss in sel.items():
            for dn, vs in dss.items():
                lines.append('%s / %s\n' % (well, dn))
                for v in vs:
                    lines.append('    %s\n' % v)
                lines.append('\n')
        self.cond_result.clear()
        self.cond_result.insert('1.0', ''.join(lines) or '（无匹配变量）')

    def _show_func_conditional(self):
        w = self._selected_well()
        self.func_title.setText('条件选择变量')
        self.func_stack.setCurrentIndex(2)
        self._func_key = 'conditional'
        self._func_input_kind = ''
        self._fill_func_input('')
        while self.func_actions.count():
            item = self.func_actions.takeAt(0)
            wd = item.widget()
            if wd is not None:
                wd.deleteLater()
        for label, slot in (('执行选择', self._cond_run),
                            ('清空结果', lambda: self.cond_result.clear())):
            b = self._mk_button(None, label, slot)
            b.setMaximumWidth(120)
            self.func_actions.addWidget(b)
        self.func_actions.addStretch(1)
        self._cond_refresh_options(w or pm.Well(''))
        self.right_nb.setCurrentIndex(1)

    def _set_func(self, title: str, text: str, actions: list[tuple[str, object]],
                  key: str = '', input_kind: str = ''):
        """切换右侧「功能」页内容并重建动作按钮/输入行。"""
        self.func_title.setText(title)
        self.func_stack.setCurrentIndex(0)
        self.func_text.configure(state='normal')
        self.func_text.delete('1.0', 'end')
        self.func_text.insert('1.0', text or '')
        self.func_text.configure(state='disabled')
        while self.func_actions.count():
            item = self.func_actions.takeAt(0)
            wd = item.widget()
            if wd is not None:
                wd.deleteLater()
        for label, slot in actions:
            b = self._mk_button(None, label, slot)
            b.setMaximumWidth(150)
            self.func_actions.addWidget(b)
        self.func_actions.addStretch(1)
        self._func_key = key
        self._func_input_kind = input_kind
        self._fill_func_input(input_kind)
        self.right_nb.setCurrentIndex(1)

    def _rebuild_func_actions(self, actions: list[tuple[str, object]]):
        """清空并重建功能页动作按钮（供各功能页复用）。"""
        while self.func_actions.count():
            item = self.func_actions.takeAt(0)
            wd = item.widget()
            if wd is not None:
                wd.deleteLater()
        for label, slot in actions:
            b = self._mk_button(None, label, slot)
            b.setMaximumWidth(150)
            self.func_actions.addWidget(b)
        self.func_actions.addStretch(1)

    def _fill_func_input(self, kind: str):
        """输入行选项来自「数据加载」的扫描结果，避免任何弹窗。

        【R88】roots / batch_add 两类不依赖选中井：候选 = 候选源根本身。
        """
        row = getattr(self, 'func_input_row', None)
        if row is None:
            return
        for i in range(row.count()):
            item = row.itemAt(i)
            wd = item.widget()
            if wd is not None:
                wd.setVisible(bool(kind))
        if not kind:
            return
        self.func_input_type.setVisible(kind == 'import')
        w = self._selected_well()
        cb = self.func_input_combo
        cb.blockSignals(True)
        cb.clear()
        choices: list[str] = []
        current = ''
        lab, apply_text = '输入路径（下拉来自数据加载扫描，也可直接粘贴）', '应用输入'
        if kind == 'project':
            recent = self._recent_load()
            choices = [p for p in recent
                       if os.path.abspath(p) != os.path.abspath(self.root_dir)]
            if self.root_dir not in choices:
                choices.insert(0, self.root_dir)
            lab, apply_text = '项目根目录路径（下拉 = 最近项目，也可直接粘贴）', \
                '创建新项目' if getattr(self, '_project_mode', '') == 'new' else '打开项目'
        elif kind == 'batch_add':
            # 【R92】数据源来自「浏览文件夹」；下拉仅保留最近选中的目录，便于复选
            choices = [p for p in (getattr(self, '_last_source_dir', ''),
                                   self.root_dir) if p]
            lab, apply_text = '数据源目录（点「浏览文件夹」选择，也可直接粘贴）', '扫描候选井'
        elif kind == 'logview':
            # 【R91】交互绘图页：候选 = 模板库已有模板，输入框 = 模板名（可输入新名）
            try:
                from logvis import list_logvis_templates as _lv_tpls
                choices = _lv_tpls()
            except Exception:
                choices = []
            lab, apply_text = '模板名（下拉 = 已有模板，也可输入新名）', '打开模板'
        elif w:
            out = self._well_out_dir(w)
            found = dop.discover_inputs(w.source_dir or '', out)
            opt_key = kind
            if kind == 'import':
                opt_key = self.func_input_type.currentData() or 'las'
                if opt_key == 'source_dir':
                    # 【R92】源根取消：数据源目录 = 该井已绑定的源目录（浏览时绑定）
                    choices = [w.source_dir] if w.source_dir else []
                    current = w.source_dir or ''
                else:
                    # 导入面板候选 = 井自有目录扫描（源根已取消，不再跨目录扫描）
                    choices = list(found.get(opt_key, []))
                    current = pcfg.well_options(self.root_dir, w.name).get(opt_key, '')
            else:
                choices = list(found.get(kind, []))
                if kind == 'las':
                    auto = pjob.find_main_las(w.source_dir or '')
                    if auto and auto not in choices:
                        choices.insert(0, auto)
                current = pcfg.well_options(self.root_dir, w.name).get(opt_key, '')
        for p in choices:
            cb.addItem(p)
        if current and current not in choices:
            cb.insertItem(0, current)
        cb.setEditText(current)
        self.func_input_lab.setText(lab)
        self.func_input_apply.setText(apply_text)
        cb.blockSignals(False)

    def _scan_roots_for_kind(self, kind: str, limit: int = 200) -> list[str]:
        """【R88】在候选源根里扫描同类资料文件（有界深度/数量，只读）。

        导入面板的候选不再局限于井自有目录 —— 未关联源目录的井也能
        直接从候选源根里挑外部文件导入。
        """
        exts = {'las': ('.las', '.las2'),
                'gas': ('.csv', '.txt', '.dat', '.xls', '.xlsx', '.las'),
                'nmr': ('.csv', '.xlsx', '.xls', '.dlis'),
                'fmi': ('.png', '.jpg', '.jpeg', '.bmp', '.tif', '.tiff', '.csv', '.las'),
                'config': ('.json',)}.get(kind)
        out: list[str] = []
        if not exts:
            return out
        for sr in pcfg.source_roots(self.root_dir):
            if not os.path.isdir(sr):
                continue
            for base, dirs, files in os.walk(sr):
                if base[len(sr):].count(os.sep) >= 4:
                    dirs[:] = []
                dirs[:] = [d for d in dirs if not d.startswith('.') and not d.startswith('_')]
                for fn in files:
                    if fn.lower().endswith(exts):
                        out.append(os.path.join(base, fn))
                        if len(out) >= limit:
                            return out
        return out

    def _apply_func_input(self):
        """输入行的统一入口：按当前功能页路由（全程无对话框）。

        【R88】导入面板的文件类型 = **导入并指定**：先把外部文件复制到
        井的原始资料目录（没有则自动建立并登记），再把井级指定指向
        复制后的文件 —— 此前只写配置不复制，外部文件根本进不了项目。
        """
        kind = getattr(self, '_func_input_kind', '')
        val = self.func_input_combo.currentText().strip()
        if not kind:
            return
        if kind == 'batch_add':
            self._batch_scan()
            return
        if kind == 'project':
            if getattr(self, '_project_mode', '') == 'new':
                self._project_create(val)
            else:
                self._apply_root(val)
            return
        if kind == 'logview':
            # 【R91】交互绘图页：输入行 = 模板名 →「应用输入」= 打开模板
            self._func_lv_open()
            return
        w = self._selected_well()
        if not w:
            self._log('请先选中一口井')
            return
        opt_key = kind
        if kind == 'import':
            opt_key = self.func_input_type.currentData() or 'las'
        if opt_key == 'source_dir':
            if not val or not os.path.isdir(val):
                self._log('请输入存在的原始资料目录绝对路径')
                return
            if pcfg.bind_well(self.root_dir, w.name, val):
                self._log('已关联源目录：%s → %s' % (w.name, val))
                self.refresh()
            else:
                self._log('关联源目录失败：项目配置不可写')
            self._show_func_import()
            return
        if kind == 'import':
            if not val or not os.path.isfile(val):
                self._log('请输入存在的文件绝对路径再导入')
                return
            dest = w.source_dir or os.path.join(self.root_dir, 'sources', w.name)
            if not w.source_dir:
                if not pcfg.bind_well(self.root_dir, w.name, dest):
                    self._log('导入失败：无法为井 %s 建立源目录登记' % w.name)
                    return
                self._log('已为井 %s 自动建立源目录：%s' % (w.name, dest))
            r = dop.import_files([val], dest)
            if r.get('copied'):
                copied = r['copied'][0]
                pcfg.set_well_option(self.root_dir, w.name, opt_key, copied)
                self._log('已导入并指定 %s：%s → %s'
                          % (pcfg.WELL_OPTION_LABELS.get(opt_key, opt_key),
                             os.path.basename(val), dest))
                self.refresh()
            for s in r.get('skipped') or []:
                self._log('跳过：%s' % s)
            if not r.get('ok') and r.get('error'):
                self._log('导入失败：%s' % r['error'])
            self._show_func_import()
            return
        if pcfg.set_well_option(self.root_dir, w.name, opt_key, val):
            self._log('已指定 %s：%s' % (pcfg.WELL_OPTION_LABELS.get(opt_key, opt_key),
                                       val or '（清除，回到自动探测）'))
            self.refresh()
            key = getattr(self, '_func_key', '')
            if key in pjob.JOB_TYPES:
                self._show_func_job(key)
        else:
            self._log('输入应用失败：项目配置不可写')

    def _copy_func_input(self):
        """把输入行里的外部文件复制到当前井的原始资料目录（无文件对话框）。

        【R88】井未关联源目录时自动建立 ``<项目根>/sources/<井名>`` 并登记；
        路径先校验，导入后按导入面板当前所选类型写入井级指定。
        """
        w = self._selected_well()
        val = self.func_input_combo.currentText().strip()
        if not w or not val:
            self._log('请先选中井并在输入行填写文件路径')
            return
        if not os.path.isfile(val):
            self._log('输入的路径不是存在的文件：%s' % val)
            return
        dest = w.source_dir or os.path.join(self.root_dir, 'sources', w.name)
        if not w.source_dir:
            if not pcfg.bind_well(self.root_dir, w.name, dest):
                self._log('导入失败：无法为井 %s 建立源目录登记' % w.name)
                return
            self._log('已为井 %s 自动建立源目录：%s' % (w.name, dest))
        r = dop.import_files([val], dest)
        if r.get('copied'):
            self._log('已导入 %d 个文件：%s → %s'
                      % (len(r['copied']),
                         '、'.join(os.path.basename(p) for p in r['copied']), dest))
            kind = getattr(self, '_func_input_kind', '')
            opt_key = self.func_input_type.currentData() if kind == 'import' else None
            if opt_key and opt_key in pcfg.WELL_OPTIONS:
                pcfg.set_well_option(self.root_dir, w.name, opt_key, r['copied'][0])
            self.refresh()
        for s in r.get('skipped') or []:
            self._log('跳过：%s' % s)
        if not r.get('ok') and r.get('error'):
            self._log('导入失败：%s' % r['error'])
        self._show_func_import()

    def _func_head(self, w) -> str:
        if not w:
            return '未选中井 —— 请先在左侧项目树选择一口井。\n'
        return ('井：%s\n源目录：%s\n产物目录：%s\n\n'
                % (w.name, w.source_dir or '（未关联）', self._well_out_dir(w)))

    def _func_text(self, key: str) -> str:
        w = self._selected_well()
        head = self._func_head(w)
        if not w:
            return head
        out = self._well_out_dir(w)
        if key == 'load':
            lines = [head + '数据加载：按**文件**精确选择（不扫目录）→ 复制进入库目录并登记。',
                     '入库目录：%s' % os.path.join(self.root_dir, 'sources', w.name)]
            files = pcfg.well_files(self.root_dir, w.name)
            if files:
                lines.append('已加载（每类唯一）：')
                for it in files:
                    lines.append('  %-8s %s'
                                 % (pcfg.FILE_ROLE_LABELS.get(it['role'], it['role']),
                                    os.path.basename(it['path'])))
            else:
                lines.append('已加载：尚未按文件加载（该井暂无唯一数据源）')
            lines.append('')
            lines.append('操作：点「浏览文件…」多选 LAS / 气测 / 录井图 / 测试数据')
            lines.append('      → 「启动数据加载」；同类再加载会替换旧的那一个。')
            return '\n'.join(lines)
        if key == 'clean':
            csv = self._processed_csv(w)
            lines = [head + '数据清洗：单位归一、缺测/非法值清理、深度去重排序。',
                     '输入曲线集：%s' % (csv or '（未找到 <井名>_processed.csv）')]
            for name in ('%s_cleaned.csv' % w.name, '%s_data_clean_report.json' % w.name):
                p = os.path.join(out, name)
                lines.append('%s：%s' % (name, '已存在' if os.path.isfile(p) else '尚未生成'))
            return '\n'.join(lines)
        if key == 'qc':
            csv = self._processed_csv(w)
            p = os.path.join(out, '%s_qc_report.json' % w.name)
            lines = [head + '数据质检：深度列、采样间隔、关键曲线、值域、缺测统计。',
                     '输入曲线集：%s' % (csv or '（未找到 <井名>_processed.csv）'),
                     '质检报告：%s' % (p if os.path.isfile(p) else '尚未生成')]
            if os.path.isfile(p):
                try:
                    with open(p, 'r', encoding='utf-8') as f:
                        r = json.load(f)
                    lines.append('等级：%s ｜ 错误 %s ｜ 警告 %s ｜ 记录 %s 行'
                                 % (r.get('level'), r.get('errors'), r.get('warnings'), r.get('rows')))
                    for c in (r.get('checks') or [])[:8]:
                        lines.append('  [%s] %s：%s' % (c.get('level'), c.get('item'), c.get('detail')))
                except Exception:
                    pass
            return '\n'.join(lines)
        if key == 'import':
            opts = pcfg.well_options(self.root_dir, w.name)
            lines = [head + '数据导入：把外部数据复制到井的原始资料目录（源文件不动）。']
            for k in pcfg.WELL_OPTIONS:
                lines.append('  %-10s：%s' % (pcfg.WELL_OPTION_LABELS.get(k, k),
                                             opts.get(k) or '（未指定，自动探测）'))
            return '\n'.join(lines)
        if key == 'export':
            csv = self._processed_csv(w)
            cols = dop.columns_of(csv)
            lines = [head + '数据导出：把解释曲线集导出为 CSV / XLSX / LAS / DLIS（不覆盖源文件）。',
                     '源曲线集：%s' % (csv or '（未找到）'),
                     '列数：%d ｜ 前 24 列：%s' % (len(cols), ', '.join(cols[:24]))]
            return '\n'.join(lines)
        if key in ('quicklook', 'comprehensive', 'gas', 'nmr', 'fmi'):
            opts = pcfg.well_options(self.root_dir, w.name)
            desc = {
                'quicklook': '快速解释图（QuickLook）：一键出草图与主要解释曲线。',
                'comprehensive': '综合解释：完整测井解释流程（岩性/流体/层段/图件）。',
                'gas': '气测解释：图版法 ITP + 同井相对异常 → 对齐主深度的曲线变量。',
                'nmr': '核磁处理：T2 谱、T1、扩散系数、孔隙度与渗透率。',
                'fmi': '电成像处理：微电阻率图像的孔隙、溶孔与裂缝识别。',
            }[key]
            input_key = {'gas': 'gas', 'nmr': 'nmr', 'fmi': 'fmi'}.get(key)
            lines = [head + desc,
                     '执行方式：独立子进程，产物自动归入 output/%s/' % w.name]
            if input_key:
                lines.append('指定输入：%s' % (opts.get(input_key) or '（未指定 → 自动探测源目录）'))
            else:
                lines.append('主 LAS：%s' % (opts.get('las') or '（自动探测源目录）'))
            patterns = {'gas': ('*gas_curves.csv', '*gas_result.json'),
                        'nmr': ('*_nmr_results_*.csv', '*_nmr_result.json', '*.png'),
                        'fmi': ('*_fmi_results.csv', '*_fmi_result.json', '*.png')}.get(key, ())
            import glob
            for pat in patterns:
                hits = sorted(glob.glob(os.path.join(out, pat)))
                lines.append('产物 %-22s：%d 个%s' % (
                    pat, len(hits), ('（最新：%s）' % os.path.basename(hits[-1])) if hits else ''))
            return '\n'.join(lines)
        if key == 'logview':
            n_tpl = len(_lv_templates_safe())
            return (head + '交互绘图（logvis）是**独立功能区**（R91）：\n'
                    '  · 项目树井下「曲线」节点展开全部曲线，拖进绘图区即自动按族成图\n'
                    '    （数值曲线 → 线性/对数道；岩性/解释结论 → 色块道；核磁谱/波形/成像 → 二维道）；\n'
                    '  · 模板：新建空白版式 → 拖曲线布局 → 保存/另存为模板（templates/logvis/），\n'
                    '    换井打开同一模板即可复用（模板 %d 个）；\n'
                    '  · 保存图形：PNG/PDF 直接落到井产物目录；\n'
                    '  · 再次打开自动载入该井上次保存的布局继续修改。\n'
                    % n_tpl)
        return head

    def _menu_load_single(self):
        """菜单：数据 → 加载数据（单井/单项目）：直接选文件并加载。"""
        self._menu_load_to_project()

    def _menu_load_multi(self):
        """菜单：批量加载多井：直接选文件，按 LAS 头井名自动分井，无中间页。"""
        self._menu_load_to_project()

    def _show_func_load(self, multi: bool = False):
        """【R94/R95】数据加载：浏览**文件**（不是扫描目录）。

        ``multi=True`` 时按 LAS 头井名把文件自动分到各井，一次性加载多口井。
        每类资料只有一个来源，同类再加载即替换。
        """
        self._pick_multi = bool(multi)
        self.func_title.setText(
            '数据加载·多井（浏览文件 → 按 LAS 头井名自动分井加载）' if multi else
            '数据加载（浏览文件 → 直接加载；井名不存在自动新建）')
        self.func_stack.setCurrentIndex(3)
        self._func_key = 'load'
        self._func_input_kind = 'load'
        w = self._selected_well()
        if w is not None and not self.batch_name_edit.text().strip():
            self.batch_name_edit.setText(w.name)
        self.batch_name_edit.setEnabled(not multi)
        if multi:
            self.batch_name_edit.setPlaceholderText('多井模式：按 LAS 头井名 / 所在目录名自动分井')
        self._pick_reload_list()
        self._rebuild_func_actions(
            [('浏览文件…', self._batch_browse),
             ('批量加载（自动分井）', self._batch_apply_multi),
             ('移除所选文件', self._batch_remove),
             ('清空列表', self._batch_clear)] if multi else
            [('浏览文件…', self._batch_browse),
             ('加载', lambda: self._batch_apply(create_new=True)),
             ('移除所选文件', self._batch_remove),
             ('打开数据目录', self._menu_open_dir),
             ('交互绘图', self._show_func_logview)])
        self.right_nb.setCurrentIndex(1)

    def _well_name_of_file(self, path: str) -> str:
        """多井加载时给单个文件定归属井名。

        优先 LAS 头里的井名；表格/PDF 这类没有井名的，用所在目录名
        （去掉末尾 `_20250425` 这种日期后缀），并与已登记井名对齐。
        """
        ext = os.path.splitext(path)[1].lower()
        if ext in ('.las', '.las2'):
            try:
                n = pm.las_well_name(path) or ''
            except Exception:
                n = ''
            if n:
                return n
        base = os.path.basename(os.path.dirname(os.path.abspath(path))).rstrip('\\/')
        head, _, tail = base.rpartition('_')
        if head and tail.isdigit() and len(tail) >= 6:
            base = head
        known = {k.lower(): k for k in pcfg.registered_wells(self.root_dir)}
        return known.get(base.lower(), base or 'WELL')

    def _batch_apply_multi(self):
        """多井加载：按文件归属井分组 → 每井复制+登记（同名替换、不同名并存）→ 刷新树。"""
        if not self._batch_files:
            self._log('请先点「浏览文件…」选择要加载的数据文件')
            return
        groups: dict[str, list[str]] = {}
        for p in list(self._batch_files):
            groups.setdefault(self._well_name_of_file(p), []).append(p)
        self._log('多井加载：%d 个文件 → %d 口井' % (len(self._batch_files), len(groups)))
        total, failed = 0, 0
        empty_dirs = []
        for name, files in sorted(groups.items()):
            self._log('  %s ← %d 个文件（%s）' % (
                name, len(files),
                '；'.join('%s/%s' % (pcfg.FILE_ROLE_LABELS.get(pcfg.file_role(f), '?'),
                                     os.path.basename(f)) for f in files[:4])
                + ('…' if len(files) > 4 else '')))
            keep = self._batch_files
            self._batch_files = files
            ok_n, rep_n, fails = self._load_files_into_well(name)
            self._batch_files = keep
            if ok_n:
                self._bind_auto_source(name, os.path.join(self.root_dir, 'sources', name))
                total += ok_n
                failed += len(fails)
                self._log('    登记 %d 个（替换 %d）%s' % (
                    ok_n, rep_n, ('，失败 %d' % len(fails)) if fails else ''))
            else:
                failed += len(fails) or 1
                self._log('    无一成功，跳过')
        self._batch_files = []
        self.batch_list.clear()
        self.batch_path_lab.setText('（多井加载完成：%d 个文件入库，失败 %d）' % (total, failed))
        self.refresh()
        if groups:
            self._select_well(sorted(groups)[0])
        self._show_func_load(multi=True)

    def _ingest_well(self, name: str, src_dir: str) -> bool:
        """把源目录的 LAS / 气测 / 基础资料**复制**进 ``<项目根>/sources/<井名>``。

        只复制、不移动、不删源文件；同名文件默认不覆盖，但**源文件更新过**
        （mtime 更新）时会刷新一份。复制完成后把该井的 source_dir 指向
        复制后的目录（图头信息也从这里读），原始目录记在 origin_dir 里备查。
        """
        dest = os.path.join(self.root_dir, 'sources', name)
        found = dop.discover_inputs(src_dir)
        files = (list(found.get('las') or [])
                 + list(found.get('gas') or [])
                 + list(found.get('doc') or []))
        if not files:
            self._log('入库失败：%s 下没有发现 LAS / 气测 / 基础资料' % src_dir)
            return False
        self._log('入库：%s ← %s' % (name, src_dir))
        r = dop.import_files(files, dest, overwrite=False)
        copied = r.get('copied') or []
        skipped = r.get('skipped') or []
        self._log('  新增 %d 个文件 → %s' % (len(copied), dest))
        # 同名但源更新的文件：刷新一份（src 是主数据，dest 是项目副本）
        refreshed = 0
        for s in skipped:
            base = s.split('（')[0].strip()
            src = next((f for f in files if os.path.basename(f) == base), '')
            dst = os.path.join(dest, base)
            try:
                if src and os.path.isfile(dst) \
                        and os.path.getmtime(src) > os.path.getmtime(dst):
                    if dop.import_files([src], dest, overwrite=True).get('ok'):
                        refreshed += 1
            except Exception:
                pass
        if refreshed:
            self._log('  刷新 %d 个更新过的同名文件' % refreshed)
        _skip_left = len(skipped) - refreshed
        if _skip_left > 0:
            self._log('  跳过 %d 个同名文件（内容未更新）' % _skip_left)
        if not r.get('ok') and r.get('error'):
            self._log('  复制出错：%s' % r['error'])
            return False
        if not pcfg.bind_well(self.root_dir, name, dest,
                              extra={'origin_dir': self._last_source_dir}):
            self._log('  入库完成但绑定失败：项目配置不可写')
            return False
        return True

    def _load_start(self):
        """启动数据加载：把浏览到的数据源里的 LAS 复制进 sources/<井名> 再绑定。

        未选中井时：按 LAS 头里的井名（取不到则用目录名）登记成一口新井。
        """
        d = getattr(self, '_last_source_dir', '')
        if not os.path.isdir(d):
            txt = self.func_input_combo.currentText().strip()
            d = txt if os.path.isdir(txt) else ''
        if not d:
            self._log('请点「浏览数据源…」选择井目录（数据源）后再启动数据加载')
            return
        w = self._selected_well()
        name = w.name if w is not None else ''
        if not name:
            try:
                _main_las = pjob.find_main_las(d)
                name = pm.las_well_name(_main_las) if _main_las else ''
            except Exception:
                name = ''
            name = name or os.path.basename(d.rstrip('\\/')) or 'WELL'
        if not self._ingest_well(name, d):
            return
        self._log('数据加载完成：%s（LAS 已复制进 %s）'
                  % (name, os.path.join(self.root_dir, 'sources', name)))
        self.refresh()
        self._select_well(name)
        self._show_func_load()

    def _show_func_clean(self):
        self._set_func('数据清洗', self._func_text('clean'), [
            ('执行清洗', self._func_clean_run),
            ('打开产物目录', self._menu_open_dir),
        ])

    def _show_func_qc(self):
        self._set_func('数据质检', self._func_text('qc'), [
            ('执行质检', self._func_qc_run),
            ('重新扫描', self.refresh),
        ])

    def _show_func_import(self):
        self._set_func('数据导入', self._func_text('import'), [
            ('复制文件到井目录', self._copy_func_input),
            ('刷新扫描', self._show_func_import),
        ], key='import', input_kind='import')

    def _show_func_export(self):
        self._set_func('数据导出', self._func_text('export'), [
            ('导出 CSV', lambda: self._func_export_run('csv')),
            ('导出 XLSX', lambda: self._func_export_run('xlsx')),
            ('导出 LAS', lambda: self._func_export_run('las')),
            ('导出 DLIS', lambda: self._func_export_run('dlis')),
        ])

    def _menu_dlis_tool(self):
        """【R190】数据菜单独立功能：读取/修改任意 DLIS 文件。

        有选中井时预填该井的源 DLIS 或产物 `<井名>.dlis`；无井/无 DLIS 时
        打开空窗口，仍可浏览磁盘上任意 DLIS 文件。
        """
        try:
            from dlis_tool_gui import DlisToolWindow
        except Exception as e:
            self._log(f'DLIS 工具不可用：{e}')
            return
        init = ''
        w = self._selected_well()
        if w is not None:
            try:
                from logvis import find_output_dir
                out_dir = find_output_dir(self.root_dir, w.name)
                src_dir = w.source_dir or pcfg.resolve_source_dir(self.root_dir, w.name)
                for d in (out_dir, src_dir):
                    if not d or not os.path.isdir(d):
                        continue
                    for cand in (os.path.join(d, f'{w.name}.dlis'),
                                 os.path.join(d, f'{w.name}_interpreted.dlis')):
                        if os.path.isfile(cand):
                            init = cand
                            break
                    if not init:
                        for base, dirs, files in os.walk(d):
                            dirs[:] = [x for x in dirs if not x.startswith('.')]
                            for fn in sorted(files):
                                if fn.lower().endswith('.dlis'):
                                    init = os.path.join(base, fn)
                                    break
                            if init:
                                break
                    if init:
                        break
            except Exception:
                pass
        try:
            win = DlisToolWindow(self.win, init_file=init)
            win.show()
            # 非模态工具窗必须保留引用，避免被 GC 回收
            self._dlis_tool_win = win
            self._log('DLIS 读写已打开%s'
                      % (f'（预填：{os.path.basename(init)}）' if init else '（可打开任意 DLIS 文件）'))
        except Exception as e:
            self._log(f'DLIS 工具打开失败：{e}')

    def _show_func_job(self, job_type: str):
        """作业功能页：只做说明与二次执行，**不再是必经步骤**（R110）。

        主入口（菜单/右键/工具栏）已经"点作业名即执行"；这里保留页面是为了
        看到本次会用的输入文件，以及在结果不理想时重新跑一次。
        """
        label = pjob.JOB_TYPES.get(job_type, (job_type, ''))[0]
        w = self._selected_well()
        ds = self._selected_dataset()
        if w is not None:
            tip = '%s ｜ 井：%s' % (label, w.name)
            if ds is not None:
                tip += ' ｜ 数据集：%s' % ds.name
            self._log(tip)
        actions = [('重新执行（当前选中井/数据集）', lambda: self._run_job(job_type))]
        if job_type in ('quicklook', 'comprehensive'):
            actions.append(('批量执行（待解释井）', lambda: self._run_batch(job_type)))
        actions.append(('刷新输入显示', lambda: self._show_func_job(job_type)))
        input_kind = {'quicklook': 'las', 'comprehensive': 'las',
                      'gas': 'gas', 'nmr': 'nmr', 'fmi': 'fmi'}.get(job_type, '')
        self._set_func(label, self._func_text(job_type), actions,
                       key=job_type, input_kind=input_kind)

    def _show_func_logview(self):
        """【R91】交互绘图独立功能区：模板四动作 + 保存图形，全部作用于选中井。"""
        self._set_func('交互绘图（logvis）', self._func_text('logview'), [
            ('打开交互绘图', self._menu_logview),
            ('新建模板', self._func_lv_new),
            ('打开模板', self._func_lv_open),
            ('保存模板', self._func_lv_save),
            ('另存为模板', self._func_lv_save_as),
            ('保存图形 PNG', lambda: self._func_lv_export('png')),
            ('保存图形 PDF', lambda: self._func_lv_export('pdf')),
        ], input_kind='logview')

    # ---------------- 【R91】交互绘图功能页动作 ----------------

    def _func_lv_input_name(self) -> str:
        return self.func_input_combo.currentText().strip()

    def _func_lv_new(self):
        """新建空白模板：开（或前置）选中井的绘图窗口并清空布局。"""
        win = self._func_lv_window()
        if win is not None:
            win.new_template()

    def _func_lv_open(self):
        win = self._func_lv_window()
        if win is not None:
            win.open_template()

    def _func_lv_save(self):
        win = self._func_lv_window()
        if win is not None:
            win.save_template(self._func_lv_input_name())
            self._log('模板状态见绘图窗口状态栏 / 主界面输出区')

    def _func_lv_save_as(self):
        win = self._func_lv_window()
        if win is not None:
            win.save_template_as()
        self._fill_func_input('logview')

    def _func_lv_export(self, fmt: str):
        """保存图形：直接落到井产物目录（无对话框）。"""
        w = self._selected_well()
        if not w:
            self._log('请先选中一口井')
            return
        win = self._func_lv_window()
        if win is None:
            return
        out_dir = find_lv_out_dir(self.root_dir, w.name)
        os.makedirs(out_dir, exist_ok=True)
        path = os.path.join(out_dir, '%s_logvis.%s' % (w.name, fmt))
        if win.export_to(path):
            self._log(f'已保存图形：{path}')

    def _func_lv_window(self):
        """选中井的绘图窗口（没开则开）；失败已写输出区。"""
        w = self._selected_well()
        if not w:
            self._log('请先选中一口井（交互绘图的模板 / 图形动作作用于选中井）')
            return None
        return self._ensure_logview_window(w)


    def _func_clean_run(self):
        w = self._selected_well()
        if not w or not self._processed_csv(w):
            self._log('数据清洗需要该井的解释曲线集（先跑快速解释或综合解释）')
            return
        r = dop.clean_csv(self._processed_csv(w), self._well_out_dir(w), w.name)
        if r.get('ok'):
            self._log('数据清洗完成：%s（%s → %s 行）'
                      % (r['data'], r.get('rows_in'), r.get('rows_out')))
            self.refresh()
        else:
            self._log('数据清洗失败：%s' % r.get('error'))
        self._show_func_clean()

    def _func_qc_run(self):
        w = self._selected_well()
        if not w or not self._processed_csv(w):
            self._log('数据质检需要该井的解释曲线集')
            return
        r = dop.qc_csv(self._processed_csv(w), self._well_out_dir(w), w.name)
        if r.get('ok'):
            d = r['detail']
            self._log('数据质检完成：%s（%s，错误 %s / 警告 %s）'
                      % (r['report'], d.get('level'), d.get('errors'), d.get('warnings')))
        else:
            self._log('数据质检失败：%s' % r.get('error'))
        self._show_func_qc()

    def _func_export_run(self, fmt: str):
        w = self._selected_well()
        if not w or not self._processed_csv(w):
            self._log('数据导出需要该井的解释曲线集')
            return
        r = dop.export_curves(self._processed_csv(w), self._well_out_dir(w), w.name, fmt)
        if r.get('ok'):
            self._log('已导出 %s：%s（%d 列 / %d 行）'
                      % (fmt.upper(), r['file'], len(r['columns']), r['rows']))
            self.refresh()
        else:
            self._log('导出失败：%s' % r.get('error'))
        self._show_func_export()

    # ---------------- 属性面板 ----------------

    def _on_select(self, _evt=None):
        sel = self.tree.selection()
        if not sel:
            return
        iid = sel[0]
        try:
            self.right_nb.setCurrentIndex(0)
        except Exception:
            pass
        if iid in self._wells_by_iid:
            self._show_well(self._wells_by_iid[iid])
        elif iid in self._ds_by_iid:
            self._show_dataset(self._ds_by_iid[iid])
        else:
            self._show_object(iid)

    def _show_object(self, iid: str):
        vals = self.tree.item(iid, 'values')
        if hasattr(self, 'row_edit_info'):
            self.row_edit_info.setVisible(False)
        self.prop_title.setText(self.tree.item(iid, 'text'))
        self.prop_type.setText('%s　%s' % (vals[0] if vals else '', vals[1] if len(vals) > 1 else ''))
        self._set_tab('概览', '%s\n\n类型: %s\n%s' % (
            self.tree.item(iid, 'text'), vals[0] if vals else '',
            vals[1] if len(vals) > 1 else ''))
        self._set_tab('资料', '（项目视图 —— 选择一口井可查看其作业资料）')

    def _show_well(self, w: pm.Well):
        self.prop_title.setText(w.name)
        self.prop_type.setText('井 · %s' % w.status_label)
        if hasattr(self, 'row_edit_info'):
            self.row_edit_info.setVisible(True)
        s = pm.summarize(self.project)
        _registered = w.name in pcfg.registered_wells(self.root_dir)
        lines = [
            '井名        : %s' % w.name,
            '产物状态    : %s' % w.status_label,
            '源资料状态  : %s' % w.source_label,
            '项目登记    : %s' % ('已登记（项目成员）' if _registered
                                else '未登记（来自产物目录扫描）'),
            '产物目录    : %s' % w.path,
        ]
        if w.source_dir:
            lines.append('原始资料    : %s' % w.source_dir)
        else:
            lines.append('原始资料    : （未关联 —— 「数据导入」面板输入源目录）')
        lines += [
            '数据集数量  : %d（产物） + %d（源）' % (len(w.datasets), len(w.source_datasets)),
            '变量总数    : %d' % sum(len(d.variables) for d in w.datasets + w.source_datasets),
            '层数        : %d' % w.layer_count,
        ]
        if w.fluid_dist:
            lines.append('流体分布    : %s' % json.dumps(w.fluid_dist, ensure_ascii=False))
        if w.depth_min is not None:
            lines.append('深度范围    : %.2f - %.2f m' % (w.depth_min, w.depth_max or 0))
        if w.last_run:
            lines.append('最近运行    : %s' % w.last_run)
        self._set_tab('概览', '\n'.join(lines))

        # 井信息
        info = w.info or {}
        if info:
            txt = '\n'.join('%s = %s' % (k, v) for k, v in sorted(info.items())
                            if not k.startswith('_'))
        else:
            txt = '（未找到 <井名>info.json）'
        self._set_tab('井信息', txt)

        # 数据集（产物 + 源）
        rows = []
        for ds in w.source_datasets:
            rows.append('%s  [源 · %s]' % (ds.name, pm.DATASET_TYPES.get(ds.dtype, ('', ''))[0]))
            rows.append('    路径   : %s' % ds.path)
            rows.append('    大小   : %s' % _human_size(ds.size))
            rows.append('    变量   : %d' % len(ds.variables))
            if ds.note:
                rows.append('    说明   : %s' % ds.note)
            if ds.depth_min is not None:
                rows.append('    深度   : %.2f - %.2f m' % (ds.depth_min, ds.depth_max or 0))
            rows.append('')
        for ds in w.datasets:
            rows.append('%s  [%s]' % (ds.name, pm.DATASET_TYPES.get(ds.dtype, ('', ''))[0]))
            rows.append('    路径   : %s' % ds.path)
            rows.append('    大小   : %s' % _human_size(ds.size))
            rows.append('    变量   : %d' % len(ds.variables))
            if ds.note:
                rows.append('    说明   : %s' % ds.note)
            if ds.depth_min is not None:
                rows.append('    深度   : %.2f - %.2f m' % (ds.depth_min, ds.depth_max or 0))
            rows.append('')
        self._set_tab('数据集', '\n'.join(rows) or '（无）')

        # 变量（【R87】按族 → 分支变量展示；解释产物归并到输入 LAS/DLIS 下）
        vrows = []
        for ds in w.source_datasets + w.datasets:
            if not ds.variables:
                continue
            tag = '［输入数据集］' if ds.dtype == 'source' else ''
            vrows.append('── %s %s ──' % (ds.name, tag))
            if ds.note:
                vrows.append('  %s' % ds.note)
            for gname, vs in pm.group_variables(ds.variables):
                mode = (vs[0].draw_mode if vs else '') or 'linear'
                legend = (vs[0].legend_id if vs else '') or ''
                head = '  ▣ %s（%d） %s' % (gname, len(vs), mode)
                if legend:
                    head += ' → 图例 %s' % legend
                vrows.append(head)
                for v in vs:
                    mark = {'ok': '●', 'warn': '●', 'error': '●', 'muted': '·'}.get(v.color, '·')
                    origin = '解释' if v.origin == 'interpretation' else '输入'
                    vrows.append('    %s %-18s %-16s %-10s %s' % (
                        mark, v.name, v.family or '（无分支）',
                        v.unit or '—', origin))
            vrows.append('')
        self._set_tab('变量', '\n'.join(vrows) or '（无变量）')

        # 资料（原启动界面"手动校正资料"的下沉视图）：
        # 显示作业**实际会用的**文件，以及它是手工指定还是自动探测来的
        ins = self._well_inputs(w)
        ilines = [
            '原始资料目录: %s' % (w.source_dir or
                                   '（未关联 —— 「数据导入」面板输入源目录）'),
            '',
            '作业实际使用的文件（手工指定优先于自动探测）:',
        ]
        for key in ('las', 'gas', 'config'):
            label = pcfg.WELL_OPTION_LABELS.get(key, key)
            val, src = ins.get(key, ('', ''))
            ilines.append('  %s' % label)
            ilines.append('    文件 : %s' % (val or '（无）'))
            ilines.append('    来源 : %s' % (src or '—'))
            ilines.append('')
        ilines.append('右键井 → 指定主 LAS / 指定气测文件 / 选择甲方出图格式')
        self._set_tab('资料', '\n'.join(ilines))

        self._set_tab('原始', json.dumps(w.to_dict(), ensure_ascii=False, indent=2))

    def _show_dataset(self, ds: pm.Dataset):
        self.prop_title.setText(ds.name)
        self.prop_type.setText('数据集 · %s' % pm.DATASET_TYPES.get(ds.dtype, ('', ''))[0])
        if hasattr(self, 'row_edit_info'):
            self.row_edit_info.setVisible(False)
        lines = [
            '名称    : %s' % ds.name,
            '类型    : %s' % pm.DATASET_TYPES.get(ds.dtype, ('', ''))[0],
            '路径    : %s' % ds.path,
            '大小    : %s' % _human_size(ds.size),
            '变量数  : %d' % len(ds.variables),
        ]
        if ds.n_rows:
            lines.append('行数    : %d' % ds.n_rows)
        if ds.depth_min is not None:
            lines.append('深度    : %.2f - %.2f m' % (ds.depth_min, ds.depth_max or 0))
        lines.append('完整    : %s' % ('是' if ds.complete else '否（存在缺族/缺单位的变量）'))
        self._set_tab('概览', '\n'.join(lines))
        vrows = []
        for gname, vs in pm.group_variables(ds.variables):
            mode = (vs[0].draw_mode if vs else '') or 'linear'
            legend = (vs[0].legend_id if vs else '') or ''
            head = '▣ %s（%d） %s' % (gname, len(vs), mode)
            if legend:
                head += ' → 图例 %s' % legend
            vrows.append(head)
            for v in vs:
                mark = {'ok': '●', 'warn': '●', 'error': '●', 'muted': '·'}.get(v.color, '·')
                origin = '解释' if v.origin == 'interpretation' else '输入'
                vrows.append('  %s %-20s %-14s %-10s %-12s %s' % (
                    mark, v.name, v.family or '（无分支）', v.unit or '（无单位）',
                    v.scale or '', origin))
        self._set_tab('变量', '\n'.join(vrows) or '（无变量）')
        self._set_tab('数据集', '本数据集属性\n\n' + '\n'.join(lines))
        self._set_tab('井信息', '（数据集视图）')
        self._set_tab('资料', '（数据集视图）')
        self._set_tab('原始', json.dumps(ds.to_dict(), ensure_ascii=False, indent=2))

    def _set_tab(self, name: str, text: str):
        t = self._tabs.get(name)
        if not t:
            return
        t.configure(state='normal')
        t.delete('1.0', 'end')
        t.insert('1.0', text or '')
        t.configure(state='disabled')

    # ---------------- 交互 ----------------

    # 【R85】旧的 _on_double_click 已删除（R83 迁移后从未绑定=死代码）；
    # 双击统一由 _on_tree_double 处理（井→交互绘图，数据集→属性）。
    # 其"打开数据集目录"能力由右键「打开产物目录」覆盖，无能力丢失。

    def _menu_open_well(self):
        w = self._selected_well()
        if w:
            self._open_well(w)

    # ---------------- 作业（在项目里做） ----------------

    def _menu_quicklook(self):
        """项目内作业：对选中井跑 QuickLook（快速解释图）。"""
        self._run_job('quicklook')

    def _menu_comprehensive(self):
        """项目内作业：对选中井跑综合解释。"""
        self._run_job('comprehensive')

    # R86/R150：四个专用处理作业（气测 / 核磁 / 电成像 / 声成像）
    def _menu_gas(self):
        self._run_job('gas')

    def _menu_nmr(self):
        self._run_job('nmr')

    def _menu_fmi(self):
        self._run_job('fmi')

    def _menu_ubi(self):
        self._run_job('ubi')

    def _menu_logview(self):
        """【R85】交互绘图直达入口——选中井点按钮/双击/右键，均走这里。

        交互绘图是**独立模块**（logvis），不是解释作业：不跑子进程。
        它既能把任意曲线拖入新作图，也能重开已保存的图继续改界面/图头。
        因此这里**不要求先有产物**——有产物读产物，无产物则读原始 LAS /
        源目录里的二维数据；连目录都没有才给出明确引导。
        """
        w = self._selected_well()
        if not w:
            self._log('请先选中一口井，再点交互绘图')
            return
        win = self._ensure_logview_window(w)
        if win is not None:
            self._log(f'交互绘图已就绪：{w.name}（可将树里「曲线」节点拖入绘图区）')

    def _menu_logview_pick(self):
        """交互绘图（选井）：未选井时给出明确引导，选中即开图。"""
        w = self._selected_well()
        if not w:
            self._log('交互绘图：请先在左侧选一口井（无产物时用原始 LAS/源资料成图）')
            return
        self._menu_logview()

    def _menu_logview_file(self):
        """【R103】交互绘图·指定数据文件：直接选 LAS 成图，不经过解释流程。

        用途：只有原始 LAS、还没登记进项目的井（或临时看一段资料）直接出图。
        窗口挂在工作台下，井名取文件名，源目录取文件所在目录。
        """
        from PyQt5.QtWidgets import QFileDialog
        try:
            from logvis import open_logview
        except Exception as e:
            self._log(f'交互绘图模块不可用：{e}')
            return
        path, _ = QFileDialog.getOpenFileName(
            self.win, '交互绘图：选择 LAS 文件', self.root_dir or '',
            'LAS 曲线 (*.las *.LAS);;所有文件 (*)')
        if not path:
            return
        name = os.path.splitext(os.path.basename(path))[0]
        try:
            win = self._embed_logview(name, source_dir=os.path.dirname(path),
                                      las_file=path)
            self._log(f'交互绘图已在右侧打开：{os.path.basename(path)}（数据源：原始 LAS）')
        except Exception as e:
            import traceback
            self._log(f'交互绘图打开失败：{e}\n{traceback.format_exc(limit=6)}')

    def _menu_logview_list(self):
        """列出本会话已打开的交互绘图窗口。"""
        names = []
        for win in self._prune_logview_windows():
            try:
                if win.isVisible():
                    names.append(getattr(win, 'well_name', '?') or '?')
            except Exception:
                continue
        if not names:
            self._log('交互绘图：当前没有打开的图窗（用「打开交互绘图（当前井）」新建）')
            return
        self._log('交互绘图图窗（%d 个）：%s' % (len(names), '、'.join(names)))

    def _prune_logview_windows(self):
        """【R121】清掉已关闭/已被 Qt 销毁的图窗引用，避免重启/重开时命中僵尸窗口。"""
        alive = []
        for win in list(getattr(self, '_open_logview_windows', []) or []):
            try:
                if win.isVisible():
                    alive.append(win)
            except Exception:
                # RuntimeError: wrapped C/C++ object has been deleted
                continue
        self._open_logview_windows = alive
        return alive

    # ---------------- 【R178】嵌入 logvis（系统主界面内单窗口） ----------------

    def _attach_lv_menus(self, pane):
        """把 logvis 的 5 个菜单挂到系统菜单栏的「绘图」下（只挂一次/一井）。"""
        try:
            if self._lv_menu_root is None:
                self._lv_menu_root = self.win.menuBar().addMenu('绘图(&L)')
                self._lv_menu_root.setStatusTip('交互绘图（logvis）：文件 / 编辑 / 视图 / 道 / 图头')
            self._detach_lv_menus()
            for m in pane.menus():
                self._lv_menu_root.addMenu(m)
                self._lv_menus.append(m)
            self._lv_menu_root.setEnabled(True)
        except Exception as e:
            self._log(f'挂接绘图菜单失败：%s' % e)

    def _detach_lv_menus(self):
        """摘掉挂在系统菜单栏上的 logvis 菜单（不销毁菜单本身）。"""
        for m in list(self._lv_menus):
            try:
                self._lv_menu_root.removeAction(m.menuAction())
            except Exception:
                pass
        self._lv_menus = []
        try:
            if self._lv_menu_root is not None:
                self._lv_menu_root.setEnabled(False)
        except Exception:
            pass

    def _leave_logview(self):
        """收起交互绘图，回到属性页，并把左右宽度比例还原。"""
        try:
            self.right_host.setCurrentIndex(0)
        except Exception:
            pass
        if not getattr(self, '_body_split_dragged', False):
            self._set_body_ratio(3, 2)

    def _embed_logview(self, well_name: str, out_dir: str = '', source_dir: str = '',
                       las_file: str = '', kind: str = 'qlpt'):
        """在右侧栏原地打开／切换交互绘图（不新开窗口）。"""
        from logvis import open_logview
        # 先摘菜单、再销毁旧控件，避免菜单指向已删除对象
        self._detach_lv_menus()
        old = self._lv_pane
        if old is not None:
            try:
                old.setParent(None)
                old.deleteLater()
            except Exception:
                pass
            self._lv_pane = None
        pane = open_logview(self.logview_host, well_name, out_dir=out_dir,
                            source_dir=source_dir, las_file=las_file, kind=kind,
                            embedded=True)
        self.logview_layout.addWidget(pane, 1)
        self._lv_pane = pane
        self._open_logview_windows = [pane]
        self.logview_title.setText('交互绘图（logvis） —— %s' % well_name)
        self.right_host.setCurrentIndex(1)
        # 打开绘图时把左侧项目树的比例调小，给图让出宽度（用户拖过就不再干预）
        if not getattr(self, '_body_split_dragged', False):
            self._set_body_ratio(1, 4)
        self._attach_lv_menus(pane)
        try:
            pane.show()
        except Exception:
            pass
        return pane

    def _lv_data_source(self, name: str, source_dir: str = '') -> str:
        """【R183】绘图用的**源**目录：只认项目里这口井自己的目录。

        `源 = <项目>/<井>/`（`数据加载`的副本在 `<项目>/sources/<井>/`），
        `<程序>/output/...` 是处理结果，不当源用。
        """
        from pathlib import Path
        base = os.path.join(self.root_dir, name)
        copy = os.path.join(self.root_dir, 'sources', name)
        cands = [base, copy]
        for c in cands:
            if os.path.isdir(c):
                try:
                    for pat in ('*_processed.csv', '*info.json', '*_interpretation_layers.csv'):
                        if any(Path(c).glob(pat)):
                            return c
                except Exception:
                    pass
        for c in cands:
            if os.path.isdir(c):
                return c
        return base

    def _ensure_logview_window(self, w: pm.Well):
        """【R91/R178】取该井的交互绘图：已在右侧栏打开且同井 → 前置；否则新建。

        返回嵌入的 LogViewWindow 或 None（打开失败/无资料时已写输出区说明）。
        """
        try:
            cur = self._lv_pane
            if cur is not None and getattr(cur, 'well_name', '') == w.name:
                self.right_host.setCurrentIndex(1)
                return cur
        except Exception:
            pass
        try:
            from logvis import find_output_dir
        except Exception as e:
            self._log(f'交互绘图模块不可用：{e}')
            return None
        opts = pcfg.well_options(self.root_dir, w.name)
        source_dir = w.source_dir or pcfg.resolve_source_dir(self.root_dir, w.name)
        out_dir = find_output_dir(self.root_dir, w.name)
        las_file = opts.get('las', '')
        # 【R190】没显式登记原始 LAS 时，优先把井名成果 LAS 交给 logvis 出图
        if not las_file:
            try:
                from logvis import find_well_las
                las_file = find_well_las(out_dir, w.name)
            except Exception:
                pass
        # 【R182】数据加载进井的资料目录（sources/<井>）里有曲线集时，
        # 让 logvis 直接读它——加载完就在井下出图，不需要另存/另拷。
        source_dir = self._lv_data_source(w.name, source_dir)
        if not out_dir and not las_file and not source_dir:
            self._log('该井既无产物也无原始资料：请先「数据导入」面板输入源目录')
            return None
        if not out_dir:
            # 【R181】井目录就是井数据的家：没有产物也占位，之后所有输出都落这里
            try:
                from logvis import ensure_well_out_dir
                out_dir = ensure_well_out_dir(self.root_dir, w.name)
            except Exception:
                out_dir = ''
        try:
            win = self._embed_logview(w.name, out_dir=out_dir, source_dir=source_dir,
                                      las_file=las_file)
            src = '解释产物' if out_dir else ('原始 LAS' if las_file else '源资料(二维)')
            self._log(f'交互绘图已在右侧打开：{w.name}（数据源：{src}）')
            return win
        except Exception as e:
            import traceback
            self._log(f'交互绘图打开失败：{e}\n{traceback.format_exc(limit=6)}')
            return None

    def _run_job(self, job_type: str):
        if self._job_running:
            self._log('已有作业在运行，请等待完成或先取消')
            return
        w = self._selected_well()
        if not w:
            self._log('请先选择一口井')
            return
        label = pjob.JOB_TYPES.get(job_type, (job_type, ''))[0]
        # 井级资料指定（手工指定优先于自动探测）
        opts = pcfg.well_options(self.root_dir, w.name)
        # 【R110】选中哪个数据源就解释哪个：树里点中数据集节点即以其 LAS/DLIS
        #   为输入，产物归集到 output/<井>/<数据集>/，多份数据各留一套成果；
        #   没选数据集（选中井节点）时沿用井级默认 LAS，与旧行为一致。
        ds = self._selected_dataset()
        ds_las, ds_name = '', ''
        if ds is not None and ds.dtype == 'source' and os.path.isfile(ds.path):
            if os.path.splitext(ds.path)[1].lower() in ('.las', '.las2', '.dlis'):
                ds_las, ds_name = os.path.abspath(ds.path), ds.name
        # 选中"某数据集的成果"节点时，按它所在的 output/<井>/<数据集>/ 目录
        # 反查同名数据源的 LAS —— 换个数据集重跑也只需要点一下。
        if ds is not None and not ds_las and w.path:
            try:
                _rel = os.path.relpath(os.path.dirname(os.path.abspath(ds.path)),
                                       os.path.abspath(w.path))
                _seg = _rel.split(os.sep)[0] if _rel not in ('.', '..') else ''
                if _seg and not _seg.startswith('..'):
                    for _it in (w.registered_files or []):
                        if str(_it.get('role') or '') != 'las':
                            continue
                        if str(_it.get('dataset') or '') == _seg and os.path.isfile(str(_it.get('path') or '')):
                            ds_las = os.path.abspath(str(_it['path']))
                            ds_name = _seg
                            break
            except Exception:
                pass
        # 【R98】没有源目录**不是错误**：解释照常进行。
        # 兜底顺序 = 已登记文件所在目录 → 本井产物目录 → 空（只用已加载数据）。
        src_dir = w.source_dir
        if not w.has_source:
            src_dir = (pm._source_dir_from_files(w.registered_files)
                       or (w.path if w.path and os.path.isdir(w.path) else ''))
            self._log('提示：井 %s 未关联原始资料目录，本次按「%s」继续解释'
                      % (w.name, src_dir or '已加载数据（无扫描目录）'))
        if ds_name:
            self._log('数据源：%s「%s」→ %s' % (w.name, ds_name, os.path.basename(ds_las)))
        else:
            _n_las = sum(1 for it in (w.registered_files or [])
                         if str(it.get('role') or '') == 'las')
            if _n_las > 1:
                self._log('提示：井 %s 有 %d 个测井数据集，本次使用默认数据集「%s」'
                          '（想按另一份解释，请在树里先点中那个数据集）'
                          % (w.name, _n_las, os.path.basename(str(opts.get('las') or ''))
                             or '未指定'))
        runner = pjob.JobRunner(on_log=self._on_job_log, on_done=self._on_job_done)
        self._job_runner = runner
        self._job_running = True
        # 【R102】录井图唯一源：优先项目里登记的那一份（files 里 role=masterlog），
        # 其次井级手工覆盖项，最后交给 logInt 按目录名兜底扫。
        ml_file = ''
        for _it in (w.registered_files or []):
            if str(_it.get('role') or '') == 'masterlog' and os.path.isfile(str(_it.get('path') or '')):
                ml_file = os.path.abspath(str(_it.get('path')))
                break
        if not ml_file:
            _ml_opt = str(opts.get('masterlog', '') or '')
            if _ml_opt and os.path.isfile(_ml_opt):
                ml_file = os.path.abspath(_ml_opt)
        if job_type == 'quicklook' and ml_file:
            self._log('录井图（唯一源）：%s' % os.path.basename(ml_file))
        ok = runner.start(job_type, src_dir, self.root_dir,
                          las_file=(ds_las or opts.get('las', '')),
                          gas_file=opts.get('gas', ''),
                          config_file=opts.get('config', ''),
                          well_name=w.name,
                          nmr_file=opts.get('nmr', ''),
                          fmi_file=opts.get('fmi', ''),
                          masterlog_file=ml_file,
                          dataset_name=ds_name)
        if not ok:
            self._job_running = False
            return
        self._log('── %s：%s ──' % (label, w.name))

    # ---------------- 井级资料指定（统一在界面内输入行完成，无文件对话框） ----------------

    def _menu_clear_inputs(self):
        """清除井级资料指定（回到自动探测）。"""
        w = self._selected_well()
        if not w:
            self._log('请先选择一口井')
            return
        if pcfg.clear_well_options(self.root_dir, w.name):
            self._log('已清除 %s 的资料指定（回到自动探测）' % w.name)
            self.refresh()
        else:
            self._log('清除失败：无法写入项目配置 %s' % pcfg.config_path(self.root_dir))

    def _well_inputs(self, w):
        """返回该井作业实际会用的文件（手工指定 > 自动探测）。

        格式：``{'las': (值, 来源), 'gas': (值, 来源), 'config': (值, 来源)}``
        """
        opts = pcfg.well_options(self.root_dir, w.name)
        out = {}

        las = opts.get('las', '')
        src = '手工指定' if las else ''
        if not las and w.source_dir:
            las = pjob.find_main_las(w.source_dir)
            src = '自动探测' if las else ''
        out['las'] = (las, src)

        gas = opts.get('gas', '')
        out['gas'] = (gas, '手工指定' if gas else '未指定')

        cfg = opts.get('config', '')
        src = '手工指定' if cfg else ''
        if not cfg and w.source_dir:
            cfg = pjob.find_client_format(w.source_dir)
            src = '自动探测' if cfg else ''
        out['config'] = (cfg, src)
        return out

    def _menu_edit_info(self):
        """【R97】右键「编辑井信息」：直接改 ``<井名>info.json``。

        这份文件是井信息页与图头的共同来源（logvis 图头编辑也写它），
        因此在这里改完，项目树、图头、交互绘图三处同时生效。
        """
        w = self._selected_well()
        if w is None:
            self._log('请先选择一口井')
            return
        p = os.path.join(w.path, '%sinfo.json' % w.name) if w.path else ''
        template = ''
        candidates = [p,
                      os.path.join(w.source_dir or '', '%sinfo.json' % w.name)
                      if w.source_dir else '']
        for c in candidates:
            if c and os.path.isfile(c):
                template = c
                break
        dlg = _EditInfoDialog(self.win, p, w.name, template if template != p else '')
        if dlg.exec_() == QDialog.Accepted:
            self._log('井信息已保存：%s' % p)
            self.refresh()
            self._select_well(w.name)
        else:
            self._log('已取消井信息编辑')

    def _menu_open_source(self):
        w = self._selected_well()
        if not w:
            self._log('请先选择一口井')
            return
        if not w.has_source:
            # 【R98】没有源目录不算错误：退而打开本井产物目录
            d = w.path if w.path and os.path.isdir(w.path) else ''
            if d:
                try:
                    os.startfile(d)  # noqa: S606
                    self._log('井 %s 未关联源目录，已打开产物目录：%s' % (w.name, d))
                except Exception as e:
                    self._log('打开目录失败：%s' % e)
            else:
                self._log('井 %s 既无源目录也无产物目录；右键「编辑井信息」可补登记' % w.name)
            return
        try:
            os.startfile(w.source_dir)  # noqa: S606
            self._log('已打开源目录：%s' % w.source_dir)
        except Exception as e:
            self._log('打开源目录失败：%s' % e)

    def _run_batch(self, job_type: str):
        """项目级批量作业：对所有"待解释"且已关联源的井依次执行。

        批量是**项目语境**才有的能力 —— 单井流程里没有"一批井"的概念。
        """
        if self._job_running:
            self._log('已有作业在运行，请等待完成')
            return
        targets = [w for w in self.project.wells
                   if w.status in ('pending', 'empty') and not w.datasets]
        if not targets:
            self._log('没有可执行的井：批量作业针对尚无解释产物的井')
            return
        label = pjob.JOB_TYPES.get(job_type, (job_type, ''))[0]
        if not self._ask_yes_no('批量%s' % label,
                                '将对 %d 口井依次执行%s：\n%s\n\n单井可能耗时数分钟，是否继续？'
                                % (len(targets), label,
                                   '\n'.join('  · %s' % w.name for w in targets))):
            return
        self._batch_queue = [(job_type, w) for w in targets]
        self._batch_job = job_type
        self._log('批量%s：%d 口井' % (label, len(targets)))
        self._start_next_batch()

    def _start_next_batch(self):
        if not getattr(self, '_batch_queue', None):
            self._log('批量作业全部结束')
            self._batch_queue = []
            return
        job_type, w = self._batch_queue.pop(0)
        opts = pcfg.well_options(self.root_dir, w.name)
        # 【R98】源目录缺失不阻断批量：与单井同样的兜底顺序
        src_dir = w.source_dir
        if not w.has_source:
            src_dir = (pm._source_dir_from_files(w.registered_files)
                       or (w.path if w.path and os.path.isdir(w.path) else ''))
            self._log('提示：井 %s 未关联原始资料目录，本次按「%s」继续解释'
                      % (w.name, src_dir or '已加载数据（无扫描目录）'))
        runner = pjob.JobRunner(on_log=self._on_job_log, on_done=self._on_job_done)
        self._job_runner = runner
        self._job_running = True
        if not runner.start(job_type, src_dir, self.root_dir,
                            las_file=opts.get('las', ''),
                            gas_file=opts.get('gas', ''),
                            config_file=opts.get('config', ''),
                            well_name=w.name,
                            nmr_file=opts.get('nmr', ''),
                            fmi_file=opts.get('fmi', '')):
            self._job_running = False
            self._start_next_batch()

    def _ask_yes_no(self, title: str, message: str) -> bool:
        return _qg.yes_no(title, message, self.win)

    def _open_well(self, w: pm.Well):
        if self.on_open_well:
            try:
                self.on_open_well(w)
                self._log('已触发井解释流程：%s' % w.name)
            except Exception as e:
                self._log('触发解释失败: %s' % e)
        else:
            src = w.source_dir or w.path
            self._log('井目录：%s（右键可执行快速解释图 / 综合解释）' % src)

    def _menu_open_dir(self):
        w = self._selected_well()
        d = w.path if w else self.root_dir
        try:
            os.startfile(d)  # noqa: S606
            self._log('已打开目录：%s' % d)
        except Exception as e:
            self._log('打开目录失败：%s' % e)

    def _menu_copy_path(self):
        w = self._selected_well()
        p = w.path if w else self.root_dir
        QApplication.clipboard().setText(p)
        self._log('已复制路径：%s' % p)

    def _menu_conditional(self):
        """条件选择（Techlog Conditional selection）。

        【R87】改为右侧「功能」页内完成（按族 / 分支 / 单位 / 类型筛选），
        不再弹出对话框 —— 主界面是唯一界面。
        """
        self._show_func_conditional()

    # 项目成员管理（添加井/批量添加井）已功能页化：_show_func_batch_add（R88）

    def _ask_text(self, title: str, prompt: str, default: str = '') -> str | None:
        """单行输入对话框。取消返回 None。"""
        return _qg.text_input(title, prompt, default, self.win)

    def _menu_rename_well(self):
        """重命名项目内的井。

        【R184】井名 = 项目内标识。改名时连三处一起动，保证「源在井目录、
        结果在 output」两边都对得上：
          1. 源目录  `<项目>/<旧井>/`  → `<项目>/<新井>/`
          2. 结果目录 `<程序>/output/<旧>/` → `<程序>/output/<新>/`
             （旧目录可能挂着原始井名，如 `output/3-SPS-109`）
          3. 目录里的元数据（info.json / logvis.json）井名与默认图名
        """
        w = self._selected_well()
        if not w:
            self._log('请先选择一口井')
            return
        new = self._ask_text('重命名井', '新的井名：\n（= 项目内标识，也是源目录与结果目录名）',
                             w.name)
        if not new or new == w.name:
            return
        reg = pcfg.registered_wells(self.root_dir)
        if new in reg:
            _qg.warn('重命名井', '项目里已存在井「%s」。' % new, self.win)
            return
        old_dir = os.path.join(self.root_dir, w.name)
        new_dir = os.path.join(self.root_dir, new)
        if os.path.exists(new_dir):
            _qg.warn('重命名井',
                                   '目标井目录已存在：\n%s\n\n请先清理或改名。' % new_dir,
                                   self.win)
            return
        # 0) 先定位现有结果目录（可能挂着原始井名），改名后再搬
        res_old = ''
        try:
            from logvis import find_output_dir
            res_old = find_output_dir(self.root_dir, w.name)
        except Exception:
            res_old = ''
        res_old = res_old or pcfg.well_output_dir(self.root_dir, w.name)
        res_old_base = os.path.basename(res_old) if res_old else ''
        res_new = pcfg.well_output_dir(self.root_dir, new)
        # 1) 迁移源目录
        moved = False
        if os.path.isdir(old_dir):
            try:
                os.replace(old_dir, new_dir)
                moved = True
            except Exception as e:
                self._log('井目录改名失败：%s' % e)
        # 1b) 迁移结果目录
        res_moved = False
        if res_old and os.path.isdir(res_old) and \
                os.path.abspath(res_old) != os.path.abspath(res_new):
            if os.path.exists(res_new):
                self._log('结果目录已存在，未搬移：%s' % res_new)
            else:
                try:
                    os.makedirs(os.path.dirname(res_new), exist_ok=True)
                    os.replace(res_old, res_new)
                    res_moved = True
                except Exception as e:
                    self._log('结果目录改名失败：%s' % e)
        # 2) 迁移项目登记（保留资料指定；没登记过的顺手登记，源=井目录）
        entry = dict(reg.get(w.name) or {})
        src = str(entry.get('source_dir') or w.source_dir or '')
        if not src and moved:
            src = new_dir
        if w.name in reg:
            pcfg.remove_well_from_project(self.root_dir, w.name)
        if src:
            extra = {k: v for k, v in entry.items() if k in pcfg.WELL_OPTIONS}
            pcfg.add_well_to_project(self.root_dir, new, src, extra=extra)
        self._log('井已重命名：%s → %s%s%s' % (
            w.name, new,
            '（井目录已改名）' if moved else '',
            '（结果目录已改名）' if res_moved else ''))
        # 3) 元数据同步：井目录与结果目录各来一遍
        self._sync_renamed_outputs(new_dir if moved else old_dir, w.name, new)
        if res_moved and res_old_base:
            self._sync_renamed_outputs(res_new, res_old_base, new, extra_old=w.name)
        self.refresh()
        self._select_well(new)

    def _sync_renamed_outputs(self, out_dir: str, old: str, new: str,
                              extra_old: str = ''):
        """【R180】井改名后同步产物：文件改名 + 文件内井名/默认图名替换。

        只动 `<旧井名>info.json`、`<旧井名>logvis.json` 这类以井名开头的
        成果文件；曲线数据（*_processed.csv 等）按通配读取，不改名。
        """
        if not out_dir or not os.path.isdir(out_dir):
            return
        import json as _json
        try:
            names = os.listdir(out_dir)
        except Exception:
            return
        for fn in names:
            low = fn.lower()
            if not low.startswith(old.lower()):
                continue
            if not (low.endswith('info.json') or low.endswith('logvis.json')):
                continue
            src = os.path.join(out_dir, fn)
            dst = os.path.join(out_dir, new + fn[len(old):])
            try:
                if os.path.abspath(src) != os.path.abspath(dst) and not os.path.exists(dst):
                    os.replace(src, dst)
            except Exception as e:
                self._log('成果文件改名失败（%s）：%s' % (fn, e))
                dst = src
            # 文件内容：井名字段 + 含旧井名的默认图名
            try:
                with open(dst, 'r', encoding='utf-8') as f:
                    obj = _json.load(f)
            except Exception:
                continue

            def _fix(o):
                if isinstance(o, dict):
                    for k, v in list(o.items()):
                        kl = str(k).lower()
                        if kl in ('well_name', 'well', '井名') and isinstance(v, str) \
                                and (not v.strip() or old.lower() in v.lower()
                                     or (extra_old and extra_old.lower() in v.lower())):
                            o[k] = new
                        elif kl in ('ql_title', 'cmpt_title', 'title') and isinstance(v, str):
                            t = v
                            if old.lower() in t.lower():
                                t = t.replace(old, new)
                            if extra_old and extra_old.lower() in t.lower():
                                t = t.replace(extra_old, new)
                            o[k] = t
                        else:
                            _fix(v)
                elif isinstance(o, list):
                    for it in o:
                        _fix(it)

            _fix(obj)
            try:
                with open(dst, 'w', encoding='utf-8') as f:
                    _json.dump(obj, f, ensure_ascii=False, indent=2)
            except Exception as e:
                self._log('成果文件内容同步失败（%s）：%s' % (os.path.basename(dst), e))

    def _ask_yes_no_cancel(self, title: str, message: str) -> str:
        """三态确认框。返回 'yes' / 'no' / 'cancel'。"""
        return _qg.yes_no_cancel(title, message, self.win)

    def _menu_remove_well(self):
        """把井从项目移除。

        语义要分清：**移除登记** ≠ **删除产物**。
        - 无产物的井（纯登记成员）→ 移除后真正从项目树消失；
        - 有产物的井 → 产物目录还在，它就仍会被扫到。此时询问是否一并
          删除产物目录（不可恢复），默认保留并明确告知用户。
        """
        w = self._selected_well()
        if not w:
            self._log('请先选择一口井')
            return
        reg = pcfg.registered_wells(self.root_dir)
        if w.name not in reg:
            self._log('井 %s 不在项目登记名单里（来自产物目录扫描）—— '
                      '如需移出项目，请连同其产物目录一起删除' % w.name)
            return
        # 产物目录存在且非空即视为"有产物"（不依赖是否识别出规则内的数据集 ——
        # 目录里可能有尚未归类的文件，删不删必须问用户）
        has_products = False
        try:
            has_products = os.path.isdir(w.path) and bool(os.listdir(w.path))
        except OSError:
            has_products = False
        if has_products:
            ans = self._ask_yes_no_cancel(
                '从项目移除',
                '井「%s」在项目里已有产物：\n%s\n\n'
                '【是】删除产物目录并把井移出项目（不可恢复）\n'
                '【否】保留一切，什么都不做\n\n'
                '（只解除登记而保留产物会让这口井变成"有产物、缺原始资料"的孤儿，'
                '因此不做这种半吊子操作）' % (w.name, w.path))
            if ans == 'cancel':
                return
            if ans == 'no':
                self._log('已取消：井 %s 保持不变（产物与原始资料绑定都保留）' % w.name)
                return
            import shutil
            try:
                shutil.rmtree(w.path)
            except Exception as e:
                self._log('删除产物目录失败：%s' % e)
                return
            pcfg.remove_well_from_project(self.root_dir, w.name)
            self._log('已把井 %s 移出项目（产物目录已删除）' % w.name)
            self.refresh()
            return
        if not self._ask_yes_no('从项目移除',
                                '把井「%s」移出项目？\n\n'
                                '该井尚无产物，只解除项目登记。' % w.name):
            return
        if pcfg.remove_well_from_project(self.root_dir, w.name):
            self._log('已把井 %s 移出项目' % w.name)
            self.refresh()
        else:
            self._log('移除失败：井 %s' % w.name)

    def _select_well(self, name: str):
        """按井名选中树中对应节点（并刷新属性面板）。"""
        for iid, w in self._wells_by_iid.items():
            if w.name == name:
                self.tree.selection_set(iid)
                self.tree.focus(iid)
                self.tree.see(iid)
                self._on_select()
                QApplication.processEvents()
                return True
        return False

    def _popup_menu(self, evt):
        sel = self.tree.identify_row(evt.y)
        if sel:
            self.tree.selection_set(sel)
        # 项目根节点 → 项目成员管理菜单；井 / 数据集 → 井级操作菜单
        menu = self.menu_project if sel and sel == getattr(self, '_root_iid', '') \
            else self.menu
        menu.exec_(QCursor.pos())

    def _selected_well(self):
        sel = self.tree.selection()
        if not sel:
            return None
        iid = sel[0]
        if iid in self._wells_by_iid:
            return self._wells_by_iid[iid]
        return self._well_of(iid)

    def _selected_dataset(self):
        """【R110】当前树选中的数据集（选中的是井节点/分组节点时返回 None）。

        有了它，"选中数据源 → 点快速解释/综合解释"就能直接用这份数据跑作业，
        不必先指定 LAS、也不用再点"对选中井执行"。
        """
        try:
            sel = self.tree.selection()
        except Exception:
            return None
        for iid in sel:
            ds = self._ds_by_iid.get(iid)
            if ds is not None:
                return ds
        return None

    def _well_of(self, iid: str):
        cur = iid
        while cur:
            if cur in self._wells_by_iid:
                return self._wells_by_iid[cur]
            cur = self.tree.parent(cur)
        return None

    def _apply_root(self, path: str):
        """【R87】界面内切换项目根（不弹目录对话框）；【R89】记录最近项目。"""
        d = str(path or '').strip().strip('"').strip("'")
        if not d or not os.path.isdir(d):
            self._log('项目根不存在：%s' % d)
            return
        self.root_dir = os.path.abspath(d)
        self.refresh()
        self._update_title()
        self._recent_record(self.root_dir)
        self._log('项目根已切换：%s' % self.root_dir)
        self._show_func_root()

    def _show_func_root(self):
        """【R89】项目根设置并入项目管理功能页（新建/打开/保存/最近项目）。"""
        self._show_func_project('open')

    def _pick_root(self):
        """【R87】「打开项目根」入口改为功能页输入，不再弹目录框。"""
        self._show_func_project('open')

    def _log(self, msg: str):
        """写输出区。与上一条相同则不重复写（避免连续刷新刷屏）。"""
        try:
            cur = self.out_txt.get().rstrip('\n')
            last = cur.rsplit('\n', 1)[-1].strip() if cur else ''
            if last == msg:
                return
            self.out_txt.configure(state='normal')
            self.out_txt.insert('end', msg + '\n')
            self.out_txt.see('end')
            self.out_txt.configure(state='disabled')
        except Exception:
            pass

    def _shutdown_all(self):
        """【R121】退出程序时把所有外部调用/窗口一并收干净。

        收尾顺序：
          1. 终止解释作业子进程树（含它派生的进程），并等作业线程退出；
          2. 关闭所有交互绘图图窗（释放 matplotlib 画布，而不是只隐藏）；
          3. 关闭残余 matplotlib 图。
        重复调用安全（closeEvent 与菜单退出都会走这里）。
        """
        if self._shutting_down:
            return
        self._shutting_down = True
        # 【R185】记住左右分栏宽度，下次启动照旧
        try:
            from PyQt5.QtCore import QSettings
            sp = getattr(self, '_body_splitter', None)
            if sp is not None:
                QSettings('logInt', 'project_browser').setValue(
                    'body_split', '%d,%d' % tuple(sp.sizes()))
        except Exception:
            pass
        runner = getattr(self, '_job_runner', None)
        if runner is not None:
            try:
                runner.shutdown(timeout=3.0)
            except Exception:
                pass
            self._job_runner = None
        for win in list(getattr(self, '_open_logview_windows', []) or []):
            try:
                win.close()
            except Exception:
                pass
            try:
                win.deleteLater()
            except Exception:
                pass
        try:
            self._open_logview_windows.clear()
        except Exception:
            pass
        try:
            import matplotlib.pyplot as plt
            plt.close('all')
        except Exception:
            pass

    def _on_window_close(self, event):
        """QMainWindow.closeEvent：先收尾再放行关闭。"""
        try:
            self._shutdown_all()
        finally:
            try:
                event.accept()
            except Exception:
                pass
            # 即使还有被隐藏的 Qt 顶层窗口，也明确结束事件循环，保证进程退出。
            try:
                from PyQt5.QtWidgets import QApplication
                _app = QApplication.instance()
                if _app is not None:
                    QTimer.singleShot(0, _app.quit)
            except Exception:
                pass

    def _close(self):
        self._shutdown_all()
        try:
            self.win.close()
        except Exception:
            pass

    def show(self):
        self.win.show()

    def run(self):
        self.win.show()
        # 【R92】冒烟测试钩子：LOGINT_UI_AUTOCLOSE=<毫秒> 时自动关闭，默认不启用
        _ms = os.environ.get('LOGINT_UI_AUTOCLOSE', '')
        if _ms:
            try:
                QTimer.singleShot(int(_ms), self.win.close)
            except Exception:
                pass
        return _qg.exec_app()


def _human_size(n: int) -> str:
    if not n:
        return '-'
    for unit in ('B', 'KB', 'MB', 'GB'):
        if n < 1024:
            return '%.1f %s' % (n, unit)
        n /= 1024.0
    return '%.1f TB' % n


def default_root() -> str:
    """默认项目根 = 仓库下的 output/（logInt 的产物落盘位置）。"""
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        'output')


def _lv_templates_safe() -> list[str]:
    """模板库清单（logvis 不可用时返回空，不阻断界面）。"""
    try:
        from logvis import list_logvis_templates
        return list_logvis_templates()
    except Exception:
        return []


def find_lv_out_dir(project_root: str, well_name: str) -> str:
    """井的处理结果目录（logvis 不可用时回退 `<程序>/output/<井名>`）。"""
    try:
        from logvis import find_output_dir
        d = find_output_dir(project_root, well_name)
        if d:
            return d
    except Exception:
        pass
    return pcfg.well_output_dir(project_root, well_name)


def launch(root: str = '', source_root: str = '', on_open_well=None,
           prelude=None) -> int:
    """启动项目工作台（主界面）。

    root 为空时：优先使用默认项目根（仓库 ``output/``），不存在才弹窗选择。
    【R92】``prelude``：界面创建前（import 阶段）被捕获的输出行，交给输出区
    回放 —— 程序信息只出现在界面 Output，控制台保持安静。
    """
    if not root:
        _d = default_root()
        if os.path.isdir(_d):
            root = _d
        else:
            root = _qg.select_dir(title='选择项目根目录（每子目录 = 一口井）',
                                  initialdir=os.path.dirname(_d) or '.')
    if not root:
        return 1
    browser = ProjectBrowser(root, source_root, on_open_well)
    for _ln in (prelude or []):
        for _s in str(_ln).splitlines():
            _s = _s.strip()
            if _s:
                browser._log(_s)
    try:
        browser.run()
    finally:
        # 【R121】不论事件循环因何返回，都把图窗/作业子进程收干净再交还 stdout
        try:
            browser._shutdown_all()
        except Exception:
            pass
        try:
            browser.win.deleteLater()
        except Exception:
            pass
        # 【R90】GUI 退出后把 stdout/stderr 还给控制台，异常信息仍可见
        browser.restore_streams()
    return 0


def _cli():
    ap = argparse.ArgumentParser(description='项目浏览器')
    ap.add_argument('--root', default='', help='项目根目录')
    ap.add_argument('--source-root', default='', help='原始资料根目录（可选）')
    ap.add_argument('--source-roots', default='',
                    help='候选原始资料根目录，多个用 ; 分隔（可选）')
    args = ap.parse_args()
    if args.source_roots:
        for r in args.source_roots.split(';'):
            r = r.strip()
            if r:
                pcfg.add_source_root(args.root or default_root(), r)
    return launch(args.root, args.source_root)


if __name__ == '__main__':
    sys.exit(_cli())
