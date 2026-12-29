# =============================================================================
# 测井综合图可视化模块 - 完整修复版
# 修复问题：
# 1. 道名位置不对
# 2. 图头区左右边框超出问题
# 3. 图头区底框作为第一条刻度线
# 4. 添加PE曲线刻度
# =============================================================================

# 【R84】必须最先预导入 PyMuPDF：pymupdf 新版 import 时会加载 onnxruntime C
# 扩展，若晚于本文件下方的 Qt/matplotlib 导入会 access violation（详见
# logsys/fitz_safe.py）。放在所有第三方 import 之前，一次锁定加载时机。
from logsys.fitz_safe import preload as _fitz_preload  # noqa: E402
_fitz_preload()

import os
import re
import sys
import json
import colorsys
import logging
import math
import pandas as pd
import numpy as np
import matplotlib.pyplot as plt
from matplotlib.gridspec import GridSpec as MplGridSpec
from matplotlib.offsetbox import OffsetImage, AnnotationBbox
from matplotlib.path import Path as MplPath
from matplotlib.patches import PathPatch
from pathlib import Path
import datetime
import shutil
import tempfile

# 【R81 合并交互绘图 / R83 切换 PyQt5】交互画布/窗口所需 import
from dataclasses import dataclass, field, asdict
import matplotlib                      # canvas 用 matplotlib.lines.Line2D 画道头色标
try:                                    # matplotlib 3.10+ 推荐 qtagg（同时支持 PyQt5/PyQt6）
    from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
except Exception:                       # 老版本仍提供 qt5agg
    from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PyQt5.QtCore import Qt, QMimeData, QTimer
from PyQt5.QtGui import QDrag, QFont, QKeySequence, QColor
from PyQt5.QtWidgets import QAction
from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QFrame, QSplitter,
    QTreeWidget, QTreeWidgetItem, QTabWidget, QComboBox, QLineEdit,
    QPushButton, QLabel, QScrollArea, QScrollBar, QVBoxLayout, QHBoxLayout,
    QAbstractItemView, QSizePolicy,
    QDialog, QDialogButtonBox, QFormLayout, QColorDialog, QFileDialog,
    QInputDialog,
    QMenu, QTableWidget, QTableWidgetItem, QSpinBox, QDoubleSpinBox, QCheckBox,
    QHeaderView,
)
from logsys import qtgui as _qg
from logsys import project_model as pm
from logsys import variable_catalog as vc

# 【2026-10-20 RASHIDPUR_13】解除 Pillow 防炸图像素上限（默认 1.79 亿）。
# 本模块只打开**本地自生成**的 PNG（深井 quick look 长图可超 4 亿像素，
# 如 RP-13 井深 4425m 正图 465,847,200 像素），不存在不可信来源；
# 超限时 DecompressionBombError 会使 LEGEND 拼接/整图拼接/PDF 生成
# 全部失败，兜底只剩一张正图 PNG（无 PDF 交付）。
try:
    from PIL import Image as _PIL_guard
    _PIL_guard.MAX_IMAGE_PIXELS = None
except Exception:
    pass

# =============================================================================
# 【2026-10-10 quick look】出图格式注册表
# logvis 保留 4 种出图格式，供 logInt 数据选择界面选定：
#   composite  - 综合图（标准 Composite Log Plot）
#   crossplot  - 交汇图（岩性/流体/储层交会图, visualize_fluid）
#   quicklook  - 快速解释图（Quick Look, 参照 BET-1 masterlog 版式）
#   config     - 格式文件（甲方 quicklook_config.json 定义的格式）
# 未选择时按 quicklook 默认格式与默认图标出图。
# =============================================================================
PLOT_FORMATS = {
    'composite': '综合图（Composite Log）',
    'crossplot': '交汇图（Crossplot）',
    'quicklook': '快速解释图（Quick Look，默认格式+默认图标）',
    'config': '格式文件（Config File，甲方格式）',
}

# ============================================================================
# 图版模板加载器（2026-10-10 图版化）
#   templates/qlpt.json —— 快速解释图版（承接原 quicklook_config.json）
#   templates/cmpt.json —— 综合图图版
#   templates/cppt.json —— 交汇图图版
# 作图时直接调用图版：load_plot_template('qlpt'/'cmpt'/'cppt')。
# 图版中未配置的键，代码使用内置默认值（向后兼容）；
# 用户只需改 templates/<key>.json 即可调整版式，无需改代码。
# ============================================================================
TEMPLATES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'templates')
_TEMPLATE_CACHE = {}          # key -> {'mtime': float, 'tpl': dict|None}
_TEMPLATE_CACHE_MTIME = {}    # key -> 文件修改时间（GUI 常驻时改 json 可自动重载）


def _curve_is_dead(data, col, tol_span=0.002):
    """【R107】曲线是否"死曲线"：几乎没数据，或全程一条直线。

    logInt 侧 drop_invalid_curves() 已在解释前剔除并留痕
    （data.attrs['dropped_curves']），这里再兜一次，保证单独打开 LAS
    绘图时也不会画出 SP 这种恒定曲线。
    """
    try:
        _dr = (getattr(data, 'attrs', {}) or {}).get('dropped_curves') or {}
        if col in _dr:
            return True
        v = pd.to_numeric(data[col], errors='coerce')
        if getattr(v, 'dtype', None) == bool or str(v.dtype) == 'boolean':
            v = v.astype(float)
        n = int(v.notna().sum())
        if n == 0 or n < max(10, int(0.05 * len(v))):
            return True
        p5 = float(v.quantile(0.05))
        p95 = float(v.quantile(0.95))
        # 与 logInt 同一把尺：跨度 <5% 物理量程即死曲线（SP 本井 5mV/220mV）
        _scale = {'SP': 220.0, 'GR': 150.0, 'KTH': 150.0, 'DEN': 1.0,
                  'RHOB': 1.0, 'CNL': 0.5, 'DT': 150.0, 'PE': 10.0,
                  'CAL': 20.0, 'RT': 3.0, 'SW': 100.0, 'POR': 50.0}.get(
                      str(col).upper(), 1.0)
        if not np.isfinite(p5) or not np.isfinite(p95):
            return True
        return (p95 - p5) < max(0.05 * _scale, 1e-9)
    except Exception:
        return False


def load_plot_template(key, use_cache=True):
    """加载 templates/<key>.json 图版定义。

    key: 'qlpt'（快速解释图）/ 'cmpt'（综合图）/ 'cppt'（交汇图）。
    文件不存在或 JSON 解析失败时返回 None（代码用内置默认值）。
    GUI 常驻进程内：每次调用先比对文件 mtime，图版文件改动后自动重载。
    """
    if use_cache:
        try:
            p = os.path.join(TEMPLATES_DIR, f'{key}.json')
            _mtime = os.path.getmtime(p) if os.path.exists(p) else -1
            if key in _TEMPLATE_CACHE and _TEMPLATE_CACHE_MTIME.get(key) == _mtime:
                return _TEMPLATE_CACHE[key]
        except Exception:
            pass
    tpl = None
    try:
        p = os.path.join(TEMPLATES_DIR, f'{key}.json')
        if os.path.exists(p):
            with open(p, encoding='utf-8') as f:
                tpl = json.load(f)
    except Exception as _e:
        logger.warning('加载图版 %s 失败: %s', key, _e)
        tpl = None
    if use_cache:
        try:
            _TEMPLATE_CACHE_MTIME[key] = os.path.getmtime(
                os.path.join(TEMPLATES_DIR, f'{key}.json')) if os.path.exists(
                os.path.join(TEMPLATES_DIR, f'{key}.json')) else -1
        except Exception:
            _TEMPLATE_CACHE_MTIME[key] = -1
        _TEMPLATE_CACHE[key] = tpl
    return tpl


# 深度刻度配置（模板 depth_scale 覆盖；None 时用代码内置 米制100/10、英制100/20）
_TPL_DEPTH_SCALE = None
# 比例尺配置（模板 figure.curve_scale / curve_scale_den 覆盖；None 时用内置默认）
_TPL_CURVE_SCALE = None
# <井名>info.json 展平缓存（visualize_composite_log 入口刷新）。
# 【2026-10-14 用户定案】深度比例尺进 json：深度单位英尺=1:240、公制=1:200，
# json 非空值优先于图版（curve_scale_ft / curve_scale_m，人工修改后出图直接调用）
_WELLINFO_FLAT = {}


def _tpl_curve_scale_den(du):
    """比例尺分母取值链：
    <井名>info.json 深度比例尺（curve_scale_ft/curve_scale_m）>
    图版 figure.curve_scale / curve_scale_den >
    内置默认（用户2026-10-14定案：英制 240 → 1:240，公制 200 → 1:200）。"""
    # 1) 井信息 json 优先（人工可修改）
    _jv = str(_WELLINFO_FLAT.get('curve_scale_ft' if du == 'ft' else 'curve_scale_m') or '').strip()
    if _jv:
        try:
            return int(_jv.split(':')[1]) if ':' in _jv else int(float(_jv))
        except Exception:
            pass
    # 2) 图版
    _cfg = _TPL_CURVE_SCALE or {}
    if isinstance(_cfg, dict):
        _den = _cfg.get(du)
        if isinstance(_den, (int, float)):
            return int(_den)
        if isinstance(_den, str) and ':' in _den:
            try:
                return int(_den.split(':')[1])
            except Exception:
                pass
    # 3) 内置默认
    return 240 if du == 'ft' else 200


def _tpl_depth_steps(du):
    """深度刻度步长（用户2026-10-15定案：曲线区横线三档——
    公制 100/10/1（每1m一条浅色细线）、英制 100/10/2（每2ft一条浅色
    细线，"英制的深度改为100/10/2"）；每10一条深色线、每100一条加粗线；
    公制每10m标注一个深度、英制每20ft标注一个深度）。
    返回 (coarse, mid, fine, label)；图版 depth_scale 的 major/minor
    仍可覆盖前两档。"""
    coarse, mid = 100, 10
    if isinstance(_TPL_DEPTH_SCALE, dict):
        _mj = (_TPL_DEPTH_SCALE.get('major_step') or {}).get(du)
        _mn = (_TPL_DEPTH_SCALE.get('minor_step') or {}).get(du)
        if _mj:
            coarse = int(_mj)
        if _mn:
            mid = int(_mn)
    # 细线档：英制每2ft一条（100/10/2），公制每1m一条（100/10/1）
    return coarse, mid, (2 if du == 'ft' else 1), (20 if du == 'ft' else 10)


def _draw_depth_gridlines(ax, depth_min, depth_max, header_bottom_y):
    """曲线区深度横线三档（用户2026-10-15定案：公制100/10/1、英制100/10/2，
    综合图/快速解释图共用）：英制每2ft/公制每1m一条浅色细线
    （gray 0.78 / lw0.35）、每10一条深色线（黑 / lw0.8）、每100一条
    加粗线（黑 / lw1.3）。只画曲线区。"""
    fig = ax.figure
    pos = ax.get_position()
    ax_left, ax_right = pos.x0, pos.x1
    _du = DEPTH_UNIT
    if _du == 'auto':
        _du = _detect_depth_unit(depth_min, depth_max)
    coarse_step, mid_step, fine_step, _label_step = _tpl_depth_steps(_du)

    def _ticks(step):
        base = (int(depth_min) // step) * step
        t = np.arange(base, depth_max + step, step)
        return t[(t >= depth_min) & (t <= depth_max)]

    def _fy(v):
        return (depth_max - v) / (depth_max - depth_min) * header_bottom_y

    for depth_val in _ticks(fine_step):
        fig_y = _fy(depth_val)
        if 0 <= fig_y <= header_bottom_y:
            ax.plot([ax_left, ax_right], [fig_y, fig_y], transform=fig.transFigure,
                    color='0.78', linewidth=0.35, zorder=499)
    for depth_val in _ticks(mid_step):
        fig_y = _fy(depth_val)
        if 0 <= fig_y <= header_bottom_y:
            ax.plot([ax_left, ax_right], [fig_y, fig_y], transform=fig.transFigure,
                    color='black', linewidth=0.8, zorder=500)
    for depth_val in _ticks(coarse_step):
        fig_y = _fy(depth_val)
        if 0 <= fig_y <= header_bottom_y:
            ax.plot([ax_left, ax_right], [fig_y, fig_y], transform=fig.transFigure,
                    color='black', linewidth=1.3, zorder=501)

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler('logvis.log'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)


def read_las_sanitized(path):
    """LAS 读取统一入口：优先复用气测模块的错误记号清洗，缺失时回退 lasio。"""
    try:
        from gas_constraint import _read_las_sanitized as _reader
        return _reader(path)
    except Exception:
        import lasio
        return lasio.read(path)

# ========== 岩性符号图片系统 ==========
SYMBOL_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'symbol')
_lithology_symbol_cache = {}

# 岩性符号图片标准化尺寸（正方形，像素）
SYMBOL_STANDARD_SIZE = 512
# 岩性符号平铺参数
TILE_DEPTH_M = 1.0        # 每个符号单元代表的深度（米），即每1.0米重复一次图案
                           # 1:200比例下=0.5cm/单元，300DPI打印≈59px，512→256px tile=4.3x oversample→清晰
SYMBOL_TILE_PX = 256      # 单个符号单元在下采样后的像素高度（用于构建平铺图像）
SYMBOL_X_EXTENT = 0.8     # 符号在岩性道内的水平填充比例（0-1之间，0.8=占道宽80%）
MIN_LAYER_THICKNESS_M = 0.25  # 最小层厚，小于此厚度的薄层不绘制岩性/沉积相/解释结论

# 【2026-10-21 R18 用户定案：统一的井径绘制规则】CAL 与 BS(BIT) 之间双向充填色
CAL_OVERFILL_COLOR = '#F4A6A6'    # 超径 CAL > BS（扩径/井壁坍塌/溶蚀）淡红
CAL_UNDERFILL_COLOR = '#9CC3E5'   # 缩径 CAL < BS（泥饼厚/侵入）淡蓝

# 岩性值 → 符号图片文件名 映射
LITHOLOGY_TO_SYMBOL = {
    'sandstone': 'Sandstone.png',
    'shale': 'Shale.png',
    'limestone': 'Limestone.png',
    'dolomite': 'Dolomite.png',
    'anhydrite': 'Anhydrite.png',
    'gypsum': 'Gypsum.png',
    'halite': 'Halite.png',
    'salt': 'Salt.png',
    'volcanic': 'DBOS_Volcanic.png',
    'basalt': 'volcanic.png',
    'carbonate': 'Limestone.png',
    'mixed': 'Sandstone.png',
    'coal': 'Coal.png',
    'carbonaceous_shale': 'Carbonaceous shale.png',
    'carbonaceous shale': 'Carbonaceous shale.png',
    'pyrite': 'Pyrite.png',
    'conglomerate': 'Conglomerate.png',
    'mudstone': 'Shale.png',
    # 中文名称
    '砂岩': 'Sandstone.png',
    '泥岩': 'Shale.png',
    '灰岩': 'Limestone.png',
    '白云岩': 'Dolomite.png',
    '硬石膏': 'Anhydrite.png',
    '石膏': 'Gypsum.png',
    '盐岩': 'Halite.png',
    '盐': 'Salt.png',
    '火山岩': 'DBOS_Volcanic.png',
    '玄武岩': 'volcanic.png',
    '碳酸盐岩': 'Limestone.png',
    '煤': 'Coal.png',
    '煤层': 'Coal.png',
    '黄铁矿': 'Pyrite.png',
    '砾岩': 'Conglomerate.png',
    'unknown': 'Unknown.png',
}
# ======================================

# ========== 统一岩性符号绘制（岩性道 / profile道 / 图例 共用） ==========
# 2026-10-06 修正要点：
#   1) 图案在**物理空间**按固定英寸间距绘制，不随道宽/道高拉伸变形；
#   2) 砂岩 = 均匀错排圆点；泥岩 = 均匀水平短横线；灰岩/白云岩 = 砖砌线；煤 = 横线黑底；
#   3) 岩性道、profile道、图例方框全部走同一套函数，符号样式与密度完全一致。
LITH_PATTERN_PITCH_PX = 5.0       # 图案基本间距（像素，保证两道人字一致且不变形）
LITH_PATTERN_PITCH_PX_DASH = 9.0   # 泥岩/灰岩行距（像素）
LITH_DOT_MS = 1.0                  # 砂岩点直径（磅）
LITH_LINE_LW = 0.55                # 泥岩短线线宽（磅）
LITH_BRICK_LW = 0.45               # 灰岩砖线线宽（磅）
LITH_MAX_COLS = 400                # 单层最大点列数（防御上限）
LITH_MAX_ROWS = 800                # 单层最大点行数（防御上限）

# 岩性背景色（统一维护一份，避免各道各写一份导致不一致）
LITH_BG_COLORS = {
    'sandstone': '#FFFF00', 'shale': '#228B22', 'mudstone': '#228B22',
    '页岩': '#228B22', '泥岩': '#228B22', '泥页岩': '#228B22',
    # 【2026-10-23 R21】碳酸盐岩底色改为**参考图自身底色**（symbol/ 实测
    # 众数）：Limestone.png=#97CFF4、Dolomite.png=#00BFCF。原值 #87CEEB /
    # #B0E0E6 与参考图底色色距分别 26 / 232 ⇒ profile 道"只画底色不画符号"
    # 的窄带与"整段取最窄范围"露出的平涂区呈淡色，与符号区不一致 → 用户
    # 反馈"灰岩和白云岩都有淡色的不连续色带"。改后露底与符号区同源同色。
    'limestone': '#97CFF4', 'dolomite': '#00BFCF', 'carbonate': '#97CFF4',
    '灰岩': '#97CFF4', '白云岩': '#00BFCF', '碳酸盐岩': '#97CFF4',
    'anhydrite': '#FFC0CB', 'gypsum': '#FFC0CB',
    '硬石膏': '#FFC0CB', '石膏': '#FFC0CB',
    'halite': '#FF69B4', 'salt': '#FF69B4', '盐岩': '#FF69B4', '盐': '#FF69B4',
    'volcanic': '#FF0000', '火山岩': '#FF0000',
    # 【2026-10-16 用户要求】玄武岩（火山岩类）= volcanic.png 十字符号 +
    # 红色底色（原 Basalt.bmp 灰底废弃）
    'basalt': '#FF0000', '玄武岩': '#FF0000',
    # 【2026-10-20 用户定案】煤=纯黑填充、无横线（Coal.png 纯黑零墨迹→只画底色）
    'coal': '#000000', '煤': '#000000', '煤层': '#000000',
    'carbonaceous_shale': '#6B6B6B', 'carbonaceous shale': '#6B6B6B', '碳质泥岩': '#6B6B6B',
    'pyrite': '#FFD700', '黄铁矿': '#FFD700',
    'conglomerate': '#D2B48C', '砾岩': '#D2B48C',
    'mixed': '#D3D3D3', 'unknown': '#D3D3D3',
}

_SAND_NAMES = ('sandstone', '砂岩')
_SHALE_NAMES = ('shale', 'mudstone', '泥岩', '页岩', '泥页岩')
_LIME_NAMES = ('limestone', 'carbonate', '灰岩', '碳酸盐岩')
_DOLO_NAMES = ('dolomite', '白云岩')
_ANHY_NAMES = ('anhydrite', 'gypsum', '硬石膏', '石膏')
_SALT_NAMES = ('halite', 'salt', '盐岩', '盐')
_COAL_NAMES = ('coal', '煤', '煤层')
# 【2026-10-19 用户要求】火成岩/玄武岩名称集合——错开十字符号（红底）
_BASALT_NAMES = ('basalt', 'volcanic', '玄武岩', '火山岩', '火成岩')

# ---------------------------------------------------------------------------
# 【2026-10-19 机制化·单一几何定义源】SYMBOL_SPECS 注册表
# 用户定案："绘制其实是图例的重复……需要建立一套保证整体一致的机制，不能
# 每个图例都来修改。" 本机制三层，任何修改只允许发生在定义层：
#   ① 定义层（本表 + _lith_pattern_core）：8 类符号的几何比例/样式/间距
#      只在此处定义一次，_lith_pattern_core 只从本表读数、不硬编码；
#   ② 共享层（_lith_pitch_px / _lith_style）：实体道、profile道、各类图例
#      （道头 swatch / LAS 信息区微图例 / masterlog）全部调用同一组取值
#      函数——禁止任何绘制路径自行计算 pitch 或样式；
#   ③ 门禁层（_test_symbol_consistency.py）：回归测试自动验证"任意路径
#      渲染 == 图例渲染"（几何/样式/像素结构逐一相等）+ 静态检查禁止新增
#      绕过本机制的绘制代码。新增/修改符号只改本表，跑门禁确认全程序一致。
# 历史教训：2026-10-19 之前 pitch/样式在实体与图例各写一份，图例漏 mew=0
# 致砂岩点粘连、blank 落默认分支画灰线、_sym_* 死代码另有一套几何——
# 逐项"打补丁"式修复反复翻车，故收敛为本机制。
# ---------------------------------------------------------------------------
_SYMBOL_GEOM = {          # 几何比例（单位=格；屏幕等比类按 cw_px/ch_px 修正）
    'dots':        dict(stagger=0.5),                    # 奇行错半格（蜂窝交错）
    'dash':        dict(half_w=0.32),                    # 行中横线半宽
    'brick':       dict(brick_w=2.0),                    # 砖宽（格）
    'slant_brick': dict(hz=0.28, brick_w=2.0),           # 斜线半高/砖宽
    'tri':         dict(angle_k=0.577, leg_frac=0.5),    # 顶角60°/腿高=半行距
    'invL':        dict(gw=0.5, gh=0.65, top_pad=0.05),  # 短横在上/长竖在左
    'ell':         dict(vh=0.85, hw=0.6),                # 盐岩L形
    'coal':        dict(x0_frac=0.15, x1_frac=0.85),     # 行中横线（灰色）
}
_SYMBOL_STYLE = {         # 样式（磅/颜色）；dots 用 dot_ms/dot_mew，其余用 lw/color
    'dots':        dict(dot_ms=LITH_DOT_MS, dot_mew=0.0, color='black'),
    'dash':        dict(lw=LITH_LINE_LW, color='black'),
    'brick':       dict(lw=LITH_BRICK_LW, color='black'),
    'slant_brick': dict(lw=LITH_BRICK_LW, color='black'),
    'tri':         dict(lw=LITH_LINE_LW, color='black'),
    'invL':        dict(lw=LITH_LINE_LW, color='black'),
    'ell':         dict(lw=LITH_LINE_LW, color='black'),
    'coal':        dict(lw=LITH_LINE_LW, color='#5A5A5A'),
}
_SYMBOL_PITCH = {         # 像素间距（dots 密、其余疏）——全程序唯一来源
    'dots':        LITH_PATTERN_PITCH_PX,
    'dash':        LITH_PATTERN_PITCH_PX_DASH,
    'brick':       LITH_PATTERN_PITCH_PX_DASH,
    'slant_brick': LITH_PATTERN_PITCH_PX_DASH,
    'tri':         LITH_PATTERN_PITCH_PX_DASH,
    'invL':        LITH_PATTERN_PITCH_PX_DASH,
    'ell':         LITH_PATTERN_PITCH_PX_DASH,
    'coal':        LITH_PATTERN_PITCH_PX_DASH,
    # 【2026-10-20】参考图墨迹瓦片：1 参考图单元≈28px 屏幕（1:200·150dpi
    # ≈1 米/单元，与 TILE_DEPTH_M 语义同源），实体/图例共用
    'ref':         28.0,
}


def _lith_pitch_px(kind):
    """岩性符号像素间距——实体道/profile道/图例共用（禁止各处自行计算）。"""
    return _SYMBOL_PITCH.get(kind, LITH_PATTERN_PITCH_PX_DASH)


def _lith_style(kind):
    """岩性符号样式——实体道/profile道/图例共用（禁止各处自行硬编码）。"""
    return _SYMBOL_STYLE.get(kind, dict(lw=LITH_LINE_LW, color='black'))


def _lith_bg_color(lith_name):
    """按岩性取背景色，未知岩性用浅灰"""
    return LITH_BG_COLORS.get(str(lith_name).lower(), '#D3D3D3')


# 【R136】PROFILE 道矿物比例带（静态图与交互图共用同一套候选列/颜色/符号）。
# 顺序即堆叠顺序：泥质 → 石英 → 方解石 → 白云石；孔隙度在右端留白。
PROFILE_MINERALS = [
    (['VOL_ILLITE', 'VClay', 'VSH'], 'shale', 'Shale',
     _lith_bg_color('shale'), 'ref'),
    (['VQuartz', 'VSAND'], 'sandstone', 'Sandstone',
     _lith_bg_color('sandstone'), 'ref'),
    (['VOL_CALCITE', 'VCalcite'], 'limestone', 'Limestone',
     _lith_bg_color('limestone'), 'ref'),
    (['VOL_DOLOM', 'VDolomite'], 'dolomite', 'Dolomite',
     _lith_bg_color('dolomite'), 'ref'),
]


# ---------------------------------------------------------------------------
# 【2026-10-20 用户定案】岩性符号"一切以 symbol/ 参考图为准"：全部有可用
# 参考图的岩性统一走参考图墨迹瓦片（kind 'ref'）——符号几何直接取参考图
# 墨迹（_lith_ink_tile），按 _SYMBOL_REF_PITCH[文件] 正方格铺排，实体道/
# 剖面道/所有图例共用同一瓦片，机制保证"效果=岩性图例图片"。
# 参考图选用（已逐张核查）：
#   砂岩=Sandstone.png（黄底黑方点错排，与蜂窝口径一致）；泥岩=Shale.png
#   （绿底黑横线）；灰岩/碳酸盐岩=Limestone.png（蓝底砖砌）；煤=Coal_std.png
#   （深灰底灰横线——Coal.png 全黑废图禁用）；白云岩=Dolomite.png；
#   硬石膏/石膏=Anhydrite.png（Gypsum.png 全黑废图禁用）；盐岩=Halite.png
#   （Salt.png 全黑废图禁用）；玄武岩=basalt.png（2026-10-20 用户更新）；
#   火山岩=DBOS_Volcanic.png（红底黑V）；砾岩=Conglomerate.png；
#   未知=Unknown.png（灰底X）。
#   黄铁矿（Pyrite.png/Pyrite.1.png 均棋盘格废图）、碳质泥岩（亮墨青线待
#   用户确认）暂无可用参考图 → 维持旧 image 整图瓦片路径。
#   煤参考图（Coal*.png）均为纯黑无墨迹 → 按参考图渲染为纯黑填充
#   （2026-10-20 用户定案"煤就是黑色没有煤横线"）。
# 【2026-10-20 二次定案】瓦片=参考图整图（底色+纹理都以参考图为主，
# 不再统一底色）：_lith_ink_tile 保留参考图自身底色不透明上墙，
# LITH_BG_COLORS 仅作瓦片加载失败时的兜底。
# 格距规则见 _SYMBOL_REF_PITCH/_lith_ref_pitch 处"岩性绘制规则"注释：
# 行状符号=N行×统一行高9px（白云岩54/灰岩36/泥岩36/盐岩36/硬石膏18，
# 砖块行高一致）；点状（砂岩40）/块状（玄武岩28等）保持已确认格距；
# 瓦片行相位对齐+实体全局锚定 → 同道所有符号行线接续。
# ---------------------------------------------------------------------------
_SYMBOL_REF_IMAGE = {
    'dolomite': 'Dolomite.png',   '白云岩': 'Dolomite.png',
    'anhydrite': 'Anhydrite.png', '硬石膏': 'Anhydrite.png',
    'gypsum': 'Anhydrite.png',    '石膏': 'Anhydrite.png',
    'halite': 'Halite.png',       'salt': 'Halite.png',
    '盐岩': 'Halite.png',         '盐': 'Halite.png',
    'basalt': 'basalt.png',       '玄武岩': 'basalt.png',
    # 【2026-10-20 全量参考图化】
    'sandstone': 'Sandstone.png', '砂岩': 'Sandstone.png',
    'mixed': 'Sandstone.png',     '混合': 'Sandstone.png',
    'shale': 'Shale.png', 'mudstone': 'Shale.png',
    '泥岩': 'Shale.png', '页岩': 'Shale.png', '泥页岩': 'Shale.png',
    'limestone': 'Limestone.png', 'carbonate': 'Limestone.png',
    '灰岩': 'Limestone.png', '碳酸盐岩': 'Limestone.png',
    'coal': 'Coal.png', '煤': 'Coal.png', '煤层': 'Coal.png',
    # 煤参考图（Coal*.png/DBOS_Coal.png）均为纯黑无墨迹——按"以参考图为准"
    # 渲染为纯色填充（瓦片零墨迹→只画底色）；如需横线纹理请提供新参考图。
    'volcanic': 'DBOS_Volcanic.png', '火山岩': 'DBOS_Volcanic.png',
    'conglomerate': 'Conglomerate.png', '砾岩': 'Conglomerate.png',
    'unknown': 'Unknown.png',
}

# ---------------------------------------------------------------------------
# 【2026-10-20 用户定案·岩性绘制规则】"同一张图上，符号单行高度一致、一行
# 符号数协调"——按符号类别统一尺度：
#   ① 行状符号（参考图为 N 行重复离散符号：砖块/横线/L括号）：
#      格距 = N × LITH_REF_ROW_PX（统一行高 9px = LITH_PATTERN_PITCH_PX_DASH，
#      与用户已确认的泥岩/灰岩行距一致）。行数由参考图自动量测
#      （_ref_row_phase：横缝/墨迹行带周期）——白云岩 6 行×9=54 与灰岩
#      4 行×9=36 砖块纵向高度一致（根因：白云岩格距 28px→砖高 4.7px，
#      灰岩 36px→砖高 9px，此前"砖块大小不一"）。
#   ② 点状符号（砂岩点阵）：保持历史确认点距 5px → 格距 40（下表特例）。
#   ③ 块状/带状符号（玄武岩倒L、火山岩V、砾岩、未知）：
#      保持用户确认"大小合适"的格距（下表特例）。硬石膏已移出特例表
#      （二次定案：碳酸盐岩剖面每行纹理高度统一 → 2行×9=18）。
#   ④ 行相位：瓦片纵向循环移位把首行 motif 顶到瓦片顶（_lith_ink_tile），
#      实体格网全局锚定绝对深度 0 → 同道相邻段/相邻岩性行线接续对齐。
#   ⑤ 底色以图为准（2026-10-20 二次定案）：瓦片=参考图整图不透明上墙
#      （底色+纹理都来自参考图），不再统一底色；LITH_BG_COLORS 仅兜底。
# ---------------------------------------------------------------------------
LITH_REF_ROW_PX = 9.0    # 行状符号统一行高（像素，=泥岩/灰岩已确认行距）

# 点状/块状符号特例格距（屏幕像素）——均为用户已确认口径，不随行高规则变
# 【2026-10-20 二次定案】硬石膏移出特例表纳入行高统一（2行×9px=18）：
# 用户要求灰岩/白云岩/硬石膏等碳酸盐岩剖面"每行纹理高度统一"
_SYMBOL_REF_PITCH = {
    'Sandstone.png': 40.0,     # 点阵：8行点×5px 点距（历史确认密度）
    'basalt.png': 28.0,        # 块状倒L：2026-10-20 用户确认大小合适
    'DBOS_Volcanic.png': 42.0,
    'Conglomerate.png': 32.0,
    'Unknown.png': 28.0,
}

_REF_ROW_PHASE_CACHE = {}

# ---------------------------------------------------------------------------
# 【2026-10-23 用户反馈修复·R21】参考图**降采样核**注册表（机制化，禁止
# 散落硬编码）：整图缩到瓦片尺寸时用哪种重采样核。
# 根因（实测）：LANCZOS 核有负瓣振铃，参考图缩到 1/3 量级时
#   ① 细墨迹（砖缝竖线/45°斜线）被振铃打断成"点"——用户反馈"碳酸盐岩竖线
#      和白云岩斜线变成点了"；
#   ② 振铃把底色污染：Dolomite.png 128→54 后众数底色由 (0,191,207) 变成
#      (0,0,0)，81% 像素被误判为墨迹（实测），斜线呈断续阶梯。
# BOX（面积平均）无过冲：同图 128→54 后底色保持 (0,191,207)、墨迹连通域
# 完整（缝列纵向连续率 0.178→1.000），斜线恢复为连续斜杠。
# 仅对"细线型"碳酸盐岩启用 BOX；点块型（Unknown 的 X / 玄武岩倒L / 火山岩 V
# / 砾岩）实测 BOX 会把 1px 斜线稀释成断续细线，维持 LANCZOS 不变。
# 泥岩/砂岩走原生 motif 单元模式（本表不适用），其降采样行为 R19 已验证。
# ---------------------------------------------------------------------------
_SYMBOL_REF_RESAMPLE = {
    'Limestone.png': 'BOX',     # 砖砌：错缝竖线最细，振铃即断
    'Dolomite.png': 'BOX',      # 斜砌：45°斜线 + 振铃底色污染
}

# ---------------------------------------------------------------------------
# 【2026-10-23 R21】参考图瓦片**栅格超采样倍数**（屏幕像素 × SS）：
#   参考图 128px 整图缩到"格距像素"（灰岩 36px / 白云岩 54px）= 3.56×/2.37×
#   非整数降采样，8px 宽的砖缝竖线被稀释成 2.25px 灰线、45° 阶梯斜线断裂
#   成"点"（用户反馈"碳酸盐岩竖线和白云岩的斜线变成点了"）；PDF 后端又把
#   栅格原样内嵌（/Interpolate 0 次）⇒ 放大即糊成块状。
#   SS=2 ⇒ 灰岩 72px / 白云岩 108px 栅格，铺排时由 matplotlib 面积缩小，
#   PDF 内嵌 2px/pt ⇒ 放大仍连续。栅格边长不超过参考图原生边长（不插值放大）。
#   注意：dx/dy 仍按"格距像素"算 ⇒ 符号在屏幕上的**物理尺寸不变**，
#         只把栅格变细，不改变用户已确认的间距/大小。
# ---------------------------------------------------------------------------
# 【2026-10-26 R24】参考图栅格边长覆盖表：白云岩 trim+方化后原生 122x122。
# R22 把裁边后的 122x126 BOX 缩到 108x108（非整数、横纵系数不同），
# 45° 阶梯斜杠被重采样打乱——用户反馈"斜线不直/砖块下部莫名向上的短竖线"
# 即阶梯步距不均产生的竖向粘连。改为保留原生像素（见 _lith_ink_tile
# 方化裁剪），渲染时 imshow 一次性 area-average（122→54 单级），阶梯
# 不再被两级重采样破坏。灰岩 motif 为竖线/横缝，对非整数缩放不敏感，
# 维持原 pitch×SS 规则。
_SYMBOL_REF_RASTER = {
    'Dolomite.png': 122,
}

_SYMBOL_REF_SS = 2.0

# 单次 imshow 的瓦片像素上限（RGBA 字节 ≈ 4×）—— 超限时放大格距而非撑爆内存
_LITH_REF_MAX_PIX = 4_000_000

# ---------------------------------------------------------------------------
# 【2026-10-22 用户反馈修复】砂岩/泥岩符号"黑点大小不一、间距不一；泥岩
# 短横线太密"——根因=**整张参考图等比压进一个 pitch 瓦片**：Shale.png
# 512→36px(14.2×)、Sandstone.png 128→40px(3.2×)，非整数降采样使每个 motif
# 落在不同亚像素相位 ⇒ 每个点/线的实际大小与间距都不同（LANCZOS 振铃加重）。
# 修复＝"参考图原生 motif 单元"采样：裁出参考图中**周期整除、边距对称**的
# 干净单元（泥岩=1 行×1 列；砂岩=6 行×3 列），整幅降采样后按单元平铺 →
#   ① 每个 motif 逐像素同源 ⇒ 大小一致、间距一致；
#   ② 形状/底色仍直接取自参考图本身（不重绘、不改形、不动其他岩性）。
# 裁剪区按 motif 网格对齐且整除周期 ⇒ 降采样后所有 motif 同相位 ⇒ 无差异。
# 值 = (crop_x0, crop_y0, crop_w, crop_h, tile_w_px, tile_h_px)
#   Shale.png      原生行周期 128px、列距≈73px（首列 x=13）→ 裁 1 行 × 1 列
#   Sandstone.png  原生行周期 16px、列距 32px（奇偶行错半格）→ 裁 6 行 × 3 列
# 单位：原生像素 / 屏幕像素。
# ---------------------------------------------------------------------------
_SYMBOL_REF_UNIT = {
    # 【R68 用户反馈"2440m 这一排泥岩小短线看得很模糊、各行大小/深浅不一"】
    # 整页 150dpi 栅格嵌入 200in 页（PDF 上限），屏幕 100% 时整页被压缩
    # ~3.7 倍 → 10x18 单元里 1.4px 的横线间隙、3px 的线厚被插值糊成一整条，
    # 逐行看即"深浅不一"。按**参考图原始 motif 比例**放大单元（Shale.png
    # 512²：一格 73x128，短线 63x23、列隙 10 → 20x30 单元得线长 17px/线厚
    # 5.4px/列隙 2.7px；Sandstone.png 128²：点 Φ10/格 16 → 54x54 单元得点
    # Φ6.4px/隙 3.2px），使短线、点阵在被压缩显示后仍可分辨。
    # 【R68 用户反馈"2440m 这一排泥岩小短线看得很模糊、各行大小/深浅不一"】
    # 整页 150dpi 栅格嵌入 200in 页（PDF 上限），屏幕 100% 时整页被压缩
    # ~3.7 倍 → 10x18 单元里 1.4px 的横线间隙、3px 的线厚被插值糊成一整条，
    # 逐行看即"深浅不一"。按**参考图原始 motif 比例**放大单元（Shale.png
    # 512²：一格 73x128，短线 63x23、列隙 10 → 20x30 单元得线长 17px/线厚
    # 5.4px/列隙 2.7px；Sandstone.png 128²：点 Φ10/格 16 → 54x54 单元得点
    # Φ6.4px/隙 3.2px），使短线、点阵在被压缩显示后仍可分辨。
    # 【R133】格距（瓦片尺寸）保持不变以免纹理变密；改为在瓦片内部对墨迹
    # 做腐蚀（见 _SYMBOL_REF_INK_ERODE），泥岩横条变细、砂岩黑点变小。
    # 【R136】用户要求再窄/再小：泥岩纵向 2px、横向 1px（保留长度只压薄），
    # 砂岩纵横各 2px（点由 6×6 收到 2×2）。
    # 【R186】泥岩横线纵向间距与砂岩点阵对齐：旧单元 20×30 的瓦片高 30px
    # 就是“一行短横线”的纵向周期，而砂岩单元 54×54 含 6 行 ⇒ 行距 9px，
    # 两者相差 3.3 倍，剖面/岩性道里泥岩看着“空、稀、跟砂岩不搭”。
    # 现与砂岩同基准给泥岩单元高度 9px（=砂岩行距 9px），列距仍 20px。
    'Shale.png': (13, 53, 73, 128, 20, 9),
    'Sandstone.png': (10, 15, 96, 96, 54, 54),
    # 【2026-10-30 R54】basalt 原生 motif 单元：96px 参考图含 2×2 个 Γ
    # （单元 48px）——旧链路整图压进 28px 瓦片 → Γ 间距仅 14px（0.49m），
    # 用户反馈"6914m 火成岩纹理较密呈现明显的深色"。裁 1 个 Γ 单元缩到
    # 28px ⇒ Γ 间距=28px（=2026-10-20 确认格距的本意：一个 Γ 一个单元）。
    'basalt.png': (0, 0, 48, 48, 28, 28),
}

# 【R133】motif 单元内墨迹腐蚀半径（像素）：只把符号本身变细/变小，瓦片
# 格距与行列间距保持不变，因此纹理不会变密。0=不处理。
_SYMBOL_REF_INK_ERODE = {
    # 仅作非砂/泥岩的通用兜底；Shale/Sandstone 走下面的精确形状重绘。
    'Shale.png': (0, 0),
    'Sandstone.png': (0, 0),
}

# 【R136】砂/泥 motif 的最终墨迹形状：不再靠腐蚀掉像素（会掉到 3% 以下
# 让纹理发虚），而是把每个连通的符号按原长度/位置重绘成固定尺寸：
# - Shale：横条保留原长度，厚度固定 3px（R133 为 4px，再压薄 1px）；
# - Sandstone：每个点固定 3×3px（R133 为 4×4px，再缩小）。
_SYMBOL_REF_INK_SHAPE = {
    'Shale.png': ('bar', 2, 12),   # 厚度 2px，最长 12px（只留一条细横线）
    'Sandstone.png': ('square', 3),
}


def _erode_mask(mask, px=1, px_x=None):
    """二维布尔墨迹掩膜腐蚀：纵向 px 圈、横向 px_x 圈（默认等量）。

    边界按无缝平铺回卷，因此泥岩横条只变窄不变短、砂岩点只变小不位移。
    """
    m = np.asarray(mask, dtype=bool)
    py = max(0, int(px))
    pxx = py if px_x is None else max(0, int(px_x))
    for _ in range(py):
        m = m & np.roll(m, 1, axis=0) & np.roll(m, -1, axis=0)
    for _ in range(pxx):
        m = m & np.roll(m, 1, axis=1) & np.roll(m, -1, axis=1)
    return m


def _ink_components(mask):
    """四邻接连通域（瓦片边界视作可回卷），返回 [(ys, xs), ...]。"""
    m = np.asarray(mask, dtype=bool)
    h, w = m.shape[:2]
    seen = np.zeros_like(m, dtype=bool)
    comps = []
    for y0, x0 in zip(*np.where(m)):
        if seen[y0, x0]:
            continue
        stack = [(int(y0), int(x0))]
        seen[y0, x0] = True
        pts = []
        while stack:
            y, x = stack.pop()
            pts.append((y, x))
            for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                yy, xx = (y + dy) % h, (x + dx) % w
                if m[yy, xx] and not seen[yy, xx]:
                    seen[yy, xx] = True
                    stack.append((yy, xx))
        ys = np.array([p[0] for p in pts], dtype=int)
        xs = np.array([p[1] for p in pts], dtype=int)
        comps.append((ys, xs))
    return comps


def _shape_ink_mask(mask, kind='bar', size=3, max_len=None):
    """按连通符号重绘固定尺寸墨迹，保证砂/泥纹理不再发虚。

    bar   ：保留原横向长度（可限 max_len），厚度固定 size 像素；
    square：每个点重绘成 size×size 实心方块。
    """
    m = np.asarray(mask, dtype=bool)
    if not m.any():
        return m
    h, w = m.shape[:2]
    half = max(1, int(size)) // 2
    out = np.zeros_like(m)
    for ys, xs in _ink_components(m):
        if kind == 'bar':
            cy = int(round((int(ys.min()) + int(ys.max())) / 2.0))
            xcols = np.unique(xs.astype(int) % w)
            if max_len and len(xcols) > int(max_len):
                xcols = np.sort(xcols)
                start = (len(xcols) - int(max_len)) // 2
                xcols = xcols[start:start + int(max_len)]
            for yy in range(cy - half, cy + half + 1):
                out[yy % h, xcols] = True
        else:
            cy = int(round(float(ys.mean())))
            cx = int(round(float(xs.mean())))
            for yy in range(cy - half, cy + half + 1):
                for xx in range(cx - half, cx + half + 1):
                    out[yy % h, xx % w] = True
    return out


def _ref_row_phase(ref_file):
    """量测参考图 motif 行周期 P 与首行相位 O（原生像素）及图高 h。

    优先横向贯穿缝（砖块类：行墨迹率>0.55 的缝带中心差中位数）；无贯穿缝
    则用墨迹行带起点差中位数（横线/L括号/点阵/人字类）。返回 (P, O, h)，
    无法量测返回 (None, None, None)。结果按文件缓存。
    """
    key = str(ref_file)
    if key in _REF_ROW_PHASE_CACHE:
        return _REF_ROW_PHASE_CACHE[key]
    out = (None, None, None)
    try:
        from PIL import Image
        im = Image.open(os.path.join(SYMBOL_DIR, ref_file)).convert('RGB')
        a = np.asarray(im).astype(np.int16)
        h = int(a.shape[0])
        cols, counts = np.unique(a.reshape(-1, 3), axis=0, return_counts=True)
        bg = cols[int(counts.argmax())]
        ink = (np.abs(a - bg).sum(axis=2) > 60)

        def _centers(idx):
            cs = []
            if not len(idx):
                return cs
            s = p = int(idx[0])
            for i in idx[1:]:
                if i - p <= 2:
                    p = i
                else:
                    cs.append((s + p) / 2.0)
                    s = p = int(i)
            cs.append((s + p) / 2.0)
            return cs

        # ① 横向贯穿缝（砖块类）
        seams = [i for i, v in enumerate(ink.mean(axis=1)) if v > 0.55]
        cents = _centers(seams) if len(seams) >= 3 else []
        # ② 墨迹行带（其余行状类）
        if len(cents) < 3:
            rows_ink = ink.sum(axis=1) > 2
            starts = []
            s = None
            for i, v in enumerate(rows_ink):
                if v and s is None:
                    s = i
                elif not v and s is not None:
                    if i - s >= 2:
                        starts.append(s)
                    s = None
            if s is not None:
                starts.append(s)
            cents = [float(b) for b in starts] if len(starts) >= 2 else []
        if len(cents) >= 2:
            P = float(np.median(np.diff(cents)))
            if P > 1:
                out = (P, float(cents[0] % P), h)
    except Exception as exc:
        logger.debug('参考图行周期量测失败 %s: %s', ref_file, exc)
    _REF_ROW_PHASE_CACHE[key] = out
    return out


def _lith_ref_pitch(ref_file):
    """参考图铺排格距——实体道/剖面道/图例共用（禁止各处自行计算）。

    规则：特例表优先（点状/块状已确认格距）；行状符号 = motif 行数 ×
    LITH_REF_ROW_PX；量测失败回退 _SYMBOL_PITCH['ref']。
    """
    p = _SYMBOL_REF_PITCH.get(str(ref_file))
    if p:
        return float(p)
    P, _O, h = _ref_row_phase(ref_file)
    if P and h and P > 1:
        n_rows = max(1, int(round(h / P)))
        return float(n_rows * LITH_REF_ROW_PX)
    return _SYMBOL_PITCH['ref']


def _lith_ref_tile_size(ref_file):
    """参考图瓦片屏幕像素尺寸 (tw, th)——实体道/剖面道/图例共用。

    【2026-10-22】原生 motif 单元模式：tw/th = 单元降采样后的像素尺寸
    （横纵可不同 ⇒ 泥岩横线与砂岩点阵各自保持参考图比例）；
    其余参考图沿用"整图正方瓦片"（tw=th=格距）。
    """
    u = _SYMBOL_REF_UNIT.get(str(ref_file))
    if u:
        return float(u[4]), float(u[5])
    t = max(8, int(round(_lith_ref_pitch(str(ref_file)))))
    return float(t), float(t)


def _ring_ink(ink_mask, n):
    """取墨迹掩膜最外 n 圈像素（上下左右四条边，原始顺序不去重）。"""
    h, w = ink_mask.shape[:2]
    parts = [ink_mask[:n, :].ravel(), ink_mask[h - n:, :].ravel(),
             ink_mask[:, :n].ravel(), ink_mask[:, w - n:].ravel()]
    return np.concatenate(parts) if parts else np.zeros(0, bool)


def _trim_ref_frame(a, bg):
    """【2026-10-26 R22】裁掉参考图四边的**装饰框线**（如白云岩灰+黑双边框）。

    判据（逐边、最多 4px）：
    - 左/右（几何判据）：近实线列——列内像素与该列自身中位色一致比例>0.92、
      墨迹率>0.9 且 > 3x 内部列墨迹率中位。灰岩边缘真实竖缝（墨迹率~0.6）、
      煤（全黑，内部同为 1.0）均不触发。
    - 上/下（颜色判据）：近实线行且该行中位色与**主墨色**（全部墨迹像素的
      中位色）色距>60。白云岩顶部灰带触发；灰岩/泥岩底部真实黑缝带
      （=主墨色）不触发。
    返回 (裁剪后数组, 顶部裁剪行数, 左侧裁剪列数)。行相位 roll 前调用，
    _sh 按顶部裁剪量修正。
    """
    h, w = a.shape[:2]
    ink = (np.abs(a - bg).sum(axis=2) > 60)
    if float(ink.mean()) < 0.02 or int(ink.sum()) < 50:
        return a, 0, 0
    dom = np.median(a[ink], axis=0)

    def _solid(colors):
        med = np.median(colors, axis=0)
        return float((np.abs(colors - med).sum(axis=1) < 60).mean()) > 0.92

    def _vert_frame(ci):
        # 几何判据：近实线列 + 墨迹率远超内部列中位（白云岩框线 1.0 vs
        # 内部 0.34；灰岩真实竖缝 0.61、煤内部=框线=1.0 均不触发）
        col = a[:, ci]
        if float(ink[:, ci].mean()) < 0.9:
            return False
        if float(ink[:, ci].mean()) < 2.5 * _inner_col_ink:
            return False
        med = np.median(col, axis=0)
        if np.abs(med - bg).sum() < 60:
            return False
        return _solid(col)

    def _horz_color(ri):
        # 颜色判据：**中灰消色差**实线行（装饰灰框；灰岩/泥岩底部真实黑缝带
        # 亮度~0 不触发，白云岩底部青色半缝为彩色不触发，Unknown 灰底
        # 与 bg 同色不触发）
        row = a[ri, :]
        med = np.median(row, axis=0)
        if np.abs(med - bg).sum() < 60:
            return False
        if (med.max() - med.min()) > 40:
            return False
        if not (77.0 < float(med.mean()) < 235.0):
            return False
        return _solid(row)

    _inner_col_ink = (float(np.median(ink[:, 8:max(9, w - 8)].mean(axis=0)))
                      if w > 16 else 0.0)
    top = bottom = left = right = 0
    while top < 4 and _horz_color(top):
        top += 1
    while bottom < 4 and _horz_color(h - 1 - bottom):
        bottom += 1
    while left < 4 and _vert_frame(left):
        left += 1
    while right < 4 and _vert_frame(w - 1 - right):
        right += 1
    if top == 0 and bottom == 0 and left == 0 and right == 0:
        return a, 0, 0
    logger.info('参考图装饰框线裁剪: top=%d bottom=%d left=%d right=%d',
                top, bottom, left, right)
    sub = a[top:h - bottom if bottom else h,
            left:w - right if right else w]
    return np.ascontiguousarray(sub), top, left


_LITH_REF_RASTER_CACHE = {}


def _lith_ref_raster(ref_file, ss=None):
    """参考图瓦片**栅格边长**（像素）——实体道/profile 道/图例共用。

    【2026-10-23 R21】= min(参考图原生边长, 格距像素 × SS)。见
    _SYMBOL_REF_SS 处说明：提高栅格分辨率解决"非整数降采样把 8px 竖缝/45°
    斜线稀释成灰点"，且不超过原生边长（绝不插值放大）。
    """
    key = (str(ref_file), ss)
    if key in _LITH_REF_RASTER_CACHE:
        return _LITH_REF_RASTER_CACHE[key]
    out = 0
    try:
        from PIL import Image
        with Image.open(os.path.join(SYMBOL_DIR, str(ref_file))) as im:
            native = int(min(im.size))
        _ss = float(_SYMBOL_REF_SS if ss is None else ss)
        pitch = _lith_ref_pitch(str(ref_file))
        # 【2026-10-26 R24】覆盖表优先：白云岩用方化后原生 122，
        # 避免 122x126→108x108 非整数缩放破坏 45° 阶梯斜杠
        _ov = _SYMBOL_REF_RASTER.get(str(ref_file))
        if _ov:
            out = int(max(8, int(_ov)))
        else:
            out = int(max(8, min(native, round(pitch * _ss))))
    except Exception as exc:
        logger.warning('参考图栅格尺寸计算失败 %s: %s', ref_file, exc)
        out = int(max(8, round(_lith_ref_pitch(str(ref_file)))))
    _LITH_REF_RASTER_CACHE[key] = out
    return out


_lith_ink_tile_cache = {}


def _lith_ink_tile(ref_file, tpx=None):
    """symbol/ 参考图 → RGBA 整图瓦片（**底色+纹理均以参考图为准**，不透明）。

    【2026-10-20 用户定案】不用统一底色：参考图整图作为瓦片直接上墙
    （LITH_BG_COLORS 仅作瓦片加载失败时的兜底），只做三件事：
    ① 外圈贯穿示意框线（墨迹率>50%）用参考图底色覆盖；
    ② 纵向 roll 行相位对齐（首行 motif 顶到瓦片顶，配合格距=N行×9px
       全局锚定绝对深度 0 → 跨段跨岩性行线接续）；
    ③ LANCZOS 缩放到 tpx×tpx——实体与图例必须传同一 tpx（=格子屏幕像素），
       保证两端逐像素同源。
    """
    # 【2026-10-22】原生 motif 单元模式：砂/泥符号按"参考图干净单元"降采样
    # 后平铺（每个 motif 逐像素同源 ⇒ 大小/间距一致），tpx 参数不适用。
    _unit = _SYMBOL_REF_UNIT.get(str(ref_file))
    if _unit:
        key = ('unit', str(ref_file))
        if key in _lith_ink_tile_cache:
            return _lith_ink_tile_cache[key]
        tile = None
        try:
            from PIL import Image
            im = Image.open(os.path.join(SYMBOL_DIR, ref_file)).convert('RGB')
            _ux, _uy, _uw, _uh = _unit[0], _unit[1], _unit[2], _unit[3]
            _tw, _th = int(_unit[4]), int(_unit[5])
            _cell = im.crop((_ux, _uy, _ux + _uw, _uy + _uh))
            # 【R67c/d 硬边掩膜重采样】LANCZOS 降采样在亚像素处留下光晕/
            # 渐变尾（瓦片右缘半黑半绿、砂岩点带灰边），平铺后每行符号
            # 深浅不一、长短不一（用户反馈）。改为：原始分辨率裁剪 →
            # 相对底色阈值的二值掩膜 → 掩膜 BOX 面积平均缩到 (tw,th) →
            # 0.5 阈值 ⇒ 点/短线形状对称、逐格大小完全一致，墨色统一。
            try:
                _fa = np.asarray(im).astype(np.float64)
                _cc, _nn = np.unique(_fa.reshape(-1, 3).astype(np.int16),
                                     axis=0, return_counts=True)
                _bgc = _cc[int(_nn.argmax())].astype(np.float64)
                _dist = np.abs(_fa - _bgc).sum(axis=2)
                _inkm = _dist > 60
                _ic, _in = np.unique(
                    _fa[_inkm].astype(np.int16), axis=0,
                    return_counts=True)
                _inkc = _ic[int(_in.argmax())].astype(np.float64)
                _cm = np.abs(np.asarray(_cell).astype(np.float64) - _bgc)
                _cm = _cm.sum(axis=2) > 60
                _msk = Image.fromarray((_cm * 255).astype(np.uint8)).resize(
                    (_tw, _th), Image.BOX)
                _cov = np.asarray(_msk).astype(np.float64) / 255.0
                # 【R68】阈值由固定 0.5 改为**墨量守恒分位**：矩元缩到
                # tw×th 后按"单元内墨迹占比"取分位阈值 ⇒ 瓦片墨量与参考图
                # 同比例，点/短线不会因相位不同在 0.5 阈值上忽粗忽细
                # （旧口径下同一行内短线长度 4/8/12px 混现 = 用户所说
                # "各行大小不一、深浅不一"）。
                _frac = float(_cm.mean())
                _frac = min(max(_frac, 0.01), 0.6)
                _m = _cov >= float(np.quantile(_cov, 1.0 - _frac))
                # 【R196b 2026-12-25 111D 用户反馈"玄武岩应红底不是黑底"】
                # 分位阈值退化守卫：稀疏墨迹（basalt.png 的 Γ 线只占 ~19%
                # 面积，BOX 降采样后 81% 瓦片像素 coverage=0）时分位数正好
                # 落在 0 → _m 全选 → 整瓦变纯墨色（综合图玄武岩画成全黑的
                # 根因）。墨迹占比远超预期时改用"过半覆盖才算墨"。
                if _m.mean() > max(0.9, _frac * 3.0):
                    _m = _cov >= 0.5
                _shape = _SYMBOL_REF_INK_SHAPE.get(str(ref_file))
                if _shape:
                    _m = _shape_ink_mask(_m, *_shape)
                else:
                    _er = _SYMBOL_REF_INK_ERODE.get(str(ref_file), 0)
                    if isinstance(_er, (tuple, list)):
                        _ey, _ex = int(_er[0]), int(_er[1])
                    else:
                        _ey = _ex = int(_er or 0)
                    if _ey or _ex:
                        _m = _erode_mask(_m, _ey, _ex)
                a = np.empty((_th, _tw, 3), dtype=np.float64)
                a[_m] = _inkc
                a[~_m] = _bgc
            except Exception as exc:
                logger.warning('motif 单元硬边化失败 %s: %s', ref_file, exc)
                _cell = _cell.resize((_tw, _th), Image.LANCZOS)
                a = np.asarray(_cell).astype(np.float64)
            rgba = np.zeros((_th, _tw, 4), dtype=np.float32)
            rgba[..., :3] = a / 255.0
            rgba[..., 3] = 1.0
            tile = rgba
        except Exception as exc:
            logger.warning('参考图 motif 单元瓦片加载失败 %s: %s', ref_file, exc)
        _lith_ink_tile_cache[key] = tile
        return tile
    tpx = int(tpx) if tpx else 0
    key = (str(ref_file), tpx)
    if key in _lith_ink_tile_cache:
        return _lith_ink_tile_cache[key]
    tile = None
    try:
        from PIL import Image
        im = Image.open(os.path.join(SYMBOL_DIR, ref_file)).convert('RGB')
        a = np.asarray(im).astype(np.float64)
        h, w = a.shape[:2]
        cols, counts = np.unique(
            a.reshape(-1, 3).astype(np.int16), axis=0, return_counts=True)
        bg = cols[int(counts.argmax())].astype(np.float64)
        # ⓪【2026-10-26 R22】装饰框线**裁剪**（先于 roll）：白云岩参考图自带
        #   灰+黑双边框（0/127 列灰线、1-2/125-126 列黑线、顶部 0-1 行灰带），
        #   横向平铺后每格边界出现灰白竖条（用户反馈"中间有5道竖的空白"）。
        #   裁剪后重采样回方瓦，图案本体不受影响。
        a, _ct, _cl = _trim_ref_frame(a, bg)
        # ⓪b【2026-10-26 R24】方化裁剪：trim 后若横纵差 ≤8px，把多余行
        #   从底部整条裁掉（前提：底部多余行是贯穿缝带——如白云岩底部
        #   残余缝 4 行，裁掉不伤斜杠；竖向拼接为"砖→缝"自然衔接，
        #   接缝厚度与内部缝一致）。避免非正方瓦片被强行缩放成正方而
        #   破坏 45° 阶梯斜杠（R22 遗留"斜线不直/短竖线"根因）。
        _h0, _w0 = a.shape[:2]
        if _h0 > _w0 and (_h0 - _w0) <= 8:
            _cut = _h0 - _w0
            _tail_ink = float((np.abs(a[-_cut:] - bg).sum(axis=2) > 60).mean())
            if _tail_ink > 0.85:  # 底部多余行确为贯穿缝带才裁
                a = np.ascontiguousarray(a[:-_cut])
        elif _w0 > _h0 and (_w0 - _h0) <= 8:
            # 列多余时从右裁（仅当右侧多余列近乎无墨，防误切真实纹理）
            _cut = _w0 - _h0
            _tail_ink = float((np.abs(a[:, -_cut:] - bg).sum(axis=2) > 60).mean())
            if _tail_ink < 0.02:
                a = np.ascontiguousarray(a[:, :-_cut])
        h, w = a.shape[:2]
        # ①【2026-10-23 R21 顺序修正】行相位 roll **先于** 外圈清理。
        #   原实现"先清框 → 后 roll"：被清成底色的边框行随后被 np.roll 搬进
        #   瓦片**内部** ⇒ 每个格子中间出现一条纯底色横带（用户反馈"灰岩和
        #   白云岩都有淡色不连续色带"）。改为先 roll 后清框，框永远留在外圈。
        _P, _O = _ref_row_phase(ref_file)[:2]
        _sh = (max(0, int(round(_O)) - int(_ct)) % h) if (_P and _O) else 0
        # ② 装饰外框判定（**真框线**判据）：外 2px 环墨迹率高 **且** 框内侧
        #   紧邻一圈几乎无墨迹（框与内容之间留空）。
        #   旧判据只看外 2px 环均值 > 0.5，实测会误判真实纹理：
        #     Limestone.png ring=0.5078 —— 底部 8 行是**真实砖缝带**、
        #                      右侧 2 列是**真实竖缝**；
        #     Dolomite.png  ring=1.0000 —— 顶部/底部是**真实贯穿粗黑带**；
        #   误清 ⇒ 真实纹理被切断 + 留下纯底色白带。
        #   实测 symbol/ 全部 11 张参考图均**不**满足新判据 ⇒ 全部原样保留。
        _ink = (np.abs(a - bg).sum(axis=2) > 60)
        _frame = None
        _r2 = _ring_ink(_ink, 2)
        if _r2.size and float(np.mean(_r2)) > 0.5:
            _r3 = _ring_ink(_ink, 3)
            _inn_n = int(_r3.size) - int(_r2.size)
            _inn_m = ((float(_r3.sum()) - float(_r2.sum())) / _inn_n
                      if _inn_n > 0 else 1.0)
            if _inn_m < 0.15:
                _frame = np.zeros((h, w), dtype=bool)
                _frame[:2] = True
                _frame[-2:] = True
                _frame[:, :2] = True
                _frame[:, -2:] = True
        # ③ 行相位 roll：首行 motif 顶到瓦片顶（不移位则跨岩性行线错半行）
        if _sh:
            a = np.roll(a, -_sh, axis=0)
            if _frame is not None:
                _frame = np.roll(_frame, -_sh, axis=0)
        # ④ 清框（仅真框线才清；mask 随 roll 搬移 ⇒ 框不会被搬进瓦片内部）
        if _frame is not None:
            a[_frame] = bg
        # ⑤ 缩放到 tpx（实体/图例同一 tpx，两端逐像素同源）
        # 【2026-10-23 R21】降采样核按 _SYMBOL_REF_RESAMPLE 注册表取：
        # 碳酸盐岩用 BOX 面积平均（无 LANCZOS 振铃 ⇒ 细线不断、底色不被
        # 污染）；其余维持 LANCZOS（锐利，点块型符号不稀释）。
        _kern = _SYMBOL_REF_RESAMPLE.get(str(ref_file), 'LANCZOS')
        _res = (Image.BOX if _kern == 'BOX' else Image.LANCZOS)
        if tpx and tpx > 0 and tpx != h:
            _tim = Image.fromarray(a.astype(np.uint8), 'RGB').resize(
                (tpx, tpx), _res)
            a = np.asarray(_tim).astype(np.float64)
        rgba = np.zeros((a.shape[0], a.shape[1], 4), dtype=np.float32)
        rgba[..., :3] = a / 255.0
        rgba[..., 3] = 1.0
        tile = rgba
    except Exception as exc:
        logger.warning('参考图整图瓦片加载失败 %s: %s', ref_file, exc)
    _lith_ink_tile_cache[key] = tile
    return tile


# 【2026-10-27 R26】矢量重绘注册岩性：参考图 motif 含细斜线且原生像素
# 宽度不足以承受"整页 150dpi 栅格→54px 设备格"降采样的岩性，直接在
# 最终显示像素矢量重绘（几何参数按参考图实测提取，见 _lith_vector_tile）。
# 仅注册岩性走此链路，其余 10 张参考图维持"原样瓦片"基线不动。
_SYMBOL_VECTOR = {'Dolomite.png'}


def _lith_vector_tile(ref_file, size_px, ss=8):
    """矢量重绘瓦片（仅 _SYMBOL_VECTOR 注册岩性）：按参考图实测几何在
    **最终显示设备像素**尺寸直接绘制（8x 超采样 → BOX 降采样 → nearest
    1:1 贴图）。

    白云岩（Dolomite.png 128px 实测）：
      - 水平缝：缝距 20.3px（取 6 行/瓦）、缝厚 4.5px；
      - 砖宽 58px（取 0.5 瓦宽 = 2 块/瓦），行间错缝半砖；
      - 斜缝：3 段阶梯、跨层高（缝到缝）、左倾总 Δx≈-7px、段宽 4px。
    底色 (0,191,207) / 笔画 (0,0,0) 均取自参考图众数色。
    返回 (h, w, 4) float32 RGBA（归一化 0-1）。
    """
    try:
        if isinstance(size_px, (tuple, list)):
            _w, _h = int(max(6, round(size_px[0]))), int(max(6, round(size_px[1])))
        else:
            _w = _h = int(max(6, round(size_px)))
        key = ('vec', str(ref_file), _w, _h)
        if key in _lith_ink_tile_cache:
            return _lith_ink_tile_cache[key]
        from PIL import Image, ImageDraw
        S = max(_w, _h)
        C = S * ss
        bg = (0, 191, 207)
        fg = (0, 0, 0)
        im = Image.new('RGB', (C, C), bg)
        dr = ImageDraw.Draw(im)
        _rows, _cols = 6, 2
        rowh = C / _rows
        seam = 0.037 * C          # 缝厚 4.5/122
        stroke = 0.040 * C        # 斜缝段宽 4/122（略加粗保证 54px 可辨）
        dx_step = 0.019 * C       # 每阶梯段左移（总 Δx≈7/122）
        # ① 水平缝（行边界居中，r=0/rows 的半缝与邻瓦互补 → 无缝平铺）
        for r in range(_rows + 1):
            y = r * rowh
            dr.rectangle([0, y - seam / 2.0, C, y + seam / 2.0], fill=fg)
        # ② 斜缝阶梯（跨层高，3 段左倾下行）
        for r in range(_rows):
            y0 = r * rowh + seam / 2.0
            y1 = (r + 1) * rowh - seam / 2.0
            sh = (y1 - y0) / 3.0
            phase = (r % 2) * 0.25 * C     # 行间错缝半砖
            k = -1
            while k * 0.5 * C + phase < C * 1.3:
                xj = phase + k * 0.5 * C
                for i in range(3):
                    xc = xj - i * dx_step
                    yc = y0 + i * sh
                    dr.rectangle([xc - stroke / 2.0, yc - sh * 0.08,
                                  xc + stroke / 2.0, yc + sh * 1.08], fill=fg)
                k += 1
        u8 = np.asarray(im.resize((_w, _h), Image.BOX)).astype(np.float32) / 255.0
        rgba = np.zeros((_h, _w, 4), dtype=np.float32)
        rgba[..., :3] = u8
        rgba[..., 3] = 1.0
        _lith_ink_tile_cache[key] = rgba
        return rgba
    except Exception as exc:
        logger.warning('矢量瓦片绘制失败 %s: %s', ref_file, exc)
        return None


def _axes_px_width(ax):
    """返回 axes 宽度（屏幕像素）；布局未完成时返回 None。"""
    try:
        fig = ax.get_figure()
        pos = ax.get_position()
        dpi = float(fig.dpi) or 100.0
        w_px = pos.width * fig.get_figwidth() * dpi
        return w_px if w_px > 1 else None
    except Exception:
        return None


def _axes_data_per_px(ax):
    """返回 (x数据/像素, y数据/像素)；坐标轴未完成布局时返回 None。

    图案间距以像素定义，因此同一物理间距在岩性道与 profile道完全一致，
    且不随道宽/道高拉伸变形。
    """
    try:
        fig = ax.get_figure()
        pos = ax.get_position()
        dpi = float(fig.dpi) or 100.0
        w_px = pos.width * fig.get_figwidth() * dpi
        h_px = pos.height * fig.get_figheight() * dpi
        if w_px <= 1 or h_px <= 1:
            return None
        x0, x1 = ax.get_xlim()
        y0, y1 = ax.get_ylim()
        if x1 == x0 or y1 == y0:
            return None
        return (x1 - x0) / w_px, (y1 - y0) / h_px
    except Exception:
        return None


def _lith_pattern_kind(lith_name):
    name = str(lith_name).lower().strip()
    # 【2026-10-19 机制化】无符号类：孔隙度/套管/空名/未知名/NaN → 'none'。
    # 任何路径对 'none' 都不画符号（核心返回空、图例只画底色框）——旧版
    # 未知名落 'image'→图片加载失败后：实体路径静默不画、图例路径掉默认
    # 分支画煤灰线，两路径行为不一致（"孔隙度图例有灰线"即此bug）
    if name in ('', 'none', 'blank', 'porosity', 'casing', '套管', 'nan'):
        return 'none'
    # 【2026-10-20 参考图墨迹机制】白云岩/硬石膏/石膏/盐岩/玄武岩 → 'ref'：
    # 符号几何取参考图墨迹瓦片（_SYMBOL_REF_IMAGE + _lith_ink_tile），优先于
    # 矢量覆盖——形状与 symbol/ 参考图逐形一致（用户要求，机制保证）
    if name in _SYMBOL_REF_IMAGE:
        return 'ref'
    # 【2026-10-16 用户要求】综合图岩性符号改矢量绘制，优先级高于图片瓦片：
    # 砂岩/泥岩沿用快速解释图的点/横线画法；灰岩=错缝砖块、白云岩=错缝斜砖块、
    # 硬石膏=错缝倒三角、盐岩=错缝L形；其余岩性（煤/玄武岩等）仍可用图片瓦片
    if name in _DOLO_NAMES:
        return 'slant_brick'
    if name in _ANHY_NAMES:
        return 'tri'
    if name in _SALT_NAMES:
        return 'ell'
    if name in _SAND_NAMES:
        return 'dots'
    if name in _SHALE_NAMES:
        return 'dash'
    if name in _LIME_NAMES:
        return 'brick'
    # 【2026-10-19 用户要求】火成岩/玄武岩 = 倒L形（Γ：顶横杠+左竖杠，
    # Basalt.bmp，红底）——矢量绘制，优先于图片瓦片判定
    if name in _BASALT_NAMES:
        return 'invL'
    if name in _COAL_NAMES:
        return 'coal'
    if name in LITHOLOGY_TO_SYMBOL:
        img, _ = _load_lithology_symbol(name)
        if img is not None:
            return 'image'
    # 【2026-10-19 机制化】未知名岩性不画符号（旧行为：实体不画/图例画灰线）
    return 'none'


# ---------------------------------------------------------------------------
# 【2026-10-19 统一·图例与实体同一核心】岩性符号几何核心
# 用户定案："绘制其实是图例的重复"——提取图例核心几何，道内实体（岩性道/
# profile道）与各类图例（LEGEND表/道头图例）都调用本函数后各自做坐标映射，
# 保证"全井一致、与符号整体一致"；折线互相独立，无跨特征连接/其他效果。
# ---------------------------------------------------------------------------
def _lith_pattern_core(kind, cx, cy, r_base=0, cw_px=None, ch_px=None):
    """岩性符号几何核心——返回格子坐标下的散点与独立折线。

    格子坐标：x∈[0,cx]（列）、y∈[0,cy]（行），y 向下=深度增大（与数据深度
    同向；图例映射时上下翻转）。1 格=1 单元格；cx/cy 可为小数（段区尺寸/
    单元格尺寸），特征自带边界守卫，不会画出格区。

    参数
    ----
    kind : dots/dash/brick/slant_brick/tri/invL/ell/coal
    cx, cy : 段区宽/高（单元格个数）
    r_base : 全局行相位锚——逐段连续绘制时传入，使段间错缝/错开接续
    cw_px, ch_px : 单元格屏幕像素尺寸（宽/高）。斜线45°/三角60°等屏幕
        等比几何按像素定义，不随图幅纵横比漂移；None 按正方格处理。

    返回 (pts, segs)
        pts  : [(x, y), ...]     散点（砂岩圆点，蜂窝交错）
        segs : [(xs, ys), ...]   独立折线，互不相连（无多余连接）

    【2026-10-19 机制化】全部几何比例从 _SYMBOL_GEOM[kind] 读取（单一几何
    定义源），本函数只实现生成逻辑、不持有任何几何常数——改符号只改注册表。
    """
    if kind == 'none':
        return [], []            # 无符号类：任何路径都不画（图例只画底色框）
    _G = _SYMBOL_GEOM.get(kind, {})
    if cw_px is None or cw_px <= 0:
        cw_px = 1.0
    if ch_px is None or ch_px <= 0:
        ch_px = 1.0
    _EPS = 1e-9
    pts, segs = [], []
    if kind == 'dots':
        # 砂岩 = 蜂窝交错圆点：偶行顶到两端、奇行错半格（位于相邻偶行两点
        # 正中间）——2026-09-29 用户参考图放大确认的最终口径
        r = 0
        while (r + 0.5) <= cy + _EPS:
            stag = _G.get('stagger', 0.5) if ((r_base + r) % 2) else 0.0
            c = 0
            while (c + 0.5 + stag) <= cx + _EPS:
                pts.append((c + 0.5 + stag, r + 0.5))
                c += 1
            r += 1
    elif kind == 'dash':
        # 泥岩 = 行中标横短线（半宽 0.32 格，裁剪到格区内）
        r = 0
        while (r + 0.5) <= cy + _EPS:
            c = 0
            while (c + 0.5) <= cx + _EPS:
                _hw = _G.get('half_w', 0.32)
                xa = max(c + 0.5 - _hw, 0.0)
                xb = min(c + 0.5 + _hw, cx)
                if xb - xa > _EPS:
                    segs.append(([xa, xb], [r + 0.5, r + 0.5]))
                c += 1
            r += 1
    elif kind == 'brick':
        # 灰岩 = 错缝砖墙：横缝在行界线、竖缝纵贯整行（砖宽 2 格）、奇偶行
        # 错开半砖——与 lith281.bmp/Limestone.png 一致
        r = 0
        while r <= cy + _EPS:
            zt = float(r)
            zb = min(r + 1.0, cy)
            if r >= 1:
                segs.append(([0.0, cx], [zt, zt]))      # 排间横缝（行界线）
            off = _G.get('brick_w', 2.0) / 2.0 if ((r_base + r) % 2) else 0.0
            xj = off
            while xj <= cx + _EPS:
                if xj > _EPS and (cx - xj) > _EPS:      # 贴边缝不画（有边框）
                    segs.append(([xj, xj], [zt, zb]))   # 竖缝纵贯整行
                xj += _G.get('brick_w', 2.0)
            r += 1
    elif kind == 'slant_brick':
        # 白云岩 = 行间横缝 + 行中短斜线（╱ 悬空不触上下横缝），行间错开
        # 半砖，无竖缝——以 Dolomite.png 为准；斜线屏幕 45°（hx/hz 像素等距）
        # 【2026-10-19 用户要求】斜线 span 由 0.80 行收窄到 0.56 行（上下各留
        # 0.22 行间隙）——旧版斜线端点离横缝仅 0.1 行(≈0.9px)，线宽半覆盖后
        # 视觉粘连成连通 zigzag（"上下的斜线连在一块"）
        hz = _G.get('hz', 0.28)                   # 斜线半高（格）
        hx = hz * (ch_px / cw_px)                 # 屏幕45°：hx_px=hz_px
        r = 0
        while (r + 0.5) <= cy + _EPS:
            if r >= 1:
                segs.append(([0.0, cx], [float(r), float(r)]))
            off = 1.0 if ((r_base + r) % 2) else 0.0
            xc = off + _G.get('brick_w', 2.0) / 2.0  # 斜线在砖中（偶数行1,3,5…）
            while xc <= cx + _EPS:
                if (xc - hx) > _EPS and (xc + hx) < (cx - _EPS):
                    segs.append(([xc - hx, xc + hx],
                                 [r + 0.5 + hz, r + 0.5 - hz]))
                xc += _G.get('brick_w', 2.0)
            r += 1
    elif kind == 'tri':
        # 硬石膏 = 无底倒三角（∧，无底边），行间错开半格；
        # 顶角 60°（hw=angle_k·腿高 × ch/cw，屏幕等比不漂移）。
        # 纵向【2026-10-19 用户定案】等距闭合：顶边距=行间隙=底边距。
        # 横向【2026-11-03 用户修复】两行作为**整体居中簇**：
        #   - 偶数行中心集 {e₀, e₀+S, e₀+2S, …}，奇数行中心集 {eᵢ+0.5}
        #     → 上下行错开半格；
        #   - 行数 N 由最紧约束（奇数行末三角右边界）决定，保证两行相同；
        #   - 簇整体以 cx/2 为中心对称 → 左右空隙相等、所有三角等间距。
        rows_n = max(1, int(round(cy)))
        py = cy / rows_n                                # 实际行距（格）
        th = _G.get('leg_frac', 0.5) * py               # 腿高（格）
        g = (cy - rows_n * th) / (rows_n + 1.0)         # 纵向等距闭合
        hw = _G.get('angle_k', 0.577) * th * (ch_px / cw_px)  # 屏幕顶角 60°

        # --- 横向：整体居中簇 ---
        S = 2.0                                         # 相邻三角中心间距（格）
        # 整体最紧约束来自奇数行末三角右边界 = e₀ + (N-1)S + 0.5 + hw ≤ cx，
        # 簇居中要求 pad_h = cx/2 - (整体范围宽)/2，代入 N 解：
        N = max(1, int(math.floor((cx - 0.5 - 2.0 * hw) / S)) + 1)
        # 首三角中心 e₀：簇整体中心落在 cx/2 → (e₀ + (e₀ + (N-1)S + 0.5))/2 = cx/2
        e0 = cx / 2.0 - (N - 1) * S / 2.0 - 0.25

        for kk in range(rows_n):
            za = (kk + 1) * g + kk * th                 # 尖点（上/浅）
            zb = za + th                                # 两腿端（下/深）
            is_odd = ((r_base + kk) % 2) != 0
            x_off = 0.5 if is_odd else 0.0
            for i in range(N):
                xc = e0 + i * S + x_off
                # 防御守卫（极端小 cx 或大 hw 时个别三角可能越界）
                if (xc - hw) >= -_EPS and (xc + hw) <= (cx + _EPS):
                    segs.append(([xc - hw, xc, xc + hw],
                                 [zb, za, zb]))
    elif kind == 'invL':
        # 火成岩/玄武岩 = 倒L形（Γ：顶横杠+左竖杠，Basalt.bmp），红底由
        # 背景色提供；行间错开半格，杠间不相连
        # 【2026-10-19 用户定案】短横线在上、长竖线在左（Basalt.bmp 实测：
        # 横杠 4/8 周期、竖杠 5/8 周期；旧版 gw=0.9/gh=0.55 比例画反）
        gw = _G.get('gw', 0.5)                          # 顶横杠宽（格）——短横
        gh = _G.get('gh', 0.65)                         # 竖杠高（格）——长竖
        r = 0
        while (r + 0.5) <= cy + _EPS:
            ztop = r + _G.get('top_pad', 0.05)
            stag = 0.5 if ((r_base + r) % 2) else 0.0
            c = 0
            while (c + stag) <= (cx + 1.0):
                xc = c + stag
                if (xc + gw) <= (cx + _EPS):
                    segs.append(([xc, xc + gw], [ztop, ztop]))       # 顶横杠
                    segs.append(([xc, xc],                           # 左竖杠
                                 [ztop, min(ztop + gh, cy)]))
                c += 2
            r += 1
    elif kind == 'ell':
        # 盐岩 = 错开L形（竖边+底部右横边），行间错开半格
        vh = _G.get('vh', 0.85)
        hw = _G.get('hw', 0.6)
        r = 0
        while (r + 0.5) <= cy + _EPS:
            stag = 0.5 if ((r_base + r) % 2) else 0.0
            c = 0
            while (c + stag) <= (cx + 1.0):
                xc = c + stag
                if (xc + hw) <= (cx + _EPS):
                    yb = min(r + 0.5 + vh, cy)
                    segs.append(([xc, xc, xc + hw], [r + 0.5, yb, yb]))
                c += 2
            r += 1
    else:
        # coal：行中横线（灰色，由绘制端着色）
        # 【2026-10-20 机制护栏】只有 kind=='coal' 走此分支；未知/ref 等
        # 未注册 kind 一律不画（防止参考图加载失败时冒充煤横线——玄武岩
        # 图例"横线拉伸"即此 bug 的实际表现）
        if kind != 'coal':
            return [], []
        r = 0
        _x0 = _G.get('x0_frac', 0.15) * cx
        _x1 = _G.get('x1_frac', 0.85) * cx
        while (r + 0.5) <= cy + _EPS:
            segs.append(([_x0, _x1], [r + 0.5, r + 0.5]))
            r += 1
    return pts, segs


def _lith_pattern_points(ax, lith_name, z0, z1, x0, x1, tile_origin=None):
    """生成统一岩性符号的坐标点（按**像素**等间距，天然有界、不会拉伸变形）。

    【2026-10-19 统一】几何走 _lith_pattern_core（图例与实体同一核心），
    本函数只负责：像素等距单元格（dx/dy）→ 格子数（cx/cy）→ 行相位全局
    锚定（r_base）→ 格子坐标映射回数据坐标。

    返回 (kind, xs, ys)（xs/ys 以 NaN 分隔各独立折线）
    tile_origin : 全局深度锚点（profile道逐行条带调用时传入）——矢量符号的
        行相位按绝对深度计算，使相邻条带间错缝/错开接续，不会每条带都从
        第0行重来（与图片瓦片同一锚定语义）。
    """
    kind = _lith_pattern_kind(lith_name)
    if kind in ('image', 'ref'):
        return kind, [], []
    scale = _axes_data_per_px(ax)
    x0d = max(x1 - x0, 1e-9)
    z0d = max(z1 - z0, 1e-9)
    if scale is None:
        # 退化情形：直接在数据空间取有限行列（最多 60×120），保证不会点位爆炸
        dx = x0d / 60.0
        dy = z0d / 120.0
    else:
        xpi, ypi = abs(scale[0]), abs(scale[1])   # 深度轴常反向(y1<y0)，取绝对值
        pitch = _lith_pitch_px(kind)      # 与图例/全程序同一来源（机制化）
        dx = max(pitch * xpi, x0d / LITH_MAX_COLS)
        dy = max(pitch * ypi, z0d / LITH_MAX_ROWS)
    cx = x0d / dx
    cy = z0d / dy
    # 行相位全局锚定：tile_origin 给定时按绝对深度推算首行行号，
    # 使逐行条带（profile道）间错缝/错开接续
    r_base = 0
    if tile_origin is not None and dy > 1e-12:
        r_base = int(math.floor((z0 - tile_origin) / dy + 1e-6))
    # 单元格屏幕像素尺寸（dx=pitch·xpi、dy=pitch·ypi → 除回去即 pitch；
    # 触发防御上限时取实际值，保斜线45°/三角60°屏幕等比）
    if scale is not None and abs(scale[0]) > 0 and abs(scale[1]) > 0:
        cw_px = dx / abs(scale[0])
        ch_px = dy / abs(scale[1])
    else:
        cw_px = ch_px = None      # 退化：核心按正方格处理
    pts, segs = _lith_pattern_core(kind, cx, cy, r_base=r_base,
                                   cw_px=cw_px, ch_px=ch_px)
    xs, ys = [], []
    for (u, v) in pts:
        xs.append(x0 + u * dx)
        ys.append(z0 + v * dy)
    for (us, vs) in segs:
        for u, v in zip(us, vs):
            xs.append(x0 + min(max(u, 0.0), cx) * dx)     # 裁到段内（防御）
            ys.append(z0 + min(max(v, 0.0), cy) * dy)
        xs.append(np.nan)
        ys.append(np.nan)
    return kind, xs, ys


def _plot_lith_points(ax, kind, xs, ys, zorder=10):
    if not len(xs):
        return
    _st = _lith_style(kind)      # 与图例/全程序同一来源（机制化）
    # 【2026-10-19 机制化】snap=False：NaN 复合路径 mpl 本就不 snap（带 AA），
    # 图例端每条独立路径默认 snap（硬边）——显式统一关闭，两端 AA 行为一致
    if kind == 'dots':
        ax.plot(xs, ys, 'o', color=_st['color'], ms=_st['dot_ms'], mew=_st['dot_mew'],
                linestyle='none', zorder=zorder, snap=False)
    else:
        ax.plot(xs, ys, '-', color=_st['color'], lw=_st['lw'], zorder=zorder,
                snap=False)


def draw_lithology_pattern(ax, lith_name, z0, z1, x0=0.0, x1=None,
                           fill_bg=True, bg_color=None, zorder=10,
                           tile_origin=None, clip_patch=None):
    """**统一**岩性符号绘制入口：岩性道、profile道、图例方框都调用本函数。

    参数
    ----
    ax : matplotlib Axes
    lith_name : 岩性名（英文小写或中文）
    z0, z1 : 深度区间（z0 小、z1 大）
    x0, x1 : 道内水平范围（数据坐标）
    fill_bg : 是否绘制背景色
    bg_color : 自定义背景色（profile道按矿物配色时传入）
    tile_origin : 图片瓦片网格全局锚点（绝对深度）。矢量/image 类 None 时锚定
        z0（与旧行为一致）；ref 类 None 时锚定绝对深度 0（行线跨段全局对齐，
        2026-10-20 行相位规则）；剖面道逐行带调用时传全局锚点，使相邻行带
        接续同一瓦片网格，图案连续不重复。
    clip_patch : matplotlib PathPatch（data 坐标），可选
        【2026-10-30 R50】显式可见区域多边形：矿物带/余量带整段绘制时传
        逐点 bounds 线性多边形（_lith_clip_path），锯齿边界保留且符号不越
        界。None=默认矩形 [x0,x1]×[z0,z1]。

    【2026-10-30 R49 防复发不变量】（违反任何一条都会复活 R48 类"大面积
    只有底色/一行有一行没有"的斑驳，改动渲染链路后必须先过
    _test_symbol_texture.py 门禁再出图）：
      1) ref/brick/slant_brick 类一律整段一次调用（允许任意切分——相位由
         全局网格 g0 保证），**严禁**在渲染内部按段边界裁剪瓦片 extent
         （R48 根因）；
      2) 全图所有调用统一传 tile_origin=图幅 depth_min（两道的
         _tile_anchor），行线跨道对齐，image/vector 类不按段顶重启相位；
      3) 分段唯一源 _contiguous_lith_runs（岩性道与 PROFILE 道共用）；
      4) 符号行间距均匀性由 _test_symbol_texture.py 像素级自动检测。
    """
    if x1 is None:
        x1 = SYMBOL_X_EXTENT
    if (x1 - x0) <= 0 or (z1 - z0) <= 0:
        return
    # 【2026-10-09 公英制自适应】符号平铺间距按深度单位换算：
    # 米井 TILE_DEPTH_M=1.0m，英尺井换算为 1/0.3048=3.2808ft
    _du_now = DEPTH_UNIT if DEPTH_UNIT != 'auto' else 'm'
    tile_span = TILE_DEPTH_M if _du_now == 'm' else TILE_DEPTH_M / 0.3048
    name = str(lith_name).lower()
    if fill_bg:
        ax.fill_betweenx([z0, z1], x0, x1,
                         color=bg_color or _lith_bg_color(name),
                         alpha=0.95, zorder=zorder - 1)
    kind, xs, ys = _lith_pattern_points(ax, name, z0, z1, x0, x1,
                                        tile_origin=tile_origin)
    if kind == 'ref':
        # 【2026-10-20 参考图墨迹机制】参考图墨迹瓦片按正方格铺排：
        # 格距 = _SYMBOL_PITCH['ref'] 屏幕像素（与矢量同一间距机制），行相位
        # 全局锚定 tile_origin（与图片瓦片同一锚定语义）；缩放瓦片与图例
        # 同一 tpx（=格距），保证实体=图例逐像素一致。
        ref = _SYMBOL_REF_IMAGE.get(name)
        tile = _lith_ink_tile(ref) if ref else None
        if tile is None:
            return
        scale = _axes_data_per_px(ax)
        # 【2026-10-22】瓦片横纵尺寸可不同（原生 motif 单元模式）：dx 用瓦片
        # 宽、dy 用瓦片高 ⇒ 泥岩横线/砂岩点阵各自保持参考图比例且疏密可调。
        _tw, _th = _lith_ref_tile_size(ref)
        x0d = max(x1 - x0, 1e-9)
        z0d = max(z1 - z0, 1e-9)
        # 【2026-10-23 R21】瓦片**栅格**边长：原生 motif 单元模式按单元像素；
        # 其余按 min(原生, 格距×SS)（见 _lith_ref_raster）。栅格只影响"细节
        # 密度"，dx/dy 仍按格距像素算 ⇒ 符号物理尺寸与用户已确认口径不变。
        _tpx = (int(round(_tw)) if str(ref) in _SYMBOL_REF_UNIT
                else _lith_ref_raster(ref))
        if scale is not None:
            dx = max(_tw * abs(scale[0]), x0d / LITH_MAX_COLS)
            # 【R33】格距只按设备像素密度（原生 motif 行高），不再随段高
            # 放大——旧 dy=max(..., z0d/LITH_MAX_ROWS) 对厚泥岩长段把横线
            # 间距放大（XIMENIA-5 厚泥岩段横线周期 8pt vs 互层段 4pt，
            # 用户反馈"1807m/1997m 以下泥岩符号明显不一样"）。内存防护
            # 由下方按行分块渲染承担。
            # 【2026-10-30 R57d 修订】薄层不再纵向压缩：保持全局网格
            # 正常 dy（行距与厚层恒定一致，铁律 #3/#7），可见性交给
            # clip_path 裁到薄层顶底（不变量 #4）——薄层内显示被边界自然
            # 裁切的完整砖行纹理，绝不压缩行距。
            dy = _th * abs(scale[1])
        else:
            dx = x0d / 12.0
            dy = z0d / 12.0
        # 【2026-10-20 行相位规则】默认锚定绝对深度 0（非段顶）：同一道内
        # 相邻段/相邻岩性的行线落在同一全局网格上，跨段接续对齐（配合瓦片
        # 行相位对齐与"格距=N行×统一行高"）；tile_origin 显式传入时以其为准。
        _org = 0.0 if tile_origin is None else float(tile_origin)
        # 【2026-10-26 R22】列相位全局锚定 x=0：profile 道按 bounds 漂移切分
        #   的子段各自从自身 x0 起排瓦片 → 段界竖缝/砖缝水平错位（用户反馈
        #   "错开的竖线"）。统一锚定 x=0 后同道内所有段共享同一列网格。
        _x_org = 0.0
        gx0 = _x_org + math.floor((x0 - _x_org) / dx + 1e-9) * dx
        g0 = _org + math.floor((z0 - _org) / dy + 1e-9) * dy
        n_rows = max(1, int(math.ceil((z1 - g0) / dy - 1e-9)))
        n_cols = max(1, int(math.ceil((x1 - gx0) / dx - 1e-9)))
        # 【R33】删除"巨型段放大格距"防御（_f 倍增）：同一符号在任意
        # 厚度井段格距必须一致（与参考图逐形一致铁律）。内存防护由下方
        # 按行分块渲染承担（每块行数受 _LITH_REF_MAX_PIX 约束）。
        # 【2026-10-26 R25】_SYMBOL_REF_RASTER 覆盖图(白云岩)设备1:1模式:
        # 瓦片阵列按**最终显示设备像素数**预采样(PIL BOX), imshow 用
        # nearest 1:1 贴图 —— 消除 mpl antialiased 二次重采样把 2px 斜杠
        # 糊成 ~1px 灰线(整页 150dpi 栅格下 122px 阵列压到 54px 格的
        # 必然结果, 用户反馈"斜线不直/短竖线")。其余参考图维持原链路。
        if str(ref) in _SYMBOL_VECTOR and scale is not None:
            # R26 矢量岩性: 按最终显示设备像素直接重绘(降采样链路对细斜线
            # motif 无解, 见 _lith_vector_tile), nearest 1:1 贴图。
            _dev_w = max(8.0, dx / abs(scale[0]))
            _dev_h = max(8.0, dy / abs(scale[1]))
            _tile = _lith_vector_tile(ref, (_dev_w, _dev_h))
            _im_interp = 'nearest'
        elif str(ref) in _SYMBOL_REF_RASTER and scale is not None:
            _dev_px = (dx / abs(scale[0]) + dy / abs(scale[1])) / 2.0
            _tile = _lith_ink_tile(ref, tpx=int(max(8, round(_dev_px))))
            _im_interp = 'nearest'
        else:
            _tile = _lith_ink_tile(ref, tpx=_tpx)
            # 【R67c】砂/泥 motif 单元瓦片 1:1 硬边贴图：antialiased 在
            # 最终 150dpi 栅格下二次重采样（R25 同症状）——1-2px 的短线/
            # 点被亚像素相位交替成大小深浅不一。整图参考瓦片维持原口径。
            _im_interp = ('nearest' if str(ref) in _SYMBOL_REF_UNIT
                          else 'antialiased')
        if _tile is None:
            return
        # 【2026-10-23 R21】栅格换算一律用**实际瓦片像素数**（_hpx/_vpx），
        # 不再假设"栅格边长 = 格距像素"（高分辨率栅格后二者已不同）。
        _hpx = int(_tile.shape[1])
        _vpx = int(_tile.shape[0])
        # 【R33】按行分块渲染：每块行数受 _LITH_REF_MAX_PIX 约束，格距
        # 恒定不变；块间共享全局网格（g0 行相位锚定 + gx0 列锚）→ 跨块
        # 图案无缝接续。精确裁剪仍以 gx0 为基准（R22），clip_path 限定段区。
        from matplotlib.patches import Rectangle as _Rect
        # 【2026-10-30 R50】clip_patch：调用方传逐点边界多边形时直接使用
        # （矿物带/余量带整段绘制，可见性精确到锯齿边界）；默认矩形段。
        _clip = (clip_patch if clip_patch is not None else
                 _Rect((x0, z0), x1 - x0, z1 - z0, transform=ax.transData))
        _cap_rows = max(16, int(_LITH_REF_MAX_PIX /
                                max(1, n_cols * max(1, _tpx) * max(1, _tpx))))
        _k_a = max(0, int(math.floor((z0 - g0) / dy - 1e-9)))
        _k_b = max(_k_a + 1, int(math.ceil((z1 - g0) / dy + 1e-9)))
        try:
            _ka = _k_a
            while _ka < _k_b:
                _kb = min(_ka + _cap_rows, _k_b)
                _z0c = g0 + _ka * dy
                _nr = _kb - _ka
                big = np.tile(_tile, (_nr, n_cols, 1))
                _cpx = min(big.shape[1], max(1, int(round(
                    (x1 - gx0) / dx * _hpx))))
                big = big[:, :_cpx]
                # 【2026-10-30 R48 相位修复】extent 必须**原样覆盖完整格行**
                # [_z0c, _z0c+_nr*dy]，可见性交给 clip_path——旧逻辑把 extent
                # 按 z0/z1 裁剪（_rpx），瓦片阵列第0行（瓦片顶砖行）被锚到
                # 段边界 z1 而非全局网格边界：段高<1 个瓦片格（灰岩≈1.3m/
                # 白云岩≈2m）时每个薄片段都显示"瓦片顶部同一砖行"或空切片
                # ⇒ PROFILE 道矿物带（漂移切分子段）与岩性道薄互层（交界处）
                # 呈"大多只有底色、砖纹成孤立条纹"的斑驳（111D 用户反馈）。
                # 相位由全局网格 g0/_k_a 保证，段内可见部分落在正确瓦片行。
                im = ax.imshow(big,
                               extent=[gx0, gx0 + _cpx / float(_hpx) * dx,
                                       _z0c + _nr * dy, _z0c],
                               aspect='auto', interpolation=_im_interp,
                               zorder=zorder, snap=False)
                im.set_clip_path(_clip)
                _ka = _kb
        except Exception as exc:
            logger.warning('ref 墨迹瓦片实体绘制失败 %s: %s', name, exc)
        return
    if kind == 'image':
        img, _ = _load_lithology_symbol(name)
        if img is None:
            return
        try:
            from PIL import Image
            img_pil = Image.fromarray((img * 255).astype(np.uint8)
                                      if img.max() <= 1.0 else img.astype(np.uint8))
            img_pil = img_pil.resize((SYMBOL_TILE_PX, SYMBOL_TILE_PX), Image.NEAREST)
            tile = np.array(img_pil) / 255.0
        except Exception:
            tile = img
        # 【2026-10-15】瓦片网格锚定：默认锚定段顶(z0)——与旧行为一致；
        # 剖面道逐行带调用时传全局 tile_origin，使相邻行带接续同一瓦片网格，
        # 图案连续不出现重复顶条
        _org = z0 if tile_origin is None else tile_origin
        k0 = math.ceil((z0 - _org) / tile_span - 1e-9)
        k1 = math.floor((z1 - _org) / tile_span + 1e-9)
        for k in range(k0, k1 + 1):
            t0 = _org + k * tile_span
            t1 = t0 + tile_span
            lo = max(t0, z0)
            hi = min(t1, z1)
            if hi - lo <= 1e-9:
                continue
            if t0 >= z0 - 1e-9 and t1 <= z1 + 1e-9:
                ax.imshow(tile, extent=[x0, x1, t1, t0],
                          aspect='auto', interpolation='nearest',
                          clip_on=True, zorder=zorder)
            else:
                r_top = max(0, int(round((lo - t0) / tile_span * SYMBOL_TILE_PX)))
                r_bot = min(SYMBOL_TILE_PX,
                            max(r_top + 1, int(round((hi - t0) / tile_span * SYMBOL_TILE_PX))))
                ax.imshow(tile[r_top:r_bot, :, :], extent=[x0, x1, hi, lo],
                          aspect='auto', interpolation='nearest',
                          clip_on=True, zorder=zorder)
        return
    _plot_lith_points(ax, kind, xs, ys, zorder=zorder)


def _draw_pattern_seg(ax, lname, kind, z0, z1_full, z1_clip, x0, x1, dy,
                      tile_anchor, clip_patch):
    """矿物带/余量带子段纹理绘制（R57d 薄层完整纹理 + R56 逐点化资格）。

    - kind=='ref'（白云岩/灰岩参考图墨迹）：薄层不再只留底色——保持全局
      网格（正常 dy，行距与厚层**恒定一致**，铁律 #3/#7），以 clip 裁到
      薄层顶底，薄层内显示被边界自然裁切的**完整砖行纹理**，绝不纵向压缩
      （不变量 #4：extent 覆盖完整格行、可见性交给 clip_path）。只要子段
      有正深度即绘制。
    - kind!='ref'（brick/slant_brick 矢量）：维持原 0.8*dy 口径
      （薄层仍只留底色），不改动既有图面。
    返回 bool 是否绘制（不影响调用方游标推进）。
    """
    if kind == 'ref':
        if z1_clip - z0 > 0:
            draw_lithology_pattern(ax, lname, z0, z1_full, x0=x0, x1=x1,
                                   fill_bg=False, zorder=10,
                                   tile_origin=tile_anchor,
                                   clip_patch=clip_patch)
            return True
        return False
    if z1_full - z0 >= 0.8 * dy:
        draw_lithology_pattern(ax, lname, z0, z1_full, x0=x0, x1=x1,
                               fill_bg=False, zorder=10,
                               tile_origin=tile_anchor, clip_patch=clip_patch)
        return True
    return False


def _place_legend_tile(fig, big, x0, y0, w, h, zorder):
    """把已铺好的图例瓦片数组贴入 fig 坐标系的方框（BboxImage 路径）。"""
    from matplotlib.image import BboxImage
    from matplotlib.transforms import Bbox

    def _bbox_px(renderer, _fx=x0, _fy=y0, _fw=w, _fh=h):
        _cw, _ch = renderer.get_canvas_width_height()
        return Bbox([[_fx * _cw, _fy * _ch],
                     [(_fx + _fw) * _cw, (_fy + _fh) * _ch]])
    bbox_img = BboxImage(_bbox_px, zorder=zorder,
                         interpolation='nearest', origin='upper')
    bbox_img.set_data(big)
    fig.add_artist(bbox_img)


def draw_lithology_pattern_fig(fig, lith_name, x0, y0, w, h,
                               bg_color=None, zorder=6002, pitch_px=None,
                               motif=False):
    """在图形坐标系(fig.transFigure)内绘制统一岩性符号——图例方框专用。

    【2026-10-19 统一】几何与道内实体同一核心：本函数按方框**实际像素**
    尺寸换算行列数后调用 _lith_pattern_core，再做 fig 坐标映射（y 翻转，
    第0行在方框顶部=道内段顶）——图例即实体的重复，两处零偏差、无多余
    连接。间距按岩性类别取（dots=LITH_PATTERN_PITCH_PX、其余=
    LITH_PATTERN_PITCH_PX_DASH），与道内实体完全同一套；pitch_px 参数
    仅为兼容旧调用保留（dots 类取值一致）。

    【2026-10-19 修复】①name=='blank'（孔隙度图例）只画底色方框即返回，
    不再落进默认分支画出灰横线；②砂岩圆点补 mew=0（与实体 _plot_lith_points
    同口径）——旧版默认 markeredgewidth=1pt 使点径 1+1=2pt≈点距，图例小框内
    点粘连呈"大小不一致"；③motif=True：微框（如 LAS 信息区 40×7.5pt swatch）
    固定 4×2 格单 motif，按像素铺排会在微框内退化成不可辨认的碎片。
    """
    name = str(lith_name).lower()
    kind = _lith_pattern_kind(name)
    from matplotlib.lines import Line2D
    if bg_color is not None:
        fig.add_artist(plt.Rectangle((x0, y0), w, h, transform=fig.transFigure,
                                     facecolor=bg_color, edgecolor='black',
                                     lw=0.5, zorder=zorder - 1))
    if kind == 'none':
        return          # 孔隙度/套管/未知名：只画底色框（机制化，全路径同行为）
    if kind == 'ref':
        # 【2026-10-20 参考图墨迹机制】图例 = 实体的重复：同一墨迹瓦片、
        # 同一格距（_SYMBOL_PITCH['ref']）、同一缩放 tpx，铺排后 BboxImage
        # 贴入方框。motif 微框（LAS 信息区）：格子=框高，单行按宽铺排。
        ref = _SYMBOL_REF_IMAGE.get(name)
        tile = _lith_ink_tile(ref) if ref else None
        if tile is not None:
            from matplotlib.image import BboxImage
            from matplotlib.transforms import Bbox
            _dpi = float(fig.dpi or 150)
            _w_px = max(1.0, w * fig.get_figwidth() * _dpi)
            _h_px = max(1.0, h * fig.get_figheight() * _dpi)
            # 【2026-10-22】原生 motif 单元模式（砂/泥）：图例与实体用**同一**
            # 单元瓦片、同一 tw/th ⇒ 图例即实体的重复，两端零偏差。
            _unit = _SYMBOL_REF_UNIT.get(str(ref))
            if _unit:
                _tw, _th = _lith_ref_tile_size(ref)
                _rows = max(1, int(math.ceil(_h_px / _th - 1e-9)))
                _cols = max(1, int(math.ceil(_w_px / _tw - 1e-9)))
                _tile = _lith_ink_tile(ref)
                if _tile is not None:
                    big = np.tile(_tile, (_rows, _cols, 1))
                    _rpx = max(1, min(big.shape[0], int(round(_h_px))))
                    _cpx = max(1, min(big.shape[1], int(round(_w_px))))
                    big = big[:_rpx, :_cpx]
                    _place_legend_tile(fig, big, x0, y0, w, h, zorder)
                    return
            if motif:
                _cell = float(np.clip(_h_px, 8.0, 48.0))
            else:
                _cell = _lith_ref_pitch(ref)       # 与实体同一格距（机制化）
            # 【2026-10-26 R25】小框缩略模式: 框高不足一个格距时, 把**整张
            # 瓦片**单次 BOX 采样到框设备像素(全部 motif 行可见, 与参考图
            # 缩略观感一致), 替代旧"裁角+二次重采样"链(碎斜线/短竖线/
            # 行残缺, 用户反馈图头图例白云岩不可辨)。
            if (not motif) and _h_px < _cell * 0.75:
                _tw2 = max(4, int(round(_w_px)))
                _th2 = max(4, int(round(_h_px)))
                if str(ref) in _SYMBOL_VECTOR:
                    # R26 矢量岩性: 按框设备像素直接绘制(整瓦二次缩样会把
                    # 细斜缝再稀释一次, 图例小样必须与实体同一矢量链路)
                    _tarr = _lith_vector_tile(ref, (_tw2, _th2))
                else:
                    _tarr = _lith_ink_tile(ref)
                if _tarr is not None:
                    from PIL import Image as _PILImg
                    if (str(ref) in _SYMBOL_VECTOR
                            and _tarr.shape[0] == _th2
                            and _tarr.shape[1] == _tw2):
                        _mini = np.clip(_tarr[..., :3], 0.0, 1.0)
                    else:
                        _u8 = (np.clip(_tarr[..., :3], 0.0, 1.0)
                               * 255).astype(np.uint8)
                        _mini = np.asarray(
                            _PILImg.fromarray(_u8, 'RGB').resize(
                                (_tw2, _th2), _PILImg.BOX)).astype(
                                    np.float32) / 255.0
                    _alpha = np.ones(_mini.shape[:2] + (1,),
                                     dtype=np.float32)
                    big = np.concatenate([_mini, _alpha], axis=2)

                    def _bbox_px(renderer, _fx=x0, _fy=y0,
                                 _fw=w, _fh=h):
                        _cw, _ch = renderer.get_canvas_width_height()
                        return Bbox([[_fx * _cw, _fy * _ch],
                                     [(_fx + _fw) * _cw,
                                      (_fy + _fh) * _ch]])
                    bbox_img = BboxImage(_bbox_px, zorder=zorder,
                                         interpolation='nearest',
                                         origin='upper')
                    bbox_img.set_data(big)
                    fig.add_artist(bbox_img)
                    return
            _rows = max(1, int(math.ceil(_h_px / _cell - 1e-9)))
            _cols = max(1, int(math.ceil(_w_px / _cell - 1e-9)))
            # 【2026-10-23 R21】图例与实体道用**同一栅格规格**
            # （_lith_ref_raster：min(原生, 格距×SS)）⇒ 两端同一张瓦片、
            # 同一图案；BboxImage 按框尺寸重采样，PNG/PDF 均可辨。
            # 【R21-4】motif 微框例外：motif 语义是"框里显示**一个** motif"，
            # _cell=框高像素，_tpx 必须等于 _cell 才与框 1:1（否则整张参考图被
            # 缩进框里，与实体道单 motif 不一致）。
            _tpx = (max(8, int(round(_cell))) if motif
                    else _lith_ref_raster(ref))
            if str(ref) in _SYMBOL_VECTOR:
                # R26 矢量岩性: 按格距设备像素绘制, BboxImage nearest 1:1
                _tile = _lith_vector_tile(ref, max(8, int(round(_cell))))
            else:
                _tile = _lith_ink_tile(ref, tpx=_tpx)
            if _tile is not None:
                _hpx_t = int(_tile.shape[1])
                _vpx_t = int(_tile.shape[0])
                big = np.tile(_tile, (_rows, _cols, 1))
                _rpx = max(1, min(big.shape[0],
                                  int(round(_h_px / _cell * _vpx_t))))
                _cpx = max(1, min(big.shape[1],
                                  int(round(_w_px / _cell * _hpx_t))))
                big = big[:_rpx, :_cpx]

                def _bbox_px(renderer, _fx=x0, _fy=y0, _fw=w, _fh=h):
                    _cw, _ch = renderer.get_canvas_width_height()
                    return Bbox([[_fx * _cw, _fy * _ch],
                                 [(_fx + _fw) * _cw, (_fy + _fh) * _ch]])
                bbox_img = BboxImage(_bbox_px, zorder=zorder,
                                     interpolation=('nearest'
                                                    if str(ref) in _SYMBOL_VECTOR
                                                    else 'antialiased'),
                                     origin='upper')
                bbox_img.set_data(big)
                fig.add_artist(bbox_img)
                return
    # 【2026-10-15 用户要求】图片符号岩性：图例方框内铺符号图片（与道内瓦片同源），
    # 不再用线条画法；无图片可用时才落到下方线条分支
    if kind == 'image':
        img, _ = _load_lithology_symbol(name)
        if img is not None:
            from matplotlib.image import BboxImage
            from matplotlib.transforms import Bbox
            # 【2026-10-16 修复】mpl 3.11 BboxImage.get_window_extent 直接返回
            # 构造 bbox（不应用 transform），make_image 又把它当**显示像素**并
            # 除以画布尺寸——fig 分数坐标 bbox 变成亚像素框导致图例图片全部
            # 不可见。改为传以 renderer 为参的 callable，在渲染期换算成像素
            # 坐标（make_image 内部再除回画布尺寸=归一化，整图铺满方框）。
            def _bbox_px(renderer, _fx=x0, _fy=y0, _fw=w, _fh=h):
                _cw, _ch = renderer.get_canvas_width_height()
                return Bbox([[_fx * _cw, _fy * _ch],
                             [(_fx + _fw) * _cw, (_fy + _fh) * _ch]])
            bbox_img = BboxImage(_bbox_px, zorder=zorder,
                                 interpolation='nearest', origin='upper')
            bbox_img.set_data(img)
            if img.ndim == 2:
                bbox_img.set_cmap('gray')
            fig.add_artist(bbox_img)
            return
    # ---------- 【2026-10-19 统一】行列数按方框实际像素/间距计算 ----------
    if motif:
        # 微框单 motif：固定 4×2 格（ LAS 信息区等小 swatch 专用）
        cx, cy = 4.0, 2.0
    else:
        _dpi = float(fig.dpi or 150)
        _w_px = max(1.0, w * fig.get_figwidth() * _dpi)
        _h_px = max(1.0, h * fig.get_figheight() * _dpi)
        _pitch = _lith_pitch_px(kind)   # 与实体/全程序同一来源（机制化）
        cx = max(2.0 if kind == 'dots' else 1.0, _w_px / _pitch)
        cy = max(2.0, _h_px / _pitch)      # ≥2 排：错缝/行界/行间错开才可见
    pts, segs = _lith_pattern_core(kind, cx, cy, r_base=0,
                                   cw_px=_pitch if not motif else 1.0,
                                   ch_px=_pitch if not motif else 1.0)
    # 格子坐标 → fig 坐标（y 翻转：格区第0行落在图例方框顶部，与道内段顶一致）
    def _X(u):
        return x0 + (u / cx) * w

    def _Y(v):
        return y0 + (1.0 - v / cy) * h
    _st = _lith_style(kind)      # 与实体/全程序同一来源（机制化）
    # 【2026-10-19 机制化】snap=False：与实体端 NaN 复合路径的 AA 行为统一
    for (u, v) in pts:
        fig.add_artist(Line2D([_X(u)], [_Y(v)], marker='o', color=_st['color'],
                              markersize=_st['dot_ms'],
                              markeredgewidth=_st['dot_mew'],
                              linestyle='none', snap=False,
                              transform=fig.transFigure, zorder=zorder))
    for (us, vs) in segs:
        fig.add_artist(Line2D([_X(u) for u in us], [_Y(v) for v in vs],
                              color=_st['color'], lw=_st['lw'], snap=False,
                              transform=fig.transFigure, zorder=zorder))


def _contiguous_lith_runs(lith_seq, valid_seq=None):
    """【2026-10-30 R49 防复发】连续同岩性游程——**两道唯一分段源**。

    岩性道分段与 PROFILE 道特殊岩性整带共用本函数，保证两道段界一致，
    消除多处手写 while 游程循环的分叉隐患（R48 相位 bug 的教训：绘制
    链路调用面越碎，几何改动越容易漏掉某一调用模式）。

    参数
    ----
    lith_seq : 岩性字符串序列（调用方先统一 lower()）
    valid_seq : 有效性序列（None=全部有效）；无效点作为分段隔断
    返回 [(i0, i1, lith)] 闭区间游程（跳过空/ nan/none/ mixed/ casing）
    """
    runs = []
    n = len(lith_seq)
    i = 0
    while i < n:
        li = str(lith_seq[i])
        ok = True if valid_seq is None else bool(valid_seq[i])
        if (not ok or not li
                or li in ('nan', 'None', 'none', 'mixed', 'casing')):
            i += 1
            continue
        j = i + 1
        while j < n and str(lith_seq[j]) == li and (
                valid_seq is None or bool(valid_seq[j])):
            j += 1
        runs.append((i, j - 1, li))
        i = j
    return runs


def _lith_clip_path(md_seg, xl_seg, xr_seg, ax):
    """【2026-10-30 R50】逐点边界线性多边形 clip（data 坐标 PathPatch）。

    PROFILE 道矿物带/余量带符号**整段**绘制时用本多边形限定可见区域：
    锯齿状逐点边界保留、符号不越入孔隙度留白/邻带，同时把 imshow 块数
    压到最少（用户定案：绘制总体规划，纵横向一致间距，不加密不空白）。
    """
    from matplotlib.path import Path as _MPath
    from matplotlib.patches import PathPatch as _PathPatch
    _m = np.asarray(md_seg, dtype=float)
    _l = np.asarray(xl_seg, dtype=float)
    _r = np.asarray(xr_seg, dtype=float)
    n = len(_m)
    verts = np.empty((2 * n, 2), dtype=float)
    verts[:n, 0] = _l
    verts[:n, 1] = _m
    verts[n:, 0] = _r[::-1]
    verts[n:, 1] = _m[::-1]
    codes = [_MPath.MOVETO] + [_MPath.LINETO] * (2 * n - 1)
    return _PathPatch(_MPath(verts, codes), transform=ax.transData,
                      facecolor='none', edgecolor='none')


# 兼容旧接口：统一走 draw_lithology_pattern
def _draw_lithology_tiles(ax, lith_name, seg_start_md, seg_end_md,
                          tile_origin=None):
    """岩性道：统一符号（水平范围 0~SYMBOL_X_EXTENT）"""
    draw_lithology_pattern(ax, lith_name, seg_start_md, seg_end_md,
                           0.0, SYMBOL_X_EXTENT, tile_origin=tile_origin)


def _draw_lithology_tiles_profile(ax, lith_name, seg_start_md, seg_end_md):
    """profile道：与岩性道同一符号，仅水平范围占满整道"""
    draw_lithology_pattern(ax, lith_name, seg_start_md, seg_end_md, 0.0, 1.0)


def _draw_lithology_in_xrange(ax, lith_name, seg_start_md, seg_end_md, x_left, x_right):
    """在指定水平范围内绘制统一岩性符号"""
    draw_lithology_pattern(ax, lith_name, seg_start_md, seg_end_md, x_left, x_right)




# 岩性符号图案使用DBOS（中国石油行业标准）符号集，图案密度一致
# 每张符号图片在_resize_symbol_to_square中统一缩放到512×512


def _resize_symbol_to_square(img_array, target_size=SYMBOL_STANDARD_SIZE):
    """
    将符号图片统一标准化为正方形，所有图片大小和分辨率一致。
    
    所有符号图片已原生统一为 128×128，图案元素视觉密度完全一致。
    直接等比缩放到 target_size 填满画布，无需密度归一化。
    """
    try:
        from PIL import Image
        # numpy数组 → PIL Image
        if img_array.max() <= 1.0:
            img_pil = Image.fromarray((img_array * 255).astype(np.uint8))
        else:
            img_pil = Image.fromarray(img_array.astype(np.uint8))
        
        # 处理RGBA图片：【2026-10-16】保留alpha通道（玄武岩 volcanic.png
        # 白底已转透明，道内红色底色需透出）；其余非RGB模式转RGB
        if img_pil.mode != 'RGBA' and img_pil.mode != 'RGB':
            img_pil = img_pil.convert('RGB')
        
        # 等比缩放到 target_size，填满画布
        original_w, original_h = img_pil.size
        scale = target_size / max(original_w, original_h)
        new_w = max(1, int(original_w * scale))
        new_h = max(1, int(original_h * scale))
        img_pil = img_pil.resize((new_w, new_h), Image.LANCZOS)
        canvas = Image.new(img_pil.mode, (target_size, target_size),
                           (0, 0, 0, 0) if img_pil.mode == 'RGBA'
                           else (255, 255, 255))
        offset_x = (target_size - new_w) // 2
        offset_y = (target_size - new_h) // 2
        canvas.paste(img_pil, (offset_x, offset_y))
        
        # 所有图片填充率均为1.0（图案密度一致）
        fill_ratio = 1.0
        
        # 转回numpy数组（0-1范围，兼容matplotlib）
        return np.array(canvas) / 255.0, fill_ratio
    except Exception as e:
        logger.warning(f"标准化图片尺寸失败: {e}")
        return img_array, 1.0


def _load_lithology_symbol(lith_name):
    """加载岩性符号图片（带缓存），返回 (numpy数组, fill_ratio) 或 (None, 1.0)"""
    if lith_name in _lithology_symbol_cache:
        return _lithology_symbol_cache[lith_name]

    symbol_file = LITHOLOGY_TO_SYMBOL.get(lith_name)
    if symbol_file:
        img_path = os.path.join(SYMBOL_DIR, symbol_file)
        if os.path.exists(img_path):
            try:
                img = plt.imread(img_path)
                # 【2026-10-16 用户要求】玄武岩 = volcanic.png 蓝色十字 +
                # 红色底色：volcanic.png 为不透明白底（自带全255 alpha通道），
                # 近白像素置透明，道内/图例的红色背景才能透出（十字符号
                # 蓝色不透明不变）
                if symbol_file == 'volcanic.png' and img.ndim == 3 \
                        and img.shape[-1] in (3, 4):
                    _white = (img[..., :3] > 0.92).all(axis=-1)
                    _alpha = np.where(_white, 0.0, 1.0)
                    if img.shape[-1] == 4:
                        img[..., 3] = np.minimum(img[..., 3], _alpha)
                    else:
                        img = np.dstack([img, _alpha])
                # 标准化为统一正方形尺寸 + 图案密度归一化
                img, fill_ratio = _resize_symbol_to_square(img, SYMBOL_STANDARD_SIZE)
                _lithology_symbol_cache[lith_name] = (img, fill_ratio)
                return img, fill_ratio
            except Exception as e:
                logger.warning(f"加载岩性符号图片失败 {img_path}: {e}")

    _lithology_symbol_cache[lith_name] = (None, 1.0)
    return None, 1.0


def _merge_thin_layers(segments, min_thickness=None):
    """
    将薄层（厚度 < min_thickness）合并到相邻大层，保持大层连续性。
    
    参数:
        segments: [(start_md, end_md, value), ...] 按深度排序的段列表
                  start_md < end_md（start是较浅=较小值，图上方）
        min_thickness: 最小层厚阈值；None 时按 DEPTH_UNIT 自适应
                      （米井取 MIN_LAYER_THICKNESS_M=0.25m，英尺井换算 0.82ft）
    
    返回:
        合并后的段列表，薄层已吸收到相邻大层
    """
    if min_thickness is None:
        _du_now = DEPTH_UNIT if DEPTH_UNIT != 'auto' else 'm'
        min_thickness = (MIN_LAYER_THICKNESS_M if _du_now == 'm'
                         else MIN_LAYER_THICKNESS_M / 0.3048)
    if len(segments) <= 1:
        return segments
    
    # NonReservoir段作为分隔屏障，不参与合并
    BARRIER_VALUES = {'NonReservoir', 'Non-Reservoir'}

    merged = []
    i = 0
    while i < len(segments):
        start, end, val = segments[i]
        thickness = end - start

        # NonReservoir段始终保留，不参与合并
        if val in BARRIER_VALUES:
            merged.append((start, end, val))
            i += 1
            continue

        if thickness >= min_thickness:
            merged.append((start, end, val))
            i += 1
        else:
            # 薄层：比较左右邻居，合并到更厚的一方；等厚优先合并到上方
            # 不能合并到NonReservoir段（分隔屏障）
            prev_available = merged and merged[-1][2] not in BARRIER_VALUES
            prev_thick = merged[-1][1] - merged[-1][0] if prev_available else 0
            next_available = False
            next_thick = 0
            if i + 1 < len(segments):
                next_start, next_end, next_val = segments[i + 1]
                if next_val not in BARRIER_VALUES:
                    next_available = True
                    next_thick = next_end - next_start

            if prev_thick >= next_thick and prev_available:
                # 合并到上一个段（扩展上一个段的 end）
                prev_start, prev_end, prev_val = merged.pop()
                merged.append((prev_start, end, prev_val))
                i += 1
            elif next_available:
                # 合并到下一个段（扩展当前段到下一个段的 start，使用下一个段的值）
                i += 1  # 跳到下一个段
                next_start, next_end, next_val = segments[i]
                merged.append((start, next_end, next_val))
                i += 1
            else:
                # 两侧都是NonReservoir或无邻居，保留薄层
                merged.append((start, end, val))
                i += 1
    
    # 合并后可能产生新的相邻同值段，二次合并
    final = []
    for seg in merged:
        if final and final[-1][2] == seg[2]:
            final[-1] = (final[-1][0], seg[1], seg[2])
        else:
            final.append(seg)

    return final


# 同砂体流体家族（POSSIBLE归入对应主类）——与 logInt.enforce_fluid_segregation
# 的 FLUID_FAMILY_MAP 同一口径（显示层合并专用映射）
_SAME_BODY_FLUID_FAMILY = {
    'OIL': 'OIL', 'OIL_POSSIBLE': 'OIL',
    'GAS': 'GAS', 'GAS_POSSIBLE': 'GAS',
    'WATER': 'WATER', 'WATER_POSSIBLE': 'WATER',
}

# 隔层岩性（泥质岩类/煤/盐膏/套管）——同砂体合并的岩性屏障
_SAME_BODY_BARRIER_LITHS = {
    'shale', 'mudstone', 'mud', 'claystone', 'clay', 'shalestone',
    'coal', 'anthracite', 'lignite', 'carbonaceous_shale',
    'carbonaceous shale', 'casing', 'anhydrite', 'halite', 'salt',
    'gypsum', 'evaporite',
}


def _barrier_lith_thickness(data, md_lo, md_hi):
    """(md_lo, md_hi)开区间内隔层岩性连续段的最大跨度（与MD同单位）。

    用于同砂体合并的屏障判定：砂肩NonReservoir（LITHOLOGY仍为砂岩）、
    DRY/Undefined等不构成隔层；只有泥质岩类/煤/盐膏等隔层岩性的
    连续跨度 ≥ 阈值 才视为分隔两个砂体。
    """
    if 'LITHOLOGY' not in data.columns or 'MD' not in data.columns:
        return 0.0
    mds = pd.to_numeric(data['MD'], errors='coerce')
    liths = data['LITHOLOGY'].astype(str).str.lower().str.strip()
    m = (mds > md_lo) & (mds < md_hi)
    if not m.any():
        return 0.0
    seg_md = mds[m].values
    seg_bar = liths[m].isin(_SAME_BODY_BARRIER_LITHS).values
    max_t = 0.0
    run0 = None
    prev_md = None
    for md_i, is_bar in zip(seg_md, seg_bar):
        if is_bar:
            if run0 is None:
                run0 = md_i
        else:
            if run0 is not None:
                max_t = max(max_t, float(prev_md - run0))
                run0 = None
        prev_md = md_i
    if run0 is not None:
        max_t = max(max_t, float(prev_md - run0))
    return max_t


def _merge_same_body_fluid(segments, data, barrier_min_thick=3.0):
    """同砂体流体层合并——一层砂岩只能一个解释层（不分流体家族）。

    用户2026-10-09："6,7和8,9在同一个砂体内，2个或多个水层也需要合并"。
    用户2026-10-13："15,16是一个层（上部泥质高电阻率高判油、下部纯砂岩
    低阻判水，整个砂体是一个层，油水同层）；25,26是明显的水层，而不是
    2层"——异家族流体（油上水下）不再打断合并，同一砂体内合并为一个
    解释层：
      - 合并后只剩一个家族 → 标签取该家族内总跨度最长的原始值
        （保留 PROBABLE/POSSIBLE 信息）
      - 多家族并存 → 次要家族（跨度 < _MINOR_FAMILY_FRAC）并入主导家族
        只留一个结论（如 1.75ft 薄油顶 + 9ft 水层 → 水层）；其余按
        [GAS, OIL, WATER] 轻质在上顺序组合复合标签（OIL_WATER=油水同层），
        由 _paint_fluid_segment 斜对角分区绘制
    屏障判定：两段之间隔层岩性（泥质岩类/煤/盐膏）连续跨度 ≥
    barrier_min_thick 才视为真隔层打断（对同/异家族一体适用）；
    砂肩NonReservoir/DRY/薄泥岩条带不打断。
    """
    n = len(segments)
    out = []
    i = 0
    while i < n:
        start, end, val = segments[i]
        fam = _SAME_BODY_FLUID_FAMILY.get(str(val).upper())
        if fam is None:
            out.append((start, end, val))
            i += 1
            continue
        # 向后吞并：同砂体内任意家族流体段（异家族不再打断）；
        # 达标隔层岩性连续段（真隔层）打断
        j = i + 1
        last = i
        cur_end = end
        span = {str(val).upper(): end - start}
        while j < n:
            s2, e2, v2 = segments[j]
            v2u = str(v2).upper()
            f2 = _SAME_BODY_FLUID_FAMILY.get(v2u)
            if f2 is None:
                # DRY/TIGHT/Undefined/砂肩NonReservoir：不构成屏障，跨越探测
                # （真隔层岩性由下一个流体段前的屏障检查覆盖）
                j += 1
                continue
            # 两段之间存在达标隔层岩性连续段 → 真隔层打断（同/异家族同防）
            if _barrier_lith_thickness(data, cur_end, s2) >= barrier_min_thick:
                break
            span[v2u] = span.get(v2u, 0.0) + (e2 - s2)
            last = j
            cur_end = e2
            j += 1
        if last > i:
            label = _merged_body_label(span)
            out.append((start, cur_end, label))
            i = last + 1
        else:
            out.append((start, end, val))
            i += 1
    return out


# 次要流体家族并入主导的跨度占比阈值（用户2026-10-13：25/26 的 1.75ft
# 薄油顶并入 9ft 水层判水层；15/16 油水各占半壁保留油水同层复合标签）
_MINOR_FAMILY_FRAC = 0.25

# 复合标签的家族排序（轻质在上=典型深度顺序：气→油→水）
_MERGED_FAMILY_ORDER = {'GAS': 0, 'OIL': 1, 'WATER': 2}


def _merged_body_label(span):
    """同砂体多家族流体合并标签。

    span: {原始结论值(大写): 跨度}。次要家族（家族总跨度 < 25%）并入主导；
    剩余单家族 → 取该家族内跨度最长的原始值；多家族 → 按 [GAS, OIL, WATER]
    顺序组合复合标签（如 OIL_WATER 油水同层，_paint_fluid_segment 斜对角绘制）。
    """
    total = sum(span.values())
    fam_span = {}
    raw_by_fam = {}
    for v, t in span.items():
        f = _SAME_BODY_FLUID_FAMILY.get(v, str(v).upper())
        fam_span[f] = fam_span.get(f, 0.0) + t
        raw_by_fam.setdefault(f, {}).setdefault(v, 0.0)
        raw_by_fam[f][v] += t
    keep = [f for f, t in fam_span.items() if t >= _MINOR_FAMILY_FRAC * total]
    if not keep:
        keep = [max(fam_span, key=fam_span.get)]
    if len(keep) == 1:
        raws = raw_by_fam[keep[0]]
        return max(raws, key=raws.get)
    keep.sort(key=lambda f: _MERGED_FAMILY_ORDER.get(f, 9))
    return '_'.join(keep)


plt.rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei', 'WenQuanYi Micro Hei']
plt.rcParams['font.family'] = ['sans-serif']
plt.rcParams['axes.unicode_minus'] = False
plt.rcParams['font.size'] = 12

HEADER_HEIGHT_CM = 7  # 基础值，将在代码中根据曲线数量动态调整
TITLE_LAS_GAP_CM = 1
LAS_HEADER_GAP_CM = 0.5
TITLE_HEIGHT_CM = 2

# 固定的刻度位置常量（从图头区底部向上的厘米数）
# 将在代码中根据每道实际曲线数量动态计算，确保所有道对齐
TICK_POSITIONS_CM = {
    'bottom': 0.8,      # 底部刻度位置（距底部0.8cm）
    'lower_middle': 2.3, # 下中部刻度位置（距底部2.3cm），与bottom间距1.5cm
    'upper_middle': 3.8, # 上中部刻度位置（距底部3.8cm），与lower_middle间距1.5cm
    'top': 5.2          # 顶部刻度位置（距底部5.2cm），与upper_middle间距1.4cm，距上框1.8cm
}


def _draw_legend_image(fig, x, y, symbol_size, img_array):
    """在图例中绘制纹理图片方块"""
    fig_w_inches = fig.get_figwidth()
    img_w_inches = img_array.shape[1] / 72.0
    target_w_inches = symbol_size * fig_w_inches
    zoom = target_w_inches / img_w_inches
    imagebox = OffsetImage(img_array, zoom=zoom, interpolation='bilinear')
    ab = AnnotationBbox(imagebox, (x + symbol_size / 2, y),
                       frameon=False, pad=0,
                       xycoords=fig.transFigure,
                       box_alignment=(0.5, 0.5))
    fig.add_artist(ab)


def _draw_logo_pair(fig, company_logo=None, contractor_logo=None,
                    logo_cx=0.5, logo_h_ratio=0.68, title_zone_top=None):
    """在图头页/正图页绘制左上 company 图标、右上 contractor 图标。

    Args:
        fig: 目标 figure
        company_logo/contractor_logo: 图标路径（随井的业主动态更换），
            None 用 symbol 目录默认 company.png/contractor.png
        logo_cx: 图标中心的纵向位置（figure 坐标 y）
        logo_h_ratio: 图标高度（相对标题区高度）
        title_zone_top: 标题区顶部（figure 坐标 y，用于计算图标高度）
    """
    try:
        from PIL import Image as _PIL_IMG
        _sym_dir = Path(SYMBOL_DIR)
        if title_zone_top is None:
            title_zone_top = logo_cx + logo_h_ratio / 2.0
        _logo_h = (title_zone_top - (logo_cx - logo_h_ratio / 2.0)) * logo_h_ratio
        for _side, _fname, _override in (('left', 'company.png', company_logo),
                                         ('right', 'contractor.png', contractor_logo)):
            _logo_p = Path(_override) if _override else (_sym_dir / _fname)
            if not _logo_p.exists():
                logger.warning("图标文件不存在, 跳过: %s", _logo_p)
                continue
            _pil = _PIL_IMG.open(str(_logo_p)).convert('RGBA')
            _ratio = _pil.width / max(_pil.height, 1)
            _logo_w = _logo_h * _ratio
            _x0 = 0.008 if _side == 'left' else 0.992 - _logo_w
            _lax = fig.add_axes([_x0, logo_cx - _logo_h / 2.0, _logo_w, _logo_h],
                                zorder=6000)
            _lax.imshow(_pil, aspect='auto')
            _lax.axis('off')
            for _sp in _lax.spines.values():
                _sp.set_visible(False)
            logger.info("图头图标 %s 已绘制: %s", _side, _logo_p.name)
    except Exception as _le:
        logger.warning('图头图标绘制失败（不影响主图）: %s', _le)


# =====================================================================
# 【2026-10-10 quick look 严格对齐 BET-1 样本版式】竖排工具
# 样本 BET-1_8.5IN_SLAM_Res_MD200_20261003.pdf 页首为 masterlog 老式
# "转置 90 度"竖排表：label 竖排 + value 竖排（列式），右上为竖排标题块。
# =====================================================================

def _vtext(fig, x, y, text, fontsize=7, weight='normal', color='black',
           va='top', fontfamily='Microsoft YaHei', char_dy=None):
    """竖排文字：逐字符从上到下竖排（模拟扫描件 masterlog 转置 90 度）。

    Args:
        x: 列中心（figure 坐标 0-1）
        y: 起始 y（figure 坐标；va='top' 时向下逐字排）
        char_dy: 单字符纵向间距（figure 单位）；None 时按字号自动计算
    Returns:
        结束 y（最后一个字符中心）
    """
    s = str(text)
    if not s:
        return y
    fh = fig.get_figheight()
    if char_dy is None:
        char_dy = fontsize * 1.45 / 72.0 / fh  # 含行距的字符高（figure 单位）
    yy = y
    for _ch in s:
        fig.text(x, yy, _ch, fontsize=fontsize, ha='center', va='center',
                 rotation=-90, fontweight=weight, color=color,
                 fontfamily=fontfamily, zorder=3002)
        yy -= char_dy
    return yy


def _ql_vtable(fig, x_left, x_right, y_top, y_bottom, rows, fontsize=6.5,
               value_color='#0033CC', label_weight='normal'):
    """竖排转置表（样本第 0 页样式）：每列 = 竖排 label（上）+ 竖排 value（下）。

    Args:
        rows: [(label, value), ...] —— 第 1 个字段排在最右列（样本从右到左）
        x_left/x_right: 表区左右边界（figure 坐标）
        y_top/y_bottom: 表区上下边界（figure 坐标）
    返回: (label区底, value区底) 供后续布局参考
    """
    from matplotlib.lines import Line2D
    n = max(len(rows), 1)
    col_w = (x_right - x_left) / n
    # 自适应 label/value 分界：label 区高度 = 最长 label 字符数 × 字符高
    fh = fig.get_figheight()
    _cd = fontsize * 1.45 / 72.0 / fh
    _max_lab = max((len(str(l)) for l, _ in rows), default=1)
    _max_val = max((len(str(v)) for _, v in rows), default=1)
    _lab_h = _max_lab * _cd
    _val_h = _max_val * _cd
    _tot_h = y_top - y_bottom
    # label 区不超过表高 60%，value 区不少于表高 30%
    _lab_frac = min(0.60, max(0.30, _lab_h / _tot_h))
    if _lab_h + _val_h > _tot_h * 1.05:
        _lab_frac = min(0.55, _lab_h / max(_lab_h + _val_h, 1e-9))
    y_mid = y_top - _tot_h * _lab_frac
    for i, (lab, val) in enumerate(rows):
        cx = x_right - (i + 0.5) * col_w  # 从右到左（样本：Corrected BY 最左、Company 最右）
        # 列分隔线
        if i > 0:
            fig.add_artist(Line2D([cx + col_w / 2, cx + col_w / 2],
                                  [y_top, y_bottom], color='black',
                                  linewidth=0.4, transform=fig.transFigure,
                                  zorder=2900))
        # label 竖排（顶部向下）
        _vtext(fig, cx, y_top - 0.002, lab, fontsize=fontsize,
               weight=label_weight, color='black', va='top')
        # value 竖排（label 下方，蓝色）
        _vtext(fig, cx, y_mid - 0.002, val, fontsize=fontsize,
               weight='normal', color=value_color, va='top')
    # label/value 分隔横线
    fig.add_artist(Line2D([x_left, x_right], [y_mid, y_mid], color='black',
                          linewidth=0.4, transform=fig.transFigure, zorder=2900))
    # 【2026-10-10 对齐样本】表外框：上/下横线 + 左右竖线（样本表1/表2 均为完整矩形框）
    fig.add_artist(Line2D([x_left, x_right], [y_top, y_top], color='black',
                          linewidth=0.5, transform=fig.transFigure, zorder=2900))
    fig.add_artist(Line2D([x_left, x_right], [y_bottom, y_bottom], color='black',
                          linewidth=0.5, transform=fig.transFigure, zorder=2900))
    fig.add_artist(Line2D([x_left, x_left], [y_top, y_bottom], color='black',
                          linewidth=0.5, transform=fig.transFigure, zorder=2900))
    fig.add_artist(Line2D([x_right, x_right], [y_top, y_bottom], color='black',
                          linewidth=0.5, transform=fig.transFigure, zorder=2900))
    return y_mid, y_bottom


# 【R165】列名存在性判定。原先定义在文件末尾（GUI 类之后），而 __main__ 的
#   自检块在 8314 行就执行，走到综合图渲染时 _any_col 尚未定义 → NameError。
#   这里提前到首次使用（_render_log_plot）之前，保证脚本自检与 GUI 共用一份。
def _any_col(cols: list[str], names: list[str]) -> bool:
    upper = {str(c).upper() for c in cols}
    return any(n.upper() in upper for n in names)


def _ql_rotated_header(rows1, rows2, well_name, title_text, scale_text,
                       company_logo, contractor_logo, bh_rows=None,
                       cs_rows=None, disclaimer='', legend_title='',
                       legend_items=None, header_w_in=22.0, header_h_in=12.0,
                       fig_cfg=None):
    """【2026-10-10 整表右转90°】quick look 页首整体表（样本 BET-1 版式）。

    用户定案："开头是个右转90度的表，可以先把它放正，绘制完表之后再右转90度"。
    实现：独立画布上绘制一张"放正的横向页首表"（行从上到下：
    图标行 → 井名大字 → 图名 Well Logging Interpretation Result Plot →
    比例尺 → 表1 井位 15 字段 → 表2 测量 12 字段 → BOREHOLE/CASING →
    免责声明 → LEGEND 色块），渲染后用 PIL 顺时针旋转 90°（字头朝右）。

    旋转前表尺寸：宽 = 页首区高（header_h_in）、高 = 页首区宽（header_w_in），
    旋转后宽=页首区宽、高=页首区高，正好铺满页首区。

    返回: PIL Image（RGBA），已顺时针旋转 90°。
    """
    import textwrap as _tw
    from PIL import Image as _PIL
    _dpi = int((fig_cfg or {}).get('dpi') or 150)
    _W = max(header_h_in, 4.0)     # 旋转前表宽（=页首区高）
    _H = max(header_w_in, 8.0)     # 旋转前表高（=页首区宽）
    _fig = plt.figure(figsize=(_W, _H), dpi=_dpi)
    _fig.patch.set_facecolor('white')
    _ax = _fig.add_axes([0, 0, 1, 1])
    _ax.set_xlim(0, _W); _ax.set_ylim(0, _H)
    _ax.axis('off')
    for _sp in _ax.spines.values():
        _sp.set_visible(False)

    _bh = bh_rows or []
    _cs = cs_rows or []
    _lg = legend_items or []
    # 【2026-10-12 样本对齐（BET-1 第1页取证）】放正表行结构（用户 2026-10-12 定案）：
    #   行0 图标（company左/contractor右，行高2×，单列无竖线）| 行1 井名大字（2×）|
    #   行2 图名+比例尺分2行（2×，单列无竖线）| 行3-5 Company/Field/Well
    #   Coordinate（各 2 列）| 行6-17 24 字段对每行 2 对（4 列 label|value|label|value）|
    #   免责声明 | LEGEND。整表外框加粗、每行之间行线分隔（1-3 行无列内竖线）。
    #   BOREHOLE/CASING 不进第一页（用户定案拆第二页正放表）。
    _rot_cfg = ((fig_cfg or {}).get('rot') or {}).get('header') or {}
    _top_n = int(_rot_cfg.get('top_2col') or 3)   # 前 N 个字段独立成 2 列行
    _top3 = list(rows1[:_top_n])                  # 行3-5：Company/Field/Well Coordinate（各 2 列 1 行）
    # 【2026-10-12 修复】样本配对铁证（_sp_r0.png OCR）：放正行 = [表1字段|值|表2字段|值]
    #   即 Date Spudded↔Bit Size、Date TD Reached↔Type of Fluid in Hole、Date Logged↔Fluid Density…
    #   表1 余 12 字段与表2 全 12 字段一一 zip 配对成 12 行（每行 2 对 4 列）。
    _pair_rows = [list(pp) for pp in zip(rows1[_top_n:], rows2)]
    _disc_rows = 4 if disclaimer else 0           # 免责声明占 4 行（样本 4 行文字）；为空不占位
    _lg_title_rows = 1 if legend_title else 0
    _n_lg_rows = max(1, (len(_lg) + 5) // 6) if legend_title else 0
    _nrows = (1 + 1 + 1 + len(_top3) + len(_pair_rows)
              + _disc_rows + _lg_title_rows + _n_lg_rows)
    # 【2026-10-12 修复】1-3 行（图标/井名/图名比例尺）行高 = 普通行的 2 倍，
    #   等效总行数 = 3*2 + (nrows-3)，反推普通行高使各行高总和恰好 = _H。
    #   （旧实现 _rh=_H/nrows 使 _heights 总和高出表高 3*_rh，
    #     底部免责声明/LEGEND 行溢出表底外框，旋转后即超出表右端）
    _rh = _H / (3 * 2 + (_nrows - 3))
    # 【2026-10-12 用户定案】1-3 行（图标/井名/图名比例尺）行高 = 普通行的 2 倍
    _rh0 = _rh * 2.0

    _heights = [_rh0, _rh0, _rh0] + [_rh] * (_nrows - 3)  # 行高列表（行0-2 加高 2×）

    def _row_top(i):  # 第 i 行（0起）的上边界 y（y 向上）
        return _H - sum(_heights[:i])

    def _row_y(i):  # 第 i 行中心 y
        return _row_top(i) - _heights[i] / 2.0

    def _row_bot(i):  # 第 i 行下边界 y
        return _row_top(i) - _heights[i]

    # 外框加粗（覆盖整表 0.._H，含行0 图标行）
    # 【2026-10-13 用户要求】外框与表2 一致加粗：add_axes[0,0,1,1] 时画在
    #   画布边缘的线被裁半（实测 2px），内收半线宽保证 2.0pt=4px 完整可见
    _frame_lw = 2.0
    _line_lw = 0.5
    # 内收量 = 半线宽（本 ax 数据单位=英寸，1 单位=1in；2pt/72/2=0.0139 单位）
    _fx = _frame_lw / 72.0 / 2.0
    _fy = _frame_lw / 72.0 / 2.0
    _ax.plot([_fx, _W - _fx], [_H - _fy, _H - _fy], color='black', lw=_frame_lw)
    _ax.plot([_fx, _W - _fx], [_fy, _fy], color='black', lw=_frame_lw)
    _ax.plot([_fx, _fx], [_fy, _H - _fy], color='black', lw=_frame_lw)
    _ax.plot([_W - _fx, _W - _fx], [_fy, _H - _fy], color='black', lw=_frame_lw)
    # 行线：每行之间（图标行/井名行/图名行/2列行/4列行/免责/LEGEND 均分隔）
    # 【2026-10-12 修复】行间线加粗 lw=1.0：旋转后即列间竖线，用户口径"1-3行没有竖表格线"= 原 0.5 太细不可见
    _row_lw = 1.0
    for _i in range(1, _nrows):
        _ax.plot([0, _W], [_row_top(_i), _row_top(_i)], color='black', lw=_row_lw)

    _ri = 0  # 当前行号

    # ---- 行0：图标行（company 左 / contractor 右，统一内容高度）----
    _ico_y = _row_y(0)
    # 【2026-10-10 修复】旋转表内图标统一按"图标行高"驱动：
    # 旧实现沿用整图版 logo_content_frac/logo_width_max_frac，company 横条 logo
    # （内容比3.1）被全局宽度上限压扁导致高度小于 contractor（0.43 vs 0.56 in）。
    # 现统一内容高度 = 行高*0.72，宽度按内容比例自然伸展（上限放宽到半表宽，
    # 实际远不会触及），保证两图标视觉高度一致。
    _logo_in = float((fig_cfg or {}).get('logo_inner_frac') or 0.01) * _W
    _logo_items = []
    for _side, _fname, _override in (('left', 'company.png', company_logo),
                                     ('right', 'contractor.png', contractor_logo)):
        _logo_p = Path(_override) if _override else None
        if _logo_p is None or not _logo_p.exists():
            _src_dir = os.path.dirname(os.path.abspath(__file__))
            _cand = Path(_src_dir) / _fname
            _logo_p = _cand if _cand.exists() else (Path(SYMBOL_DIR) / _fname)
        if not _logo_p.exists():
            logger.warning("旋转表图标不存在, 跳过: %s", _logo_p)
            continue
        try:
            _pil = _PIL.open(str(_logo_p)).convert('RGBA')
            _pa = np.asarray(_pil)
            _alpha = _pa[:, :, 3].astype(int)
            _rgb = _pa[:, :, :3].astype(int)
            _cont = (_alpha > 10) | (np.any(_rgb < 245, axis=2))
            _ys, _xs = np.where(_cont)
            if len(_ys):
                _cw = _xs.max() - _xs.min() + 1
                _ch = _ys.max() - _ys.min() + 1
            else:
                _cw, _ch = _pil.width, _pil.height
            _ratio = _cw / max(_ch, 1)
            # 图标高度取行高的 62%（0.55 偏小，图标不清晰且加剧"空行"感）
            _logo_h = _rh0 * 0.62                  # 统一内容高度（图标行行高驱动，扩大第一行后容下图标）
            _logo_w = _logo_h * _ratio
            _logo_items.append([_side, _logo_p, _pil, _logo_w, _logo_h])
        except Exception as _le:
            logger.warning('旋转表图标失败: %s', _le)
    # 【2026-10-10 修复】两图标高度统一后，宽者还需收敛（用户口径"宽度不能相差太大"）：
    # 样本中 company(CNG)/contractor(CNLC) 均为近方块、宽度接近；
    # 本实现 company 横条 logo（比3.1）自然宽度约为 contractor 方块（比1.67）的 1.87 倍，
    # 故按"宽者 ≤ 1.4× 窄者"动态压宽（轻微压扁、不截断，保持两图标视觉平衡）。
    if _logo_items:
        _min_w = min(_i[3] for _i in _logo_items)
        _cap_w = max(_min_w * 1.4, 0.3)
        _frame_pad = 0.06                     # 【2026-10-10 修复】图标外框边距（in）
        for _side, _logo_p, _pil, _logo_w, _logo_h in _logo_items:
            if _logo_w > _cap_w:
                _logo_w = _cap_w
            # 【2026-10-12 修复】图标收拢至表中部（样本：company 转正 x≈18-35%、contractor x≈60-75%）；
            #   原实现 company 最左/contractor 最右，旋转后同列内相距 15in，用户"第一行只有一列/看不到 CNLC"
            # 【2026-10-14 二十轮定案】两图标距离拉大（用户：第一个图标前留一个空格
            #   左对齐、第二个图标后留一个空格右对齐）——推翻 0.30/0.70 收拢定案，
            #   改为贴边放置，边距 = 32pt 字号一个空格宽（≈0.13in）
            _pad_sp = 32.0 / 72.0 * 0.30
            if _side == 'left':
                _cx = _pad_sp + _logo_w / 2
            else:
                _cx = _W - _pad_sp - _logo_w / 2
            _x0 = _cx - _logo_w / 2
            _lax = _fig.add_axes([_x0 / _W, (_ico_y - _logo_h / 2) / _H,
                                  _logo_w / _W, _logo_h / _H], zorder=6000)
            # 【2026-10-12 修复】图标清晰度：LANCZOS 预放大 2× + lanczos 插值渲染，
            #   解决 company.png（233×75）放大后发糊问题。
            _up = _pil.resize((_pil.width * 2, _pil.height * 2), _PIL.LANCZOS)
            _lax.imshow(_up, aspect='auto', interpolation='lanczos')
            _lax.axis('off')
            for _sp in _lax.spines.values():
                _sp.set_visible(False)
            # 【2026-10-12 修复】图标不加外框（用户定案：图标自带实线边，不需要表格式外框）
            logger.debug("旋转表图标 %s (%.3fx%.3f in): %s", _side, _logo_w, _logo_h, _logo_p.name)
        # 【2026-10-12 用户定案】第1-3行单列、无列内竖线（图标行不再画 0.5W 竖线）
    _ri += 1

    # ---- 行1：井名（大字居中，单列无竖线）/ 行2：图名+比例尺分2行（单列无竖线）----
    # 【2026-10-12 用户定案】2-3 行（井名/图名/比例尺）加粗、字号 = 其他行 2 倍
    #   （字段 16 号 → 2×16 = 32 号）；字体微软雅黑。
    # 【2026-10-14 十八轮定案】表1-3 字体整体加大加粗（与表格适配、全图一致）：
    #   井名/图名/比例尺 28→32，字段行 14→16，正文行 12→14，BH/CS 节 7→9、
    #   单元格 6→8（均加粗），免责 4.2→5.5（小字保持常规字重），图例项 5→6.5
    _fs_well = 32.0
    _fs_title = 32.0
    _fs_scale = 32.0
    _ax.text(_W / 2, _row_y(1), str(well_name), ha='center', va='center',
             fontsize=_fs_well, fontweight='bold', color='black',
             fontfamily='Microsoft YaHei')
    # 【2026-10-12 用户定案】图名与比例尺分2行：图名上行、比例尺下行（同一表格行内）
    # 【2026-10-12 修复】行距 0.5rh 时两行文字分居行2上下端、中间空 1rh
    #   （用户"第一页多了个空行"）→ 收拢为 0.35rh，中间空隙约 0.37in
    _ax.text(_W / 2, _row_top(2) - _rh * 0.35, str(title_text),
             ha='center', va='center', fontsize=_fs_title, fontweight='bold',
             color='black', fontfamily='Microsoft YaHei')
    _ax.text(_W / 2, _row_bot(2) + _rh * 0.35, str(scale_text),
             ha='center', va='center', fontsize=_fs_scale, fontweight='bold',
             color='black', fontfamily='Microsoft YaHei')
    _ri += 2   # 行1 井名、行2 图名+比例尺

    # ---- 行3-5：top 2 列字段（label | value，竖线分隔）----
    # 【2026-10-12 用户定案】4-6 行（Company/Field/Well Coordinate 2 列）的唯一竖线
    #   与后面 4 列行（7-18 行）的第一条竖线对齐（0.22W，10-12 再前移腾出右侧空间）
    _x_sep2 = 0.22 * _W
    # 【2026-10-12 用户定案】字段（Company/Field/Well Coordinate 2 列行）微软雅黑 14 号字
    _fs_top = 16.0
    _vcolor = '#0033CC'
    for _k, (_lab, _val) in enumerate(_top3):
        _yc = _row_y(3 + _k)
        _ax.text(0.06, _yc, str(_lab), ha='left', va='center',
                 fontsize=_fs_top, fontweight='bold', color='black',
                 fontfamily='Microsoft YaHei')
        # 【2026-10-12 用户定案】Well Coordinate 保持同一列、内容分 2 行：
        #   第 1 行 经纬度（Lat./Long.）、第 2 行 XY 坐标（X:/Y:），不加行不拆列。
        _disp = str(_val)
        if str(_lab) == 'Well Coordinate':
            _sp = _ql_split_coord_val(_val)
            if _sp:
                _lat_l, _xy_l = _sp
                _disp = '  '.join(_lat_l) + '\n' + '  '.join(_xy_l)
        _ax.text(_x_sep2 + 0.06, _yc, _disp, ha='left', va='center',
                 fontsize=_fs_top, fontweight='bold', color=_vcolor,
                 fontfamily='Microsoft YaHei')
        _ax.plot([_x_sep2, _x_sep2], [_row_bot(3 + _k), _row_top(3 + _k)],
                 color='black', lw=_line_lw)
    _ri += len(_top3)

    # ---- 行6-17：字段对 4 列（label|value|label|value，每行 2 对）----
    # 【2026-10-12 用户定案】4-17 行内容微软雅黑 12 号字；
    #   10-12 第一根（0.22W）与第三根（0.65W）前移，为右侧 value 列腾出空间
    # 【2026-10-14 用户定案】表2 与表1 同宽：表1 标签列 [0, 0.22W]、值列
    #   [0.22W, 0.5W]；表2 标签列 [0.5W, 0.72W]、值列 [0.72W, 1.0W]，
    #   四列对称 0.22/0.28/0.22/0.28（原 0.66W 分隔使表2 标签列仅 0.16W、
    #   值列 0.34W，与表1 不一致）
    _fs_body = 14.0
    _x4 = [0.22 * _W, 0.5 * _W, 0.72 * _W]
    for _k, (_p1, _p2) in enumerate(_pair_rows):
        _yc = _row_y(6 + _k)
        _cells = [(_p1[0], 0.06), (_p1[1], _x4[0] + 0.06),
                  (_p2[0], _x4[1] + 0.06), (_p2[1], _x4[2] + 0.06)]
        for _j, (_txt, _xx) in enumerate(_cells):
            _ax.text(_xx, _yc, str(_txt), ha='left', va='center',
                     fontsize=_fs_body, fontweight='bold',
                     color=_vcolor if _j % 2 else 'black',
                     fontfamily='Microsoft YaHei')
        for _xx in _x4:
            _ax.plot([_xx, _xx], [_row_bot(6 + _k), _row_top(6 + _k)],
                     color='black', lw=_line_lw)
    _ri += len(_pair_rows)

    # ---- BOREHOLE RECORD / CASING RECORD（标题 + 列头 SIZE|FROM|TO + 数据行）----
    # 【2026-10-10 修复】第一页右转表不再包含 BH/CS（移至第二页正放表）；两者皆空时整段跳过
    if _bh or _cs:
        _fs_sec = max(9, _rh * 0.28)
        _fs_cell = max(8, _rh * 0.24)
        _bhx = [0.06, 0.34 * _W, 0.62 * _W, 0.82 * _W]
        for _title, _rec in (('BOREHOLE RECORD', _bh), ('CASING RECORD', _cs)):
            _y_top = _row_top(_ri)
            _n = 1 + 1 + len(_rec)
            _y_bot = _row_bot(_ri + _n - 1)
            _ax.text(_W / 2, _row_y(_ri), _title, ha='center', va='center',
                     fontsize=_fs_sec, fontweight='bold', color='black',
                     fontfamily='Microsoft YaHei')
            for _cc in (1, 2, 3):
                _ax.plot([_bhx[_cc], _bhx[_cc]], [_y_bot, _y_top],
                         color='black', lw=0.6)
            _hdr_y = _row_y(_ri + 1)
            for _j, _hd in enumerate(('SIZE', 'FROM', 'TO')):
                _ax.text(_bhx[_j + 1] + 0.04, _hdr_y, _hd, ha='left', va='center',
                         fontsize=_fs_cell, fontweight='bold', color='black',
                         fontfamily='Microsoft YaHei')
            for _k, _r in enumerate(_rec):
                _yc = _row_y(_ri + 2 + _k)
                _vals = [_r.get('size', ''), _r.get('from', ''), _r.get('to', '')]
                for _j, _v in enumerate(_vals):
                    _ax.text(_bhx[_j + 1] + 0.04, _yc, str(_v), ha='left',
                             va='center', fontsize=_fs_cell, fontweight='bold',
                             color='black', fontfamily='Microsoft YaHei')
                if _k < len(_rec) - 1:
                    _ax.plot([0, _W], [_row_top(_ri + 2 + _k), _row_top(_ri + 2 + _k)],
                             color='black', lw=0.4)
            _ri += _n

    # ---- 免责声明（小字横排，按行宽自动断行）----
    if disclaimer:
        _fs_disc = max(5.5, _rh * 0.19)
        _chars = max(60, int(_W / ( _fs_disc / 72.0 * 0.55)))
        _lines = _tw.wrap(str(disclaimer), width=_chars)
        if not _lines:
            _lines = [str(disclaimer)]
        for _ll in _lines[:4]:
            _ax.text(_W / 2, _row_y(_ri), _ll, ha='center',
                     va='center', fontsize=_fs_disc, color='black',
                     fontfamily='Microsoft YaHei')
            _ri += 1
        if len(_lines) > 4:
            _ri += len(_lines) - 4  # 多出的行按行高占位（保持表结构）
    # 免责声明为空：不占用任何行（页1 末尾不再出现空行）

    # ---- LEGEND（标题 + 色块行，每行 6 个）----
    if legend_title:
        _fs_lg = max(9, _rh * 0.28)
        _ax.text(_W / 2, _row_y(_ri), legend_title, ha='center',
                 va='center', fontsize=_fs_lg, fontweight='bold', color='black',
                 fontfamily='Microsoft YaHei')
        _ri += 1
        _n_lg_rows = max(1, (len(_lg) + 5) // 6)
        _fs_lgi = max(6.5, _rh * 0.20)
        _sq = min(_rh * 0.5, 0.14)
        for _lr in range(_n_lg_rows):
            _yc = _row_y(_ri)
            _row_items = _lg[_lr * 6:(_lr + 1) * 6]
            _n_it = len(_row_items)
            _slot = _W / max(_n_it, 1)
            for _ii, _it in enumerate(_row_items):
                _lab = str(_it[0]); _col = _it[1]
                _col2 = _it[2] if len(_it) > 2 else None
                _cx = _slot * (_ii + 0.5)
                # 【2026-10-14 用户定案】图例色块加纹理全覆盖（不能只取颜色）
                if _col2 is None:
                    _ax.add_patch(plt.Rectangle((_cx - _sq / 2, _yc - _sq / 2),
                                                _sq, _sq, facecolor=_col,
                                                hatch='///',
                                                edgecolor='black', lw=0.3))
                else:
                    # 双色块并列（与页3 LEGEND 一致）
                    _ax.add_patch(plt.Rectangle((_cx - _sq, _yc - _sq / 2),
                                                _sq, _sq, facecolor=_col,
                                                hatch='///',
                                                edgecolor='black', lw=0.3))
                    _ax.add_patch(plt.Rectangle((_cx, _yc - _sq / 2),
                                                _sq, _sq, facecolor=_col2,
                                                hatch='///',
                                                edgecolor='black', lw=0.3))
                _ax.text(_cx + _sq / 2 + 0.03, _yc, _lab, ha='left',
                         va='center', fontsize=_fs_lgi, fontweight='bold',
                         color='black', fontfamily='Microsoft YaHei')
            _ri += 1
    else:
        _ri += 1

    # 渲染 → PIL → 顺时针旋转 90°
    _fig.canvas.draw()
    _buf = np.asarray(_fig.canvas.buffer_rgba())
    _pil = _PIL.fromarray(_buf).convert('RGBA')
    plt.close(_fig)
    return _pil.rotate(-90, expand=True)


def _save_ql_bhcs_page(well_name, bh_rows, cs_rows, out_dir, timestamp,
                       fig_cfg=None, disclaimer='', tbl_w_in=None, du=None):
    """【2026-10-12 重构】quick look 第二页：BH/CS 正放表（样本 BET-1 结构）。

    用户定案（2026-10-12）：第二个表格为正放表——
      顶部第 1 行 免责声明（横排小字，跨全宽；样本 4 行英文原文）
      第 2 行 2 列：BOREHOLE RECORD（钻头记录）| CASING RECORD（套管记录）
      第 3 行 6 列：SIZE | FROM | TO | SIZE | FROM | TO
      第 4-7 行 实际数据（无数据留白，表结构不变，不编造）
    表格外框加粗（lw=2.0），BOREHOLE|CASING 组分隔线加粗，其余列线/行线 lw=1.0。
    【2026-10-12】tbl_w_in：表宽英寸数（默认 10.5），调用方传页1 转置表宽
      （_hdr_w_in）实现"页2 正放表与页1 转置表宽度一致"（用户定案）。

    返回: 保存的 PNG 绝对路径；无数据时返回 None。
    """
    import textwrap as _tw
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    _bh = bh_rows or []
    _cs = cs_rows or []
    if not _bh and not _cs:
        return None
    # 【2026-10-21 用户修正】BH/CS 深度单位跟随检测单位（RP-13 masterlog 明标
    #   "MD(meter)"、GTO 套管设计 Depth(m)，故应为米；此前硬编码 FT 与源/深度轴不符。
    #   du=None 时按全局 DEPTH_UNIT 解析（'auto'→_detect_depth_unit 恒返回 'm'）。
    if du is None:
        du = DEPTH_UNIT
    if str(du).lower() == 'auto':
        du = _detect_depth_unit(0, 1)
    _dep_unit = ' FT' if str(du).lower().startswith('ft') else ' M'
    _dpi = int((fig_cfg or {}).get('dpi') or 150)
    _disc = str(disclaimer or '').strip()
    # 【2026-10-12 修复】免责声明分 3 行（用户定案：可以分成 3 行）；
    # 之前按表宽/字符宽估算 wrap 成 2 行，每行 214 字符贴满表宽，
    # 字符宽系数 0.52 偏小 → 实际文字横向溢出外框被截断。
    _disc_n = 3 if _disc else 0
    _data_n = max(len(_bh), len(_cs), 4)  # 数据行固定 4 行（表结构不变）
    _tbl_n = 2 + _data_n                 # 标题 + 表头 + 数据
    _nrows = _disc_n + _tbl_n
    # 【2026-10-12 修复】表宽与页1 转置表一致（用户：页2 表太小放不下免责声明）
    _tbl_w = float(tbl_w_in or 10.5)
    # 【2026-10-13 用户定案】页2 表体满幅 = 页1/页3 宽：fig 宽直接取表宽
    #   （不再 +1in 边距），表体从 0 到 _fig_w，输出像素宽 = 页1/页3 完全一致，
    #   纵向拼接无需缩放、无质量损失。
    _fig_w = _tbl_w
    _row_h = 0.66
    _fig_h = 0.7 + _nrows * _row_h
    _fig = plt.figure(figsize=(_fig_w, _fig_h), dpi=_dpi)
    _fig.patch.set_facecolor('white')
    # 【2026-10-14 用户反馈】表2 与表1 同宽：axes x 改满幅（0~1），
    # 表体（数据坐标 0~_fig_w）直达页缘，输出像素 0~3600 与页1/页3 一致；
    # y 保持 0.03~0.97 不变（纵向居中布局为 2026-10-12 定案，不动）。
    _ax = _fig.add_axes([0.0, 0.03, 1.0, 0.94])
    _ax.set_xlim(0, _fig_w); _ax.set_ylim(0, _fig_h)
    _ax.axis('off')

    _x0, _x1 = 0.0, _fig_w
    _cw = (_x1 - _x0) / 6.0
    # 【2026-10-12 用户定案】钻头套管记录表上下左右居中：外框顶/底边距均衡。
    #   免责文字中心下移至 _fig_h-0.50，外框顶 _fig_h-0.12：
    #   外框顶在免责文字上方留足空白（约 0.38in），确保"免责声明在表格内"
    #   视觉明确，且第 1 行文字不再压外框顶线。
    _ytop = _fig_h - 0.55
    # 免责声明并入 BH/CS 正放表：整个表（免责行组 + BH/CS）加粗外框，
    # 免责声明为表内第 1 行组（横排小字跨全宽，组内不画行线）。
    _tbl_top = _fig_h - 0.12

    # ---- 表内第 1 行组：免责声明（横排小字，跨全宽，3 行）----
    if _disc:
        # 【2026-10-13 用户定案】免责声明分 3 行；字号 14 优先，放不下自动递减。
        # 【2026-10-14 二十轮定案】1/2 行基本填满表宽、剩余进第 3 行：
        #   按文本自身平均字符宽估每行容量（此前 0.66em 保守估导致换行过早、
        #   1/2 行右侧留白大），逐行估宽校验防溢出（沿用 2026-10-12 防截断
        #   定案），估宽超限缩 _cap 重排；行数超限交外层递减字号。
        def _est_disc_w(_s, _fs):
            _u = 0.0
            for _c in _s:
                if _c == ' ':
                    _u += 0.30
                elif _c.isupper() or _c.isdigit():
                    _u += 0.68
                elif _c.isalpha():
                    _u += 0.52
                else:
                    _u += 0.40
            return _u * _fs / 72.0

        _fs_d = 14.0
        _lines = []
        _wch = _fs_d / 72.0 * 0.66
        for _fs in (14.0, 13.0, 12.0, 11.0, 10.5, 10.0, 9.5, 9.0):
            _wch = _fs / 72.0 * 0.66
            _avail = (_x1 - _x0) - 3.0 * _wch      # 减左缩进2空格 + 右余量≈1空格
            _cap = max(40, int(len(_disc) * _avail /
                               max(_est_disc_w(_disc, _fs), 1e-6)))
            for _try in range(14):
                _lines = _tw.wrap(_disc, width=_cap) or [_disc]
                if len(_lines) > _disc_n:
                    break                           # 行数超限 → 外层缩字号
                if any(_est_disc_w(_l, _fs) > _avail for _l in _lines):
                    _cap -= 2                       # 估宽超限 → 缩容重排
                    continue
                break
            if len(_lines) <= _disc_n:
                _fs_d = _fs
                break
        _lines = _lines[:_disc_n]
        _xpad = 2 * _wch                            # 左侧缩进 2 个空格宽
        for _li, _ll in enumerate(_lines):
            _ax.text(_x0 + _xpad, _ytop - _li * _row_h, _ll,
                     ha='left', va='center', fontsize=_fs_d,
                     color='black', fontfamily='Microsoft YaHei')

    # ---- BH/CS 表（全部行以 _tbl_top 为基准，修 0.38in 错位：文字不再压线/越框）----
    _hdr_top = _tbl_top - _disc_n * _row_h       # 第2行（BOREHOLE|CASING 标题行）顶
    # 第 2 行：BOREHOLE RECORD | CASING RECORD（2 列，各跨 3 列）
    # 【2026-10-14 十八轮定案】表2 字体加大加粗：标题 12→14、列头 10→12、
    #   数据 10→12（加粗），与表1 字号层级协调
    _fs_hdr = 14
    _ax.text(_x0 + _cw * 1.5, _hdr_top - _row_h / 2, 'BOREHOLE RECORD',
             ha='center', va='center', fontsize=_fs_hdr, fontweight='bold',
             color='black', fontfamily='Microsoft YaHei')
    _ax.text(_x0 + _cw * 4.5, _hdr_top - _row_h / 2, 'CASING RECORD',
             ha='center', va='center', fontsize=_fs_hdr, fontweight='bold',
             color='black', fontfamily='Microsoft YaHei')

    _col_top = _hdr_top - _row_h                  # 第3行（6 列表头）顶
    # 第 3 行：SIZE | FROM | TO | SIZE | FROM | TO（6 列表头）
    _fs_col = 12
    for _j in range(6):
        _hd = ('SIZE', 'FROM', 'TO')[_j % 3]
        _ax.text(_x0 + _cw * (_j + 0.5), _col_top - _row_h / 2, _hd,
                 ha='center', va='center', fontsize=_fs_col, fontweight='bold',
                 color='black', fontfamily='Microsoft YaHei')

    # 第 4-7 行：实际数据（BH 左 3 列 / CS 右 3 列，无数据留白）
    # 【2026-10-21 用户修正】SIZE 单位 IN、FROM/TO 单位跟随检测深度单位
    #   （_dep_unit：米制 ' M' / 英制 ' FT'）；无数据留白（表结构不变，不编造）。
    def _qcell(_v, _unit):
        _vs = str(_v or '').strip()
        return f'{_vs} {_unit}' if _vs else ''
    _fs_cell = 12
    for _i in range(_data_n):
        _b = _bh[_i] if _i < len(_bh) else {}
        _c = _cs[_i] if _i < len(_cs) else {}
        _vals = ([_qcell(_b.get('size', ''), 'IN'),
                  _qcell(_b.get('from', ''), _dep_unit),
                  _qcell(_b.get('to', ''), _dep_unit)] +
                 [_qcell(_c.get('size', ''), 'IN'),
                  _qcell(_c.get('from', ''), _dep_unit),
                  _qcell(_c.get('to', ''), _dep_unit)])
        _row_top_i = _col_top - (_i + 1) * _row_h
        for _j, _v in enumerate(_vals):
            _ax.text(_x0 + _cw * (_j + 0.5), _row_top_i - _row_h / 2, _v,
                     ha='center', va='center', fontsize=_fs_cell,
                     fontweight='bold', color='black',
                     fontfamily='Microsoft YaHei')

    _tbl_bot = _col_top - (_data_n + 1) * _row_h

    # ---- 表线：外框加粗、行列线细、BOREHOLE|CASING 组分隔线加粗 ----
    _frame_lw = 2.0
    _line_lw = 1.0
    _hdr_top = _tbl_top - _disc_n * _row_h    # 第2行（BOREHOLE|CASING 标题行）顶
    _col_top = _hdr_top - _row_h              # 第3行（6 列表头）顶
    _ax.plot([_x0, _x1], [_tbl_top, _tbl_top], color='black', lw=_frame_lw)
    _ax.plot([_x0, _x1], [_tbl_bot, _tbl_bot], color='black', lw=_frame_lw)
    # 竖向边框线内收半线宽（数据单位=英寸）：axes 满幅后画在 0/_fig_w 的线
    # 会被画布边缘裁掉一半（三轮定案同款处理），内收后可见线宽仍为完整 4px
    _fx = _frame_lw / 72.0 / 2.0
    _ax.plot([_fx, _fx], [_tbl_bot, _tbl_top], color='black', lw=_frame_lw)
    _ax.plot([_fig_w - _fx, _fig_w - _fx], [_tbl_bot, _tbl_top],
             color='black', lw=_frame_lw)
    # 【2026-10-12 用户定案】第2行（BOREHOLE RECORD | CASING RECORD）只有 2 列：
    #   仅组分隔线（x = 3 列宽）延伸到标题行，6 列表头的其余竖线从第3行（列头）才开始。
    _xx_sep = _x0 + 3 * _cw
    _ax.plot([_xx_sep, _xx_sep], [_hdr_top, _col_top],
             color='black', lw=_frame_lw)
    for _j in range(1, 6):
        _xx = _x0 + _j * _cw
        _lw = _frame_lw if _j == 3 else _line_lw   # 第 3 列/第 4 列间 = 组分隔线
        _ax.plot([_xx, _xx], [_col_top, _tbl_bot], color='black', lw=_lw)
    # 行线：免责行组内不画线，免责组底/标题底/列头底/数据行间各 1 条（3-7 行行线不变）
    for _r in range(1, _nrows):
        if _disc_n and _r < _disc_n:
            continue                    # 免责声明行组内不画行线
        _yy = _tbl_top - _r * _row_h
        _ax.plot([_x0, _x1], [_yy, _yy], color='black', lw=_line_lw)

    # 【2026-10-20 用户定案】不落 PNG：savefig → BytesIO → PIL Image（内存）
    import io as _io
    _buf = _io.BytesIO()
    _fig.savefig(_buf, format='png', dpi=_dpi, metadata={'Software': None})
    plt.close(_fig)
    _buf.seek(0)
    from PIL import Image as _PILB
    _PILB.MAX_IMAGE_PIXELS = None
    _img = _PILB.open(_buf).convert('RGB')
    _buf.close()
    logger.debug('quick look 第二页 BH/CS 正放表已渲染(内存): %dx%d',
                 _img.width, _img.height)
    return _img


def _ql_find_symbol(label, sym_dir=None):
    """在 SYMBOL_DIR 中按标签匹配图例图标文件（PNG/JPG/BMP）。

    【2026-10-12 用户定案】页3 图例"问题太多，只进行文字识别，
    图例图标到 symbol 目录里去取，没有就空着，但文字必须在"。
    匹配规则（宽松、按名称近似）：
      ① 精确映射表（Gas/Oil/Water/Poor Oil/Tight/Possible Hydrocarbon 等
         指向确定文件名，避免 'oil' 误匹配 'oil shale'）；
      ② 规范化后文件名包含标签（或标签包含文件名）；
      ③ 匹配不到返回 None（图例位置留空，文字仍渲染）。

    返回: 匹配到的图标文件 Path；无则 None。
    """
    import unicodedata, re
    _d = Path(sym_dir or SYMBOL_DIR)
    if not _d.is_dir():
        return None
    _key = unicodedata.normalize('NFKC', str(label).lower())
    _key = re.sub(r'[^a-z0-9]', '', _key)

    _map = {
        # 【2026-10-13】油气水结论图标固化至 symbol/fluid_conclusions（英文名），
        # 优先取新图；找不到回退旧文件
        'gas': ['fluid_conclusions/gas.png', 'GAS.png', 'gas.jpg', 'Gas.1.png', 'Gas.png'],
        'poorgas': ['fluid_conclusions/poor_gas.png'],
        'gaswater': ['fluid_conclusions/gas_water.png', 'gas_water.jpg', 'gasy water.jpg', 'Gas&Water.png'],
        'gasbearingwater': ['fluid_conclusions/gas_bearing_water.png'],
        'oil': ['fluid_conclusions/oil.png', 'OIL.png', 'oil.bmp'],
        'pooroil': ['fluid_conclusions/poor_oil.png', 'poor oil.png', 'poor oil0.png'],
        'oilwater': ['fluid_conclusions/oil_water.png', 'OiL_Water.png', 'Oil&Water.png'],
        'oilbearingwater': ['fluid_conclusions/oil_bearing_water.png'],
        'gasoil': ['fluid_conclusions/gas_oil.png'],
        'water': ['fluid_conclusions/water.png', 'water.png', 'water (2).png', 'water.jpg', 'Water.1.png'],
        'tight': ['fluid_conclusions/tight.png', 'Tight.png', 'tight.jpg', 'Tight_2.png'],
        'possiblehydrocarbon': ['possible-oil.bmp', 'poss gas.jpg',
                                'Probable oil.png', 'probable-oil.bmp'],
        'probableoil': ['fluid_conclusions/probable_oil.png', 'probable-oil.bmp'],
        'possibleoil': ['fluid_conclusions/possible_oil.png', 'possible-oil.bmp'],
        'probablegas': ['fluid_conclusions/probable_gas.png'],
        'possiblegas': ['fluid_conclusions/possible_gas.png', 'poss gas.jpg'],
        # logInt 输出的大写下划线形式（GAS_POSSIBLE / OIL_POSSIBLE / GAS_PROBABLE / OIL_PROBABLE）
        'gaspossible': ['fluid_conclusions/possible_gas.png', 'poss gas.jpg'],
        'oilpossible': ['fluid_conclusions/possible_oil.png', 'possible-oil.bmp'],
        'gasprobable': ['fluid_conclusions/probable_gas.png'],
        'oilprobable': ['fluid_conclusions/probable_oil.png', 'probable-oil.bmp'],
        'dry': ['fluid_conclusions/tight.png', 'tight.jpg'],
    }
    for _f in _map.get(_key, []):
        _p = _d / _f
        if _p.is_file():
            return _p

    # 模糊匹配：文件名规范化后互相包含（精确映射未命中时）
    for _p in sorted(_d.iterdir()):
        if _p.suffix.lower() not in ('.png', '.jpg', '.jpeg', '.bmp'):
            continue
        _n = unicodedata.normalize('NFKC', _p.stem.lower())
        _n = re.sub(r'[^a-z0-9]', '', _n)
        if _key and (_key in _n or _n in _key):
            return _p
    return None


def _render_ql_legend_pil(legend_title, items, w_in=24.0, h_in=2.6,
                          fig_cfg=None):
    """【2026-10-12 新增】quick look 第三个表格：LEGEND 正放表。

    用户定案（2026-10-12）：第三个表格正放、第一行大写标题
    LEGEND OF WELL-LOGGING RESULT、第二行起排列测井解释图例，
    其下才是正式的测井解释图。
    【2026-10-12 用户定案】图例图标从 symbol 目录取（_ql_find_symbol），
    取不到留空（槽位空白），但文字必须渲染；放弃逐像素复刻色块样式。

    返回: PIL Image（RGBA，放正不旋转）。
    """
    from PIL import Image as _PIL
    from matplotlib.offsetbox import OffsetImage, AnnotationBbox
    _dpi = int((fig_cfg or {}).get('dpi') or 150)
    _W, _H = max(w_in, 4.0), max(h_in, 1.2)
    _fig = plt.figure(figsize=(_W, _H), dpi=_dpi)
    _fig.patch.set_facecolor('white')
    _ax = _fig.add_axes([0, 0, 1, 1])
    _ax.set_xlim(0, 1); _ax.set_ylim(0, 1)
    _ax.axis('off')
    for _sp in _ax.spines.values():
        _sp.set_visible(False)

    _items = list(items or [])
    _title = str(legend_title or 'LEGEND OF WELL-LOGGING RESULT')
    # 行结构：标题 1 行 + 图例 3 行（样本 4 列 × 3 行 12 项）
    _cols = 4
    _rows = max(1, (len(_items) + _cols - 1) // _cols)
    _rh = 1.0 / (1 + _rows)

    # 外框加粗 + 标题分隔线
    # 【2026-10-13 用户要求】外框与表2 一致（lw=2.0=4px 完整可见）：画布边缘
    #   线被裁半（实测 2px），内收半线宽修复
    _flw = 2.0
    _fx = _flw / 72.0 / _W / 2
    _fy = _flw / 72.0 / _H / 2
    _ax.plot([_fx, 1 - _fx], [1 - _fy, 1 - _fy], color='black', lw=_flw)
    _ax.plot([_fx, 1 - _fx], [_fy, _fy], color='black', lw=_flw)
    _ax.plot([_fx, _fx], [_fy, 1 - _fy], color='black', lw=_flw)
    _ax.plot([1 - _fx, 1 - _fx], [_fy, 1 - _fy], color='black', lw=_flw)
    _ax.plot([_fx, 1 - _fx], [1 - _rh, 1 - _rh], color='black', lw=1.0)

    # 标题（大写居中）
    # 【2026-10-13 用户要求】字号与表2 协调：标题 12 bold、图例文字 10
    # 【2026-10-14 十八轮定案】表3 字体加大加粗：标题 12→14、图例文字 10→12（加粗）
    _ax.text(0.5, 1 - _rh / 2, _title, ha='center', va='center',
             fontsize=14, fontweight='bold', color='black',
             fontfamily='Microsoft YaHei')

    # 图例项（3 行 × 4 列：图标槽位 + 标签，图标与文字各自严格对齐）
    # 【2026-10-12 用户定案】① 图标上下左右对齐：每列图标固定居中于列中心
    #   （不再按"组宽"居中——组居中导致每项文字宽不同 → 图标水平漂移）；
    #   ② 文字左缘固定 = 列中心 + 槽位半宽 + 间隙；
    #   ③ 图标与文字之间留一点空白（间隙加大）；
    #   ④ 垂直方向：图标 contain 于统一 0.22in 槽位、槽位中心=行中心 → 上下对齐。
    _sq_in = 0.22                       # 图标槽位边长（英寸）
    _sq_h = _sq_in / _H                 # figure 相对高
    _sq_w = _sq_in / _W                 # figure 相对宽
    _lbl_fs = 12.0
    _gap = 0.012                        # 图标与文字间隙（figure 坐标，~0.22in）
    for _r in range(_rows):
        _yc = 1.0 - _rh * (_r + 1.5)
        _row_items = _items[_r * _cols:(_r + 1) * _cols]
        for _c, _it in enumerate(_row_items):
            _lab = str(_it[0])
            _cx = 0.125 + _c * 0.25           # 列中心
            _icon_p = _ql_find_symbol(_lab)
            # 固定布局：图标居中于列中心，文字左缘固定在图标右侧 + 间隙
            _sq_left = _cx - _sq_w / 2.0
            _lbl_left = _cx + _sq_w / 2.0 + _gap
            if _icon_p is not None:
                # 图标贴入槽位（保持纵横比、contain 居中、不加外框）
                try:
                    _ic = _PIL.open(str(_icon_p)).convert('RGBA')
                except Exception:
                    _ic = None
                if _ic is not None:
                    _iw, _ih = _ic.size
                    # zoom：目标显示 = 槽位 0.22in 见方（屏幕 px = in×dpi）
                    _zoom = min(_sq_in * _dpi / max(_iw, 1),
                                _sq_in * _dpi / max(_ih, 1))
                    _oi = OffsetImage(_ic, zoom=_zoom)
                    _ab = AnnotationBbox(
                        _oi, (_cx, _yc), frameon=False)
                    _ax.add_artist(_ab)
            _ax.text(_lbl_left, _yc, _lab, ha='left', va='center',
                     fontsize=_lbl_fs, fontweight='bold', color='black',
                     fontfamily='Microsoft YaHei')

    _fig.canvas.draw()
    _buf = np.asarray(_fig.canvas.buffer_rgba())
    _pil = _PIL.fromarray(_buf)
    plt.close(_fig)
    return _pil


def _combine_ql_legend_main(legend_pil, main_img, header_h_in,
                            dpi=150, blk_y0=None, blk_y1=None):
    """【2026-10-12 新增】页3 拼接：LEGEND 正放表 + 正图主体。

    【2026-10-20 用户定案】全程内存：main_img 为 PIL Image（不再读/写
    PNG 文件），返回 (拼接后 PIL Image, 道头区块 PIL Image 或 None)。

    主图顶部页首区（原右转表区 + 图名区，高 header_h_in 英寸）为留白，
    按页首区高度裁掉后在其上方粘贴 LEGEND 正放表。

    blk_y0/blk_y1（figure 坐标 0..1，正图道头区顶/底）：非空时另裁道头
    区块 Image（1-8 道曲线名/刻度/图例整块），供 _assemble_ql_full 复制
    到图尾作 footer，方便阅读长图底部。
    """
    from PIL import Image as _PIL
    _PIL.MAX_IMAGE_PIXELS = None
    _main = main_img.convert('RGB') if isinstance(main_img, _PIL.Image) \
        else _PIL.open(str(main_img)).convert('RGB')
    _W, _H = _main.size
    _top_px = int(float(header_h_in or 0) * float(dpi or 150))   # 页首区像素高
    _top_px = max(0, min(_top_px, _H - 4))
    _body = _main.crop((0, _top_px, _W, _H))     # 正图主体（图头区+曲线区+图例区）
    _canvas = _PIL.new('RGB', (_W, legend_pil.height + _body.height),
                       'white')
    # 【2026-10-12 修复】LEGEND 表宽与页2/页1 表宽一致（可能小于正图宽）→ 水平居中
    _lx = max(0, (_W - legend_pil.width) // 2)
    _canvas.paste(legend_pil.convert('RGB'), (_lx, 0))
    _canvas.paste(_body, (0, legend_pil.height))
    logger.debug('quick look 第三页 = LEGEND 正放表 + 正图已拼接(内存): '
                 '%dx%d (裁掉页首区 %d px)', _canvas.width, _canvas.height,
                 _top_px)
    # ---- 道头区块（footer 用）----
    _hdr_blk = None
    try:
        if blk_y0 is not None and blk_y1 is not None:
            _y0 = max(0, int(round((1.0 - float(blk_y1)) * _H)) - _top_px)
            _y1 = max(_y0 + 4, int(round((1.0 - float(blk_y0)) * _H)) - _top_px)
            _hdr_blk = _body.crop((0, _y0, _W, _y1))
            logger.debug('道头区块已裁出(footer 用, 内存): %dx%d',
                         _hdr_blk.width, _hdr_blk.height)
    except Exception as _be:
        logger.warning('道头区块裁剪失败(跳过 footer): %s', _be)
        _hdr_blk = None
    return _canvas, _hdr_blk


def _append_header_footer(png_path, blk_y0, blk_y1):
    """【2026-10-14 用户定案】综合图尾部追加与 header 一致的 footer（道头区块）。

    从 PNG 顶部裁出 blk_y0..blk_y1（figure 坐标，道头区：曲线名/刻度/图例
    整块），粘贴到整图最下方，并补 4px 底部外框粗线，就地写回。
    返回 footer 高度(px)，失败返回 0。
    """
    try:
        from PIL import Image as _PIL
        from PIL import ImageDraw as _ID
        _PIL.MAX_IMAGE_PIXELS = None
        _im = _PIL.open(str(png_path)).convert('RGB')
        _W, _H = _im.size
        _y0 = max(0, int(round((1.0 - float(blk_y1)) * _H)))
        _y1 = max(_y0 + 4, int(round((1.0 - float(blk_y0)) * _H)))
        _blk = _im.crop((0, _y0, _W, _y1))
        _canvas = _PIL.new('RGB', (_W, _H + _blk.height), 'white')
        _canvas.paste(_im, (0, 0))
        _canvas.paste(_blk, (0, _H))
        # 底部补 4px 外框粗线（footer 底缘是分隔细线，与页框口径一致）
        # 【2026-10-15 用户反馈】底框线 x 端点必须对齐图外框左右侧线——
        # 此前 [0, _W-1] 横贯整页宽，两端超出外框侧线"出头"。
        # 外框侧线 = footer 区块内贯穿全高的连续深色竖线（最左/最右者），
        # 用列深色占比≥0.9 检出；检测失败回退全宽。
        _xl, _xr = 0, _W - 1
        try:
            _arr_b = np.asarray(_blk.convert('RGB'))
            _dkb = (_arr_b < 100).all(axis=2)
            _line_cols = np.where(_dkb.mean(axis=0) >= 0.9)[0]
            if len(_line_cols) >= 2:
                _xl, _xr = int(_line_cols[0]), int(_line_cols[-1])
        except Exception:
            pass
        _ID.Draw(_canvas).rectangle([_xl, _canvas.height - 4, _xr,
                                     _canvas.height - 1], fill=(0, 0, 0))
        _canvas.save(str(png_path))
        logger.debug('综合图 footer(道头区块)已追加: %s (+%d px)',
                    png_path, _blk.height)
        return _blk.height
    except Exception as _fe:
        logger.warning('综合图 footer 追加失败(跳过): %s', _fe)
        return 0


def _save_single_page_pdf(png_path, pdf_path, dpi=150):
    """【2026-10-13】PNG → 单页 PDF（页面尺寸 = px/dpi*72pt 物理尺寸）。

    快速解释整图与综合图共用。PDF 页面单边上限 14400pt(200in,
    Acrobat 限制)，超限整页等比缩放。
    返回 PDF 绝对路径；失败返回 None（保留 PNG）。
    """
    try:
        import fitz
        from PIL import Image as _PIL2
        # 本地自产超大图（综合图可超 2.8 亿像素）需解除 PIL 解压炸弹保护上限
        _PIL2.MAX_IMAGE_PIXELS = None
        _src = str(png_path)
        _tmp_img = None
        _im = _PIL2.open(_src)
        _w, _h = _im.size
        try:
            # MuPDF 单图解码上限约 2^28≈2.68 亿像素（"Overly large image"），
            # 超限时按面积比轻微降采样（页面物理尺寸不变，仅嵌入图像降 DPI）
            if _w * _h > 250_000_000:
                _f = (250_000_000.0 / (_w * _h)) ** 0.5
                _nw, _nh = max(1, int(_w * _f)), max(1, int(_h * _f))
                _tmp_img = str(Path(png_path).with_name(
                    Path(png_path).stem + '_pdfsrc.png'))
                _im.convert('RGB').resize((_nw, _nh),
                                          getattr(_PIL2, 'LANCZOS', 1)).save(_tmp_img)
                logger.debug('图像超 MuPDF 像素上限，入 PDF 前降采样: %dx%d -> %dx%d',
                            _w, _h, _nw, _nh)
                _src = _tmp_img
        finally:
            _im.close()
        _dpi_eff = float(dpi or 150)
        _w_pt = _w * 72.0 / _dpi_eff
        _h_pt = _h * 72.0 / _dpi_eff
        _scale = min(1.0, 14400.0 / max(_w_pt, _h_pt))
        _w_pt *= _scale
        _h_pt *= _scale
        _doc = fitz.open()
        _page = _doc.new_page(width=_w_pt, height=_h_pt)
        _page.insert_image(fitz.Rect(0, 0, _w_pt, _h_pt), filename=_src)
        _doc.save(str(pdf_path), deflate=True)
        _doc.close()
        if _tmp_img:
            try:
                os.remove(_tmp_img)
            except Exception:
                pass
        logger.debug('单页 PDF 已生成: %s (%.1fx%.1f in%s)',
                    Path(pdf_path).absolute(), _w_pt / 72, _h_pt / 72,
                    ', 页面超限已缩放' if _scale < 1.0 else '')
        return str(Path(pdf_path).absolute())
    except Exception as _e:
        logger.warning('单页 PDF 输出失败(保留 PNG): %s', _e)
        return None


def _save_single_page_pdf_from_image(im, pdf_path, dpi=150):
    """【2026-10-20】PIL Image → 单页 PDF（内存，不落中间 PNG）。

    页面尺寸 = im 尺寸 px/dpi*72pt；单边超 14400pt(200in, Acrobat 限制)
    整页等比缩放；超 MuPDF 单图解码上限（≈2.68 亿像素）时按面积比轻微
    降采样后以 PNG 字节流嵌入（页面物理尺寸不变）。失败返回 None。
    """
    try:
        import io as _io
        import fitz
        from PIL import Image as _PIL2
        _PIL2.MAX_IMAGE_PIXELS = None
        _im = im.convert('RGB') if isinstance(im, _PIL2.Image) \
            else _PIL2.open(str(im)).convert('RGB')
        _w, _h = _im.size
        _src = _im
        _tmp = None
        try:
            if _w * _h > 250_000_000:
                _f = (250_000_000.0 / (_w * _h)) ** 0.5
                _nw, _nh = max(1, int(_w * _f)), max(1, int(_h * _f))
                _tmp = _im.resize((_nw, _nh), getattr(_PIL2, 'LANCZOS', 1))
                logger.debug('图像超 MuPDF 像素上限，入 PDF 前降采样(内存): '
                             '%dx%d -> %dx%d', _w, _h, _nw, _nh)
                _src = _tmp
            _buf = _io.BytesIO()
            _src.save(_buf, format='PNG')
            _png_bytes = _buf.getvalue()
            _buf.close()
        finally:
            if _tmp is not None:
                _tmp.close()
            _im.close()
        _dpi_eff = float(dpi or 150)
        _w_pt = _w * 72.0 / _dpi_eff
        _h_pt = _h * 72.0 / _dpi_eff
        _scale = min(1.0, 14400.0 / max(_w_pt, _h_pt))
        _w_pt *= _scale
        _h_pt *= _scale
        _doc = fitz.open()
        _page = _doc.new_page(width=_w_pt, height=_h_pt)
        _page.insert_image(fitz.Rect(0, 0, _w_pt, _h_pt), stream=_png_bytes)
        _doc.save(str(pdf_path), deflate=True)
        _doc.close()
        logger.debug('单页 PDF 已生成(内存直出): %s (%.1fx%.1f in)',
                     Path(str(pdf_path)).absolute(), _w_pt / 72, _h_pt / 72)
        return str(Path(str(pdf_path)).absolute())
    except Exception as _e:
        logger.warning('内存直出单页 PDF 失败: %s', _e)
        return None


def _assemble_ql_vector(well_name, p1, p2, legend, body_pdf_path,
                        footer, pdf_out_dir, timestamp, dpi=150):
    """R146：quick look 单页矢量 PDF 组装。

    页1/页2/LEGEND/footer 仍是小面积栅格表（无纹理），正图主体直接嵌入
    matplotlib 生成的矢量 PDF 页面（show_pdf_page），不再把整张正图压成
    150dpi 位图。这样查看器缩放时只重采样局部纹理块，不会出现整页
    20–40m 周期的摩尔纹。

    body_pdf_path 必须是正图 figure 单独导出的 PDF；legend 为 LEGEND 表
    PIL Image，拼接顺序与原 _assemble_ql_full 一致：p1 → p2 → legend →
    body → footer。
    """
    import io as _io
    import fitz
    from PIL import Image as _PIL

    _PIL.MAX_IMAGE_PIXELS = None
    _out = Path(pdf_out_dir) if pdf_out_dir else Path('.')
    _pdf = _out / f'{well_name}_quicklook_{timestamp}.pdf'

    def _im(_x):
        if _x is None:
            return None
        if isinstance(_x, _PIL.Image):
            return _x.convert('RGB')
        if not Path(_x).exists():
            return None
        return _PIL.open(str(_x)).convert('RGB')

    def _png_bytes(_img):
        _buf = _io.BytesIO()
        _img.save(_buf, format='PNG')
        _v = _buf.getvalue()
        _buf.close()
        return _v

    try:
        _bdoc = fitz.open(str(body_pdf_path))
        _brect = _bdoc[0].rect
        # 页宽以正图物理宽度为准（px/dpi*72pt），其它页按此宽度等比缩放
        _width = _brect.width
        _body_h = _brect.height
        _rows = []
        for _img in (_im(p1), _im(p2), _im(legend)):
            if _img is None:
                continue
            _h = _img.height * _width / max(1, _img.width)
            _rows.append(('img', _img, _h))
        _rows.append(('body', None, _body_h))
        _f = _im(footer)
        if _f is not None:
            _rows.append(('img', _f, _f.height * _width / max(1, _f.width)))
        _total_h = sum(_r[2] for _r in _rows)
        _scale = min(1.0, 14400.0 / max(_width, _total_h))
        _w_pt, _h_pt = _width * _scale, _total_h * _scale
        _doc = fitz.open()
        _page = _doc.new_page(width=_w_pt, height=_h_pt)
        _y = 0.0
        for _kind, _img, _rh in _rows:
            _rh *= _scale
            _rect = fitz.Rect(0, _y, _w_pt, _y + _rh)
            if _kind == 'body':
                _page.show_pdf_page(_rect, _bdoc, 0, keep_proportion=False)
            else:
                _page.insert_image(_rect, stream=_png_bytes(_img))
            _y += _rh
        # 底部外框粗线，与原长图一致
        try:
            _page.draw_line(fitz.Point(0, _h_pt - 2),
                            fitz.Point(_w_pt, _h_pt - 2),
                            color=(0, 0, 0), width=2)
        except Exception:
            pass
        _doc.save(str(_pdf), deflate=True, garbage=4)
        _doc.close()
        _bdoc.close()
        logger.info('矢量单页 PDF 已生成: %s (%.1fx%.1f in)',
                    _pdf.absolute(), _w_pt / 72, _h_pt / 72)
        return None, str(_pdf.absolute())
    except Exception as _e:
        logger.warning('矢量 PDF 组装失败，回退位图拼接: %s', _e)
        return None, None


def _assemble_vector_page(body_pdf_path, footer_img, pdf_path):
    """R147：单页矢量 PDF（正图主体矢量 + 可选 footer 小条位图）。

    综合图（非 quicklook）使用：主体 figure 直接存矢量 PDF，footer 道头条
    仍按原逻辑裁成小图，嵌在矢量页下方；页面仍保持单页、200in 上限。
    """
    import io as _io
    import fitz
    from PIL import Image as _PIL

    try:
        _bdoc = fitz.open(str(body_pdf_path))
        _brect = _bdoc[0].rect
        _w = _brect.width
        _body_h = _brect.height
        _ft = None
        if footer_img is not None:
            _ft = (footer_img.convert('RGB')
                   if isinstance(footer_img, _PIL.Image)
                   else _PIL.open(str(footer_img)).convert('RGB'))
        _ft_h = (_ft.height * _w / max(1, _ft.width)) if _ft is not None else 0.0
        _total = _body_h + _ft_h
        _scale = min(1.0, 14400.0 / max(_w, _total))
        _w_pt, _h_pt = _w * _scale, _total * _scale
        _doc = fitz.open()
        _page = _doc.new_page(width=_w_pt, height=_h_pt)
        _page.show_pdf_page(fitz.Rect(0, 0, _w_pt, _body_h * _scale),
                            _bdoc, 0, keep_proportion=False)
        if _ft is not None:
            _buf = _io.BytesIO()
            _ft.save(_buf, format='PNG')
            _page.insert_image(
                fitz.Rect(0, _body_h * _scale, _w_pt, _h_pt),
                stream=_buf.getvalue())
            _buf.close()
        try:
            _page.draw_line(fitz.Point(0, _h_pt - 2),
                            fitz.Point(_w_pt, _h_pt - 2),
                            color=(0, 0, 0), width=2)
        except Exception:
            pass
        _doc.save(str(pdf_path), deflate=True, garbage=4)
        _doc.close()
        _bdoc.close()
        logger.info('矢量单页 PDF 已生成: %s (%.1fx%.1f in)',
                    Path(str(pdf_path)).absolute(), _w_pt / 72, _h_pt / 72)
        return str(Path(str(pdf_path)).absolute())
    except Exception as _e:
        logger.warning('矢量单页 PDF 组装失败: %s', _e)
        return None


def _assemble_ql_full(well_name, p1_path, p2_path, p3_path, out_dir,
                      timestamp, dpi=150, footer_path=None, pdf_out_dir=None,
                      body_pdf_path=None, legend_img=None):
    """【2026-10-13 用户定案】quick look 完整一张图（对齐样本格式）。

    样本 BET-1 PDF 为"一张连续图"：页1 右转信息表 → 页2 免责+BH/CS 表 →
    LEGEND → 正图，纵向顺序排列、宽度一致、无分页感。

    将三张 PNG（页1/页2/页3=LEGEND+正图）统一宽度后纵向拼接为一张长图，
    输出 {well}_quicklook_full_{ts}.png，并用 PyMuPDF 输出单页
    {well}_quicklook_{ts}.pdf（页面尺寸=长图物理尺寸 px/dpi*72pt，
    一页连续、不分页）。

    【2026-10-14 用户定案】footer_path：正图道头区块 PNG（1-8 道曲线名/
    刻度/图例），拼接在长图最后作为 footer，方便阅读长图底部（样本惯例：
    长图中重复 header 条）。
    【2026-10-14 只出一次 PDF】pdf_out_dir：最终 PDF 存放目录（输出目录）；
    out_dir 仅存中间长图 PNG（临时目录），出 PDF 后即弃。

    Returns:
        (full_png, pdf_path) 绝对路径；失败返回 (None, None)。
    """
    from PIL import Image as _PIL
    _PIL.MAX_IMAGE_PIXELS = None
    # 【2026-10-20 用户定案】长图不再落盘：页1/页2/页3/footer 均可为
    # PIL Image 或路径；拼接结果仅在内存，直接产单页 PDF。
    # out_dir 仅为旧签名兼容保留（quicklook 内存流程传 None）。
    _out = Path(out_dir) if out_dir else Path('.')
    _pdf = Path(pdf_out_dir) if pdf_out_dir else _out
    _pdf = _pdf / f'{well_name}_quicklook_{timestamp}.pdf'

    # R146：优先走矢量正图路径；失败再回退原整页位图拼接
    if body_pdf_path and Path(str(body_pdf_path)).exists():
        _vp, _vpdf = _assemble_ql_vector(
            well_name, p1_path, p2_path, legend_img, body_pdf_path,
            footer_path, pdf_out_dir, timestamp, dpi=dpi)
        if _vpdf:
            return _vp, _vpdf

    def _ql_to_img(_x):
        if _x is None:
            return None
        if isinstance(_x, _PIL.Image):
            return _x.convert('RGB')
        if not Path(_x).exists():
            return None
        return _PIL.open(str(_x)).convert('RGB')

    try:
        # 【2026-10-23 R21-4】缺页不再整体放弃：p1（页1 右转表）、p2（页2
        # BH/CS 表）为**可选页**——_save_ql_bhcs_page 在无钻头/套管数据时正常
        # 返回 None（设计如此），旧逻辑因此让这类井 quicklook 完全出不了 PDF
        # （只剩 PNG）。现在缺可选页即跳过该页继续拼接，只有**正图主体 p3**
        # 缺失才放弃（有 p1/p2 时行为与旧版完全一致）。
        _imgs = []
        _p3 = None
        for _idx, _p in enumerate((p1_path, p2_path, p3_path)):
            _im = _ql_to_img(_p)
            if _im is None:
                logger.warning('整图拼接缺页, 跳过: %s', _p)
                continue
            if _idx == 2:
                _p3 = _im
            else:
                _imgs.append(_im)
        if _p3 is None:
            logger.warning('整图拼接缺正图主体, 放弃 PDF')
            return None, None
        # 统一宽度 = 页3（LEGEND+正图）宽度；页1/页2 等比缩放对齐
        _w3 = _p3.width
        _aligned = []
        for _im in _imgs:
            if _im.width != _w3:
                _h = max(1, round(_im.height * _w3 / _im.width))
                _im = _im.resize((_w3, _h), _PIL.LANCZOS)
            _aligned.append(_im)
        _aligned.append(_p3)
        # 【2026-10-14】footer = 正图道头区块，拼接到长图最后（内存 Image 或路径）
        _ft_img = _ql_to_img(footer_path) if footer_path is not None else None
        if _ft_img is not None:
            try:
                if _ft_img.width != _w3:
                    _h = max(1, round(_ft_img.height * _w3 / _ft_img.width))
                    _ft_img = _ft_img.resize((_w3, _h), _PIL.LANCZOS)
                _aligned.append(_ft_img)
                logger.debug('footer 道头区块已加入长图末尾(内存)')
            except Exception as _fe:
                logger.warning('footer 拼接失败(跳过): %s', _fe)
        _full_h = sum(_im.height for _im in _aligned)
        _canvas = _PIL.new('RGB', (_w3, _full_h), 'white')
        _yy = 0
        for _im in _aligned:
            _canvas.paste(_im, (0, _yy))
            _yy += _im.height
        # 【2026-10-14 用户反馈】长图最底部补 4px 外框粗线（footer 拼接后
        # 底缘是道头/曲线区分隔细线，缺与页1/页3 一致的外框粗线）；
        # 端点 x 对齐正图侧框线（footer 道头区块内实测左右边框位置），
        # 避免底框线两端超出侧框"出头"。
        try:
            from PIL import ImageDraw as _ID
            _xl, _xr = 0, _w3 - 1
            try:
                _ft_h = _aligned[-1].height
                _arr_f = np.asarray(_canvas.crop(
                    (0, max(0, _full_h - _ft_h), _w3, _full_h)).convert('RGB'))
                _dk = (_arr_f < 100).all(axis=2)
                _cs = np.where(_dk.any(axis=0))[0]
                if len(_cs):
                    _xl, _xr = int(_cs[0]), int(_cs[-1])
            except Exception:
                pass
            _ID.Draw(_canvas).rectangle([_xl, _full_h - 4, _xr, _full_h - 1],
                                        fill=(0, 0, 0))
        except Exception as _de:
            logger.warning('长图底部外框线绘制失败(跳过): %s', _de)
        # 【2026-10-20 用户定案】长图不落 PNG：内存画布直接产单页 PDF
        # 【2026-10-13】页面尺寸 = 长图物理尺寸: px/dpi*72pt（此前把像素
        # 当点数导致页面 50x333in、打印比例全错）。默认 150dpi 与出图一致。
        _pdf = _save_single_page_pdf_from_image(_canvas, _pdf, dpi=dpi)
        return None, _pdf
    except Exception as _e:
        logger.warning('整图拼接失败: %s', _e)
        return None, None


def _ql_norm_coord(s):
    """坐标文本规范化：全角→半角、压缩空白（保留 ° ' " 度分秒符号）。

    样本 BET-1 LAS 的 LOC 行含中文全角冒号（"TOP X：341,597.00 m"），
    lasio 按 cp1252 解码会把 UTF-8 全角字符读成 mojibake（ï¼š=：、ï¼Œ=，），
    直接绘制会显示为乱码/方框；统一还原后清洗为半角。
    """
    import re
    s = str(s or '')
    # UTF-8 → cp1252 mojibake 还原（全角标点常见映射）
    s = s.replace('ï¼š', ': ').replace('ï¼Œ', ', ').replace('ï¼ˆ', '(') \
         .replace('ï¼‰', ')').replace('ã€‚', '. ')
    s = s.replace('：', ': ').replace('，', ', ').replace('　', ' ')
    s = re.sub(r'\s+', ' ', s).strip()
    return s


def _ql_extract_xy(s):
    """从 LOC 文本提取 X/Y 坐标对（米制），找不到返回 []。

    样本 Well Coordinate 显示 4 行：Lat./Long. + X/Y；
    LOC 值如 "TOP X：341,597.00 m Y：9,886,901.00 m BOTTOM X Y"
    只保留 X/Y 两行，丢弃多余描述。
    """
    import re
    s = str(s or '').replace('ï¼š', ':').replace('ï¼Œ', ',')
    s = s.replace('：', ':').replace('，', ',')
    out = []
    x = re.search(r'X\s*[:=]\s*([\d,]+\.?\d*)', s)
    y = re.search(r'Y\s*[:=]\s*([\d,]+\.?\d*)', s)
    if x:
        out.append('X: ' + x.group(1) + ' m')
    if y:
        out.append('Y: ' + y.group(1) + ' m')
    return out


def _ql_split_coord_val(v):
    """Well Coordinate 值分 2 列：经纬度列（Lat./Long.）+ XY 列（X:/Y:）。

    【2026-10-12 用户定案】页1 井位坐标经纬度和 XY 坐标分开、分 2 列排列、适当拉开距离。
    返回 (left_lines, right_lines)；不匹配时返回 None（调用方保持单列原样）。
    """
    lines = [ln for ln in str(v).split('\n') if ln.strip()]
    lat = [ln for ln in lines if ln.lower().startswith(('lat', 'long'))]
    xy = [ln for ln in lines if ln.lower().startswith(('x:', 'y:'))]
    if lat and xy:
        return lat, xy
    return None


def _fmt_mud_density(v):
    """泥浆密度智能单位【2026-10-14 二三轮用户定案】。

    值已带单位（非纯数字）→ 原值为主不拼接；纯数字：≤3 补 g/cc、
    >7 补 ppg，3<x≤7 无常见单位区间留原数字。
    """
    _s = str(v or '').strip()
    if not _s:
        return ''
    try:
        _n = float(_s)
    except (ValueError, TypeError):
        return _s
    if _n <= 3:
        return f"{_s}g/cc"
    if _n > 7:
        return f"{_s}ppg"
    return _s


def _fmt_fluid_loss(v):
    """失水统一单位 L【2026-10-14 二四轮用户定案】。

    纯数字补大写 L（升, 大写以与数字 1 区分）；已带单位原值为主,
    仅结尾孤立小写 l（前邻数字/小数点/空格, 非 ml 等组合单位）归一为大写 L。
    """
    _s = str(v or '').strip()
    if not _s:
        return ''
    try:
        float(_s)
        return f"{_s}L"
    except (ValueError, TypeError):
        pass
    if (_s.endswith('l') and len(_s) >= 2
            and (_s[-2].isdigit() or _s[-2] in '. ')):
        return _s[:-1] + 'L'
    return _s


def _last_mud_type(v):
    """Type of Fluid in Hole 取值精简【2026-10-21 用户定案】。

    取泥浆程序串最后一段的泥浆类型：泥浆程序形如
    'Bentonite(10.5-235.00m) / Polymer(235-1523m) / KCl-HIP(1523-3062m) / KCl-HIP(3062-3735m)'，
    取末段 'Kind(..)' 的 Kind；非泥浆程序串（已是单一类型如 'Polymer'/'WATER BASED MUD'）
    原值返回。RP-13 实际末段为 KCl-HIP。"""
    s = str(v or '').strip()
    if not s:
        return s
    segs = [x.strip() for x in s.split('/') if x.strip()]
    if not segs:
        return s
    last = segs[-1]
    kind = last.split('(')[0].strip()
    return kind or last


def _ql_cfg_value(spec, well_info, param_info, du):
    """从 quick look 图版（qlpt.json header.fields_v）字段定义解析取值。

    spec 支持两种形态：
      - 字符串 "well:company" / "param:bit_size" / "special:logged_interval"
      - dict {label, src(well|param|special|join), key, keys?, sep?,
              fmt(float2), prefix, suffix, default}
    返回: str（取不到返回 ''）
    """
    if isinstance(spec, str):
        if ':' in spec:
            _src, _key = spec.split(':', 1)
            spec = {'src': _src, 'key': _key}
        else:
            spec = {'src': 'well', 'key': spec}
    if not isinstance(spec, dict):
        return ''
    src = spec.get('src', 'well')
    key = spec.get('key', '')
    v = ''
    if src == 'special':
        if key == 'logged_interval':
            _s = well_info.get('start_depth', '')
            _t = well_info.get('stop_depth', '')
            if _s or _t:
                v = f"{_s}-{_t} {du}"
        elif key == 'well_coordinate':
            # 【2026-10-12 修复】样本 Well Coordinate 为多行：Lat./Long. + X/Y。
            #   LAS LOC 行含全角冒号与多余描述，规范化后按 X/Y 拆行；
            #   LAS LATI/LONG 段（well_info.latitude/longitude）存在时优先。
            #   【2026-10-14 井设置】UTM X/Y 优先取 well_info.x_coordinate/
            #   y_coordinate（<井名>info.json 坐标组可编辑字段），回退 LOC 解析。
            wc = well_info.get('well_coordinate') or ''
            _lat = str(well_info.get('latitude') or '').strip()
            _lon = str(well_info.get('longitude') or '').strip()
            _xc = str(well_info.get('x_coordinate') or '').strip()
            _yc = str(well_info.get('y_coordinate') or '').strip()
            _lines = []
            if _lat:
                _lines.append('Lat. : ' + _ql_norm_coord(_lat))
            if _lon:
                _lines.append('Long. : ' + _ql_norm_coord(_lon))
            if _xc or _yc:
                if _xc:
                    _lines.append('X: ' + _ql_norm_coord(_xc))
                if _yc:
                    _lines.append('Y: ' + _ql_norm_coord(_yc))
            else:
                _lines.extend(_ql_extract_xy(wc))
            if not _lines:
                _n = _ql_norm_coord(wc)
                if _n:
                    _lines.append(_n)
            v = '\n'.join(_lines)
        elif key == 'processed_by':
            v = well_info.get('processed_by', '')
        elif key == 'corrected_by':
            v = well_info.get('corrected_by', '')
    elif src == 'join':
        _parts = []
        for _k in (spec.get('keys') or []):
            _pv = _ql_cfg_value(_k, well_info, param_info, du)
            if _pv:
                _parts.append(_pv)
        v = spec.get('sep', ' / ').join(_parts)
    elif src == 'param':
        v = param_info.get(key, '')
    else:
        v = well_info.get(key, '')
    if v is None or v == '':
        return spec.get('default', '')
    if spec.get('fmt') == 'float2':
        try:
            v = f"{float(v):.2f}"
        except (ValueError, TypeError):
            pass
    if spec.get('fmt') == 'mud_density':
        # 【2026-10-14 二三轮】泥浆密度智能单位（≤3→g/cc、>7→ppg、带单位原值为主）
        v = _fmt_mud_density(v)
    if spec.get('fmt') == 'fluid_loss':
        # 【2026-10-14 二四轮】失水统一单位 L（纯数字补 L、孤立小写 l 归一）
        v = _fmt_fluid_loss(v)
    if spec.get('prefix'):
        v = spec['prefix'] + str(v)
    if spec.get('suffix'):
        v = str(v) + spec['suffix']
    return str(v)


def _ql_header_rows_from_cfg(_tpl, quicklook_config, well_info, param_info, du):
    """从 quick look 图版（qlpt.json header.fields_v）解析页首两组竖排表。

    返回: (rows1, rows2)；图版未配 fields_v 时回退 None（由调用方用硬编码默认）。
    """
    _hdr = (quicklook_config or {}).get('header') or (_tpl or {}).get('header') or {}
    _fv = _hdr.get('fields_v')
    if not _fv or not isinstance(_fv, dict):
        return None, None
    _mk = lambda _list: [(_f.get('label', ''), _ql_cfg_value(_f, well_info, param_info, du))
                         for _f in (_list or [])]
    return _mk(_fv.get('table1')), _mk(_fv.get('table2'))


def fill_gas_effect(ax, md, nphi, den,
                    nphi_range=(1.1, -0.1), den_range=(1.7, 2.9),
                    color='red', alpha=0.45, zorder=1):
    """密度-中子挖掘效应填充（独立方法模块，供其它程序 import 调用）。

    纯相对位置规则（2026-10-13 用户定案）：只填充"中子在右、密度在左"
    （归一化 x_nphi > x_den）深度段两曲线之间的中间部分；
    中子相对在左（x_nphi <= x_den）一律不填。

    参数：
        ax: 目标 matplotlib Axes，其 x 轴刻度须与 nphi_range/den_range
            一致（中子为倒序刻度，密度为正序刻度）
        md: 深度数组（fill_betweenx 的 y，与 nphi/den 等长）
        nphi: 中子曲线值（NPHI/CNL/CNCF 等含氢指数）
        den: 密度曲线值（RHOB/DEN，g/cc）
        nphi_range: (左刻度, 右刻度)，中子倒序惯例 (1.1, -0.1)
        den_range: (左刻度, 右刻度)，密度正序惯例 (1.7, 2.9)
        color / alpha / zorder: 填充样式

    返回：
        实际填充的深度点数（int）
    """
    _md_s = pd.Series(md)
    _n_s = pd.Series(nphi)
    _d_s = pd.Series(den)
    if len({len(_md_s), len(_n_s), len(_d_s)}) != 1:
        logger.warning('fill_gas_effect: md/nphi/den 长度不一致 (%s/%s/%s)，按最短截取',
                       len(_md_s), len(_n_s), len(_d_s))
    _len = min(len(_md_s), len(_n_s), len(_d_s))
    _md = pd.to_numeric(_md_s.iloc[:_len], errors='coerce').reset_index(drop=True)
    _nv = pd.to_numeric(_n_s.iloc[:_len], errors='coerce').reset_index(drop=True)
    _dv = pd.to_numeric(_d_s.iloc[:_len], errors='coerce').reset_index(drop=True)

    # 归一化 x 位置（与 _plot_curve 的 set_xlim 线性映射一致）：
    # x = (v - 左刻度) / (右刻度 - 左刻度)；倒序刻度（右<左）分母为负是合法映射。
    # 防零保护用 abs：不能用 max(span, 1e-9)，否则倒序范围分母被钳成 1e-9 致填充全失。
    _n_lo, _n_hi = float(nphi_range[0]), float(nphi_range[1])
    _d_lo, _d_hi = float(den_range[0]), float(den_range[1])
    _span_n = _n_hi - _n_lo
    _span_d = _d_hi - _d_lo
    if abs(_span_n) > 1e-9:
        _x_n = (_nv - _n_lo) / _span_n
    else:
        _x_n = pd.Series(0.5, index=_nv.index)
    if abs(_span_d) > 1e-9:
        _x_d = (_dv - _d_lo) / _span_d
    else:
        _x_d = pd.Series(0.5, index=_dv.index)
    _mask = (_x_n > _x_d) & _md.notna() & _x_n.notna() & _x_d.notna()
    _nfill = int(_mask.sum())
    if _nfill > 0:
        ax.fill_betweenx(
            _md.to_numpy(), _x_d.to_numpy(), _x_n.to_numpy(),
            where=_mask.to_numpy(),
            color=color, alpha=alpha, zorder=zorder, interpolate=False)
    return _nfill



def ensure_render_gate():
    """【2026-10-30 R52】渲染门禁自动触发：logvis.py 或门禁脚本比上次门禁
    通过时间戳（_gate_pass.stamp）新 → 先跑 _test_symbol_texture.py，
    FAIL 即抛异常中止出图；门禁脚本缺失的部署环境跳过并记日志。
    背景（用户 2026-10-30 定案）：可视化问题已多次反复（R48 底色/R49 断行/
    R50 密疏），检测必须焊进出图流程——不依赖任何人记得手动跑门禁。"""
    import subprocess
    _here = Path(__file__).resolve().parent
    _gate = _here / '_test_symbol_texture.py'
    if not _gate.exists():
        logger.debug('渲染门禁脚本缺失，跳过自动门禁: %s', _gate)
        return
    _stamp = _here / '_gate_pass.stamp'
    _src = Path(__file__).resolve()
    _key = max(_src.stat().st_mtime, _gate.stat().st_mtime)
    if _stamp.exists() and _stamp.stat().st_mtime >= _key:
        return
    logger.info('渲染门禁触发（logvis/门禁脚本有更新），运行 _test_symbol_texture.py ...')
    # 【R99】Windows 下默认按系统编码(GBK)解码子进程输出，门禁脚本输出里有
    # UTF-8 中文/符号 → _readerthread 抛 UnicodeDecodeError，门禁被误判失败。
    # 显式按 UTF-8 解码并容错，且给子进程固定 UTF-8 输出。
    _env = dict(os.environ)
    _env['PYTHONIOENCODING'] = 'utf-8'
    _env['PYTHONUTF8'] = '1'
    try:
        _r = subprocess.run([sys.executable, str(_gate)], cwd=str(_here),
                            capture_output=True, text=True, timeout=600,
                            encoding='utf-8', errors='replace', env=_env)
    except subprocess.TimeoutExpired:
        raise RuntimeError('渲染门禁超时(600s)，禁止出图')
    _tail = '\n'.join((( _r.stdout or '') + (('' if not _r.stderr else '\n' + _r.stderr))
                       ).splitlines()[-10:])
    if _r.returncode != 0:
        logger.error('渲染门禁 FAIL（exit %d）——出图中止。门禁输出尾部:\n%s',
                     _r.returncode, _tail)
        raise RuntimeError('渲染门禁 _test_symbol_texture.py 未通过（exit %d），'
                           '禁止出图，详见运行日志' % _r.returncode)
    _stamp.write_text(str(datetime.datetime.now()))
    logger.info('渲染门禁 PASS（自动触发），时间戳已更新。\n%s', _tail)


# 图面 QC 跳过行距断言的岩性（符号本身天然不规则/随机虚线）：
# 火成岩人字纹/杂斑、蒸发岩 dash 类
_QC_SKIP_LITH_PREFIX = ('basalt', 'ign', 'volcanic', 'andesite', 'rhyolite',
                        'granite', 'diorite', 'porphyry', 'spilit',
                        'halite', 'anhy')


def figure_texture_qc(fig, well_name='', data=None):
    """【2026-10-30 R52/R52b】出图前图面纹理 QC（报告不阻断，logger.warning 留痕）：
    对打 _lith_qc 标记的符号道（岩性道=整宽 3%-97%、PROFILE 道=矿物带左缘
    2%-20% 窄条），按**岩性游程**（_contiguous_lith_runs 唯一分段源）逐段做
    整段墨迹检查（两道）+ 行距均匀性（**仅岩性道**），兜底抓渲染门禁盲区/
    GUI 路径回归。
    【R52b】分段必须用岩性游程而非固定窗口——不同岩性符号天然行距不同
    （砖纹/点阵/横线混在一个 1400px 窗里 CV 必然虚高，111D 实测假阳性 9 窗）。
    【R52c】行距断言仅限岩性道：PROFILE 道是矿物比例**堆叠带**，各矿物子带
    宽度随深度变化，任何固定窄条都会横穿移动的子带边界混入不同符号行距
    （111D 实测 4 条灰岩游程假阳性，rowcheck 证伪）——PROFILE 带行距由渲染
    门禁的合成矿物抖动场景把关，QC 侧只查空白/墨迹。
    阈值比门禁宽（CV>0.5、空缺>3×中位行距）——本 QC 无逐段符号类别信息，
    只报"肉眼可见"级异常；精细判定仍以 _test_symbol_texture.py 为准。
    返回问题列表（写入 results['render_qc_warnings']）。"""
    problems = []
    arr = np.asarray(fig.canvas.buffer_rgba())[:, :, :3]
    H, W = arr.shape[:2]
    # 岩性游程（两道唯一分段源），[(i0, i1, lith)] 索引闭区间
    runs = []
    _md = None
    if data is not None and 'LITHOLOGY' in getattr(data, 'columns', []):
        _md = (data['MD'] if 'MD' in data.columns else data.index)
        _liths = data['LITHOLOGY'].astype(str).str.lower().tolist()
        _valid = None
        if 'VALID_CURVES_COUNT' in data.columns:
            _valid = (data['VALID_CURVES_COUNT'] >= 3).tolist()
        runs = _contiguous_lith_runs(_liths, _valid)
    for ax in fig.axes:
        _tag = getattr(ax, '_lith_qc', None)
        if not _tag:
            continue
        xa0, xa1 = ax.get_xlim()
        ya0, ya1 = ax.get_ylim()
        d_top, d_bot = min(ya0, ya1), max(ya0, ya1)
        fx0, fx1 = ((0.03, 0.97) if _tag == 'lith' else (0.02, 0.20))
        x_l = xa0 + (xa1 - xa0) * min(fx0, fx1)
        x_r = xa0 + (xa1 - xa0) * max(fx0, fx1)
        _pa = ax.transData.transform((x_l, d_bot))
        _pb = ax.transData.transform((x_r, d_top))
        r_top = max(0, int(min(H - _pa[1], H - _pb[1])) + 1)
        r_bot = min(H, int(max(H - _pa[1], H - _pb[1])) - 1)
        c0 = max(0, int(min(_pa[0], _pb[0])) + 2)
        c1 = min(W, int(max(_pa[0], _pb[0])) - 2)
        if r_bot - r_top < 200 or c1 - c0 < 8:
            continue

        def _row_of(_d):
            _f = (_d - d_top) / max(d_bot - d_top, 1e-9)
            return int(r_top + _f * (r_bot - r_top))

        for (i0, i1, lith) in runs:
            if _md is None:
                break
            d0 = float(_md.iloc[i0])
            d1 = float(_md.iloc[i1])
            if any(lith.startswith(_p) for _p in _QC_SKIP_LITH_PREFIX):
                continue    # 火成岩人字纹/蒸发岩 dash 类符号天然不规则
            if _tag != 'lith':
                pass        # 【R52c】PROFILE 堆叠带不做行距断言（见 docstring）
            ra, rb = _row_of(d0), _row_of(d1)
            ra2, rb2 = max(ra, r_top), min(rb, r_bot)
            if rb2 - ra2 < 180:
                continue    # 段高不足（<~5m）不做行距断言，薄段由相邻段接续
            reg = arr[ra2:rb2, c0:c1].astype(int)
            med = np.median(reg, axis=1, keepdims=True)
            ink = (np.abs(reg - med).sum(axis=2) > 120)
            tot = float(ink.mean())
            if tot < 0.004:
                problems.append('%s %.0f-%.0fm %s: 整段墨迹率 %.4f——疑似纯底色无符号'
                                % (well_name, d0, d1, lith, tot))
                continue
            rowd = ink.sum(axis=1).astype(float)
            if rowd.max() <= 0:
                continue
            thr = rowd.max() * 0.5
            peaks, i, n = [], 0, len(rowd)
            while i < n:
                if rowd[i] > thr:
                    j = i
                    while j < n and rowd[j] > thr:
                        j += 1
                    peaks.append((i + j) / 2.0)
                    i = j
                else:
                    i += 1
            dd = np.diff(peaks)
            dd = dd[(dd > 4) & (dd < 400)]
            if len(dd) < 10:
                continue
            if _tag != 'lith':
                continue    # 【R52c】PROFILE 堆叠带只查空白，不做行距断言
            pitch = float(np.median(dd))
            cv = float(dd.std() / pitch)
            gaps = int((dd > 3.0 * pitch).sum())
            if cv > 0.5 or gaps:
                problems.append(
                    '%s %.0f-%.0fm %s: 行距 CV=%.2f 空缺=%d (pitch=%.1fpx)'
                    '——疑似间隔不一致/稀疏' % (well_name, d0, d1, lith, cv, gaps, pitch))
    for _p in problems:
        logger.warning('图面纹理QC: %s', _p)
    if not problems:
        logger.info('图面纹理QC: 通过（符号道行距/墨迹无异常段）')
    return problems



def visualize_composite_log(data, results, gas_data=None, quicklook_config=None):
    """综合图绘制流程入口（用户2026-10-15"综合图走可视化综合图的绘制流程，
    快速解释走可视化快速解释的绘制流程，前期处理流程一样"）。

    cmpt 图版 → 图头(18字段信息表/图例) → 正图 → footer → 单页 PDF。
    前期处理流程（数据加载/QC/计算/岩性/沉积相/解释）由调用方 logInt
    主流程完成，与本绘制流程无关。
    """
    return _render_log_plot(data, results, gas_data=gas_data, quicklook=False,
                            quicklook_config=quicklook_config)


def visualize_quicklook_log(data, results, gas_data=None, quicklook_config=None,
                            company_logo=None, contractor_logo=None):
    """快速解释图绘制流程入口（与综合图绘制流程并列、互不混用）。

    qlpt 图版 → 页1 右转表(表1/表2) → 页2 BH/CS → 页3 LEGEND+正图
    → footer 拼装 → 单页 PDF。quicklook_config/图标仅本流程使用。
    """
    return _render_log_plot(data, results, gas_data=gas_data, quicklook=True,
                            quicklook_config=quicklook_config,
                            company_logo=company_logo,
                            contractor_logo=contractor_logo)


def _render_log_plot(data, results, gas_data=None, quicklook=False,
                            company_logo=None, contractor_logo=None,
                            quicklook_config=None):
    """可视化综合测井图，可选气测数据道
    
    Args:
        data: 主测井数据 DataFrame，必须包含MD列
        results: 结果字典，包含 well_name, output_dir, las_info 等
        gas_data: 可选的气测数据 DataFrame，包含MD和气体组分列（如TG, C1, C2等）
        quicklook: 是否为 quick look 快速解释格式
            （True: 图头=Well Logging Interpretation Result Plot + BOREHOLE/CASING RECORD
             + 井位表 + LEGEND 流体类别；False: 标准 Composite Log Plot 版式）
        company_logo: 左上角业主图标路径（随业主动态更换），None 用 symbol/company.png
        contractor_logo: 右上角承包商图标路径（随业主动态更换），None 用 symbol/contractor.png
        quicklook_config: quick look 出图格式配置 dict（图例顺序/颜色/标题可随甲方变化），
            None 用内置默认（BET-1 masterlog 12 类流体）。
            字段: format_name / title_template / legend_title / legend_items[{'label','color'}]
            兼容说明（2026-10-10 图版化）: quicklook_config 仍优先；未传时
            logvis 直接调用 templates/qlpt.json（快速解释图版）出图。
    """
    # 【2026-10-10 图版化】读取图版：quicklook→qlpt.json，综合图→cmpt.json；
    # 显式传入 quicklook_config（旧式配置）时以其覆盖图版同名字段，向后兼容。
    # 【2026-10-30 R52】渲染门禁自动触发（可视化问题多次反复，检测必须
    # 焊进出图流程）：logvis/门禁脚本有更新 → 先跑合成井纹理门禁，FAIL 中止
    ensure_render_gate()
    _tpl = {}
    if quicklook_config and isinstance(quicklook_config, dict):
        _tpl = dict(quicklook_config)
    else:
        _tpl = load_plot_template('qlpt' if quicklook else 'cmpt') or {}
    _fig_cfg = _tpl.get('figure') or {}
    _title_cfg = _tpl.get('title') or {}
    _ds_cfg = _tpl.get('depth_scale') or {}
    _lith_cfg = _tpl.get('lithology') or {}
    _io_cfg = _tpl.get('io') or {}
    global _TPL_DEPTH_SCALE, _TPL_CURVE_SCALE, _WELLINFO_FLAT
    _TPL_DEPTH_SCALE = _ds_cfg or None
    _TPL_CURVE_SCALE = (_fig_cfg.get('curve_scale') or _fig_cfg.get('curve_scale_den') or None)
    # 【2026-10-14】<井名>info.json 非空值优先于图版（深度比例尺 curve_scale_ft/m 等）
    _WELLINFO_FLAT = _load_well_info_json(results)
    _lith_colors_tpl = _lith_cfg.get('colors')
    if isinstance(_lith_colors_tpl, dict) and _lith_colors_tpl:
        LITH_BG_COLORS.update(_lith_colors_tpl)
    # 【2026-10-13 用户要求】图内所有字体一致：未显式指定字体的文字（刻度
    # 数字、Depth 标签等默认 DejaVu Sans）统一为微软雅黑，与表1/表2/表3 一致
    plt.rcParams['font.family'] = 'sans-serif'
    plt.rcParams['font.sans-serif'] = (['Microsoft YaHei']
                                       + list(plt.rcParams['font.sans-serif']))
    if data is None:
        logger.error("数据未加载")
        return None
    
    try:
        if 'MD' not in data.columns:
            logger.error("数据中缺少Depth列 'MD'")
            return None
        
        data = data.sort_values('MD').reset_index(drop=True)
        if len(data) == 0:
            logger.error("数据为空")
            return None
        
        depth = data['MD']

        # 气测单位自动归一：TGAS 为 unit 时 ×200 = ppm（印尼惯例，量级守卫防重复换算）
        if gas_data is not None and 'TGAS' in gas_data.columns:
            _tg = pd.to_numeric(gas_data['TGAS'], errors='coerce')
            if _tg.notna().any() and 0 < _tg.median() < 1000:
                gas_data = gas_data.copy()
                gas_data['TGAS'] = _tg * 200.0
                logger.info('气测 TGAS 按 unit×200 换算为 ppm')
        
        # 定义有效曲线列表（原始测井曲线，不包括计算出来的曲线如Sw、VSH等）
        # 10条曲线：CAL, SP, GR, 3条电阻率, 4条孔隙度
        # 添加阵列感应曲线：AT10-AT90（阵列感应）、M2R1-M2RX（多阵列感应）
        raw_curves = ['CAL', 'SP', 'GR', 'RT', 'LLD', 'ILD', 'R90', 'MSFL', 'LLS', 
                      'AT10', 'AT20', 'AT30', 'AT60', 'AT90',
                      'M2R1', 'M2R2', 'M2R3', 'M2R6', 'M2RX',
                      'DEN', 'RHOB', 'NPHI', 'CNL', 'DT', 'DTCO', 'AC', 'PE']
        
        # 找到有有效曲线的深度范围
        # 顶部：从第一条有有效曲线的深度开始
        # 底部：到最后一条有有效曲线的深度截止
        # 如果某段深度所有10条曲线的值都无效（NaN或超出合理范围），则不绘制这段区域
        
        # 获取数据中实际可用的曲线
        # 【R107 2026-11-26 用户定案】无效曲线不画：全程一条直线（如本井 SP
        # 恒定）、或有效点 <5% 的曲线，解释里也已剔除，绘图同步跳过。
        available_curves = [curve for curve in raw_curves
                            if curve in data.columns
                            and not _curve_is_dead(data, curve)]

        # 【2026-10-21 R18】绘图前置：套管/水泥块段与「有效曲线 <3 条」段整段置空
        # （只作用于绘图副本，不回写 processed.csv）
        _pr_cfg = _load_plot_range_cfg()
        _minc_draw = int(_pr_cfg.get('start_min_valid_curves', 3) or 3)
        # 【R101】孔/套管标记先留底：_blank_borehole_and_lowcurve() 会把套管内
        # 布尔列统一置 False（绘图副本口径），底部"裸眼段起点"判据就再也找不到
        # 套管点（实测 TITAS-31 只剩 0 点、图从 45 m 的套管内起画）。这里先快照。
        _cs_snapshot = (data['IS_CASING'].fillna(False).astype(str).str.lower()
                        .isin(('true', '1', '1.0')) if 'IS_CASING' in data.columns else None)
        data, _n_blank = _blank_borehole_and_lowcurve(
            data, _minc_draw, '快速解释图' if quicklook else '综合图')

        # 使用数据的实际深度范围，不进行有效曲线过滤
        # 确保完整绘制所有数据，不因为有效曲线判断而裁剪
        # 【2026-10-08 用户要求】可视化出图从套管外（裸眼段）开始：
        # IS_CASING=True 的套管段点测井反映泥浆/钢材，不作为绘图起点，
        # depth_min 取第一个裸眼采样点（BET-1 实测：6307→6456ft）
        actual_first_depth = data['MD'].iloc[0]
        if _cs_snapshot is not None and bool(_cs_snapshot.any()) and len(_cs_snapshot) == len(data):
            _oh = data.loc[~_cs_snapshot.values, 'MD']
            if len(_oh) > 0:
                actual_first_depth = float(_oh.iloc[0])
                logger.info('从裸眼段起点 %.1f 开始（套管段已跳过，%d 点）',
                            actual_first_depth, int(_cs_snapshot.sum()))
        # 【2026-10-21 R18 用户口径】"出图也要参照综合图的要求，少于3条有效曲线
        # 或者在套管内就不绘制，只绘制在裸眼的井段图" —— 综合图起点判据是
        # VALID_CURVES_COUNT >= 3（config plot_range.start_min_valid_curves），
        # 快速解释此前**完全没接**这条规则 ⇒ 导管/表层/未测段（RP-13 占 84%）
        # 整段画成空白道。这里把同一判据接到两种图上。
        _plot_start_cfg = _load_plot_range_cfg()
        if _plot_start_cfg.get('enabled', True):
            _minc = int(_plot_start_cfg.get('start_min_valid_curves', 3) or 3)
            if 'VALID_CURVES_COUNT' in data.columns:
                _vc = pd.to_numeric(data['VALID_CURVES_COUNT'], errors='coerce').fillna(0)
                _ok = data.loc[_vc >= _minc, 'MD']
                if 'IS_CASING' in data.columns:
                    _cs2 = data['IS_CASING'].fillna(False).astype(str).str.lower().isin(
                        ('true', '1', '1.0'))
                    _ok = _ok[~_cs2.reindex(_ok.index, fill_value=False)]
                if len(_ok) > 0:
                    _new_first = float(_ok.iloc[0])
                    if _new_first > actual_first_depth:
                        logger.info(
                            '出图起点裁剪: %.1f → %.1f m'
                            '（首个有效曲线 ≥%d 的深度，其上井段不绘制）',
                            actual_first_depth, _new_first, _minc)
                        actual_first_depth = _new_first
        actual_last_depth = data['MD'].iloc[-1]
        
        # 深度刻度显示范围：向下取整到10个深度单位（顶部），向上取整到10个深度单位（底部）。
        # 【2026-10-09 公英制自适应】10 的倍数在米制（整十米）与英制（整十英尺，
        # 深度道刻度（米制主100/次10；英制主100/次20）均为10的倍数）下都自洽，无需按单位区分步长。
        depth_min = ((int(float(actual_first_depth)) // 10) * 10)
        depth_max = ((int(float(actual_last_depth)) + 9) // 10) * 10
            
        depth_range = depth_max - depth_min
        
        if depth_range <= 0:
            logger.error("Depth范围无效")
            return None
        
        # logger.info(f"深度范围: {depth_min:.1f}m - {depth_max:.1f}m")
        # logger.info(f"实际数据深度范围: {data['MD'].min():.1f}m - {data['MD'].max():.1f}m")
        # logger.info(f"总数据点数: {len(data)}")
        # logger.info(f"可用曲线: {available_curves}")
        
        # 检查数据第一行和最后一行（调试用）
        # logger.info(f"第一行数据: MD={data['MD'].iloc[0]:.1f}")
        # for curve in available_curves[:5]:
        #     if curve in data.columns:
        #         logger.info(f"  {curve}={data[curve].iloc[0]}")
        # logger.info(f"最后一行数据: MD={data['MD'].iloc[-1]:.1f}")
        # for curve in available_curves[:5]:
        #     if curve in data.columns:
        #         logger.info(f"  {curve}={data[curve].iloc[-1]}")
        
        # 检查曲线数据和深度数据的长度（调试用）
        # for curve in available_curves:
        #     if curve in data.columns:
        #         curve_len = len(data[curve])
        #         depth_len = len(depth)
        #         if curve_len != depth_len:
        #             logger.warning(f"曲线 {curve} 长度({curve_len})与深度长度({depth_len})不一致")
        #         # 检查曲线数据的有效范围
        #         valid_data = data[curve].dropna()
        #         if len(valid_data) > 0:
        #             logger.info(f"  {curve}: min={valid_data.min():.2f}, max={valid_data.max():.2f}, valid_count={len(valid_data)}")
        
        valid_curves = ['GR', 'RT', 'LLD', 'ILD', 'R90', 'MSFL', 'LLS',
                  'AT10', 'AT20', 'AT30', 'AT60', 'AT90',
                  'M2R1', 'M2R2', 'M2R3', 'M2R6', 'M2RX',
                  'DEN', 'RHOB', 'NPHI', 'CNL', 'DT', 'DTCO', 'AC', 'PE', 'PEF', 'CAL', 'CALS', 'CALI']
        available_curves = [curve for curve in valid_curves if curve in data.columns]
        has_enough_curves = len(available_curves) >= 2
        
        # ========== 预识别电阻率曲线和BS曲线（用于动态计算图头区高度和对齐刻度线） ==========
        # 【2026-10-15 用户要求】侧向电阻率只有 RD/RS/MSFL 等就只绘制3条（一道）；
        # 阵列电阻率 AT/AF/M2R 系列（浅→深 10-90 或 10-120）要完全绘制——
        # 每条阵列曲线自成一条刻度槽；传统与阵列两者都有时增加电阻率道（分两道）。
        traditional_res = {
            'MSFL': ['MSFL', 'RMSL'],
            'LLS': ['LLS', 'RS'],
            'LLD': ['LLD', 'RD', 'RT', 'ILD', 'R90']
        }

        trad_res_cols = []
        for _rt in ('MSFL', 'LLS', 'LLD'):
            for col in traditional_res[_rt]:
                if col in data.columns and col not in trad_res_cols:
                    trad_res_cols.append(col)
                    break

        # 阵列系列：前缀 + 浅→深后缀（用户2026-10-15补充：不只 AT/M2R 开头，
        # 还有 AF 开头，均为 10-90 或 10-120）；取第一个有命中的前缀系列全部曲线
        _ARRAY_SERIES = [
            ('AT', ['AT10', 'AT20', 'AT30', 'AT60', 'AT90']),
            ('AF', ['AF10', 'AF20', 'AF30', 'AF60', 'AF90', 'AF120']),
            ('M2R', ['M2R1', 'M2R2', 'M2R3', 'M2R6', 'M2RX']),
            # 【2026-10-21 R18】补 RAL 系列（HAL7506 等老井的阵列电阻率，1~5 编号；
            #   RAL1 探测最深 → 按浅→深排 RAL5…RAL1，与 AT/AF 的槽位顺序一致）
            ('RAL', ['RAL5', 'RAL4', 'RAL3', 'RAL2', 'RAL1']),
        ]
        array_res_cols = []
        for _pfx, _members in _ARRAY_SERIES:
            _hits = [c for c in _members if c in data.columns]
            if _hits:
                array_res_cols = _hits
                break

        # 【2026-10-16 / 2026-10-21 用户定案】RT 来自阵列回填时不绘旧电阻率道。
        # 【R18 强化】用户口径："没有 RD/RS/MSFL 等曲线只有 RT 的老电阻率道，
        #   在有阵列及其它电阻率道的情况下不用绘制了，但阵列的电阻率道必须绘制"。
        #   ⇒ 判据从"数值一致"放宽为"**无任何原生侧向曲线**"（MSFL/RMSL/LLS/RS/
        #   LLD/RD 全无），此时传统道只剩 RT/ILD/R90 这类回填/单曲线 → 整道不绘。
        #   数值一致检查保留为附加证据（ILT 等多源混合情形下仍能识别）。
        _NATIVE_LATERAL = ('MSFL', 'RMSL', 'LLS', 'RS', 'LLD', 'RD')

        def _drop_trad_backfill_rt(trad_list, arr_cols):
            """传统道仅由回填 RT 构成且存在阵列道 → 传统道置空。"""
            if not trad_list or not arr_cols:
                return trad_list
            if any(c in _NATIVE_LATERAL for c in trad_list):
                return trad_list
            _extra = ''
            _rt_ser = pd.to_numeric(data['RT'], errors='coerce') \
                if 'RT' in data.columns else None
            if _rt_ser is not None:
                for _ac in arr_cols:
                    _ar = pd.to_numeric(data[_ac], errors='coerce')
                    _both = _rt_ser.notna() & _ar.notna()
                    if _both.sum() >= 100 and float(
                            (_rt_ser[_both] == _ar[_both]).mean()) > 0.95:
                        _extra = f'（RT 与 {_ac} 数值一致=回填）'
                        break
            logger.info('传统电阻率道仅含回填 RT/ILD/R90（无 RD/RS/MSFL 等原生'
                        '侧向）且存在阵列道 %s → 不绘传统电阻率道%s',
                        arr_cols, _extra)
            return []

        trad_res_cols = _drop_trad_backfill_rt(trad_res_cols, array_res_cols)

        # 向后兼容：下游（绘图块）沿用分道视图
        resistivity_cols_pre = trad_res_cols + array_res_cols
        has_traditional_pre = bool(trad_res_cols)
        # 【2026-10-15 用户要求】快速图（现场出图）传统道"尽量全"：传统系列池中
        # 所有出现的列都画（如 LLD 与 RT 并存时都保留）；综合图（后方分析）
        # 传统道精选3条（深/中/浅——判岩性油气层核心），沿用上方 alias 归并结果
        _trad_pool = []
        for _aliases in traditional_res.values():
            for col in _aliases:
                if col in data.columns and col not in _trad_pool:
                    _trad_pool.append(col)
        trad_res_all = [c for c in ['MSFL', 'RMSL', 'LLS', 'RS',
                                    'LLD', 'RD', 'RT', 'ILD', 'R90'] if c in _trad_pool]
        # 【2026-10-16 / R18】快速图传统池同样剔除回填 RT（与综合图口径一致）
        trad_res_all = _drop_trad_backfill_rt(trad_res_all, array_res_cols)
        # TG（全烃）在快速图并入传统电阻率道末槽 → 槽位规划需预留 1 个
        has_gas_pre = gas_data is not None and len(gas_data) > 0
        if quicklook:
            _tg_extra = 1 if (has_gas_pre and (trad_res_all or array_res_cols)) else 0
            n_res_curves = max(len(trad_res_all) + _tg_extra, len(array_res_cols))
        else:
            n_res_curves = max(len(trad_res_cols), len(array_res_cols))
        
        # 检查是否有BS曲线
        has_bs = _find_column(data, ['BS', 'BIT', 'BITSIZE', 'BIT_SIZE', 'BSIZE', 'DRILL_BIT']) is not None
        # 【2026-10-21 R18】无 BS 列但有井眼程序时也会占一个槽位（合成 BIT 曲线）
        if not has_bs and (results or {}).get('hole_program'):
            has_bs = True
        
        # ========== 计算最大曲线数量和对齐刻度位置 ==========
        # 第1道（岩性道）：BS(有则算)+CAL+SP+GR = 4(有BS)或3(无BS)，
        #                   +KTH(无铀伽马,有则算)【2026-10-16 用户要求】
        # 第2道（电阻率道）：n_res_curves（传统3条或阵列感应5条）
        # 第3道（孔隙度道）：PE+NPHI+RHOB+DT = 4
        _kth_col_pre = _find_column(data, ['KTH', 'CGR'])
        n_track1_curves = (4 if has_bs else 3) + (1 if _kth_col_pre else 0)
        n_track3_curves = 4
        max_curves = max(n_track1_curves, n_res_curves, n_track3_curves)

        # 确保至少3个刻度位置，最多8个
        max_curves = max(3, min(max_curves, 8))

        # 动态计算图头区高度：每条曲线2.0cm + 底部0.5cm余量
        # 【2026-10-10 图版化】每条曲线高度可配（图版 figure.header_per_curve_cm）
        # 【2026-10-16 用户要求】刻度条纵向间距整体压缩：默认 2.0 → 1.7cm，
        # 为气测道容纳 MCH 等更多刻度槽留出纵向空间
        _hpc = _fig_cfg.get('header_per_curve_cm') or 1.7
        HEADER_HEIGHT_CM_ADJUSTED = max_curves * _hpc + 0.5
        # 计算对齐刻度位置（从底部0.8cm到顶部0.8cm均匀分布）
        ALIGNED_POSITIONS_CM = []
        for i in range(max_curves):
            pos = 0.8 + i * (HEADER_HEIGHT_CM_ADJUSTED - 1.6) / max(max_curves - 1, 1)
            ALIGNED_POSITIONS_CM.append(pos)
        
        cm_to_inch = 1 / 2.54
        header_height_inch = HEADER_HEIGHT_CM_ADJUSTED * cm_to_inch
        title_las_gap_inch = TITLE_LAS_GAP_CM * cm_to_inch
        las_header_gap_inch = LAS_HEADER_GAP_CM * cm_to_inch
        # 【2026-10-10 图版化】标题区高度可配（图版 figure.title_height_cm）
        _title_h_cm = _fig_cfg.get('title_height_cm') or TITLE_HEIGHT_CM
        title_height_inch = _title_h_cm * cm_to_inch

        # 计算曲线区高度（比例尺可配：英制默认 1:240(den=240)，可 1:480(den=480)；
        # 公制默认 1:200(den=200)，可 1:500(den=500)。图版 figure.curve_scale={'ft':'1:240','m':'1:200'}
        # 或 figure.curve_scale_den={'ft':240,'m':200}）
        _du = DEPTH_UNIT if DEPTH_UNIT != 'auto' else _detect_depth_unit(depth_min, depth_max)
        _scale_cfg = _fig_cfg.get('curve_scale')
        _legacy_den = _fig_cfg.get('curve_scale_den')
        # 解析 '1:240' 或 240 两种形态；兼容 dict{ft,m} / 标量 / 字符串旧形态
        def _parse_den(v, default):
            if isinstance(v, (int, float)):
                return int(v)
            if isinstance(v, str) and ':' in v:
                try:
                    return int(v.split(':')[1])
                except Exception:
                    return default
            return default
        if isinstance(_legacy_den, dict) or isinstance(_scale_cfg, dict):
            # dict 形态：curve_scale_den dict 优先，curve_scale dict 兜底
            _d = _legacy_den if isinstance(_legacy_den, dict) else {}
            _s = _scale_cfg if isinstance(_scale_cfg, dict) else {}
            _den_ft = _parse_den(_d.get('ft'), _parse_den(_s.get('ft'), 240))
            _den_m = _parse_den(_d.get('m'), _parse_den(_s.get('m'), 200))
        else:
            # 旧单值形态（cmpt.json）：curve_scale_den=240 / curve_scale='1:200'
            _den_ft = _parse_den(_legacy_den if _legacy_den is not None else _scale_cfg, 240)
            _den_m = _parse_den(_scale_cfg, 200)
        _scale_den = _den_ft if _du == 'ft' else _den_m
        curve_height_cm = depth_range * (30.48 if _du == 'ft' else 100) / _scale_den
        curve_height_inch = curve_height_cm * cm_to_inch

        # 计算LAS信息区高度（4列，5行数据 + 3部分图例*2行，每行约1.3cm）
        # 【2026-10-10 图版化】图版 figure.las_height_cm 可配；null 按自动
        _las_h_tpl = _fig_cfg.get('las_height_cm')
        las_height_cm = _las_h_tpl if _las_h_tpl else (11 * 1.3)
        if quicklook:
            # 【2026-10-10 单页式 quick look】图头区（LAS 区）放竖排转置信息表
            # （表1 井位 15 字段 + 表2 测量 12 字段竖排）+ 免责声明 + BOREHOLE/CASING
            # 并排 3 列表 + LEGEND 两列排布。竖排表占用高度大，默认 32cm
            # （图版 figure.las_height_cm 可配；null 按自动）。
            las_height_cm = _las_h_tpl if _las_h_tpl else 32
        las_height_inch = las_height_cm * cm_to_inch

        # 总高度 = 图名高度 + 图名-LAS间隔 + LAS高度 + 图头区高度 + 曲线区高度
        # 去掉LAS-图头区间隔，让LAS信息区直接紧贴图头区，避免黑色带状区域
        total_height_inch = curve_height_inch + header_height_inch + las_height_inch + title_las_gap_inch + title_height_inch
        # 【2026-10-10 图版化】整图最低高度可配（图版 figure.min_total_height_inch）
        total_height_inch = max(total_height_inch, _fig_cfg.get('min_total_height_inch') or 14)
        
        # 计算各部分占总高度的比例
        curve_height_ratio = curve_height_inch / total_height_inch
        header_height_ratio = header_height_inch / total_height_inch
        las_height_ratio = las_height_inch / total_height_inch
        title_las_gap_ratio = title_las_gap_inch / total_height_inch
        las_header_gap_ratio = las_header_gap_inch / total_height_inch
        title_height_ratio = title_height_inch / total_height_inch
        
        # 从底部往上计算位置（确保曲线区高度正确）
        # 曲线区上边界 = 曲线区高度占总高度的比例
        header_bottom_y = curve_height_ratio
        # 图头区上边界 = 曲线区上边界 + 图头区高度
        header_top_y = header_bottom_y + header_height_ratio
        # LAS信息区下边界 = 图头区上边界（直接紧贴，无间隔）
        las_bottom_y = header_top_y
        # LAS信息区上边界 = LAS下边界 + LAS高度
        las_top_y = las_bottom_y + las_height_ratio
        # 图名底部位置 = LAS上边界 + 图名-LAS间隔
        title_bottom_y = las_top_y + title_las_gap_ratio
        
        # 如果图名超出figure范围，调整总高度
        if title_bottom_y > 0.99:
            extra_height_inch = (title_bottom_y - 0.99) * total_height_inch
            total_height_inch += extra_height_inch
            # logger.info(f"图名超出范围，增加总高度: {extra_height_inch:.1f} inch")
            # 重新计算比例
            curve_height_ratio = curve_height_inch / total_height_inch
            header_height_ratio = header_height_inch / total_height_inch
            las_height_ratio = las_height_inch / total_height_inch
            title_las_gap_ratio = title_las_gap_inch / total_height_inch
            # 重新计算位置
            header_bottom_y = curve_height_ratio
            header_top_y = header_bottom_y + header_height_ratio
            las_bottom_y = header_top_y
            las_top_y = las_bottom_y + las_height_ratio
            title_bottom_y = las_top_y + title_las_gap_ratio
        
        # 添加关键调试信息（调试用）
        # logger.info(f"深度范围差值: {depth_range:.1f}m")
        # logger.info(f"曲线区高度(cm): {curve_height_cm:.1f}")
        # logger.info(f"曲线区高度(inch): {curve_height_inch:.1f}")
        # logger.info(f"总高度(inch): {total_height_inch:.1f}")
        # logger.info(f"curve_height_ratio: {curve_height_ratio:.4f}")
        # logger.info(f"header_height_ratio: {header_height_ratio:.4f}")
        # logger.info(f"header_bottom_y: {header_bottom_y:.4f}")
        # logger.info(f"header_top_y: {header_top_y:.4f}")
        # logger.info(f"图头区高度: {header_top_y - header_bottom_y:.4f}")
        
        # 【2026-10-10 图版化】图宽可配（图版 figure.figwidth_inch，默认24）
        # 【2026-10-27 R27】figure 必须用与 savefig 相同的 dpi 创建：此前缺省
        # dpi=100、savefig 用模板 150 —— 设备像素按 100dpi 计算，最终被
        # nearest 放大 1.5 倍，矢量瓦片斜缝出现锯齿（"毛毛刺刺"），
        # 竖线因轴对齐不受影响。dpi 一致后瓦片 1:1 贴图。
        _fig_w = _fig_cfg.get('figwidth_inch') or 24
        _fig_dpi = int(_fig_cfg.get('dpi') or 150)
        fig = plt.figure(figsize=(_fig_w, total_height_inch), dpi=_fig_dpi)
        has_gas = gas_data is not None and len(gas_data) > 0
        
        # 预检测气测曲线数量（用于动态计算气测道宽度）
        gas_track_width = 0.6
        if has_gas:
            gas_curve_cols_pre = _find_gas_columns(gas_data)
            tg_keywords = ('TG', 'TOTGAS', 'TOTALGAS', 'TOTAL_GAS', 'GAS_TOTAL', 'GAS', 'TOTAL', 'TOTG')
            tg_found_pre = any(col.upper().strip() in tg_keywords for col in gas_curve_cols_pre) if gas_curve_cols_pre else False
            component_cols_pre = [col for col in gas_curve_cols_pre if not col.upper().strip() in tg_keywords] if gas_curve_cols_pre else []
            gas_curve_count = (1 if tg_found_pre else 0) + len(component_cols_pre)
            # 动态宽度：每条曲线0.15单位，最小0.4，最大2.0
            # 【2026-10-10 图版化】气测道宽度参数可配（图版 figure.gas_track_width_*）
            _gtw_min = _fig_cfg.get('gas_track_width_min') or 0.4
            _gtw_max = _fig_cfg.get('gas_track_width_max') or 2.0
            _gtw_per = _fig_cfg.get('gas_track_width_per_curve') or 0.15
            gas_track_width = max(_gtw_min, min(_gtw_max, gas_curve_count * _gtw_per))
            # 更新max_curves以包含气测曲线数量，确保所有气测曲线都有刻度槽位
            # 【2026-10-16 用户要求】上限 10 → 12：本井气测 C1-C8+MCH+BZ+TL
            # 共 11 条曲线，10 槽会截断 MCH 刻度
            max_curves = max(max_curves, min(gas_curve_count, 12))
            # 更新图头区高度：气测槽位已并入 max_curves 统一均匀分布，
            # 【2026-10-16 用户要求】取消"超4条每条+1.5cm"的额外扩高（改为
            # 压缩槽距），图头高度 = max_curves × _hpc + 余量，与其他道一致
            HEADER_HEIGHT_CM_ADJUSTED = max(HEADER_HEIGHT_CM_ADJUSTED,
                                            max_curves * _hpc + 0.5)
            # 重新计算对齐刻度位置
            ALIGNED_POSITIONS_CM = []
            for i in range(max_curves):
                pos = 0.8 + i * (HEADER_HEIGHT_CM_ADJUSTED - 1.6) / max(max_curves - 1, 1)
                ALIGNED_POSITIONS_CM.append(pos)
            cm_to_inch = 1 / 2.54
            header_height_inch = HEADER_HEIGHT_CM_ADJUSTED * cm_to_inch
            # 重新计算总高度
            curve_height_inch = curve_height_cm * cm_to_inch
            las_height_inch = las_height_cm * cm_to_inch
            total_height_inch = curve_height_inch + header_height_inch + las_height_inch + title_las_gap_inch + title_height_inch
            total_height_inch = max(total_height_inch, 14)
            curve_height_ratio = curve_height_inch / total_height_inch
            header_height_ratio = header_height_inch / total_height_inch
            las_height_ratio = las_height_inch / total_height_inch
            header_bottom_y = curve_height_ratio
            header_top_y = header_bottom_y + header_height_ratio
            las_bottom_y = header_top_y
            las_top_y = las_bottom_y + las_height_ratio
            title_bottom_y = las_top_y + title_las_gap_ratio
        
        if quicklook:
            # 【2026-10-10 严格对齐样本】quick look 正图（样本 BET-1 版式）：
            #   Lithology | Resistivity(传统) | [Resistivity(阵列)] | Depth | Porosity
            #   | Saturation | Permeability | Volume Analysis | RESULT（最右竖排）
            # 气测 TG 并入传统电阻率道（样本无独立气测道）；岩性填充/沉积相合并为 Volume Analysis 道。
            # 【2026-10-13 用户要求正图带油气水】RESULT 道由 0.20 加宽至 0.42。
            # 【2026-10-15 用户要求】电阻率道与综合图逻辑一致：传统道+阵列道分道
            # （两者都有→2道，只有其一→1道）；道宽1.4 与综合图相同（容纳刻度数字）。
            # 【R80】道布局改由模板解析（内置道布局解析），
            # 与交互画布（logvis）同一套解析，避免两套版式分叉。
            # 模板缺 track.layout 时回落到内置兜底（数值与原硬编码逐一对齐）。
            _flags = {'has_res_trad': bool(trad_res_cols),
                      'has_res_array': bool(array_res_cols),
                      'has_gas': bool(has_gas),
                      'has_nmr': bool(_any_col(
                          list(getattr(data, 'columns', [])),
                          ['MBVM', 'MPHE', 'MPHS'])),
                      'has_calib': bool(_any_col(
                          list(getattr(data, 'columns', [])),
                          ['XRD_CAL', 'XRD_DOL', 'XRD_QTZ', 'XRF_AL',
                           'CORE_LITH', 'CALC_LIME_CO2', 'CALC_DOL_CO2']))}
            _q_layout, _from_tpl_layout = resolve_track_layout(
                _tpl, 'qlpt', _flags, gas_track_width=min(gas_track_width, 1.6))
            # 【R109】地层道：录井图读出的 FORMATION 列单独开一道画出来。
            # 模板没有这一道就插在岩性道左侧（地层是比岩性更粗的框架）。
            if 'FORMATION' in getattr(data, 'columns', []) and 'FORM' not in [t for t, _ in _q_layout]:
                _q_layout.insert(0, ('FORM', 0.85))
            logger.info("quicklook 道布局来源：%s，共 %d 道：%s",
                        '模板 track.layout' if _from_tpl_layout else '内置兜底',
                        len(_q_layout), [t for t, _ in _q_layout])
            if has_gas:
                logger.info("气测道已插入 quicklook 道布局（位于 profile 道之前）")
            _n_tracks = len(_q_layout)
            # 【2026-10-13 用户要求】解释图与表1/表2/表3 一样宽：近满幅（留半线宽余量）。
            gs = MplGridSpec(1, _n_tracks, width_ratios=[w for _, w in _q_layout], wspace=0,
                          left=0.002, right=0.998, top=1.0, bottom=0.0)
            axes = [fig.add_subplot(gs[i]) for i in range(_n_tracks)]
            _q_map = {name: i for i, (name, _) in enumerate(_q_layout)}
            IDX_LITHO = _q_map['LITHO']
            IDX_RES_TRAD = _q_map.get('RES_TRAD')
            IDX_RES_ARRAY = _q_map.get('RES_ARRAY')
            IDX_RES = IDX_RES_TRAD if IDX_RES_TRAD is not None else IDX_RES_ARRAY
            IDX_DEPTH = _q_map['DEPTH']
            IDX_POR = _q_map['POR']
            IDX_SW = _q_map['SW']
            IDX_POR2 = _q_map.get('POR2')
            IDX_PROFILE = _q_map['PROFILE']
            IDX_INTERP = _q_map['INTERP']
            # 【2026-10-22】quicklook 新增独立气测道
            IDX_GAS = _q_map.get('GAS')
            IDX_CALIB = _q_map.get('CALIB')
            IDX_LITHO_FILL = IDX_FACIES = None
            IDX_REG = _q_map.get('REG')
            IDX_FORM = _q_map.get('FORM')
            IDX_NMR = None  # 核磁道仅综合图布局
        else:
            # 【2026-10-15 用户要求】综合图道布局动态化：
            #   ①传统电阻率(RD/RS/MSFL 3条)与阵列电阻率(AT/AF/M2R 全系列)两者都有
            #     →2个电阻率道（道宽1.4 容纳刻度数字与曲线名），只有其一→1道；
            #   ②SW与孔隙度合并一道（Sw 左锚 + 孔隙度反刻度右锚），原第6道取消；
            #   ③气测道在合并道之后。
            # 【R80】同 quicklook：道布局由模板解析，与交互画布同源。
            _flags = {'has_res_trad': bool(trad_res_cols),
                      'has_res_array': bool(array_res_cols),
                      'has_gas': bool(has_gas),
                      'has_nmr': bool(_any_col(
                          list(getattr(data, 'columns', [])),
                          ['MBVM', 'MPHE', 'MPHS'])),
                      'has_calib': bool(_any_col(
                          list(getattr(data, 'columns', [])),
                          ['XRD_CAL', 'XRD_DOL', 'XRD_QTZ', 'XRF_AL',
                           'CORE_LITH', 'CALC_LIME_CO2', 'CALC_DOL_CO2']))}
            _layout, _from_tpl_layout = resolve_track_layout(
                _tpl, 'cmpt', _flags, gas_track_width=gas_track_width)
            logger.info("综合图道布局来源：%s，共 %d 道：%s",
                        '模板 track.layout' if _from_tpl_layout else '内置兜底',
                        len(_layout), [t for t, _ in _layout])
            track_widths = [w for _, w in _layout]
            _n_tracks = len(_layout)
            gs = MplGridSpec(1, _n_tracks, width_ratios=track_widths, wspace=0)
            axes = [fig.add_subplot(gs[i]) for i in range(_n_tracks)]
            _idx_map = {name: i for i, (name, _) in enumerate(_layout)}
            IDX_LITHO = _idx_map['LITHO']
            IDX_RES_TRAD = _idx_map.get('RES_TRAD')
            IDX_RES_ARRAY = _idx_map.get('RES_ARRAY')
            IDX_RES = IDX_RES_TRAD if IDX_RES_TRAD is not None else IDX_RES_ARRAY
            IDX_POR = _idx_map['POR']
            IDX_DEPTH = _idx_map['DEPTH']
            IDX_SW = _idx_map['SWPOR']
            # 【R196】核磁道（综合图）：模板启用且有 MR 曲线时才有
            IDX_NMR = _idx_map.get('NMR')
            IDX_GAS = _idx_map.get('GAS')
            IDX_LITHO_FILL = _idx_map['LITHO_FILL']
            IDX_FACIES = _idx_map['FACIES']
            IDX_PROFILE = _idx_map['PROFILE']
            IDX_INTERP = _idx_map['INTERP']
            IDX_POR2 = None  # 综合图孔隙度已并入 SWPOR 合并道
            IDX_CALIB = None
            IDX_REG = _idx_map.get('REG')
            IDX_FORM = None  # 地层道仅用于 quicklook 布局
        
        for i in range(len(axes)):
            if i != IDX_LITHO:
                axes[i].sharey(axes[IDX_LITHO])
        
        # 设置所有axes背景透明，避免遮挡figure背景
        for ax in axes:
            ax.patch.set_alpha(0)
        
        # 必须先绘制一次才能获取正确的axes位置
        fig.canvas.draw()
        
        # 检查axes位置（调试用）
        # for i, ax in enumerate(axes):
        #     pos = ax.get_position()
        #     logger.info(f"Axes[{i}]位置: x0={pos.x0:.4f}, y0={pos.y0:.4f}, x1={pos.x1:.4f}, y1={pos.y1:.4f}")
        
        # 设置axes位置，确保覆盖整个曲线区
        for ax in axes:
            pos = ax.get_position()
            new_pos = [pos.x0, 0, pos.x1 - pos.x0, header_bottom_y]
            ax.set_position(new_pos)
        
        # 再次检查axes位置（调试用）
        # for i, ax in enumerate(axes):
        #     pos = ax.get_position()
        #     logger.info(f"Axes[{i}]新位置: x0={pos.x0:.4f}, y0={pos.y0:.4f}, x1={pos.x1:.4f}, y1={pos.y1:.4f}")
        
        def get_tick_position_in_header(cm_from_bottom):
            """计算刻度线在图头区内的位置（figure坐标）"""
            cm_from_bottom = max(0.3, min(HEADER_HEIGHT_CM_ADJUSTED - 0.8, cm_from_bottom))
            return header_bottom_y + (cm_from_bottom / HEADER_HEIGHT_CM_ADJUSTED) * header_height_ratio
        
        def draw_tick_line(ax, cm_from_bottom, color='black', linewidth=1):
            """在图头区内绘制刻度横线（使用figure坐标）"""
            from matplotlib.lines import Line2D
            
            y_pos = get_tick_position_in_header(cm_from_bottom)
            # 获取当前axes在figure中的位置
            pos = ax.get_position()
            ax_left = pos.x0
            ax_right = pos.x1
            
            # 使用fig.add_line直接在figure级别绘制，避免axes裁剪影响
            # zorder设置为6000，确保在边框(zorder=5000)之上
            line = Line2D([ax_left, ax_right], [y_pos, y_pos], color=color, 
                          linewidth=linewidth, zorder=6000, transform=fig.transFigure)
            fig.add_artist(line)
            return y_pos
        
        def draw_tick_labels(ax, cm_from_bottom, label, min_val, max_val, color='black', fontsize_label=9, fontsize_value=7, is_log=False, draw_tick_marks=True, end_labels='both', mid_labels='below'):
            """在图头区内绘制刻度标签和首尾数据，确保都在图头区内（使用figure坐标）

            【2026-10-16 用户要求】默认字号 11/9 → 9/7，与电阻率道/气测道既有
            取值一致 —— 各道刻度字体统一（原来第一道/孔隙度道 11/9、电阻率道
            9/7 混用）。显式传参的调用不受影响。

            Args:
                is_log: 是否为对数刻度。True时会在min_val和max_val之间绘制10的幂次刻度线和标签
                draw_tick_marks: 是否绘制对数刻度小竖线标记（气测道设为False避免视觉杂乱）
                end_labels: 首尾数值显示方式 'both'|'min'|'max'|'none'
                    【2026-10-15 用户要求】气测道标起始值+自适应最大值 → 传 'both'
                mid_labels: 对数中间幂次标签 'below'(线下,默认)|'none'
                    【2026-10-15 用户要求】气测道不标中间值 → 传 'none'
            """
            y_pos = get_tick_position_in_header(cm_from_bottom)
            
            # 获取当前axes在figure中的位置
            pos = ax.get_position()
            ax_left = pos.x0
            ax_right = pos.x1
            ax_center = (ax_left + ax_right) / 2
            
            # 计算图头区高度（figure坐标）
            header_height_fig = header_top_y - header_bottom_y
            
            # 标签和数值在刻度线下方（向上偏移），确保在图头区内
            # 使用更小的偏移量(0.05cm)使标签更贴近刻度线
            offset_ratio = 0.05 / HEADER_HEIGHT_CM_ADJUSTED  # 0.05cm相对于图头区高度的比例
            label_offset = header_height_fig * offset_ratio
            
            # 确保标签不会超出图头区上边界和下边界
            # 【2026-10-30 R55 用户反馈】原 5% 比例余量在图头较高时（12 槽 ×1.7cm
            # ≈20.9cm → 5%≈1.05cm）超过边缘槽位到边界的空间（0.8cm）：顶部槽位
            # （TL）文字被压到刻度线下方、底部槽位（BS/AT10/PE/TG）文字被抬离
            # 刻度线约 0.25cm，与其它行"贴线 0.05cm"不一致。改固定 0.1cm 余量：
            # 标签 va='bottom' 向上生长，正常永不触界，仅作兜底保护。
            _edge_ratio = 0.1 / HEADER_HEIGHT_CM_ADJUSTED  # 固定 0.1cm
            max_y_for_label = header_top_y - header_height_fig * _edge_ratio
            min_y_for_label = header_bottom_y + header_height_fig * _edge_ratio
            actual_y_pos = max(min(y_pos + label_offset, max_y_for_label), min_y_for_label)
            
            # 确保首尾数值在图头区内，向内偏移更多
            margin_ratio = 0.08  # 8%的边距
            left_pos = ax_left + (ax_right - ax_left) * margin_ratio
            right_pos = ax_right - (ax_right - ax_left) * margin_ratio
            
            if is_log and min_val > 0 and max_val > min_val:
                # 【2026-10-12 用户定案】对数刻度条：左右首尾显示 min_val/max_val
                # （如 0.2 / 2000，与线性刻度行为一致），中间绘制 10 的幂次
                # 刻度线与数值标签（1/10/100/1000…）。
                # 【2026-10-15 用户要求】end_labels 控制首尾显示（气测道标起始值+最大值）
                if end_labels in ('both', 'min'):
                    ax.text(left_pos, actual_y_pos, f'{min_val:g}', color=color, fontsize=fontsize_value,
                           ha='left', va='bottom', transform=fig.transFigure, zorder=1001)
                if end_labels in ('both', 'max'):
                    # 【2026-10-15 用户要求】最大值 ≥1M 显示 1M/10M…（与幂次标签风格一致）；
                    # 其余用 %g 去掉浮点尾零（10000.0 → 10000）
                    _max_txt = f'{max_val / 1_000_000:g}M' if max_val >= 1_000_000 else f'{max_val:g}'
                    ax.text(right_pos, actual_y_pos, _max_txt, color=color, fontsize=fontsize_value,
                           ha='right', va='bottom', transform=fig.transFigure, zorder=1001)
                if mid_labels == 'none':
                    # 不标中间值：连幂次刻度小竖线一起跳过（气测道）
                    tick_powers = []
                else:
                    log_min = math.log10(min_val)
                    log_max = math.log10(max_val)
                    tick_powers = list(range(int(math.ceil(log_min)), int(math.log10(max_val)) + 1))

                # 中间幂次刻度（跳过已被首尾覆盖的边界幂次）
                for power in tick_powers:
                    val = 10 ** power
                    if val <= min_val or val >= max_val:
                        continue
                    norm_x = (power - log_min) / (log_max - log_min)
                    x_pos = ax_left + norm_x * (ax_right - ax_left - 2 * margin_ratio * (ax_right - ax_left)) + margin_ratio * (ax_right - ax_left)

                    # 刻度竖线（仅在draw_tick_marks=True时绘制）
                    if draw_tick_marks:
                        tick_top = y_pos + header_height_fig * 0.03
                        tick_bottom = y_pos - header_height_fig * 0.03
                        fig.add_artist(Line2D([x_pos, x_pos], [tick_bottom, tick_top],
                                             color=color, linewidth=0.8, transform=fig.transFigure, zorder=1001))

                    # 刻度数值标签
                    if val >= 1_000_000:
                        tick_label = '1M'
                    elif val >= 1_000:
                        tick_label = f'{val//1000}K'
                    else:
                        tick_label = str(val)
                    ax.text(x_pos, actual_y_pos, tick_label, color=color, fontsize=6,
                           ha='center', va='bottom', transform=fig.transFigure, zorder=1001)
            else:
                # 线性刻度：只显示首尾数值
                # 【2026-10-15 用户要求】最大值 ≥1M 显示 1M/10M…（快速图TG槽等线性路径）；
                # 其余用 %g 去掉浮点尾零（10000.0 → 10000）
                _max_txt = f'{max_val / 1_000_000:g}M' if max_val >= 1_000_000 else f'{max_val:g}'
                ax.text(left_pos, actual_y_pos, f'{min_val:g}', color=color, fontsize=fontsize_value,
                       ha='left', va='bottom', transform=fig.transFigure, zorder=1001)
                ax.text(right_pos, actual_y_pos, _max_txt, color=color, fontsize=fontsize_value,
                       ha='right', va='bottom', transform=fig.transFigure, zorder=1001)
            
            ax.text(ax_center, actual_y_pos, label, color=color, fontsize=fontsize_label, 
                   ha='center', va='bottom', transform=fig.transFigure, zorder=1001)
        
        # 获取所有道的位置范围，用于绘制整体外框
        all_axes_pos = [ax.get_position() for ax in axes]
        overall_x_left = min(pos.x0 for pos in all_axes_pos)
        overall_x_right = max(pos.x1 for pos in all_axes_pos)
        
        # 统一绘制整体外框（只绘制一次，避免重复）
        from matplotlib.lines import Line2D
        linewidth = 0.8
        # 【2026-10-13 用户要求】解释图外框加粗 = 表2 口径（lw=2.0）；
        # 道间分隔线/图头分隔线仍用 0.8 细线
        _frame_lw_main = 2.0 if quicklook else linewidth
        # 上边框（图头区顶部）
        fig.add_artist(Line2D([overall_x_left, overall_x_right], [header_top_y, header_top_y],
                              color='black', linewidth=_frame_lw_main, transform=fig.transFigure, zorder=5000))
        # 左边框
        fig.add_artist(Line2D([overall_x_left, overall_x_left], [0, header_top_y],
                              color='black', linewidth=_frame_lw_main, transform=fig.transFigure, zorder=5000))
        # 右边框
        fig.add_artist(Line2D([overall_x_right, overall_x_right], [0, header_top_y],
                              color='black', linewidth=_frame_lw_main, transform=fig.transFigure, zorder=5000))
        # 下边框
        fig.add_artist(Line2D([overall_x_left, overall_x_right], [0, 0],
                              color='black', linewidth=_frame_lw_main, transform=fig.transFigure, zorder=5000))
        # 图头区和曲线区分隔线
        fig.add_artist(Line2D([overall_x_left, overall_x_right], [header_bottom_y, header_bottom_y],
                              color='black', linewidth=linewidth, transform=fig.transFigure, zorder=5000))
        
        # 绘制道之间的分隔线（竖线）
        # 获取每个道的右边界位置（从axes位置计算）
        ax_right_positions = [pos.x1 for pos in all_axes_pos]
        # 按x坐标排序，确保从左到右绘制
        ax_right_positions.sort()
        
        # 绘制道间分隔线（从底部到图头区顶部）
        for x_pos in ax_right_positions[:-1]:  # 不绘制最右边的线（已经是外框）
            fig.add_artist(Line2D([x_pos, x_pos], [0, header_top_y],
                                  color='black', linewidth=linewidth, transform=fig.transFigure, zorder=5000))
        
        # ========== 第0道: 地层道（R109，录井图 FORMATION 分段） ==========
        if IDX_FORM is not None:
            from matplotlib.patches import Rectangle as _FmtRect
            _axf = axes[IDX_FORM]
            _setup_track_with_header(_axf, depth_max, depth_min, curve_height_ratio,
                                     header_bottom_y, header_top_y)
            _axf.set_xlim(0, 1)
            _axf.set_ylim(depth_max, depth_min)
            _axf.set_xticks([])
            _axf.set_yticks([])
            _dm = pd.to_numeric(depth, errors='coerce')
            _form = data['FORMATION'].astype(str)
            _runs = []
            _prev = None
            for _i in range(len(_form)):
                _v = _form.iloc[_i]
                _d = _dm.iloc[_i]
                if pd.isna(_d):
                    continue
                if _v != _prev:
                    _runs.append([_v, float(_d), float(_d)])
                    _prev = _v
                else:
                    _runs[-1][2] = float(_d)
            for _k, (_name, _t, _b) in enumerate(_runs):
                if _name in ('nan', 'None', ''):
                    continue
                _h = max(_b - _t, 0.5)
                _axf.add_patch(_FmtRect((0, _t), 1, _h,
                                        facecolor=('#eeeeee' if _k % 2 else '#ffffff'),
                                        edgecolor='none', zorder=0))
                if _h > 12:      # 太薄的段画字只会糊成一团，只留界线
                    _axf.text(0.5, _t + _h / 2.0, _name, rotation=90,
                              ha='center', va='center', fontsize=7, zorder=3)
                if _k > 0:
                    _axf.axhline(_t, color='k', linewidth=0.6, zorder=2)
            _axf.text(0.5, 1.0, '地层', transform=_axf.transAxes, ha='center',
                      va='bottom', fontsize=7, clip_on=False)

        # ========== 第1道: 岩性道 ==========
        ax1 = axes[IDX_LITHO]
        _setup_track_with_header(ax1, depth_max, depth_min, curve_height_ratio, header_bottom_y, header_top_y)
        
        # 第1道曲线分配槽位（从底部向上编号）：
        # 有BS时：BS→slot0, CAL→slot1, SP→slot2, GR→slot3
        # 无BS时：CAL→slot0, SP→slot1, GR→slot2
        track1_slot = 0
        
        # BS单独画刻度线（slot0）
        bs_col = _find_column(data, ['BS', 'BIT', 'BITSIZE', 'BIT_SIZE', 'BSIZE', 'DRILL_BIT'])
        # 【2026-10-21 R18】LAS 无 BS 时用井眼程序合成阶梯 BIT 曲线
        # （用户："最后一个钻头是 8.5in 的，要以他为 bit 绘制 bit 曲线"）
        _bs_series = None
        if bs_col:
            _bs_series = pd.to_numeric(data[bs_col], errors='coerce')
        else:
            _bs_gen = _build_bs_from_hole_program(depth, results)
            if _bs_gen is not None:
                _bs_series = pd.Series(_bs_gen, index=data.index)
        # 井径刻度自适应：取 BS/CAL 实际量程（老井 8.5in 井 + 6in 井径时
        # 固定 (5.5,16.5) 会把两条曲线全压到左端看不出差别）
        _cal_col_probe = _find_column(data, _CAL_CANDIDATES)
        _rng_vals = []
        for _s in (_bs_series, (pd.to_numeric(data[_cal_col_probe], errors='coerce')
                                if _cal_col_probe else None)):
            if _s is not None:
                _v = pd.to_numeric(_s, errors='coerce').dropna()
                if len(_v):
                    _rng_vals += [_v.min(), _v.max()]
        if _rng_vals:
            _d_lo = max(0.0, min(_rng_vals) - 1.0)
            _d_hi = max(_rng_vals) + 1.5
            _d_t0 = round(_d_lo)
            _d_t1 = round(_d_hi)
        else:
            _d_lo, _d_hi, _d_t0, _d_t1 = 5.5, 16.5, 6, 16
        if _bs_series is not None and _bs_series.notna().any():
            _plot_curve(ax1, _bs_series, depth, 'black', (_d_lo, _d_hi), depth_max, depth_min, curve_height_ratio, header_bottom_y,
                       linestyle='--')
            draw_tick_line(ax1, ALIGNED_POSITIONS_CM[track1_slot], 'black')
            draw_tick_labels(ax1, ALIGNED_POSITIONS_CM[track1_slot], 'BS (in)', _d_t0, _d_t1, 'black', fontsize_value=7)
            track1_slot += 1
        else:
            _bs_series = None

        # CAL（下一个槽位）
        cal_col = _cal_col_probe
        if cal_col:
            _cal_series = pd.to_numeric(data[cal_col], errors='coerce')
            _plot_curve(ax1, _cal_series, depth, 'red', (_d_lo, _d_hi), depth_max, depth_min, curve_height_ratio, header_bottom_y)
            draw_tick_line(ax1, ALIGNED_POSITIONS_CM[track1_slot], 'red')
            draw_tick_labels(ax1, ALIGNED_POSITIONS_CM[track1_slot], 'CAL (in)', _d_t0, _d_t1, 'red')
            track1_slot += 1

            # 【2026-10-21 R18 用户定案：统一的井径绘制规则】CAL 与 BS 之间
            # 按方向双色充填——超径(CAL>BS，扩径/井壁坍塌) 淡红、
            # 缩径(CAL<BS，泥饼/侵入) 淡蓝；无 BS 段不填。
            if _bs_series is not None:
                fill_ax = ax1.twiny()
                fill_ax.set_position(ax1.get_position())
                fill_ax.set_ylim(depth_max, depth_min)
                fill_ax.set_xlim(_d_lo, _d_hi)
                for spine in fill_ax.spines.values():
                    spine.set_visible(False)
                fill_ax.tick_params(axis='x', which='both', bottom=False, top=False,
                                    labelbottom=False, labeltop=False, length=0)
                fill_ax.set_xticks([])
                _c, _b = _cal_series, _bs_series
                _ok = _c.notna() & _b.notna()
                if int(_ok.sum()) > 10:
                    _vd, _vc, _vb = depth[_ok], _c[_ok], _b[_ok]
                    _over = _vc >= _vb
                    if _over.any():
                        fill_ax.fill_betweenx(_vd[_over], _vb[_over], _vc[_over],
                                              color=CAL_OVERFILL_COLOR, alpha=0.55,
                                              zorder=1, lw=0)
                    _under = ~_over
                    if _under.any():
                        fill_ax.fill_betweenx(_vd[_under], _vc[_under], _vb[_under],
                                              color=CAL_UNDERFILL_COLOR, alpha=0.55,
                                              zorder=1, lw=0)
        
        # SP（下一个槽位）
        # 【2026-10-15 用户要求】第一道没有曲线的（如SP）就不保留刻度条和曲线名——
        # SP 列缺失或全为 NaN 时不再画刻度条/'SP (mV)' 标签，后续曲线前移补位
        if 'SP' in data.columns and data['SP'].notna().any() and not _curve_is_dead(data, 'SP'):
            _plot_curve(ax1, data['SP'], depth, 'blue', (-110, 110), depth_max, depth_min, curve_height_ratio, header_bottom_y)
            draw_tick_line(ax1, ALIGNED_POSITIONS_CM[track1_slot], 'blue')
            draw_tick_labels(ax1, ALIGNED_POSITIONS_CM[track1_slot], 'SP (mV)', -100, 100, 'blue')
            track1_slot += 1
        
        # GR（下一个槽位）
        if 'GR' in data.columns:
            _plot_curve(ax1, data['GR'], depth, 'green', (-10, 210), depth_max, depth_min, curve_height_ratio, header_bottom_y)
            draw_tick_line(ax1, ALIGNED_POSITIONS_CM[track1_slot], 'green')
            draw_tick_labels(ax1, ALIGNED_POSITIONS_CM[track1_slot], 'GR (API)', 0, 200, 'green')
            track1_slot += 1

        # KTH（无铀伽马）【2026-10-16 用户要求】：碳酸盐岩+火成岩井去铀影响，
        # 刻度与 GR 一致（0-200 API）；列缺失或全 NaN 时不占槽位
        _kth_col = _find_column(data, ['KTH', 'CGR'])
        if _kth_col and data[_kth_col].notna().any():
            _plot_curve(ax1, data[_kth_col], depth, 'darkorange', (-10, 210),
                        depth_max, depth_min, curve_height_ratio, header_bottom_y)
            draw_tick_line(ax1, ALIGNED_POSITIONS_CM[track1_slot], 'darkorange')
            draw_tick_labels(ax1, ALIGNED_POSITIONS_CM[track1_slot],
                             f'{_kth_col} (API)', 0, 200, 'darkorange')
            track1_slot += 1

        # 【2026-10-13 用户要求】第1道图头区不再标注 WASH OUT（样本无需此文字）

        # ========== 电阻率道（quicklook 单一道 / 综合图 传统道+阵列道） ==========
        res_colors = ['green', 'red', 'black', 'blue', 'orange', 'purple']
        # 【2026-10-15 用户要求】电阻率道快速图与综合图逻辑一致：传统道+阵列道
        # 分道绘制（两者都有→2道，只有其一→1道）。差异仅在曲线取舍：
        #   快速图=现场出图：传统道尽量全（传统系列所有列）+ 阵列道全系列；
        #   综合图=后方分析：传统道精选3条（深/中/浅——判岩性油气层核心）+ 阵列道全系列。
        _trad_track_cols = trad_res_all if quicklook else trad_res_cols
        _res_track_specs = []
        if IDX_RES_TRAD is not None and _trad_track_cols:
            _res_track_specs.append((axes[IDX_RES_TRAD], _trad_track_cols, '传统'))
        if IDX_RES_ARRAY is not None and array_res_cols:
            _res_track_specs.append((axes[IDX_RES_ARRAY], array_res_cols, '阵列'))
        resistivity_cols = []
        for _ax_res, _res_cols, _res_tag in _res_track_specs:
            _setup_resistivity_track(_ax_res, depth_max, depth_min, curve_height_ratio, header_bottom_y, header_top_y)
            for i, col in enumerate(_res_cols):
                color = res_colors[i % len(res_colors)]
                _plot_log_curve(_ax_res, data[col], depth, color, (0.15, 3000), depth_max, depth_min, curve_height_ratio, header_bottom_y)
                draw_tick_line(_ax_res, ALIGNED_POSITIONS_CM[i], color)
                draw_tick_labels(_ax_res, ALIGNED_POSITIONS_CM[i], f'{col} (ohmm)', 0.2, 2000, color,
                                 fontsize_label=9, fontsize_value=7)
            resistivity_cols = _res_cols
            logger.info(f"电阻率道[{_res_tag}]绘制曲线: {_res_cols}")

        # 【2026-10-13 用户定案】quick look 时气测全烃 TG 并入传统电阻率道末槽
        # （无传统道时并入阵列道末槽）。
        # 【2026-10-15 用户要求】气测刻度一致性自适应：起始值固定 10，最大值取
        # 100/1000/10000/100000/1M…中最小的不小于数据最大值，曲线范围与刻度一致。
        # 【2026-10-22】气测已有独立气测道 → 不再在电阻率道末槽骑乘 TG
        if quicklook and has_gas and _res_track_specs and IDX_GAS is None:
            _tg_col = None
            for _c in ('TG', 'GAS_TG', 'TOTALGAS', 'GAS'):
                if _c in (gas_data.columns if gas_data is not None else []):
                    _tg_col = _c
                    break
            if _tg_col:
                # TG 骑乘分道逻辑下的第一道（优先传统道，其次阵列道）末槽
                _tg_ax, _tg_track_cols, _ = _res_track_specs[0]
                _tg_slot = len(_tg_track_cols)
                _gas_depth_col = _find_column(gas_data, ['MD', 'DEPTH', 'DEP', 'DEPT'])
                _gd = gas_data[_gas_depth_col] if _gas_depth_col else gas_data.iloc[:, 0]
                _tg_ser = gas_data[_tg_col]
                # 深度对齐到主深度轴（最近邻插值）
                _tg_aligned = np.interp(depth, _gd, _tg_ser.fillna(0).values)
                # 【2026-10-15 用户要求】TG 刻度自适应：起始 10，最大值取最紧整十倍数上界
                _tg_pos = _tg_aligned[_tg_aligned > 0]
                _tg_peak = float(_tg_pos.max()) if _tg_pos.size else 0.0
                _tg_vmax = 100.0
                while _tg_vmax < _tg_peak:
                    _tg_vmax *= 10.0
                if _tg_peak <= 0:
                    _tg_vmax = 1_000_000.0  # 无有效数据时回退 10-1M
                _plot_curve(_tg_ax, pd.Series(_tg_aligned, index=depth.index), depth,
                            'red', (10, _tg_vmax), depth_max, depth_min,
                            curve_height_ratio, header_bottom_y, linestyle='--')
                draw_tick_line(_tg_ax, ALIGNED_POSITIONS_CM[_tg_slot], 'red')
                draw_tick_labels(_tg_ax, ALIGNED_POSITIONS_CM[_tg_slot],
                                 f'{_tg_col} (ppm)', 10, _tg_vmax, 'red',
                                 fontsize_value=7)
        
        # ========== 第3道: 孔隙度道 ==========
        ax3 = axes[IDX_POR]
        _setup_track_with_header(ax3, depth_max, depth_min, curve_height_ratio, header_bottom_y, header_top_y)
        
        # 第3道曲线分配槽位（与第1道对齐）：
        # PE→slot0, NPHI→slot1, RHOB→slot2, DT→slot3
        track3_slot = 0
        
        # PE曲线（slot0，与BS对齐）
        pe_col = _find_column(data, ['PEF', 'PE'])
        if pe_col:
            _plot_curve(ax3, data[pe_col], depth, 'orange', (-1, 11), depth_max, depth_min, curve_height_ratio, header_bottom_y)
            draw_tick_line(ax3, ALIGNED_POSITIONS_CM[track3_slot], 'orange')
            draw_tick_labels(ax3, ALIGNED_POSITIONS_CM[track3_slot], f'{pe_col} (b/e)', 0, 10, 'orange')
            track3_slot += 1
        
        # 中子曲线（slot1，与CAL对齐，倒序绘制）
        # 第3道优先绘制**真实中子曲线**(NPHI/CNL/CNCF)，直观反映含氢指数；
        # 【2026-10-08】中子是原始测井读数，不受孔隙度有效性/储层判定限制——
        # 此前无 NPHI 时落到计算孔隙度 PHI 且被 mask 置NaN，造成曲线断续/平头
        phi_plot = None
        phi_label = None
        _nphi_col = next((c for c in ('NPHI', 'CNL', 'CNCF') if c in data.columns), None)
        if _nphi_col:
            nphi = data[_nphi_col].copy()
            if nphi.max() > 1:
                x_range = (65, -5)
                phi_label = f'{_nphi_col} (%)'
                tick_vals = [60, 0]
            else:
                x_range = (1.1, -0.1)
                phi_label = f'{_nphi_col} (v/v)'
                tick_vals = [1, 0]
            phi_plot = nphi
        elif 'PHI' in data.columns:
            phi_plot = data['PHI'].copy()
            phi_label = 'PHI (v/v)'
            x_range = (1.1, -0.1)
            tick_vals = [1, 0]
        elif 'PHIE' in data.columns:
            phi_plot = data['PHIE'].copy()
            phi_label = 'PHIE (v/v)'
            x_range = (1.1, -0.1)
            tick_vals = [1, 0]
        if phi_plot is not None:
            # 【2026-10-13】固定捕获中子刻度范围：x_range 会被后续 DT 块覆盖，
            # 密度-中子填充必须用此刻的中子范围，不能用后面的 x_range
            _nphi_x_range = x_range
            # 原始中子读数只反映真实缺测，不做任何 mask 置NaN（用户明确要求）
            _plot_curve(ax3, phi_plot, depth, 'green', x_range, depth_max, depth_min, curve_height_ratio, header_bottom_y)
            # 刻度始终绘制
            draw_tick_line(ax3, ALIGNED_POSITIONS_CM[track3_slot], 'green')
            draw_tick_labels(ax3, ALIGNED_POSITIONS_CM[track3_slot], phi_label, tick_vals[0], tick_vals[1], 'green')
            track3_slot += 1
        
        # RHOB（slot2，与SP对齐）
        # 优先使用RHOB，如果没有则使用DEN
        den_col = 'RHOB' if 'RHOB' in data.columns else ('DEN' if 'DEN' in data.columns else None)
        if den_col:
            # 原始密度读数只反映真实缺测，不做任何 mask 置NaN（与中子同规则）
            den_plot = data[den_col].copy()
            _plot_curve(ax3, den_plot, depth, 'blue', (1.7, 2.9), depth_max, depth_min, curve_height_ratio, header_bottom_y)
            # 刻度始终绘制
            draw_tick_line(ax3, ALIGNED_POSITIONS_CM[track3_slot], 'blue')
            draw_tick_labels(ax3, ALIGNED_POSITIONS_CM[track3_slot], f'{den_col} (g/cc)', 1.8, 2.8, 'blue')
            track3_slot += 1
        
        # DT/DTCO（slot3，与GR对齐，倒序绘制）
        dt_col = None
        if 'DT' in data.columns:
            dt_col = 'DT'
        elif 'DTCO' in data.columns:
            dt_col = 'DTCO'
        if dt_col:
            # 原始声波读数只反映真实缺测，不做任何 mask 置NaN（与中子同规则）
            dt_plot = data[dt_col].copy()
            dt_max = data[dt_col].max()
            if dt_max > 200:
                x_range = (620, 80)
                label = f'{dt_col} (us/m)'
                tick_vals = [600, 100]
            else:
                x_range = (150, 30)
                label = f'{dt_col} (us/ft)'
                tick_vals = [140, 40]
            _plot_curve(ax3, dt_plot, depth, 'red', x_range, depth_max, depth_min, curve_height_ratio, header_bottom_y)
            # 刻度始终绘制
            draw_tick_line(ax3, ALIGNED_POSITIONS_CM[track3_slot], 'red')
            draw_tick_labels(ax3, ALIGNED_POSITIONS_CM[track3_slot], label, tick_vals[0], tick_vals[1], 'red')
            track3_slot += 1

        # 【用户定案 2026-10-22】quicklook 孔隙度道图头不再标注 ZDEN>CNCF

        # 【2026-10-13 用户定案】Porosity 道密度-中子填充（挖掘效应）：
        # 调用独立方法模块 fill_gas_effect（quicklook 与综合图共用），
        # 纯相对位置规则：只填"中子在右、密度在左"两曲线之间的中间部分。
        if _nphi_col and den_col and phi_plot is not None and den_plot is not None:
            try:
                _nfill = fill_gas_effect(
                    ax3, data['MD'], data[_nphi_col], data[den_col],
                    nphi_range=_nphi_x_range, den_range=(1.7, 2.9))
                logger.info(f'Porosity 道密度-中子填充(仅中子在右)完成: {_nfill} 点')
            except Exception as _e:
                logger.warning('Porosity 道密度-中子填充失败: %s', _e)
        
        # ========== 深度道 ==========
        ax4 = axes[IDX_DEPTH]
        _setup_depth_track(ax4, depth, depth_min, depth_max, curve_height_ratio, header_bottom_y, header_top_y)
        
        # ========== 含水饱和度 + 孔隙度合并道（Sw 左锚 + PHI 反刻度右锚） ==========
        # 【2026-10-15 用户要求】参照快速解释图，第5道SW和第6道孔隙度合成一道，
        # 孔隙度使用反刻度（0 贴右边框）——SW 与孔隙度分别绘制在道的两边
        ax5 = axes[IDX_SW]
        _setup_track_with_header(ax5, depth_max, depth_min, curve_height_ratio, header_bottom_y, header_top_y)

        # 检查是否有足够的有效曲线
        has_valid_curves = False
        if 'VALID_CURVES_COUNT' in data.columns:
            has_valid_curves = data['VALID_CURVES_COUNT'].max() >= 3

        # 【2026-10-08】Sw 显示读 SW_DISP（logInt 生成：非储层归0，仅显示用）；
        # 无显示列时回退原始 Sw。判断逻辑一律读原始列，禁止用显示值。
        sw_col = _find_column(data, ['SW_DISP', 'Sw', 'SW'])
        if sw_col and has_valid_curves:
            # 0值保留为0（不设NaN），0即左边框，曲线自然闭合到左边框
            sw_plot = data[sw_col].copy()
            if not quicklook:
                # 综合图：线性 0-1（v/v），0 在左贴左边框；刻度条槽位1（与 quicklook 同序：SW 上/POR 下）
                _plot_curve(ax5, sw_plot, depth, 'blue', (0, 1.0), depth_max, depth_min, curve_height_ratio, header_bottom_y)
                draw_tick_line(ax5, ALIGNED_POSITIONS_CM[1], 'blue')
                draw_tick_labels(ax5, ALIGNED_POSITIONS_CM[1], 'Sw (v/v)', 0, 1, 'blue')
            else:
                # 【2026-10-14 二十一轮定案】SW 刻度反转为 0→100（0 在左、曲线贴
                # 左边框），与 POR（0 在右、贴右边框）各以道左右两边为起点，便于区分；
                # 数据为小数(<1.5)自动 ×100；非储层归 0 显示在 0 刻度（左）。
                _sw_dmax = float(sw_plot.max())
                if _sw_dmax <= 1.5:
                    sw_plot = sw_plot * 100.0
                _plot_curve(ax5, sw_plot, depth, 'blue', (0.0, 100.0), depth_max,
                            depth_min, curve_height_ratio, header_bottom_y)
                # 【2026-10-14 用户定案】第5道2条刻度条与第4道底部往上第1条PE、
                # 第2条CNL横向对齐：SW→槽位1（CNL行），保持 SW 上/POR 下次序
                draw_tick_line(ax5, ALIGNED_POSITIONS_CM[1], 'blue')
                draw_tick_labels(ax5, ALIGNED_POSITIONS_CM[1], 'Sw (%)', 0, 100, 'blue')

        # 【2026-10-16 用户要求】岩心分析含水饱和度点绘制（SW_CORE .V/V :
        # Water saturation predicted using COREANALYSIS）：凡岩心分析点均以
        # 明显黑色菱形点绘制在本道 Sw 侧，并加独立刻度条（槽位2）
        _swc_col = _find_column(data, ['SW_CORE', 'SWCORE'])
        if _swc_col and has_valid_curves:
            _swc = pd.to_numeric(data[_swc_col], errors='coerce')
            _swc_md = (pd.to_numeric(data['MD'], errors='coerce')
                       if 'MD' in data.columns else pd.Series(depth))
            _m = _swc.notna() & _swc_md.notna() & (_swc >= 0) & (_swc <= 1.5)
            if _m.sum() > 0:
                _sx = _swc_md[_m].values.astype(float)
                _sy = _swc[_m].values.astype(float)
                # 岩心点抽稀：原始采样过密（如 0.076m 间距 5288 点）连片不成"点"，
                # 按 ~0.5m 间隔取样（1:200 图上点距约 2.5mm），岩心点清晰可辨
                _uniq = np.unique(_sx)
                _dstep = (float(np.median(np.diff(_uniq)))
                          if len(_uniq) > 1 else 0.5)
                _thin = max(int(round(0.5 / max(abs(_dstep), 1e-3))), 1)
                # 道内曲线约定 x=测量值、y=深度MD：x=SW_CORE值，y=MD
                _px, _py = _sy[::_thin], _sx[::_thin]
                if not quicklook:
                    # 综合图：与道内 Sw 同为 v/v 线性 0-1
                    ax5.plot(_px, _py, 'D', ms=3.2, mfc='black', mec='white',
                             mew=0.4, linestyle='none', zorder=15, clip_on=True)
                    draw_tick_line(ax5, ALIGNED_POSITIONS_CM[2], 'black')
                    draw_tick_labels(ax5, ALIGNED_POSITIONS_CM[2],
                                     f'{_swc_col} (v/v)', 0, 1, 'black')
                else:
                    # quicklook：与道内 Sw 同为 % 0-100
                    ax5.plot(_px * 100.0, _py, 'D', ms=3.2, mfc='black',
                             mec='white', mew=0.4, linestyle='none',
                             zorder=15, clip_on=True)
                    draw_tick_line(ax5, ALIGNED_POSITIONS_CM[2], 'black')
                    draw_tick_labels(ax5, ALIGNED_POSITIONS_CM[2],
                                     f'{_swc_col} (%)', 0, 100, 'black')
                logger.info('岩心含水饱和度点绘制: %s %d点(抽稀@%.0fcm) %.1f-%.1fm',
                            _swc_col, len(_px), _dstep * 100,
                            _sx.min(), _sx.max())

        if not quicklook:
            # 【2026-10-15 用户要求】综合图合并道右侧：孔隙度反刻度 0.5→0
            # （0 贴右边框，与左边 SW 相对），读 PHI_DISP（非储层归0，仅显示用）
            _por_sw_col = _find_column(data, ['PHI_DISP', 'PHI', 'PHIE', 'POR'])
            if _por_sw_col and has_valid_curves:
                _por_sw = data[_por_sw_col].copy()
                _plot_curve(ax5, _por_sw, depth, 'green', (0.5, 0.0), depth_max,
                            depth_min, curve_height_ratio, header_bottom_y)
                draw_tick_line(ax5, ALIGNED_POSITIONS_CM[0], 'green')
                draw_tick_labels(ax5, ALIGNED_POSITIONS_CM[0],
                                 f'{_por_sw_col} (v/v)', 0.5, 0, 'green')
        else:
            # 【2026-10-10 严格对齐样本】quick look 饱和度道加孔隙度双刻度
            # 【2026-10-12 用户定案】孔隙度刻度条 50→0、与 SW 刻度条分开；
            # 数据为小数(<0.6)自动 ×100；非储层归 0 显示在 0 刻度。
            # 【2026-10-26 R22b 用户修正】画 **PHI_DISP**（非储层归0后的
            # 孔隙度），与 profile 道留白同一列同一口径——此前 POR 优先
            # 导致归零口径不一致（POR 未归零、PHI_DISP 归零）。
            _por_sw_col = _find_column(data, ['PHI_DISP', 'PHI', 'PHIE', 'POR'])
            if _por_sw_col:
                _por_sw = data[_por_sw_col].copy()
                _por_dmax = float(_por_sw.max())
                if _por_dmax <= 0.6:
                    _por_sw = _por_sw * 100.0
                _plot_curve(ax5, _por_sw, depth, 'green', (50.0, 0.0), depth_max,
                            depth_min, curve_height_ratio, header_bottom_y)
                # 【2026-10-14 用户定案】POR→槽位0（PE行），与第4道底部刻度条横向对齐
                draw_tick_line(ax5, ALIGNED_POSITIONS_CM[0], 'green')
                draw_tick_labels(ax5, ALIGNED_POSITIONS_CM[0],
                                 f'{_por_sw_col} (%)', 50, 0, 'green')

        # ========== 孔隙度/渗透率道（quick look 正图第6道） ==========
        # 【2026-10-15 用户要求】综合图孔隙度已并入第5道（Sw+PHI 合并道），
        # 本道仅 quick look 保留：优先画渗透率（PERM），无渗透率列时回退 PHI。
        if quicklook and IDX_POR2 is not None:
            ax6 = axes[IDX_POR2]
            _setup_track_with_header(ax6, depth_max, depth_min, curve_height_ratio, header_bottom_y, header_top_y)

            # 【2026-10-12 用户定案】PERM 为对数刻度 0.2-2000 mD；非储层归 0
            # 在对数轴上无法显示 → ≤0 置 NaN 自动断开（仅储层段显示曲线）。
            # 【2026-10-16】候选移除 'K'——K 是能谱钾曲线非渗透率，避免误匹配
            _perm_col = _find_column(data, ['PERM', 'PERMEABILITY', 'PERM_K', 'KH'])
            if _perm_col:
                perm_plot = data[_perm_col].copy()
                # 【2026-10-14 用户要求】渗透率道补刻度：图头对数刻度条(0.2-2000 mD)
                # + 曲线区对数网格线，样式与电阻率道一致
                _plot_log_curve(ax6, perm_plot, depth, 'green', (0.2, 2000.0),
                                depth_max, depth_min, curve_height_ratio, header_bottom_y)
                _draw_log_gridlines(ax6, header_bottom_y, 0.2, 2000.0)
                draw_tick_line(ax6, ALIGNED_POSITIONS_CM[0], 'green')
                # 【2026-10-14 用户定案】图头不显示竖向的4条对数刻度条（1/10/100/1000
                # 小竖线），样式与电阻率道一致：仅首尾 0.2/2000；曲线区对数网格线保留
                draw_tick_labels(ax6, ALIGNED_POSITIONS_CM[0], f'{_perm_col} (mD)',
                                 0.2, 2000, 'green', fontsize_value=7)
            else:
                # 无渗透率列时回退画 PHI（有效孔隙度）
                # 【2026-10-08】优先读 PHI_DISP（logInt 生成：非储层归0，仅显示用）
                por_col = _find_column(data, ['PHI_DISP', 'PHI', 'PHIE', 'POR'])
                if por_col:
                    _plot_curve(ax6, data[por_col], depth, 'green', (0, 0.5), depth_max, depth_min, curve_height_ratio, header_bottom_y)
                    draw_tick_line(ax6, TICK_POSITIONS_CM['upper_middle'], 'green')
                    draw_tick_labels(ax6, TICK_POSITIONS_CM['upper_middle'], f'{por_col} (v/v)', 0, 0.5, 'green')

        # ========== 核磁道（综合图，R196 用户要求"综合图带入核磁解释结果"） ==========
        # MR 交付成果：MBVM 可动流体、MPHS 总孔隙度（%PU 线性 0-50）；
        # PERM 渗透率（对数 0.2-2000 mD，非储层归0 置 NaN 自动断开）。
        # 【R196】draw_tick_line/draw_tick_labels 是本函数内的局部辅助，
        # 因此核磁道绘制逻辑必须内联在本函数作用域内（勿再抽成模块级函数）。
        if not quicklook and IDX_NMR is not None:
            ax_nmr = axes[IDX_NMR]
            _setup_track_with_header(ax_nmr, depth_max, depth_min, curve_height_ratio,
                                     header_bottom_y, header_top_y)
            _nmr_valid = False
            if 'VALID_CURVES_COUNT' in data.columns:
                _nmr_valid = data['VALID_CURVES_COUNT'].max() >= 3

            def _pu(series):
                s = pd.to_numeric(series, errors='coerce').copy()
                _mx = float(np.nanmax(s.values)) if s.notna().any() else 0.0
                if 0 < _mx <= 1.5:          # v/v 小数 → %PU
                    s = s * 100.0
                return s

            # MPHS 总孔隙度（槽1，黑）
            _mphs_col = _find_column(data, ['MPHS', 'TCMR', 'TPOR_NMR'])
            if _mphs_col and _nmr_valid:
                _plot_curve(ax_nmr, _pu(data[_mphs_col]), depth, 'black', (0, 50),
                            depth_max, depth_min, curve_height_ratio, header_bottom_y)
                draw_tick_line(ax_nmr, ALIGNED_POSITIONS_CM[1], 'black')
                draw_tick_labels(ax_nmr, ALIGNED_POSITIONS_CM[1],
                                 f'{_mphs_col} (pu)', 0, 50, 'black')
            # MBVM 可动流体（槽0，蓝虚线）——核磁解释的核心成果
            _mbvm_col = _find_column(data, ['MBVM', 'FFI', 'CMFF'])
            if _mbvm_col and _nmr_valid:
                _plot_curve(ax_nmr, _pu(data[_mbvm_col]), depth, 'blue', (0, 50),
                            depth_max, depth_min, curve_height_ratio, header_bottom_y,
                            linestyle='--')
                draw_tick_line(ax_nmr, ALIGNED_POSITIONS_CM[0], 'blue')
                draw_tick_labels(ax_nmr, ALIGNED_POSITIONS_CM[0],
                                 f'{_mbvm_col} (pu)', 0, 50, 'blue')
            # PERM 渗透率（槽2，绿，对数）——≤0 置 NaN 断开（对数轴无 0）
            _perm_col = _find_column(data, ['PERM', 'PERMEABILITY', 'K_NMR'])
            if _perm_col and _nmr_valid:
                perm_plot = pd.to_numeric(data[_perm_col], errors='coerce').copy()
                perm_plot[perm_plot <= 0] = np.nan
                _plot_log_curve(ax_nmr, perm_plot, depth, 'green', (0.2, 2000.0),
                                depth_max, depth_min, curve_height_ratio, header_bottom_y)
                _draw_log_gridlines(ax_nmr, header_bottom_y, 0.2, 2000.0)
                draw_tick_line(ax_nmr, ALIGNED_POSITIONS_CM[2], 'green')
                draw_tick_labels(ax_nmr, ALIGNED_POSITIONS_CM[2],
                                 f'{_perm_col} (mD)', 0.2, 2000, 'green', fontsize_value=7)
                logger.info('核磁道绘制: %s/%s/%s', _mphs_col, _mbvm_col, _perm_col)

        # ========== 岩性剖面道（quick look 简化正图不画） ==========
        if not quicklook:
            ax7 = axes[IDX_LITHO_FILL]
            _setup_lithology_track(ax7, data, depth, depth_min, depth_max, curve_height_ratio, header_bottom_y, header_top_y, has_enough_curves)

        # ========== 沉积相道（quick look 简化正图不画） ==========
        if not quicklook:
            ax8 = axes[IDX_FACIES]
            _setup_facies_track(ax8, data, depth, depth_min, depth_max, curve_height_ratio, header_bottom_y, header_top_y, has_enough_curves)
        
        # ========== 矿物剖面道 ==========
        ax_profile = axes[IDX_PROFILE]
        # 【2026-10-26 R22】孔隙度留白列与"第5道"曲线**完全同源**。
        # 【2026-10-26 R22b 用户修正】第5道绿曲线应画 **PHI_DISP**（非储层
        # 归0后的孔隙度），quicklook 与综合图同口径——留白列两模式统一
        # PHI_DISP 优先（与第5道同一候选链、同一归零语义）。
        _prof_phi = _find_column(data, ['PHI_DISP', 'PHI', 'PHIE', 'POR'])
        _setup_profile_track(ax_profile, data, depth, depth_min, depth_max, curve_height_ratio, header_bottom_y, header_top_y, has_enough_curves, phi_col=_prof_phi)

        # ========== REG 法综合气层指示道 ==========
        try:
            if IDX_REG is not None:
                ax_reg = axes[IDX_REG]
                _reg_scales = {'RTI':[-0.5,1.0],'NDI':[-0.05,0.15],'GSI':[-0.5,2.0],'CGI':[0,1.5]}
                _reg_colors = {'RTI':'#c0392b','NDI':'#2471a3','GSI':'#b9770e','CGI':'#27ae60'}
                _reg_thr = {'RTI':0.20,'NDI':0.05,'GSI':0.5,'CGI':0.6}
                _reg_order = ['RTI','NDI','GSI','CGI']
                _n_reg = len(_reg_order)
                # 图头标签用 figure 坐标绘制（ax_reg 的 y 轴是深度轴，不能用数据坐标）
                _reg_pos = ax_reg.get_position()
                _slot_w = (_reg_pos.x1 - _reg_pos.x0) / float(_n_reg)
                # 【2026-10-23 R21-5】4 个子槽是**横向并列**（x 方向把道宽
                # 四等分），不是纵向堆叠 ⇒ 必须**共用同一条刻度线高度**。
                # 此前每个子槽各取 ALIGNED_POSITIONS_CM[i]（那是"纵向堆叠的
                # 曲线槽位"高度）⇒ 4 个标签被画在 4 个不同 y 上（实测
                # 0.8706/0.8772/0.8837/0.8903），标签阶梯错落、阈值悬空。
                # 改为统一取一个偏上的槽位：阈值画在曲线名正下方仍落在图头区内。
                _reg_slot_idx = min(2, len(ALIGNED_POSITIONS_CM) - 1)
                _reg_hdr_y = get_tick_position_in_header(
                    ALIGNED_POSITIONS_CM[_reg_slot_idx])
                for _i, _cn in enumerate(_reg_order):
                    if _cn not in data.columns: continue
                    _vmin,_vmax = _reg_scales[_cn]
                    _col = _reg_colors[_cn]
                    _x0 = _i/float(_n_reg); _x1 = (_i+1)/float(_n_reg)
                    _vals = pd.to_numeric(data[_cn], errors='coerce')
                    _norm = ((_vals - _vmin)/max(_vmax-_vmin,1e-9)).clip(0,1)
                    _xcurve = _x0 + _norm.values*(_x1-_x0)
                    ax_reg.plot(_xcurve, depth.values, color=_col, linewidth=0.7)
                    if _cn in _reg_thr:
                        _tv = _reg_thr[_cn]
                        if _vmin < _tv < _vmax:
                            _tx = _x0+(_tv-_vmin)/max(_vmax-_vmin,1e-9)*(_x1-_x0)
                            ax_reg.axvline(_tx, color=_col, linestyle='--', linewidth=0.5, alpha=0.6)
                            # 【2026-10-22 用户要求】按当前（暂时）阈值标准，把基线
                            # （阈值虚线）与指示曲线之间填充为指示气层
                            _mask = (_vals > _tv).fillna(False).values
                            if _mask.any():
                                ax_reg.fill_betweenx(depth.values, _tx, _xcurve,
                                                     where=_mask, color=_col,
                                                     alpha=0.28, linewidth=0, zorder=1)
                    # 【2026-10-22 用户要求】图头补曲线名与起止刻度（每个子槽
                    # 各占一行刻度，横线只画在本格范围内，线中央为曲线名+阈值）
                    _fx0 = _reg_pos.x0 + _i*_slot_w
                    _fx1 = _fx0 + _slot_w
                    _y = _reg_hdr_y
                    fig.add_artist(Line2D([_fx0, _fx1], [_y, _y], color=_col,
                                          linewidth=1.0, zorder=6000,
                                          transform=fig.transFigure))
                    # 【2026-10-23 R21】标签压叠修复（两轮）：
                    # ①R21：原写法把"阈值+起止值+曲线名"挤在同一行
                    #   （"0CGI>=0.65"）→ 互相覆盖；且 4 个子槽各取一个
                    #   纵向刻度高度（ALIGNED_POSITIONS_CM[i]）⇒ 标签阶梯
                    #   错落（补丁五已统一为同一高度）。
                    # ②R21-6：REG 道总宽仅约 83pt、4 子槽各约 21pt，
                    #   "曲线名(居中)+起止值(左右内缩)" 三元素同行仍会重叠
                    #   （其它道整道宽≈270px 才放得下）。改为**三行分层**：
                    #   行1 阈值 / 行2 曲线名 / 行3 起止值（贴曲线区）。
                    #   方向以 _hh 符号为准（实测 _hh<0 ⇒ y 越大越靠上）。
                    _lbl = _cn
                    _lbl_x = (_fx0+_fx1)/2.0
                    _hh = header_top_y - header_bottom_y
                    _row = abs(_hh) * 0.075      # 一行的纵向间距
                    # 行2：曲线名（主标签）
                    fig.text(_lbl_x, _y, _lbl, ha='center', va='bottom',
                             fontsize=7, color=_col, weight='bold',
                             transform=fig.transFigure, zorder=1001)
                    # 行1：阈值
                    if _cn in _reg_thr:
                        fig.text(_lbl_x, _y + _row,
                                 f'>{_reg_thr[_cn]:g}', ha='center', va='bottom',
                                 fontsize=6, color=_col,
                                 transform=fig.transFigure, zorder=1001)
                    # 行3/行4：起止刻度值**各占一行**（【R21-7】REG 道 4 子槽
                    # 每槽仅约 21pt，"-0.05"与"0.15"同行必然重叠——实测 NDI
                    # 子槽叠成 "-0.0⑮"；改为 min 一行、max 一行，彻底分开）
                    _m = 0.08
                    fig.text(_fx0+(_fx1-_fx0)*_m, _y - _row, f'{_vmin:g}',
                             ha='left', va='bottom', fontsize=6, color=_col,
                             transform=fig.transFigure, zorder=1001)
                    fig.text(_fx1-(_fx1-_fx0)*_m, _y - 1.5*_row, f'{_vmax:g}',
                             ha='right', va='bottom', fontsize=6, color=_col,
                             transform=fig.transFigure, zorder=1001)
                ax_reg.set_xlim(0,1)
                ax_reg.set_ylim(depth_max, depth_min)
                ax_reg.set_xticks([])
                ax_reg.tick_params(axis='y', left=False, labelleft=False)
                for _sp in ax_reg.spines.values(): _sp.set_visible(False)
                for _k in range(1,4):
                    ax_reg.axvline(_k/4.0, color='gray', linewidth=0.3, alpha=0.5)
                _posr = ax_reg.get_position()
                _vtext(fig, _posr.x0+_posr.width/2, (header_bottom_y+header_top_y)/2,
                       'REG', fontsize=8, weight='bold', color='black')
                logger.info("REG 道: RTI/NDI/GSI/CGI 四条曲线已绘制")
        except Exception as _re2:
            logger.warning("REG 道绘制失败（不影响主图）: %s", _re2)
        
        # ========== 测井解释道 ==========
        ax9 = axes[IDX_INTERP]
        if quicklook:
            # 【2026-10-13 用户要求：正图必须带油气水解释结论】
            # 原实现只画竖排 RESULT 标签，解释段色块/油气水图标/层编号全部缺失，
            # 正图 RESULT 道空白。现在与综合图一致调用 _setup_interpretation_track
            # 绘制解释结论（色块 + fluid_conclusions 图标 + 层编号），
            # 并在图头保留竖排 RESULT 道名（样本版式）。
            _setup_interpretation_track(ax9, data, depth, depth_min, depth_max, curve_height_ratio, header_bottom_y, header_top_y, has_enough_curves)
            _pos9 = ax9.get_position()
            _vtext(fig, _pos9.x0 + _pos9.width / 2,
                   (header_bottom_y + header_top_y) / 2
                   + (header_top_y - header_bottom_y) * 0.12,
                   'RESULT', fontsize=9, weight='bold', color='black')
        else:
            _setup_interpretation_track(ax9, data, depth, depth_min, depth_max, curve_height_ratio, header_bottom_y, header_top_y, has_enough_curves)
        
        # ========== 气测道 ==========
        # 【2026-10-22 用户要求】quicklook 也要把气测数据绘制上 → 与综合图同实现
        if has_gas and IDX_GAS is not None:
            ax_gas = axes[IDX_GAS]
            _setup_gas_track(ax_gas, depth_max, depth_min, curve_height_ratio, header_bottom_y, header_top_y)
            
            # 识别气测组分列
            gas_depth_col = _find_column(gas_data, ['MD', 'DEPTH', 'DEP', 'DEPT'])
            gas_curve_cols = _find_gas_columns(gas_data)
            
            if gas_curve_cols:
                # 对齐深度
                gas_depth = gas_data[gas_depth_col] if gas_depth_col else gas_data.iloc[:, 0]
                
                # 判断气测数据是否包含C5+组分（C6/C7/C8/BZ/TL）
                # 包含C5+时绘制C4/C5，否则绘制IC4/NC4/IC5/NC5
                # 【2026-10-15 用户要求】不要MCH曲线——MCH 从 C5+ 判定关键词中移除
                c5plus_keywords = ['C6', 'C7', 'C8', 'BZ', 'TL']
                has_c5plus = any(
                    any(kw in col.upper().strip() for kw in c5plus_keywords)
                    for col in gas_curve_cols
                )
                
                # 分离TG（全烃）和烃类组分
                tg_col = None
                component_cols = []
                for col in gas_curve_cols:
                    col_upper = col.upper().strip()
                    # 【2026-10-16 用户要求】恢复 MCH 绘制（甲基环己烷），
                    # 气测道保留其曲线与刻度槽
                    if col_upper in tg_keywords:
                        tg_col = col
                    else:
                        # 判断是否为C4/C5/IC4/NC4/IC5/NC5相关的列
                        is_c4_total = col_upper in ['C4', 'C4PCT', 'C4%', 'C4_PCT', 'BUTANE']
                        is_c5_total = col_upper in ['C5', 'C5PCT', 'C5%', 'C5_PCT', 'PENTANE']
                        is_ic4_nc4 = any(kw in col_upper for kw in ['IC4', 'NC4'])
                        is_ic5_nc5 = any(kw in col_upper for kw in ['IC5', 'NC5'])
                        is_c1_c3 = any(kw in col_upper for kw in ['C1', 'C2', 'C3'])
                        is_c5plus = any(kw in col_upper for kw in ['C6', 'C7', 'C8', 'BZ', 'TL'])
                        is_mch = 'MCH' in col_upper

                        if has_c5plus:
                            # 有C5+：保留C4/C5/C6/C7/C8/MCH/BZ/TL/C1/C2/C3，排除IC4/NC4/IC5/NC5
                            if is_ic4_nc4 or is_ic5_nc5:
                                continue
                            if (is_c4_total or is_c5_total or is_c1_c3
                                    or is_c5plus or is_mch):
                                component_cols.append(col)
                        else:
                            # 只有C5及以下：保留IC4/NC4/IC5/NC5/C1/C2/C3，排除C4/C5
                            if is_c4_total or is_c5_total:
                                continue
                            if is_ic4_nc4 or is_ic5_nc5 or is_c1_c3 or is_mch:
                                component_cols.append(col)

                # 【2026-10-15 用户要求】气测道全部曲线统一刻度：起始值固定 10，
                # 最大值取 100/1000/10000/100000/1M…中最小的不小于数据最大值
                # （按 TG+组分联合峰值自适应），道头只标起始值和该最大值
                _gas_peak = 0.0
                for _c in ([tg_col] if tg_col else []) + component_cols:
                    _gs = pd.to_numeric(gas_data[_c], errors='coerce')
                    _gm = _gs.where(_gs > 0).max()
                    if pd.notna(_gm) and float(_gm) > _gas_peak:
                        _gas_peak = float(_gm)
                _gas_vmax = 100.0
                while _gas_vmax < _gas_peak:
                    _gas_vmax *= 10.0
                if _gas_peak <= 0:
                    _gas_vmax = 1_000_000.0  # 无有效数据时回退 10-1M

                # 颜色方案：TG用红色粗线，C1-C8用不同颜色区分
                # 【2026-10-15 用户要求】每条曲线使用不同的颜色，不能同色——
                # NC4/NC5 不再与 IC4/IC5 同色
                # 【2026-10-16 用户要求】补 C4/C5 总组分色（DataLoader 模糊匹配
                # 会把 IC4/IC5 重命名为 C4/C5，原表缺键导致两者都落默认蓝色）；
                # MCH 改品红与 TG 红区分
                gas_color_map = {
                    'C1': '#1A7A1A',    # 深绿
                    'C2': '#1A5B9C',    # 深蓝
                    'C3': '#E67E22',    # 橙
                    'C4': '#C0392B',    # 砖红（总丁烷）
                    'IC4': '#9B59B6',   # 紫
                    'NC4': '#E91E63',   # 玫红
                    'C5': '#16A085',    # 青绿（总戊烷）
                    'IC5': '#8B4513',   # 褐
                    'NC5': '#DAA520',   # 金褐
                    'C6': '#34495E',    # 深灰蓝
                    'C7': '#7F8C8D',    # 灰
                    'C8': '#BDC3C7',    # 浅灰
                    'MCH': '#FF00FF',   # 品红（甲基环己烷，与TG红区分）
                    'BZ': '#F39C12',    # 金（苯）
                    'TL': '#2ECC71',    # 绿（甲苯）
                }
                
                # 1. 绘制TG全烃（粗红线，占用第一个刻度槽）
                gas_slot = 0
                if tg_col:
                    # 将0值设为NaN，semilogx会自动在NaN处断开曲线，避免过滤后连接非相邻点产生异常直线
                    tg_plot = pd.Series(pd.to_numeric(gas_data[tg_col], errors='coerce').values, index=gas_data.index).copy()
                    tg_plot[tg_plot <= 0] = np.nan
                    if tg_plot.notna().any():
                        _plot_log_curve(ax_gas, tg_plot.values, gas_depth.values, 'red',
                                       (10, _gas_vmax), depth_max, depth_min,
                                       curve_height_ratio, header_bottom_y, linewidth=2.0)
                        draw_tick_line(ax_gas, ALIGNED_POSITIONS_CM[gas_slot], 'red')
                        draw_tick_labels(ax_gas, ALIGNED_POSITIONS_CM[gas_slot],
                                        f'{tg_col} (ppm)', 10, _gas_vmax, 'red',
                                        fontsize_value=7, is_log=True, draw_tick_marks=False,
                                        end_labels='both', mid_labels='none')
                        gas_slot += 1
                
                # 2. 绘制C1-C8组分
                for col in component_cols:
                    if gas_slot >= len(ALIGNED_POSITIONS_CM):
                        break
                    # 确定颜色
                    col_upper = col.upper().strip()
                    color = 'blue'
                    for key, c in gas_color_map.items():
                        if key in col_upper:
                            color = c
                            break
                    
                    # 将0值设为NaN，semilogx会自动在NaN处断开曲线，避免过滤后连接非相邻点产生异常直线
                    gas_plot = pd.Series(pd.to_numeric(gas_data[col], errors='coerce').values, index=gas_data.index).copy()
                    gas_plot[gas_plot <= 0] = np.nan
                    
                    if gas_plot.notna().any():
                        _plot_log_curve(ax_gas, gas_plot.values, gas_depth.values, color,
                                       (10, _gas_vmax), depth_max, depth_min,
                                       curve_height_ratio, header_bottom_y, linewidth=1.0)
                        draw_tick_line(ax_gas, ALIGNED_POSITIONS_CM[gas_slot], color)
                        draw_tick_labels(ax_gas, ALIGNED_POSITIONS_CM[gas_slot],
                                        f'{col} (ppm)', 10, _gas_vmax, color,
                                        fontsize_value=7, is_log=True, draw_tick_marks=False,
                                        end_labels='both', mid_labels='none')
                        gas_slot += 1
                
                logger.info(f"气测道绘制曲线: TG={'有' if tg_col else '无'}, 组分{len(component_cols)}条")
            else:
                logger.warning("气测数据中未识别到有效气体组分列")
        
        # 隐藏非深度道的y轴
        for i, ax in enumerate(axes):
            if i == IDX_DEPTH:
                continue
            ax.set_yticks([])
            ax.set_yticklabels([])
            ax.yaxis.set_visible(False)
        
        # 添加图名和道名
        well_name = results.get('well_name', 'Unknown Well')
        
        # 【2026-10-10 图版化】标题文本与样式可配（图版 title 段）：
        # quicklook 优先旧式 quicklook_config.title_template，其次 qlpt 图版 title.template；
        # 综合图用 cmpt 图版 title.template（默认 "{well} Composite Log Plot"）。
        if quicklook:
            _winfo = (results.get('las_info') or {}).get('well') or {}
            _start_v = _winfo.get('start_depth', '')
            _stop_v = _winfo.get('stop_depth', '')
            _ql_title_tpl = None
            if quicklook_config and quicklook_config.get('title_template'):
                _ql_title_tpl = quicklook_config['title_template']
            elif _title_cfg.get('template'):
                _ql_title_tpl = _title_cfg['template']
            if _ql_title_tpl:
                try:
                    _title_text = _ql_title_tpl.format(
                        well=well_name, start=_start_v, stop=_stop_v,
                        unit=str(_du).upper())
                except Exception:
                    _title_text = 'Well Logging Interpretation Result Plot'
            else:
                # 【2026-10-10 严格对齐样本】主标题单行（无井名前缀/无换行符；
                # 井名在竖排标题块单独成项，井段在表1 Logged Interval）
                _title_text = 'Well Logging Interpretation Result Plot'
        else:
            _cm_tpl = _title_cfg.get('template') or '{well} Composite Log Plot'
            try:
                _title_text = _cm_tpl.format(well=well_name)
            except Exception:
                _title_text = f"{well_name} Composite Log Plot"
        _title_fs = _title_cfg.get('fontsize') or 16
        _title_fw = _title_cfg.get('fontweight') or 'bold'
        _title_color = _title_cfg.get('color') or '#000000'
        _title_family = _title_cfg.get('family') or 'Microsoft YaHei'
        if not quicklook:
            # 标准综合图：标题居中横排
            fig.text(0.5, title_bottom_y, _title_text, fontsize=_title_fs,
                     fontweight=_title_fw, color=_title_color,
                     ha='center', va='bottom', fontfamily=_title_family)
        else:
            # 【2026-10-10 quick look 严格对齐样本】标题竖排放在页首右侧
            # （样本右上为竖排标题块：比例尺 / 主标题 / 井名 / 公司徽标文字），
            # 在页首主体绘制段（_ql_header_rows 区）统一绘制，此处仅预留。
            pass
        
        # 【2026-10-10 quick look】图头图标：左上 company / 右上 contractor
        # 【2026-10-15 用户定案】标准综合图不绘制业主/承包商图标
        # （对齐 TITAS-31 参照格式；quick look 图标仍在页首"表1 图标行"内
        # 绘制，见 _ql_render_ql_header_rows）。

        # 在图名和道名之间添加井信息表格（4列布局，与图头区曲线区同宽）
        las_info = results.get('las_info', {})
        if las_info:
            well_info = las_info.get('well', {})
            param_info = las_info.get('parameter', {})
            # 【2026-10-14 用户定案】<井名>info.json（快速解释图井信息收集文件）
            # 仅快速解释图使用——标准综合图 las 信息区只用 LAS 自带 ~W/~P 段
            # 信息，此前无条件合并致综合图头显示快速图的 Company/Field/日期等
            # （用户："综合图las信息区也错误，和快速图的信息混淆了"）。
            if quicklook:
                try:
                    _wl_cfg = _load_well_info_json(results)
                    if _wl_cfg:
                        well_info = dict(well_info)
                        well_info.update(_wl_cfg)
                except Exception as _wie:
                    logger.warning('井信息 json 读取失败（不影响出图）: %s', _wie)
            
            # 收集图例数据
            lith_types_raw = []
            if has_enough_curves and 'LITHOLOGY' in data.columns:
                unique_liths = set(data['LITHOLOGY'].dropna().unique())
                lith_types_raw = sorted([str(l).strip().title() for l in unique_liths if str(l).strip()])
            if not lith_types_raw:
                lith_types_raw = ['Sandstone', 'Shale', 'Limestone', 'Dolomite']
            # 【2026-10-08 用户要求】套管段不绘制不用符号 → 图例也不含套管
            lith_types = [lt for lt in lith_types_raw if lt.lower() not in ('mixed', 'casing')]
            if not lith_types:
                lith_types = ['Sandstone', 'Shale', 'Limestone', 'Dolomite']
            # 【2026-10-14 井信息收集】图例文字优先取 <井名>info.json（逗号分隔）：
            # 岩性空=数据自动提取；沉积微相/解释结论空=程序默认
            def _leg_items(_k, _d):
                _ls = [s.strip() for s in str(well_info.get(_k) or '').split(',') if s.strip()]
                return _ls or list(_d)
            _lith_cfg = [s.strip() for s in str(well_info.get('lithology_legend') or '').split(',') if s.strip()]
            if _lith_cfg:
                lith_types = _lith_cfg
            facies_items = _leg_items('facies_legend', ['Channel', 'Floodplain', 'Delta Front', 'Prodelta'])
            interp_items = _leg_items('interpretation_legend', ['Oil', 'Gas', 'Water'])
            engi_name = (well_info.get('engi', '') or well_info.get('engineer', '')
                         or well_info.get('field_recorded_by', '') or '')
            
            # 图例颜色映射
            # 【2026-10-08 统一符号/颜色】岩性背景色引用 LITH_BG_COLORS（_lith_bg_color）
            # —— 与岩性道/PROFILE道/交汇图同一套，不再各写一份；
            # 解释结论颜色与 FLUID_COLOR（交会图）保持同一套色值。
            # 【2026-10-23 R21】碳酸盐岩改为引用 LITH_BG_COLORS（= 参考图自身
            # 底色 Limestone.png=#97CFF4 / Dolomite.png=#00BFCF）。此前此处是
            # 第二份独立硬编码色表且仍是旧值 #87CEEB/#B0E0E6 ⇒ 与符号区不同色，
            # 在 profile 道/图例露出"淡色不连续色带"。引用统一表后只有一份真值。
            fallback_colors = {'Sandstone': _lith_bg_color('sandstone'),
                              'Shale': _lith_bg_color('shale'),
                              'Mudstone': _lith_bg_color('mudstone'),
                              'Limestone': _lith_bg_color('limestone'),
                              'Dolomite': _lith_bg_color('dolomite'),
                              'Anhydrite': _lith_bg_color('anhydrite'),
                              'Gypsum': _lith_bg_color('gypsum'),
                              'Halite': _lith_bg_color('halite'),
                              'Salt': _lith_bg_color('salt'),
                              'Coal': _lith_bg_color('coal'),
                              'Carbonaceous Shale': _lith_bg_color('carbonaceous shale'),
                              'Pyrite': _lith_bg_color('pyrite'),
                              'Volcanic': _lith_bg_color('volcanic'),
                              'Conglomerate': _lith_bg_color('conglomerate')}
            facies_color_map = {'Channel': 'firebrick', 'Floodplain': 'sandybrown',
                                'Delta Front': 'wheat', 'Prodelta': 'darkolivegreen'}
            # 与 FLUID_COLOR 保持同一套色值；
            # 【2026-10-13】油/气/水主色切换为 fluid_conclusions 图标色系
            interp_color_map = {'Oil': '#006400', 'Gas': '#ff0000', 'Water': '#0066ff',
                                'Dry': '#8a8a8a'}
            
            # 预加载岩性纹理图片
            lithology_image_map = {}
            for lith_name in lith_types:
                img, _ = _load_lithology_symbol(lith_name.lower())
                if img is not None:
                    lithology_image_map[lith_name] = img
            
            # 基础数据
            def _fmt_val(v):
                """将数值格式化为2位小数，非数值原样返回"""
                if v is None or str(v).strip() == '':
                    return ''
                try:
                    fv = float(v)
                    return f'{fv:.2f}'
                except (ValueError, TypeError):
                    return str(v)
            
            if quicklook:
                # 【2026-10-10 quick look 严格对齐 BET-1 样本版式】
                # 样本页首为 masterlog 老式竖排转置表（label 竖排+value 竖排，列式）：
                #   表1 井位信息 15 字段；表2 钻井液/测量参数 12 字段；
                #   随后 BOREHOLE/CASING 并排 3 列表 + LEGEND 4列×3行 + 免责声明。
                _du_u = str(_du).upper()
                # 甲方固定信息以 quicklook_config 为准（header_fixed 优先于
                # LAS/知识文件提取——甲方更换时改配置即可, 不依赖数据源）
                _qfix = (quicklook_config or {}).get('header_fixed') or {}
                for _k, _v in _qfix.items():
                    if _v and not well_info.get(_k):
                        well_info[_k] = str(_v)
                # 【2026-10-14 用户定案】钻头/套管数据优先取 <井名>info.json
                # （json 字符串可人工修改, 解析回 rows 生效; 空回退 quicklook_config/提取值）
                _qbh = _wellinfo_rec_rows(well_info.get('borehole_record')) or \
                    (quicklook_config or {}).get('borehole_record')
                if _qbh:
                    param_info['borehole_record_rows'] = _qbh
                _qcs = _wellinfo_rec_rows(well_info.get('casing_record')) or \
                    (quicklook_config or {}).get('casing_record')
                if _qcs:
                    param_info['casing_record_rows'] = _qcs
                # 【2026-10-14 用户定案】表 Bit Size 取最后一个钻头尺寸
                # （裸眼段钻头 = 钻头记录最后一段 SIZE）
                _bh_rows_all = _wellinfo_rec_rows(well_info.get('borehole_record')) \
                    or (_qbh if isinstance(_qbh, list) else [])
                if _bh_rows_all:
                    param_info['bit_size'] = str(
                        _bh_rows_all[-1].get('size') or '').strip()
                # 【2026-10-10 用户定案】BH/CS 在第一页右转表不再绘制，移入第二页正放表；
                # 无数据时按图版 bhcs 结构行数生成空白行（表结构不变、数据留白，不编造）
                _bhcs_cfg = (_tpl.get('header') or {}).get('bhcs') or {}
                _nb = int(_bhcs_cfg.get('borehole_rows') or 0)
                _nc = int(_bhcs_cfg.get('casing_rows') or 0)
                _bh_rows = param_info.get('borehole_record_rows') or (
                    [{'size': '', 'from': '', 'to': ''} for _ in range(_nb)] if _nb else [])
                _cs_rows = param_info.get('casing_record_rows') or (
                    [{'size': '', 'from': '', 'to': ''} for _ in range(_nc)] if _nc else [])
                _well_coord = well_info.get('well_coordinate') or ''
                if not _well_coord and well_info.get('latitude') and well_info.get('longitude'):
                    _well_coord = f"Lat: {well_info.get('latitude')} / Long: {well_info.get('longitude')}"
                if not _well_coord and (well_info.get('x_coordinate') or well_info.get('y_coordinate')):
                    _well_coord = (f"X: {well_info.get('x_coordinate', '')} "
                                   f"Y: {well_info.get('y_coordinate', '')}")
                # ---- 表1：井位信息 15 字段（样本字段顺序） ----
                # 【2026-10-10 参数化】字段定义优先读图版 qlpt.json header.fields_v
                # （解析函数 _ql_header_rows_from_cfg），未配时回退下方硬编码默认。
                _ql_rows_cfg1, _ql_rows_cfg2 = _ql_header_rows_from_cfg(
                    _tpl, quicklook_config, well_info, param_info, _du_u)
                if _ql_rows_cfg1 is not None:
                    _ql_rows1 = _ql_rows_cfg1
                    _ql_rows2 = _ql_rows_cfg2 or []
                else:
                    _ql_rows1 = [
                        ('Company', well_info.get('company', '')),
                        ('Field', well_info.get('field_name', '')),
                        ('Well Coordinate', _well_coord),
                        ('Spud Date', well_info.get('spud_date', '')),
                        ('TD Date', well_info.get('td_date', '')),
                        ('Log Date', well_info.get('log_date', '')),
                        ('Process Date', well_info.get('process_date', '')),
                        ('Logged Interval', f"{_fmt_val(well_info.get('start_depth', ''))}-{_fmt_val(well_info.get('stop_depth', ''))} {_du_u}"),
                        ('Ele. KB', well_info.get('elevation_kb', '')),
                        ('Ele. GL', well_info.get('elevation_gl', '')),
                        ('Well Type', well_info.get('well_type', '')),
                        ('Equip. NO.', well_info.get('equipment_no', '')),
                        ('RIG Name', well_info.get('rig_name', '')),
                        ('processed By', well_info.get('processed_by', '')),
                        ('Corrected BY', well_info.get('corrected_by', '')),
                    ]
                    # ---- 表2：钻井液/测量参数 12 字段（样本字段顺序） ----
                    _ql_rows2 = [
                        ('Bit Size', f"{_fmt_val(param_info.get('bit_size', ''))} IN"),
                        ('Type of Fluid in Hole', _last_mud_type(param_info.get('drilling_fluid_type', ''))),
                        # 【2026-10-14 二三轮】去掉图版自带单位拼接（LB/G、C3）：
                        # 密度智能补单位（≤3→g/cc、>7→ppg、带单位原值为主）
                        # 【2026-10-14 二四轮】失水统一单位 L
                        ('Fluid Density / Visvosity',
                         f"{_fmt_mud_density(param_info.get('drilling_fluid_density', ''))} / {_fmt_val(param_info.get('drilling_fluid_viscosity', ''))}"),
                        ('Fluid PH / Fluid Loss',
                         f"{_fmt_val(param_info.get('drilling_fluid_ph', ''))} / {_fmt_fluid_loss(param_info.get('drilling_fluid_loss', ''))}"),
                        ('RM at Meas. Temp.', param_info.get('rm_meas_temp', '')),
                        ('RMF at Meas. Temp.', param_info.get('rmf_meas_temp', '')),
                        ('RMC at Meas. Temp.', param_info.get('rmc_meas_temp', '')),
                        ('RM at BHT', param_info.get('rm_bht', '')),
                        ('Time Since Circulation', param_info.get('time_since_circulation', '')),
                        ('Max. Record Temp.', param_info.get('max_record_temp', '')),
                        ('Field Recorded By', well_info.get('field_recorded_by', '')),
                        ('Field Witnessed By', well_info.get('field_witnessed_by', '')),
                    ]
                _ql_bh_rows = _bh_rows or [{'size': r.get('size'), 'from': r.get('from'),
                                            'to': r.get('to')} for r in []]
                _ql_cs_rows = _cs_rows
                # 无结构化套管记录时回退简表
                if not _ql_cs_rows and param_info.get('current_casing_size'):
                    _ql_cs_rows = [{'size': param_info.get('current_casing_size'),
                                    'from': param_info.get('casing_depth_from', ''),
                                    'to': param_info.get('casing_shoe_depth', '')}]
            else:
                # 【2026-10-14 用户定案】综合图信息表参照 TITAS-31_composite_log
                # 格式：18 字段 4列×5行（井位 12 字段 + 钻参数 6 字段
                # Bit Size/Casing Size/Mud 系列，值取 LAS ~P 参数段）。
                # 行列按 num_cols 网格定位（row_idx=i//num_cols，2026-10-14
                # 错位修复）——此前字段坠入图例区显"不知道从哪儿来"即此根因。
                table_data = [
                    ['Company', well_info.get('company', '')],
                    ['Country', well_info.get('country', '')],
                    ['Contractor', well_info.get('service_company_name', '')],
                    ['Field', well_info.get('field_name', '')],
                    ['Well Name', well_info.get('well_name', '')],
                    ['State/Prov', well_info.get('state_or_province', '')],
                    ['Log Date', well_info.get('log_date', '')],
                    ['Datum', well_info.get('permanent_datum', '')],
                    ['TD Driller', _fmt_val(well_info.get('total_depth_driller', ''))],
                    ['TD Logger', _fmt_val(well_info.get('total_depth_logger', ''))],
                    ['Start Depth', _fmt_val(well_info.get('start_depth', ''))],
                    ['Stop Depth', _fmt_val(well_info.get('stop_depth', ''))],
                    ['Bit Size', f"{_fmt_val(param_info.get('bit_size', ''))}@{_fmt_val(param_info.get('bit_size_depth_from', ''))}"],
                    ['Casing Size', f"{_fmt_val(param_info.get('current_casing_size', ''))}@{_fmt_val(param_info.get('casing_depth_from', ''))}"],
                    ['Mud Type', param_info.get('drilling_fluid_type', '')],
                    ['Mud Density', _fmt_val(param_info.get('drilling_fluid_density', ''))],
                    ['Mud Viscosity', _fmt_val(param_info.get('drilling_fluid_viscosity', ''))],
                    ['Mud Loss', _fmt_val(param_info.get('drilling_fluid_loss', ''))],
                ]
            
            if quicklook:
                # 【2026-10-10 单页式 quick look 严格对齐样本】
                # 页首为竖排转置表（表1 井位 15 字段 + 表2 测量 12 字段）
                # + BOREHOLE/CASING 并排 3 列表 + LEGEND 4列×3行 + 免责声明。
                # num_cols/num_rows 仅对非 quicklook 的 4 列横排表有意义；
                # quicklook 走 _ql_vtable 竖排，table_data 置空占位。
                table_data = []
                num_cols = 2
                _sec_rows_set = {'BOREHOLE RECORD', 'CASING RECORD'}
                _label_frac = 0.34
                num_rows = 1
            else:
                num_cols = 4
                _sec_rows_set = set()
                _label_frac = 0.4
                num_rows = (len(table_data) + num_cols - 1) // num_cols
        
            # 获取道区域的实际宽度（从axes位置计算）
            all_axes_pos = [ax.get_position() for ax in axes]
            tracks_x_left = min(pos.x0 for pos in all_axes_pos)
            tracks_x_right = max(pos.x1 for pos in all_axes_pos)
            tracks_width = tracks_x_right - tracks_x_left
        
            # 表格宽度与道区域完全一致
            table_x_left = tracks_x_left
            table_x_right = tracks_x_right
            table_width = table_x_right - table_x_left
            cell_width = table_width / num_cols
        
            # LAS信息区高度由前面计算的las_height_ratio确定
            table_height_ratio = las_height_ratio
            table_y_start = las_top_y
            table_y_end = las_bottom_y
        
            # 行间距减小，字体与图头区一致（8号）
            cell_height = table_height_ratio / num_rows
        
            # 绘制表格边框（与图头区曲线区格式一致）
            from matplotlib.lines import Line2D
            # 【2026-10-10 修复】quick look 竖排表（表1/表2/BHCS）各自画完整外框，
            # 此处不再画贯穿整个页首区的左右框线——否则会形成"多一条贯穿长竖线"
            # （用户反馈：表内竖线长度不齐，第1条贯穿、其余只到部分行）。
            if not quicklook:
                # 外框
                # 上边框
                fig.add_artist(Line2D([table_x_left, table_x_right], [table_y_start, table_y_start], 
                                      color='black', linewidth=0.5, transform=fig.transFigure))
                # 下边框不绘制，因为图头区的上边框会覆盖它，避免重复导致黑色横带
                # fig.add_artist(Line2D([table_x_left, table_x_right], [table_y_end, table_y_end], 
                #                       color='black', linewidth=0.5, transform=fig.transFigure))
                # 左边框
                fig.add_artist(Line2D([table_x_left, table_x_left], [table_y_start, table_y_end], 
                                      color='black', linewidth=0.5, transform=fig.transFigure))
                # 右边框
                fig.add_artist(Line2D([table_x_right, table_x_right], [table_y_start, table_y_end], 
                                      color='black', linewidth=0.5, transform=fig.transFigure))
            # 列分隔线（标准表画各列分隔线；quick look 竖排表由 _ql_vtable 内部画）
            if not quicklook:
                for col_idx in range(1, num_cols):
                    x_pos = table_x_left + col_idx * cell_width
                    fig.add_artist(Line2D([x_pos, x_pos], [table_y_start, table_y_end],
                                          color='black', linewidth=0.5, transform=fig.transFigure))
            # 总行数（数据行 + 图例行6行）
            total_rows = num_rows + 6  # 5数据行 + 6图例行(3部分×2行)
            cell_height = table_height_ratio / total_rows
        
            # 行分隔线（只绘制数据行之间）
            if not quicklook:
                for row_idx in range(1, num_rows):
                    y_pos = table_y_start - row_idx * cell_height
                    fig.add_artist(Line2D([table_x_left, table_x_right], [y_pos, y_pos], 
                                          color='black', linewidth=0.5, transform=fig.transFigure))
        
            # 绘制数据行
            for i, (label, value) in enumerate(table_data):
                # 【2026-10-14 错位修复】按 num_cols 列网格的行号定位
                # （row_idx = i // num_cols）——原按项序号 i 逐项递减
                # cell_height，第 2 行起全部下坠越界，与图例行/道区重叠
                # （Bit Size/Mud 等字段混进图例区的直接根因）。
                col_idx = i % num_cols
                row_idx = i // num_cols
                y_pos = table_y_start - (row_idx + 0.5) * cell_height
                if quicklook:
                    # 【2026-10-10 单页式 quick look 严格对齐样本】竖排转置表在下方
                    # _ql_render_ql_header_rows 统一绘制（表1/表2 竖排 + BOREHOLE/CASING
                    # 并排 3 列表）；此处的 table_data 仅用于占位布局（row 计数）。
                    pass
                else:
                    x_start = table_x_left + col_idx * cell_width
                    fig.text(x_start + 0.003, y_pos, label, fontsize=8, ha='left', va='center',
                            fontfamily='Microsoft YaHei', color='black')
                    fig.text(x_start + cell_width * 0.4, y_pos, str(value), fontsize=8, ha='left', va='center',
                            fontfamily='Microsoft YaHei', color='black')

            # ========== 【2026-10-10 quick look 严格对齐样本】页首主体竖排绘制 ==========
            # 页首区 y 从 table_y_start 向下，按样本比例划分：
            #   右侧 22% 竖排标题块（比例尺/主标题/井名/公司徽标文字，样本右上）
            #   左侧表区：表1 井位竖排表（~34%）| 表2 测量竖排表（~30%）
            #   | 免责声明（~7%）| BOREHOLE/CASING 并排 3 列表（~15%）| LEGEND（~16%）
            if quicklook:
                # ========== 【2026-10-10 整表右转90°】页首整体表 ==========
                # 用户定案："开头是个右转90度的表，可以先把它放正，绘制完表之后再右转90度"。
                # 整表行序（放正时从上到下）：图标行（表内第一行，company左/contractor右）
                # → 井名大字 → 图名 Well Logging Interpretation Result Plot → 比例尺
                # → 表1 井位 15 字段 → 表2 测量 12 字段 → BOREHOLE/CASING →
                # 免责声明 → LEGEND 色块；渲染后 PIL 顺时针旋转 90°（字头朝右）。
                _hh = table_y_start - table_y_end
                _ql_hdr_cfg = (quicklook_config or {}).get('header') or (_tpl or {}).get('header') or {}
                _ql_scale_text = f"1:{_scale_den} ({_du_u} MD)"
                if str(_du).upper() == 'M':
                    _ql_scale_text = f"1:{_scale_den} (MD)"
                _ql_disp_name = (results.get('display_name') or well_info.get('display_name')
                                 or well_name)
                # 图例项（甲方可变：quicklook_config > 图版 legend.items > 内置默认 12 类）
                if quicklook_config and quicklook_config.get('legend_items'):
                    _ql_fluid = [(it['label'], it.get('color', '#bdbdbd'))
                                 for it in quicklook_config['legend_items']]
                elif _tpl and _tpl.get('legend', {}).get('items'):
                    _ql_fluid = [(it.get('label', ''), it.get('color', '#bdbdbd'))
                                 for it in _tpl['legend']['items'] if it.get('label')]
                else:
                    _ql_fluid = [
                        ('Gas', '#d73027'), ('Poor Gas', '#f39b7f'),
                        ('Gas & Water', '#e67e22'), ('Gas-bearing Water', '#fdbf6f'),
                        ('Oil', '#1a9850'), ('Poor Oil', '#a6d96a'),
                        ('Oil & Water', '#8c6bb1'), ('Oil-bearing Water', '#c994c7'),
                        ('Gas & Oil', '#f4a582'), ('Water', '#00a8f8'),
                        ('Possible Hydrocarbon', '#ffd700'),
                    ]
                # 【2026-10-12 修复】LEGEND 双色块：复合流体项（Gas&Water 等）样本为
                #   双色块并列（红+蓝/绿+蓝/红+绿），第三页正放表按 (label, color, color2)
                #   渲染；旧版页内图例 legend_sections 仍用 2 元组 _ql_fluid。
                if quicklook_config and quicklook_config.get('legend_items'):
                    _ql_fluid2 = [(it['label'], it.get('color', '#bdbdbd'),
                                   it.get('color2')) for it in quicklook_config['legend_items']]
                elif _tpl and _tpl.get('legend', {}).get('items'):
                    _ql_fluid2 = [(it.get('label', ''), it.get('color', '#bdbdbd'),
                                   it.get('color2'))
                                  for it in _tpl['legend']['items'] if it.get('label')]
                else:
                    _ql_fluid2 = [(f, c, None) for f, c in _ql_fluid]
                _ql_legend_title = (quicklook_config or {}).get(
                    'legend_title') or (_tpl or {}).get('legend', {}).get(
                    'title') or 'LEGEND OF WELL-LOGGING RESULT'
                # 【2026-10-14 井信息收集】免责声明优先取 <井名>info.json（非空值优先）
                _ql_disclaimer = str(well_info.get('disclaimer') or '').strip() or \
                    (quicklook_config or {}).get(
                    'disclaimer') or (_tpl or {}).get('legend', {}).get(
                    'disclaimer') or ''
                # 页首区尺寸（figure 分数 → inch）
                # 【2026-10-13 用户定案】表1/表2/LEGEND 与解释正图宽度一致：
                #   页首区宽不再取 table_width*_fig_w（窄于正图），而是直接取
                #   正图 figsize 全宽 _fig_w（默认 24in = 3600px @150dpi），
                #   三张表与正图输出像素宽度完全一致，可纵向拼接为完整一张图。
                _hdr_w_in = _fig_w
                _hdr_h_in = _hh * total_height_inch
                # 放正绘制 → 右转 90° → 第一页（右转表单独一页，不再铺入正图页）
                # 【2026-10-12 三页拆分】页1=右转表（信息表）；免责声明移至第二页
                # BH/CS 表顶部、LEGEND 移至第三页正放表（正图上方）→ 此处均传空。
                _hdr_pil = _ql_rotated_header(
                    _ql_rows1, _ql_rows2, _ql_disp_name, _title_text, _ql_scale_text,
                    company_logo, contractor_logo,
                    # 【2026-10-10 用户定案】BOREHOLE/CASING 不在第一页右转表面上，
                    # 已移至第二页正放表（_save_ql_bhcs_page 输出）。
                    bh_rows=None, cs_rows=None,
                    disclaimer=None,
                    legend_title=None, legend_items=[],
                    header_w_in=_hdr_w_in, header_h_in=_hdr_h_in,
                    fig_cfg=_fig_cfg)
                logger.debug("quick look 第一页右转表已生成 (%.1f x %.1f in)",
                            _hdr_w_in, _hdr_h_in)
                # 【2026-10-12 第三个表格】LEGEND 正放表（标题 + 3行×4列图例），
                # 与正图拼接为第三页（正图上方）。
                # 【2026-10-12 修复】表宽与页1 转置表一致（用户：页3 与页2 对齐放大）
                _ql_legend_pil = _render_ql_legend_pil(
                    _ql_legend_title, _ql_fluid2, w_in=_hdr_w_in, h_in=2.8,
                    fig_cfg=_fig_cfg)

        
            # ========== 图例绘制（在数据行下方，使用3部分×2行，所有方块为统一大小正方形） ==========
            # 数据行底部
            data_bottom_y = table_y_start - num_rows * cell_height
            # 图例区域总高度
            legend_total_height = data_bottom_y - table_y_end
        
            if quicklook:
                # 【2026-10-10 quick look】LEGEND OF WELL-LOGGING RESULT —— 流体类别
                # 默认 BET-1 masterlog 12 类（参照 BET-1_8.5IN_SLAM_Res_MD200_20261003.pdf）;
                # 甲方格式不同时由 quicklook_config['legend_items'] 覆盖
                # （图例顺序/颜色/类别随甲方变化）
                if quicklook_config and quicklook_config.get('legend_items'):
                    _ql_fluid = [(it['label'], it.get('color', '#bdbdbd'))
                                 for it in quicklook_config['legend_items']]
                elif _tpl and _tpl.get('legend', {}).get('items'):
                    # 【2026-10-10 图版化】甲方格式变化改 qlpt.json legend.items 即可
                    _ql_fluid = [(it.get('label', ''), it.get('color', '#bdbdbd'))
                                 for it in _tpl['legend']['items'] if it.get('label')]
                else:
                    _ql_fluid = [
                        ('Gas', '#d73027'), ('Poor Gas', '#f39b7f'),
                        ('Gas & Water', '#e67e22'), ('Gas-bearing Water', '#fdbf6f'),
                        ('Oil', '#1a9850'), ('Poor Oil', '#a6d96a'),
                        ('Oil & Water', '#8c6bb1'), ('Oil-bearing Water', '#c994c7'),
                        ('Gas & Oil', '#f4a582'), ('Water', '#00a8f8'),
                        ('Possible Hydrocarbon', '#ffd700'),
                    ]
                _ql_legend_title = (quicklook_config or {}).get(
                    'legend_title') or (_tpl or {}).get('legend', {}).get(
                    'title') or 'LEGEND OF WELL-LOGGING RESULT'
                legend_sections = [
                    (_ql_legend_title, [f for f, _ in _ql_fluid], None,
                     dict(_ql_fluid), 'color'),
                ]
            else:
                # 图例区域划分：3部分（岩性、沉积相、解释），每部分2行
                legend_sections = [
                    ('Litho:', lith_types, lithology_image_map, fallback_colors, 'texture'),
                    ('Facies:', facies_items, None, facies_color_map, 'color'),
                    ('Interp:', interp_items, None, interp_color_map, 'color'),
                ]
            n_sections = len(legend_sections)
            section_height = legend_total_height / n_sections  # 每部分高度
            row_height = section_height / 2  # 每行高度
            if quicklook and legend_sections and legend_sections[0][1]:
                # 【2026-10-10 quick look】图例项数随甲方配置可变，
                # 每行最多6个，行数动态分配（如 12 项=2行、16 项=3行）；
                # 标题独占 1 行；图例区占 80% 高度，底部 20% 留给免责声明
                _ql_n = len(legend_sections[0][1])
                _ql_rows = max(3, (_ql_n + 5) // 6 + 1)
                section_height = legend_total_height * 0.80
                row_height = section_height / _ql_rows
        
            # 计算图宽高比，使方块在视觉上为正方形
            # 因 figure 宽>高，figure坐标中的正方形会变横条，需校正
            fig_hw_ratio = fig.get_figheight() / fig.get_figwidth()  # <1
            # 高度受行高约束，宽度按比例缩小以保持视觉正方形
            sq_h = row_height * 0.85  # figure坐标中的高度
            sq_w = sq_h * fig_hw_ratio  # figure坐标中的宽度（校正后视觉正方形）
            # 同时确保不超出列宽
            max_sq_w = cell_width * 0.22
            if sq_w > max_sq_w:
                sq_w = max_sq_w
                sq_h = sq_w / fig_hw_ratio  # 重新计算高度保持正方形
        
            for sec_idx, (sec_name, items, img_map, color_map, draw_type) in enumerate(legend_sections):
                # 【2026-10-10 quick look】行数动态：每行最多6个图例项
                _sec_rows = max(2, (len(items) + 5) // 6)
                if quicklook:
                    # 【2026-10-10 整表右转90°】图例已并入页首旋转表
                    # （_ql_rotated_header 内 LEGEND 段），主图不再重复绘制。
                    pass
                # 【2026-10-10 严格对齐样本】免责声明在页首最底部（LEGEND 之后）
                if quicklook:
                    # 【2026-10-10 整表右转90°】免责声明已并入页首旋转表
                    # （_ql_rotated_header 内免责段），主图不再重复绘制。
                    pass
                else:
                    for row_in_sec in range(_sec_rows):
                        # 行中心y坐标
                        y_center = data_bottom_y - (sec_idx * _sec_rows + row_in_sec + 0.5) * row_height
                    
                        # 该行应显示的图例项（每行最多6个）
                        items_in_row = items[row_in_sec * 6 : (row_in_sec + 1) * 6]
                    
                        if items_in_row:
                            # 部分名称只在第1行第1列显示
                            if row_in_sec == 0:
                                fig.text(table_x_left + 0.003, y_center, sec_name, fontsize=6,
                                        ha='left', va='center', fontfamily='Microsoft YaHei', color='black')
                        
                            # 每行最多6个图例项，按2列排列在3个单元格中
                            # 每个单元格分为左/右2个子列，共6个位置
                            for j, name in enumerate(items_in_row):
                                col_idx = j // 2  # 列索引 0,1,2 → 对应单元格1,2,3
                                sub_col = j % 2   # 0=左, 1=右
                                # 实际列索引（从1开始，因为列0是部分名称）
                                actual_col = 1 + col_idx
                                x_start = table_x_left + actual_col * cell_width
                                # 子列偏移：左列在0.05宽度处，右列在0.52宽度处
                                sub_offset = 0.05 if sub_col == 0 else 0.52
                                x_pos = x_start + cell_width * sub_offset
                            
                                # 符号方块缩小到半格宽度
                                sub_sq_w = sq_w * 0.45
                                sub_sq_h = sub_sq_w / fig_hw_ratio
                            
                                # 绘制符号方块
                                if draw_type == 'texture' and name:
                                    # 【2026-10-19】微框 motif 模式：固定 4×2 格
                                    # 单符号（40×7.5pt 小方块内按像素铺排会退化
                                    # 成不可辨认的碎片——"不知道是哪儿来的"）
                                    draw_lithology_pattern_fig(
                                        fig, name, x_pos, y_center - sub_sq_h / 2,
                                        sub_sq_w, sub_sq_h,
                                        bg_color=_lith_bg_color(name), zorder=6002,
                                        motif=True)
                                else:
                                    color = color_map.get(name, '#D3D3D3')
                                    sq = plt.Rectangle((x_pos, y_center - sub_sq_h/2),
                                                       sub_sq_w, sub_sq_h,
                                                       transform=fig.transFigure, facecolor=color,
                                                       linewidth=0.5, edgecolor='black')
                                    fig.add_artist(sq)
                            
                                # 名称标签（紧跟在方块右侧）
                                fig.text(x_pos + sub_sq_w + 0.002, y_center, name,
                                        fontsize=5, ha='left', va='center',
                                        fontfamily='Microsoft YaHei', color='black')
                        elif sec_idx == 2 and row_in_sec == 1:
                            # Interp部分第2行至少显示工程师信息
                            fig.text(table_x_left + 0.003, y_center, f'Eng: {engi_name}', fontsize=6,
                                    ha='left', va='center', fontfamily='Microsoft YaHei', color='black')

            # ========== quick look 免责声明（竖排表段已绘制；此处禁用旧短文本） ==========
            # 【2026-10-10 严格对齐样本】免责声明已在 _ql_disc_text 竖排页首段
            # 横排绘制（样本原文两行），不再重复绘制旧短文本。
            if quicklook:
                pass

            # ========== 绘制分隔横线 ==========
            # 1. 数据行与图例之间的分隔线（图例顶部）
            fig.add_artist(Line2D([table_x_left, table_x_right], [data_bottom_y, data_bottom_y],
                                  color='black', linewidth=0.5, transform=fig.transFigure))
            # 2. Interp图例项与Eng信息之间的分隔线（quick look 模式 12 类流体单部分，不画）
            if not quicklook:
                # Interp部分第2行（Eng信息）与第1行之间的边界 = data_bottom_y - 5 * row_height
                interp_sep_y = data_bottom_y - 5 * row_height
                fig.add_artist(Line2D([table_x_left, table_x_right], [interp_sep_y, interp_sep_y],
                                  color='black', linewidth=0.5, transform=fig.transFigure))
    
        # ========== 标定道：取芯岩性点 + XRD/XRF 点 + CALC 酸解曲线 ==========
        if quicklook and IDX_CALIB is not None:
            try:
                ax_cal = axes[IDX_CALIB]
                _setup_track_with_header(
                    ax_cal, depth_max, depth_min, curve_height_ratio,
                    header_bottom_y, header_top_y)
                ax_cal.set_xlim(0.0, 1.0)
                ax_cal.set_ylim(depth_max, depth_min)
                # CALC1=前1min CO2→灰岩；CALC3/5=3-5min CO2→白云岩
                _c1 = data['CALC_LIME_CO2'] if 'CALC_LIME_CO2' in data.columns else (
                    data['CALC1'] if 'CALC1' in data.columns else None)
                if 'CALC_DOL_CO2' in data.columns:
                    _cd = data['CALC_DOL_CO2']
                elif 'CALC3' in data.columns or 'CALC5' in data.columns:
                    _parts = [pd.to_numeric(data[c], errors='coerce')
                              for c in ('CALC3', 'CALC5') if c in data.columns]
                    _cd = pd.concat(_parts, axis=1).mean(axis=1)
                else:
                    _cd = None
                _vals = []
                for _v in (_c1, _cd):
                    if _v is not None:
                        _s = pd.to_numeric(_v, errors='coerce')
                        _vals.append(_s)
                _mx = 1.0
                if _vals:
                    _all = pd.concat(_vals).dropna()
                    if len(_all):
                        _mx = float(np.nanpercentile(_all.values, 95))
                        if not np.isfinite(_mx) or _mx <= 0:
                            _mx = 1.0
                if _c1 is not None:
                    ax_cal.plot(pd.to_numeric(_c1, errors='coerce') / _mx,
                                depth, color='#1f77b4', lw=0.8,
                                zorder=12, clip_on=True)
                if _cd is not None:
                    ax_cal.plot(pd.to_numeric(_cd, errors='coerce') / _mx,
                                depth, color='#ff7f0e', lw=0.8,
                                zorder=12, clip_on=True)
                # XRD 矿物点（0–1）
                for _col, _mk, _cc in (('XRD_CAL', 'o', '#2ca02c'),
                                       ('XRD_DOL', '^', '#d62728'),
                                       ('XRD_QTZ', 's', '#9467bd')):
                    if _col in data.columns:
                        _x = pd.to_numeric(data[_col], errors='coerce')
                        _m = _x.notna() & depth.notna()
                        if _m.sum():
                            ax_cal.plot(_x[_m].values, depth[_m].values, _mk,
                                        ms=2.0, color=_cc, linestyle='none',
                                        zorder=14, clip_on=True)
                # XRF Al 点（归一化 0–1）
                if 'XRF_AL' in data.columns:
                    _xrf = pd.to_numeric(data['XRF_AL'], errors='coerce')
                    _valid = _xrf.dropna()
                    _xmx = float(np.nanpercentile(_valid.values, 95)) if len(_valid) else 1.0
                    if not np.isfinite(_xmx) or _xmx <= 0: _xmx = 1.0
                    _m = _xrf.notna() & depth.notna()
                    if _m.sum():
                        ax_cal.plot((_xrf[_m] / _xmx).values, depth[_m].values,
                                    'D', ms=1.8, color='#17becf', linestyle='none',
                                    zorder=13, clip_on=True)
                # 取芯岩性点（x=0.5，形状/颜色区分）
                if 'CORE_LITH' in data.columns:
                    _core = data['CORE_LITH'].astype(str).str.lower()
                    for _lith, _mk, _cc in (('limestone', 's', '#2ca02c'),
                                            ('dolomite', '^', '#ff7f0e'),
                                            ('sandstone', 'o', '#bcbd22'),
                                            ('shale', 'v', '#8c564b'),
                                            ('anhydrite', 'P', '#7f7f7f')):
                        _m = _core.eq(_lith) & depth.notna()
                        if _m.sum():
                            ax_cal.plot(np.full(int(_m.sum()), 0.5),
                                        depth[_m].values, _mk, ms=4.2,
                                        mfc=_cc, mec='black', mew=0.35,
                                        linestyle='none', zorder=16, clip_on=True)
                # 图头刻度/说明
                _slots = ALIGNED_POSITIONS_CM or []
                if len(_slots) >= 1 and _c1 is not None:
                    draw_tick_line(ax_cal, _slots[0], '#1f77b4')
                    draw_tick_labels(ax_cal, _slots[0],
                                     'CALC1 CO2 (norm)', 0, _mx, '#1f77b4',
                                     fontsize_label=7, fontsize_value=5)
                if len(_slots) >= 2 and _cd is not None:
                    draw_tick_line(ax_cal, _slots[1], '#ff7f0e')
                    draw_tick_labels(ax_cal, _slots[1],
                                     'CALC3/5 CO2 (norm)', 0, _mx, '#ff7f0e',
                                     fontsize_label=7, fontsize_value=5)
                if len(_slots) >= 3:
                    draw_tick_line(ax_cal, _slots[2], 'black')
                    draw_tick_labels(ax_cal, _slots[2],
                                     'XRD / XRF / CORE', 0, 1, 'black',
                                     fontsize_label=7, fontsize_value=5)
                # 标定道说明已由三个刻度槽表达，避免与刻度文字重叠
            except Exception as _ce:
                logger.warning('标定道绘制失败（不影响主图）: %s', _ce)

        # 必须先绘制一次才能确保布局正确
        fig.canvas.draw()
        # 【2026-10-30 R52】出图前图面纹理 QC（报告不阻断）：兜底抓门禁盲区/
        # GUI 路径回归，异常窗写 warning 日志并记入 results
        try:
            _qc_problems = figure_texture_qc(fig, well_name=well_name, data=data)
            if _qc_problems:
                results['render_qc_warnings'] = _qc_problems
        except Exception as _qce:
            logger.warning('图面纹理 QC 执行失败(跳过): %s', _qce)

        # 保存文件
        if 'output_dir' in results:
            well_output_dir = Path(results['output_dir'])
        else:
            well_output_dir = Path('output') / well_name
        
        well_output_dir.mkdir(exist_ok=True, parents=True)
        # 【R118】解释图（快速图/综合图）首次出图时落一份 logvis 可编辑布局；
        # 已存在 <井>logvis.json（用户在 logvis 里改过）则不覆盖。
        try:
            _lv_layout = save_static_logvis_layout(
                well_name, well_output_dir, data, quicklook, tpl=_tpl)
            if _lv_layout:
                results['logvis_layout'] = _lv_layout
        except Exception as _lve:
            logger.warning('logvis 可编辑布局保存失败(不影响出图): %s', _lve)
        
        timestamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
        # 【2026-10-14 用户定案】出图只出一次、只交付单页 PDF：三种出图
        # （综合图/快速解释图/交汇图）统一只在输出目录保留一个 PDF 成果。
        # 【2026-10-20 用户定案（RASHIDPUR_13）】quick look 不生成 PNG：
        # 三页全部内存渲染（BytesIO/PIL Image），PyMuPDF 直接产 PDF，
        # 全程不落任何 PNG 文件（综合图仍走临时 PNG→PDF 旧路径）。
        _tmp_dir = None
        _main_img = None
        _ql_body_pdf = None
        _comp_body_pdf = None
        if quicklook:
            output_path = None       # 无 PNG 文件；兜底名见 PDF 失败分支
        else:
            _tmp_dir = Path(tempfile.mkdtemp(prefix=f'{well_name}_plot_'))
            output_path = _tmp_dir / f'{well_name}_composite_log_{timestamp}.png'
        
        # 【2026-10-09 去除程序生成水印】matplotlib 默认在 PNG 元数据写入
        # "Software = Matplotlib version..., https://matplotlib.org/"，在
        # Windows 文件属性"详细信息-程序名称"等处显示为程序生成标记；
        # metadata={'Software': None} 可完全去除该字段（实测键值均不写入）。
        # 【2026-10-10 图版化】输出分辨率可配（图版 figure.dpi，默认150）
        _dpi = _fig_cfg.get('dpi') or 150
        # 【R147】PDF 输出模式：vector（默认）/ raster；由设置写入 qlpt/cmpt
        _pdf_mode = str(_fig_cfg.get('pdf_mode') or 'vector').strip().lower()
        if _pdf_mode not in ('vector', 'raster'):
            _pdf_mode = 'vector'

        # 【2026-10-12】页1：右转表（quicklook 时）——内存保留 PIL Image，不落 PNG
        _p1_img = None
        if quicklook:
            try:
                _p1_img = _hdr_pil.convert('RGB')
                results['header_page'] = _p1_img
                logger.debug('quick look 第一页右转表已渲染(内存): %dx%d',
                             _p1_img.width, _p1_img.height)
            except Exception as _p1e:
                logger.warning('quick look 第一页右转表渲染失败: %s', _p1e)

        if quicklook:
            # 【2026-10-20 用户定案】页3 不写 PNG：savefig → BytesIO → PIL Image
            import io as _io
            _buf = _io.BytesIO()
            plt.savefig(_buf, format='png', dpi=_dpi, metadata={'Software': None})
            _buf.seek(0)
            from PIL import Image as _PIL3
            _PIL3.MAX_IMAGE_PIXELS = None
            _main_img = _PIL3.open(_buf).convert('RGB')
            _buf.close()
            # R146/R147：正图主体另存一份矢量 PDF（不含 LEGEND/footer），
            # 供 _assemble_ql_full 以 show_pdf_page 嵌入单页 PDF。
            if _pdf_mode == 'vector':
                try:
                    _ql_body_pdf = (well_output_dir /
                                    f'{well_name}_quicklook_body_{timestamp}.pdf')
                    fig.savefig(str(_ql_body_pdf), format='pdf', dpi=300)
                except Exception as _bve:
                    logger.warning('正图矢量 PDF 导出失败，回退整页位图: %s', _bve)
                    _ql_body_pdf = None
        else:
            plt.savefig(output_path, dpi=_dpi, metadata={'Software': None})
            _comp_body_pdf = None
            if _pdf_mode == 'vector':
                try:
                    _comp_body_pdf = (_tmp_dir /
                                      f'{well_name}_composite_body_{timestamp}.pdf')
                    fig.savefig(str(_comp_body_pdf), format='pdf', dpi=300)
                except Exception as _cbv:
                    logger.warning('综合图矢量 PDF 导出失败，回退位图: %s', _cbv)
                    _comp_body_pdf = None

        # 【2026-10-12】页3：LEGEND 正放表 + 正图主体拼接（quicklook 时）
        # 【2026-10-14】同时裁出道头区块（1-8道曲线名/刻度整块）作 footer 用
        # 【2026-10-20】拼接全程内存（输入/输出均为 PIL Image）
        _hdr_blk = None
        if quicklook:
            try:
                _main_img, _hdr_blk = _combine_ql_legend_main(
                    _ql_legend_pil, _main_img, _hdr_h_in,
                    dpi=_dpi, blk_y0=header_bottom_y, blk_y1=header_top_y)
            except Exception as _ce:
                logger.warning('quick look 第三页 LEGEND+正图拼接失败, 保留正图: %s', _ce)

        plt.close(fig)

        # 【2026-10-10 新增】quick look 第二页：BOREHOLE/CASING 正放表（用户定案：
        # 钻头/套管数据在第二页、是另一个正放的表、不在第一页右转表面上）
        # 【2026-10-12】免责声明移至本页顶部第一行（样本 BET-1 结构）
        if quicklook:
            try:
                _bhcs_img = _save_ql_bhcs_page(
                    well_name, _ql_bh_rows, _ql_cs_rows, _tmp_dir,
                    timestamp, fig_cfg=_fig_cfg, disclaimer=_ql_disclaimer,
                    tbl_w_in=_hdr_w_in, du=_du)
                if _bhcs_img is not None:
                    results['bhcs_page'] = _bhcs_img
            except Exception as _be:
                logger.warning('quick look 第二页 BH/CS 表渲染失败: %s', _be)

        # 【2026-10-13 用户定案】完整一张图：页1+页2+页3 纵向拼接为一张
        # 宽度一致的长图，并输出单页 PDF（对齐样本格式，不再分 3 页）。
        # 【2026-10-20 用户定案】拼接与 PDF 产出全程内存，仅 PDF 落输出目录。
        _final_out = None
        if quicklook:
            _full_png, _full_pdf = _assemble_ql_full(
                well_name, results.get('header_page'), results.get('bhcs_page'),
                _main_img, _tmp_dir, timestamp, dpi=_dpi,
                footer_path=_hdr_blk, pdf_out_dir=well_output_dir,
                body_pdf_path=_ql_body_pdf, legend_img=_ql_legend_pil)
            if _full_pdf:
                results['quicklook_full_pdf'] = _full_pdf
                _final_out = _full_pdf
            # R146：主体矢量 PDF 只是中间件，合并后清理，避免输出目录多一份图
            try:
                if _ql_body_pdf and Path(str(_ql_body_pdf)).exists():
                    Path(str(_ql_body_pdf)).unlink()
            except Exception:
                pass
            for _k in ('header_page', 'bhcs_page', 'quicklook_full'):
                results.pop(_k, None)

        # 【2026-10-13 用户要求】综合图（非 quicklook）同样输出单页 PDF
        #（页面=图面物理尺寸 px/dpi*72pt，与快速解释整图一致）
        if not quicklook:
            # 【2026-10-14 用户定案】综合图尾部也追加与 header 一致的 footer
            #（道头区块），再输出单页 PDF
            try:
                _footer_h = _append_header_footer(
                    str(output_path), header_bottom_y, header_top_y)
            except Exception as _cfe:
                logger.warning('综合图 footer 处理失败(跳过): %s', _cfe)
                _footer_h = 0
            _comp_pdf = well_output_dir / f'{well_name}_composite_log_{timestamp}.pdf'
            _pdf_out = None
            if _pdf_mode == 'vector' and _comp_body_pdf:
                _foot_img = None
                try:
                    if _footer_h:
                        from PIL import Image as _CPIL
                        _CPIL.MAX_IMAGE_PIXELS = None
                        _cim = _CPIL.open(str(output_path)).convert('RGB')
                        _cw, _ch = _cim.size
                        _foot_img = _cim.crop(
                            (0, max(0, _ch - int(_footer_h)), _cw, _ch))
                    _pdf_out = _assemble_vector_page(
                        _comp_body_pdf, _foot_img, _comp_pdf)
                except Exception as _cvf:
                    logger.warning('综合图矢量页组装失败，回退位图: %s', _cvf)
            if not _pdf_out:
                _pdf_out = _save_single_page_pdf(
                    str(output_path), str(_comp_pdf), dpi=_dpi)
            try:
                if _comp_body_pdf and Path(str(_comp_body_pdf)).exists():
                    Path(str(_comp_body_pdf)).unlink()
            except Exception:
                pass
            if _pdf_out:
                results['composite_log_pdf'] = _pdf_out
                _final_out = _pdf_out

        # 【2026-10-14】PDF 失败兜底：避免零交付。
        # quicklook（内存流程）：正图 PIL Image 存为输出目录 PNG（唯一落盘场景）；
        # 综合图：临时正图 PNG 移入输出目录。
        if _final_out is None:
            try:
                if quicklook and _main_img is not None:
                    _fb = well_output_dir / f'{well_name}_qlplot_{timestamp}.png'
                    _main_img.save(str(_fb))
                    _final_out = str(_fb.absolute())
                elif output_path is not None:
                    _fb = well_output_dir / output_path.name
                    shutil.move(str(output_path), str(_fb))
                    _final_out = str(_fb.absolute())
                else:
                    _final_out = None
                if _final_out:
                    logger.warning('PDF 生成失败, 已保留正图 PNG: %s', _final_out)
            except Exception as _mve:
                logger.warning('正图 PNG 保留失败: %s', _mve)
        # 清理中间产物临时目录
        if _tmp_dir:
            shutil.rmtree(_tmp_dir, ignore_errors=True)

        # 【2026-10-14】最终保存消息与出图格式匹配（综合测井图/快速解释图），
        # 且指向最终交付文件（单页 PDF）
        _kind = '快速解释图' if quicklook else '综合测井图'
        logger.info(f"{_kind}已保存: {Path(str(_final_out)).absolute()}")
        results['visualization_results'] = {'well_log_composite': str(Path(str(_final_out)).absolute())}
        
        return str(Path(str(_final_out)).absolute())
        
    except Exception as e:
        logger.error(f"生成综合测井图失败: {e}")
        import traceback
        traceback.print_exc()
        return None


def _draw_border(fig, ax_left, ax_right, header_top_y, header_bottom_y, draw_top=True, draw_left=True, draw_right=True, draw_bottom=True, draw_separator=True):
    """在figure级别绘制边框（支持选择性绘制，避免重复）"""
    from matplotlib.lines import Line2D
    
    # 使用Line2D绘制真正的线条，避免Rectangle导致的宽度问题
    linewidth = 0.8
    
    # 上边框
    if draw_top:
        fig.add_artist(Line2D([ax_left, ax_right], [header_top_y, header_top_y],
                              color='black', linewidth=linewidth, transform=fig.transFigure, zorder=5000))
    # 左边框
    if draw_left:
        fig.add_artist(Line2D([ax_left, ax_left], [0, header_top_y],
                              color='black', linewidth=linewidth, transform=fig.transFigure, zorder=5000))
    # 右边框
    if draw_right:
        fig.add_artist(Line2D([ax_right, ax_right], [0, header_top_y],
                              color='black', linewidth=linewidth, transform=fig.transFigure, zorder=5000))
    # 下边框
    if draw_bottom:
        fig.add_artist(Line2D([ax_left, ax_right], [0, 0],
                              color='black', linewidth=linewidth, transform=fig.transFigure, zorder=5000))
    
    # 图头区和曲线区之间的分隔线
    if draw_separator:
        fig.add_artist(Line2D([ax_left, ax_right], [header_bottom_y, header_bottom_y],
                              color='black', linewidth=linewidth, transform=fig.transFigure, zorder=5000))


def _setup_track_with_header(ax, depth_max, depth_min, curve_height_ratio, header_bottom_y, header_top_y):
    """设置道的基本属性（完整外框，无图头区和曲线区分隔线）"""
    ax.set_xlim(0, 1)
    ax.set_ylim(depth_max, depth_min)
    ax.tick_params(axis='x', which='both', bottom=False, top=False, labelbottom=False)
    
    # 隐藏所有spine（使用自定义边框）
    for spine in ax.spines.values():
        spine.set_visible(False)
    
    # 关闭axes的顶部和底部边框
    ax.spines['top'].set_visible(False)
    ax.spines['bottom'].set_visible(False)
    
    fig = ax.figure
    # 获取当前axes在figure中的位置
    pos = ax.get_position()
    ax_left = pos.x0
    ax_right = pos.x1
    
    # 边框已在主函数中统一绘制，这里不再单独绘制
    
    # 使用figure坐标绘制十等分竖线（只在曲线区）
    # 曲线区范围：x从ax_left到ax_right，y从0到header_bottom_y
    for i in range(1, 10):
        x = ax_left + (ax_right - ax_left) * (i / 10.0)
        if i == 5:
            ax.plot([x, x], [0, header_bottom_y], transform=fig.transFigure, 
                    color='black', linewidth=1.0, zorder=500)
        else:
            ax.plot([x, x], [0, header_bottom_y], transform=fig.transFigure, 
                    color='black', linewidth=0.6, zorder=500)
    
    # 绘制深度刻度线（只在曲线区）——三档100/10/1(米)/100/10/2(英尺)统一入口（2026-10-15）
    _draw_depth_gridlines(ax, depth_min, depth_max, header_bottom_y)


def _draw_log_gridlines(ax, header_bottom_y, log_lo=0.2, log_hi=2000.0):
    """【2026-10-14 新增】曲线区对数网格线（次/主刻度竖线），样式与电阻率道一致。

    次刻度：每个数量级内 2-9（含起点 log_lo 对应的 0.2 等）；
    主刻度：1/10/100/1000 加粗。只画曲线区（0 ~ header_bottom_y）。
    """
    fig = ax.figure
    pos = ax.get_position()
    ax_left, ax_right = pos.x0, pos.x1
    log_min, log_max = np.log10(log_lo), np.log10(log_hi)
    _minor = [np.log10(i / 10.0) for i in range(3, 11)]          # 0.3-1.0
    _minor += [np.log10(i) for i in range(2, 10)]                # 2-9
    for _dec in (10, 100, 1000):
        _minor += [np.log10(i * _dec) for i in range(2, 10)]     # 20-90 ...
    for lv in _minor:
        if log_min <= lv <= log_max:
            xp = ax_left + (ax_right - ax_left) * (lv - log_min) / (log_max - log_min)
            ax.plot([xp, xp], [0, header_bottom_y], transform=fig.transFigure,
                    color='black', linewidth=0.6, zorder=500)
    for lv in (np.log10(1), np.log10(10), np.log10(100), np.log10(1000)):
        if log_min <= lv <= log_max:
            xp = ax_left + (ax_right - ax_left) * (lv - log_min) / (log_max - log_min)
            ax.plot([xp, xp], [0, header_bottom_y], transform=fig.transFigure,
                    color='black', linewidth=1.0, zorder=500)


def _setup_resistivity_track(ax, depth_max, depth_min, curve_height_ratio, header_bottom_y, header_top_y):
    """设置电阻率道（对数刻度，完整外框）"""
    ax.set_xlim(0, 1)
    ax.set_ylim(depth_max, depth_min)
    ax.tick_params(axis='x', which='both', bottom=False, top=False, labelbottom=False)
    
    # 隐藏所有spine（使用自定义边框）
    for spine in ax.spines.values():
        spine.set_visible(False)
    
    fig = ax.figure
    # 获取当前axes在figure中的位置
    pos = ax.get_position()
    ax_left = pos.x0
    ax_right = pos.x1
    
    # 边框已在主函数中统一绘制，这里不再单独绘制
    
    # 使用figure坐标绘制对数刻度竖线（只在曲线区）
    log_min = np.log10(0.2)
    log_max = np.log10(2000)
    
    log_ticks = []
    for i in range(2, 11):
        log_ticks.append(np.log10(i / 10.0))
    for i in range(1, 3):
        log_ticks.append(np.log10(i))
    for decade in [10, 100]:
        for i in range(2, 11):
            log_ticks.append(np.log10(i * decade / 10))
    for decade in [200, 300, 400, 500, 600, 700, 800, 900, 1000]:
        log_ticks.append(np.log10(decade))
    
    for log_val in log_ticks:
        if log_val >= log_min and log_val <= log_max:
            x_pos = ax_left + (ax_right - ax_left) * (log_val - log_min) / (log_max - log_min)
            ax.plot([x_pos, x_pos], [0, header_bottom_y], transform=fig.transFigure, 
                    color='black', linewidth=0.6, zorder=500)
    
    major_log_ticks = [np.log10(1), np.log10(10), np.log10(100), np.log10(1000)]
    for log_val in major_log_ticks:
        if log_val >= log_min and log_val <= log_max:
            x_pos = ax_left + (ax_right - ax_left) * (log_val - log_min) / (log_max - log_min)
            ax.plot([x_pos, x_pos], [0, header_bottom_y], transform=fig.transFigure, 
                    color='black', linewidth=1.0, zorder=500)
    
    # 绘制深度刻度线（只在曲线区）——三档100/10/1(米)/100/10/2(英尺)统一入口（2026-10-15）
    _draw_depth_gridlines(ax, depth_min, depth_max, header_bottom_y)


def _setup_gas_track(ax, depth_max, depth_min, curve_height_ratio, header_bottom_y, header_top_y):
    """设置气测道（对数刻度10-1000000，完整外框和网格线）
    
    在曲线区绘制对数刻度竖线，范围10-1000000，风格与电阻率道一致。
    """
    ax.set_xlim(0, 1)
    ax.set_ylim(depth_max, depth_min)
    ax.tick_params(axis='x', which='both', bottom=False, top=False, labelbottom=False)
    
    # 隐藏所有spine（使用自定义边框）
    for spine in ax.spines.values():
        spine.set_visible(False)
    
    fig = ax.figure
    # 获取当前axes在figure中的位置
    pos = ax.get_position()
    ax_left = pos.x0
    ax_right = pos.x1
    
    # 使用figure坐标绘制对数刻度竖线（只在曲线区）
    # 范围：10 - 1000000
    log_min = np.log10(10)
    log_max = np.log10(1000000)
    
    # 生成所有刻度线：每个数量级内 2,3,4,5,6,7,8,9 倍
    log_ticks = []
    for decade_power in range(1, 7):  # 10^1=10 到 10^6=1000000
        base = 10 ** decade_power
        log_ticks.append(np.log10(base))  # 主刻度（10的整数幂）
        # 中间刻度：2-9倍
        for i in range(2, 10):
            val = i * base
            if val >= 10 and val <= 1000000:
                log_ticks.append(np.log10(val))
    
    # 去重并按值排序
    log_ticks = sorted(set(log_ticks))
    
    # 绘制所有刻度竖线
    for log_val in log_ticks:
        if log_val >= log_min and log_val <= log_max:
            x_pos = ax_left + (ax_right - ax_left) * (log_val - log_min) / (log_max - log_min)
            # 判断是否为主刻度（10的整数幂）
            is_major = abs(log_val - round(log_val)) < 1e-10
            lw = 1.0 if is_major else 0.6
            ax.plot([x_pos, x_pos], [0, header_bottom_y], transform=fig.transFigure, 
                    color='black', linewidth=lw, zorder=500)
    
    # 绘制深度刻度线（只在曲线区）——三档100/10/1(米)/100/10/2(英尺)统一入口（2026-10-15）
    _draw_depth_gridlines(ax, depth_min, depth_max, header_bottom_y)


def _close_zero_segments(series, threshold=0.001):
    """
    将0值段内部设为NaN（避免绘制与左框线重叠的0直线），但在0段的
    边界保留0值，使曲线在进入/离开0段时各画一条到0的连线，实现"闭合"。

    输入: [0.3, 0.2, 0.0, 0.0, 0.0, 0.25, 0.3]  (中间为0段)
    输出: [0.3, 0.2, 0.0, NaN,  NaN,  0.0, 0.25, 0.3]
          (边界保留0→画闭合线，内部NaN→不画0直线)

    边界规则：
    - 0段起点：前一个点非0 → 保留0（画 non-zero→0 的连线）
    - 0段终点：后一个点非0 → 保留0（画 0→non-zero 的连线）
    - 0段内部：设NaN（不画线）
    - 0值在序列首尾且无相邻非0值 → 设NaN（无需闭合）
    """
    import numpy as np
    result = series.copy()
    vals = series.values
    n = len(vals)
    # NaN 不视为 0
    is_zero = np.array([(np.isfinite(v) and v <= threshold) for v in vals])

    i = 0
    while i < n:
        if is_zero[i]:
            # 找到0段的结束
            j = i
            while j + 1 < n and is_zero[j + 1]:
                j += 1
            # 0段 [i, j]
            # 仅当相邻点为有效非0值（非NaN、非0）时才保留边界0，避免NaN旁的无意义0线
            keep_start = (i > 0) and np.isfinite(vals[i - 1]) and (not is_zero[i - 1])
            keep_end   = (j < n - 1) and np.isfinite(vals[j + 1]) and (not is_zero[j + 1])
            for k in range(i, j + 1):
                if (k == i and keep_start) or (k == j and keep_end):
                    result.iloc[k] = 0.0
                else:
                    result.iloc[k] = np.nan
            i = j + 1
        else:
            i += 1
    return result


def _plot_curve(ax, curve_data, depth, color, x_range, depth_max, depth_min, curve_height_ratio, header_bottom_y, linestyle='-'):
    """绘制线性刻度曲线，只绘制有效数据区域"""
    import pandas as pd
    
    twin_ax = ax.twiny()
    
    # 同步twin_ax位置与ax一致
    ax_pos = ax.get_position()
    twin_ax.set_position(ax_pos)
    
    # 直接使用原始数据，不做任何过滤
    # 让matplotlib处理NaN值（自动断开曲线）
    line, = twin_ax.plot(curve_data, depth, color=color, linewidth=1.5, linestyle=linestyle)
    
    twin_ax.set_ylim(depth_max, depth_min)
    twin_ax.set_xlim(x_range)
    
    for spine in twin_ax.spines.values():
        spine.set_visible(False)
    twin_ax.tick_params(axis='x', which='both', bottom=False, top=False, 
                        labelbottom=False, labeltop=False, length=0)
    twin_ax.set_xticks([])


def _plot_log_curve(ax, curve_data, depth, color, x_range, depth_max, depth_min, curve_height_ratio, header_bottom_y, linewidth=1.5):
    """绘制对数刻度曲线，只绘制有效数据（>0）区域"""
    import pandas as pd
    
    twin_ax = ax.twiny()
    
    # 同步twin_ax位置与ax一致
    ax_pos = ax.get_position()
    twin_ax.set_position(ax_pos)
    
    # 将无效数据（<=0 或 NaN）设为 NaN，这样 matplotlib 会自动断开曲线
    valid_data = pd.Series(curve_data).copy()
    valid_data = valid_data.mask((valid_data <= 0) | valid_data.isna())
    
    line, = twin_ax.semilogx(valid_data, depth, color=color, linewidth=linewidth)
    
    # 暂时移除clip_rect，检查是否是裁剪导致曲线不完整
    # clip_rect = plt.Rectangle((0, 0), 1, header_bottom_y, transform=ax.figure.transFigure, 
    #                           clip_on=False, fill=False, edgecolor='none')
    # ax.add_patch(clip_rect)
    # line.set_clip_path(clip_rect)
    
    twin_ax.set_ylim(depth_max, depth_min)
    twin_ax.set_xlim(x_range)
    
    for spine in twin_ax.spines.values():
        spine.set_visible(False)
    twin_ax.tick_params(axis='x', which='both', bottom=False, top=False, 
                        labelbottom=False, labeltop=False, length=0)
    twin_ax.set_xticks([])


# ---------------------------------------------------------------------------
# 深度道单位：'auto' 自动识别，'m' 米（主刻度10/次刻度1），'ft' 英尺（主刻度100/次刻度10）
# 可调用 set_depth_unit('m'/'ft') 显式覆盖；logInt 会通过 results['depth_unit'] 传入。
# ---------------------------------------------------------------------------
DEPTH_UNIT = 'auto'


def set_depth_unit(unit):
    """显式设置深度道单位：'m' 或 'ft'；传 'auto' 恢复自动识别。"""
    global DEPTH_UNIT
    DEPTH_UNIT = str(unit).strip().lower()


def _detect_depth_unit(depth_min, depth_max):
    """单位回退：仅在调用方未传入单位时使用，默认按米处理。

    正常路径：单位来自 LAS 文件 ~C 区深度曲线（如 DEPT.FEET）的 unit 字段，
    由 logInt 加载 LAS 后通过 set_depth_unit('ft'/'m') 传入；
    不再按深度数值猜测（超深米井 >4500 m 曾被误判为英尺，该逻辑已废弃）。
    """
    return 'm'


def _setup_depth_track(ax, depth, depth_min, depth_max, curve_height_ratio, header_bottom_y, header_top_y):
    """设置深度道（【2026-10-15】横线三档100/10/1，公制每10m标深度、英制每20ft标深度）"""
    unit = DEPTH_UNIT
    if unit == 'auto':
        unit = _detect_depth_unit(depth_min, depth_max)
    if unit == 'ft':
        unit_label = 'Depth (ft)'
    else:
        unit_label = 'Depth (m)'
    # 【2026-10-15 用户定案】深度刻度：横线三档公制100/10/1、英制100/10/2，
    # 公制每10m标深度、英制每20ft标深度
    major_step, minor_step, _fine_step, label_step = _tpl_depth_steps(unit)
    ax.set_xlim(0, 1)
    ax.set_ylim(depth_max, depth_min)
    ax.tick_params(axis='x', which='both', bottom=False, top=False, labelbottom=False)

    # 完全隐藏y轴相关内容
    ax.tick_params(axis='y', which='both', left=False, right=False, labelleft=False, labelright=False)
    ax.set_yticks([])
    ax.yaxis.set_visible(False)

    # 隐藏所有spine（使用自定义边框）
    for spine in ax.spines.values():
        spine.set_visible(False)

    fig = ax.figure
    # 获取当前axes在figure中的位置
    pos = ax.get_position()
    ax_left = pos.x0
    ax_right = pos.x1
    ax_center = (ax_left + ax_right) / 2

    # 使用figimage在figure最顶层绘制边框（确保可见）
    _draw_border(fig, ax_left, ax_right, header_top_y, header_bottom_y)

    # 图头区只显示"深度"标签和比例尺（使用figure坐标）
    # 【2026-10-16 用户要求】Depth 与单位分两行显示——"Depth (m)" 单行时
    # 括号与道外框线重叠
    ax.text(ax_center, header_bottom_y + (header_top_y - header_bottom_y) * 0.72,
            'Depth', ha='center', va='center', fontsize=11, fontfamily='Microsoft YaHei',
            transform=fig.transFigure)
    ax.text(ax_center, header_bottom_y + (header_top_y - header_bottom_y) * 0.50,
            f'({unit})', ha='center', va='center', fontsize=9, fontfamily='Microsoft YaHei',
            transform=fig.transFigure)
    # 比例尺在单位行下方（【2026-10-13】模板化：ft 默认 1:240、m 默认 1:200，
    # 图版 figure.curve_scale 可配 1:480 / 1:500 等）
    _scale_den_txt = _tpl_curve_scale_den(unit)
    ax.text(ax_center, header_bottom_y + (header_top_y - header_bottom_y) * 0.26,
            f'1:{_scale_den_txt}', ha='center', va='center', fontsize=10, fontfamily='Microsoft YaHei',
            transform=fig.transFigure)

    # 深度数字标签（用户2026-10-15定案：公制每10m、英制每20ft标注一个深度）
    base = (int(depth_min) // label_step) * label_step
    major_ticks = np.arange(base, depth_max + label_step, label_step)
    major_ticks = major_ticks[(major_ticks >= depth_min) & (major_ticks <= depth_max)]
    label_x_center = ax_center

    for depth_val in major_ticks:
        norm_y = (depth_max - depth_val) / (depth_max - depth_min)
        fig_y = norm_y * header_bottom_y
        if fig_y < header_bottom_y - 0.01:
            ax.text(label_x_center, fig_y, f'{depth_val:.0f}', ha='center', va='center',
                    fontsize=11, fontfamily='Microsoft YaHei', transform=fig.transFigure, zorder=501)

    # 次刻度：短横线（每10m/每10ft），不标数字
    sub_base = (int(depth_min) // minor_step) * minor_step
    minor_ticks = np.arange(sub_base, depth_max + minor_step, minor_step)
    minor_ticks = minor_ticks[(minor_ticks >= depth_min) & (minor_ticks <= depth_max)]
    for depth_val in minor_ticks:
        norm_y = (depth_max - depth_val) / (depth_max - depth_min)
        fig_y = norm_y * header_bottom_y
        if fig_y >= header_bottom_y - 0.005:
            continue
        ax.plot([ax_left, ax_left + (ax_right - ax_left) * 0.18], [fig_y, fig_y],
                color='black', lw=0.5, transform=fig.transFigure, zorder=500, clip_on=False)


def _draw_track_name(fig, ax_left, ax_right, header_top_y, header_bottom_y, track_name, display_name):
    """在图头区绘制道名（用于无有效曲线时的占位显示）"""
    header_mid_y = (header_top_y + header_bottom_y) / 2
    header_mid_x = (ax_left + ax_right) / 2
    fig.text(header_mid_x, header_mid_y, display_name, ha='center', va='center',
             fontsize=7, fontfamily='Microsoft YaHei', transform=fig.transFigure,
             color='gray', style='italic')


def _setup_lithology_track(ax, data, depth, depth_min, depth_max, curve_height_ratio, header_bottom_y, header_top_y, has_enough_curves):
    """设置岩性剖面道（有效曲线不足3条的井段留空白）"""
    # 【2026-10-20 过界修复】xlim 必须与符号宽度 SYMBOL_X_EXTENT(0.8) 一致：
    # 旧 xlim(0,0.5) 而符号画 0→0.8，ref/image 分支的显式 set_clip_path
    # 矩形(0→0.8)绕过 axes 裁剪 → 岩性符号越界 60% 道宽压到沉积相道上
    ax.set_xlim(0, SYMBOL_X_EXTENT)
    ax.set_ylim(depth_max, depth_min)
    ax._lith_qc = 'lith'   # 【R52】图面纹理 QC 标记
    # 【2026-10-30 R49 防复发】全图统一瓦片锚：两道所有
    # draw_lithology_pattern 调用传同一锚点，行线跨道对齐；
    # image/vector 类不再按段顶重启相位
    _tile_anchor = float(depth_min)
    ax.tick_params(axis='x', which='both', bottom=False, top=False, labelbottom=False)
    
    # 隐藏所有spine
    for spine in ax.spines.values():
        spine.set_visible(False)
    
    fig = ax.figure
    # 获取当前axes在figure中的位置
    pos = ax.get_position()
    ax_left = pos.x0
    ax_right = pos.x1
    
    # 边框已在主函数中统一绘制，这里不再单独绘制
    
    # 检查是否有足够的有效曲线
    has_valid_curves = False
    if 'VALID_CURVES_COUNT' in data.columns:
        has_valid_curves = data['VALID_CURVES_COUNT'].max() >= 3
    
    # 如果没有足够的有效曲线，只绘制道名，不绘制岩性
    if not has_valid_curves:
        _draw_track_name(fig, ax_left, ax_right, header_top_y, header_bottom_y, 'LITHOLOGY', 'LITHOLOGY')
        return
    
    # 岩性类型列表（从数据中动态提取，只显示井中实际出现的岩性）
    lith_types_raw = []
    if has_enough_curves and 'LITHOLOGY' in data.columns:
        unique_liths = set(data['LITHOLOGY'].dropna().unique())
        # 统一转首字母大写用于显示
        lith_types_raw = sorted([str(l).strip().title() for l in unique_liths if str(l).strip()])
    # 如果数据中没有岩性信息，使用默认列表（仅常见岩性，避免过多图例压缩logo）
    if not lith_types_raw:
        lith_types_raw = ['Sandstone', 'Shale', 'Limestone', 'Dolomite']
    lith_types = lith_types_raw
    # 过滤非岩性类型：Mixed 是混合剖面类型，不是具体岩性，不纳入岩性图例
    # 【2026-10-08 用户要求】套管段不绘制不用符号 → 图例也不含套管
    lith_types = [lt for lt in lith_types if lt.lower() not in ('mixed', 'casing')]
    if not lith_types:
        lith_types = ['Sandstone', 'Shale', 'Limestone', 'Dolomite']
    
    # ========== 曲线区：使用符号图片填充岩性 ==========
    if has_enough_curves and 'LITHOLOGY' in data.columns:
        # 岩性值到符号的映射（统一转小写）
        lithology_symbol_map = {k.lower(): k for k in lith_types}
        
        # 分组：连续相同岩性的深度段
        # 【2026-10-30 R49 防复发】游程分段收敛到唯一分段源
        # _contiguous_lith_runs（与 PROFILE 道特殊岩性整带共用），
        # 消除两道各自手写 while 游程的分叉隐患
        n = len(data)
        _valid = ((data['VALID_CURVES_COUNT'] >= 3).tolist()
                  if 'VALID_CURVES_COUNT' in data.columns else None)
        raw_segments = []  # [(start_md, end_md, lith_key), ...]
        for _a, _b, _li in _contiguous_lith_runs(
                [str(v).lower() for v in data['LITHOLOGY']], _valid):
            raw_segments.append((float(data.iloc[_a]['MD']),
                                 float(data.iloc[min(_b + 1, n - 1)]['MD']),
                                 _li))
        
        # 第二步：合并薄层到相邻大层
        merged_segments = _merge_thin_layers(raw_segments)
        
        # 第三步：绘制合并后的段
        for seg_start_md, seg_end_md, lith_key in merged_segments:
            _draw_lithology_tiles(ax, lith_key, seg_start_md, seg_end_md,
                                  tile_origin=_tile_anchor)


def _setup_facies_track(ax, data, depth, depth_min, depth_max, curve_height_ratio, header_bottom_y, header_top_y, has_enough_curves):
    """设置沉积相道（完整外框，有效曲线不足3条的井段留空白）"""
    ax.set_xlim(0, 1)
    ax.set_ylim(depth_max, depth_min)
    ax.tick_params(axis='x', which='both', bottom=False, top=False, labelbottom=False)
    
    # 隐藏所有spine（使用自定义边框）
    for spine in ax.spines.values():
        spine.set_visible(False)
    
    fig = ax.figure
    # 获取当前axes在figure中的位置
    pos = ax.get_position()
    ax_left = pos.x0
    ax_right = pos.x1
    
    # 边框已在主函数中统一绘制，这里不再单独绘制
    
    # 检查是否有足够的有效曲线
    has_valid_curves = False
    if 'VALID_CURVES_COUNT' in data.columns:
        has_valid_curves = data['VALID_CURVES_COUNT'].max() >= 3
    
    # 如果没有足够的有效曲线，只绘制道名，不绘制沉积相
    if not has_valid_curves:
        _draw_track_name(fig, ax_left, ax_right, header_top_y, header_bottom_y, 'FACIES', 'FACIES')
        return
    
    facies_colors = {
        'Channel': 'firebrick',
        'Floodplain': 'sandybrown',
        'Delta Front': 'wheat',
        'Prodelta': 'darkolivegreen'
    }
    
    if has_enough_curves and 'FACIES' in data.columns:
        facies_color_map = {
            'underwater_distributary_channel': 'darkred',
            'mouth_bar': 'orange',
            'distal_bar': 'gold',
            'sheet_sand': 'lightyellow',
            'interdistributary_bay': 'lightblue',
            'distributary_channel': 'red',
            'natural_levee': 'coral',
            'crevasse_splay': 'tomato',
            'flood_plain': 'limegreen',
            'swamp': 'forestgreen',
            'prodelta_mud': 'olive',
            'deep_lake_mud': 'slategray',
            'shallow_lake_mud': 'lightgray',
            'channel': 'firebrick',
            'sandy_deposit': 'wheat',
            'transition': 'khaki',
            'muddy_deposit': 'darkolivegreen',
            'unknown': 'white'
        }
        
        # 暂时移除clip_rect，检查是否是裁剪导致曲线不完整
        # clip_rect = plt.Rectangle((0, 0), 1, curve_height_ratio, transform=ax.transAxes,
        #                           clip_on=False, fill=False, edgecolor='none')
        # ax.add_patch(clip_rect)
        
        # 第一步：逐段分组收集所有沉积相段
        n = len(data)
        i = 0
        raw_segments = []
        while i < n - 1:
            valid_count = data.iloc[i].get('VALID_CURVES_COUNT', 0)
            if valid_count < 3:
                i += 1
                continue
            
            facies = data.iloc[i]['FACIES']
            
            # 跳过空字符串的沉积相（有效曲线不足3条时不解释）
            if not facies or str(facies) == 'nan' or str(facies) == 'none':
                i += 1
                continue
                
            seg_start_md = data.iloc[i]['MD']
            
            j = i + 1
            while j < n:
                vc = data.iloc[j].get('VALID_CURVES_COUNT', 0)
                if vc < 3:
                    break
                if data.iloc[j]['FACIES'] != facies:
                    break
                j += 1
            
            seg_end_md = data.iloc[min(j, n - 1)]['MD']
            raw_segments.append((seg_start_md, seg_end_md, facies))
            i = j
        
        # 第二步：合并薄层到相邻大层
        merged_segments = _merge_thin_layers(raw_segments)
        
        # 第三步：绘制合并后的段
        for seg_start_md, seg_end_md, facies in merged_segments:
            color = facies_color_map.get(facies, '#D3D3D3')
            ax.fill_betweenx([seg_start_md, seg_end_md], 0, 0.5, color=color, alpha=0.8)


# 矿物组分 → symbol图片 映射
# Quartz使用Sandstone.png与岩性道保持一致
MINERAL_TO_SYMBOL = {
    'Quartz':    'Sandstone.png',
    'Calcite':   'Limestone.png',
    'Dolomite':  'Dolomite.png',
    'Anhydrite': 'Anhydrite.png',
    'Halite':    'Salt.png',
    'Clay':      'Shale.png',
    'Porosity':  'Gas.png',
}
# symbol图片缓存
_mineral_symbol_cache = {}

def _load_mineral_symbol(name):
    """加载矿物symbol图片（带缓存）"""
    if name in _mineral_symbol_cache:
        return _mineral_symbol_cache[name]
    
    symbol_file = MINERAL_TO_SYMBOL.get(name)
    if symbol_file:
        img_path = os.path.join(SYMBOL_DIR, symbol_file)
        if os.path.exists(img_path):
            try:
                img = plt.imread(img_path)
                # 转换为RGB（处理RGBA）
                if img.ndim == 3 and img.shape[2] == 4:
                    # RGBA → RGB（白色背景）
                    from PIL import Image as PILImage
                    pil_img = PILImage.fromarray((img * 255).astype(np.uint8))
                    if pil_img.mode == 'RGBA':
                        background = PILImage.new('RGBA', pil_img.size, (255, 255, 255, 255))
                        pil_img = PILImage.alpha_composite(background, pil_img).convert('RGB')
                    img = np.array(pil_img) / 255.0
                _mineral_symbol_cache[name] = img
                return img
            except Exception as e:
                logger.warning(f"加载矿物symbol图片失败 {img_path}: {e}")
    
    _mineral_symbol_cache[name] = None
    return None



def _setup_profile_track(ax, data, depth, depth_min, depth_max, curve_height_ratio, header_bottom_y, header_top_y, has_enough_curves, phi_col=None):
    """矿物比例堆叠 profile 道：储层按 (1-φ) 归一、非储层主矿物填满、孔隙度区留白；
    图头图例小方框（砂岩点/泥岩线/灰岩砖），孔隙度图例空白。

    【2026-10-26 R22】phi_col：孔隙度留白列显式指定——调用方按"第5道曲线
    实际画的列"传入，保证留白边界与第5道曲线逐点一致（此前固定 PHI_DISP，
    quicklook 两列有 581 行 >0.005 差异 ⇒ 用户反馈"孔隙度台阶明显"）。
    【2026-10-26 R22b 用户修正】第5道绿曲线改画 PHI_DISP（非储层归0孔隙度），
    两模式候选链统一 PHI_DISP→PHI→PHIE→POR。
    矿物重调：合格点矿物带按 scale=total/s 归一到 (1-φ)——φ 取 PHI_DISP
    归零口径 ⇒ 非储层段 φ=0、矿物铺满整带，矿物+孔隙度恒=1。"""

    PROFILE_MINERALS = [
        # 【2026-10-08 统一符号】颜色统一引用 LITH_BG_COLORS（_lith_bg_color）——
        # 与岩性道/图例/交汇图完全同一套（此前泥岩#7CC47C/砂岩#FFE066 与统一表
        # #228B22/#FFFF00 不一致）
        # 【2026-10-14 十九轮定案】全图英文一致：图头图例标签改英文
        # （cname 仅第7道图头图例使用，原地改英文安全）
        # 【2026-10-16 用户要求】矿物源优先 VOL_* 元素测井反演列（与岩性识别
        # 同源），解决 V* 矿物列失效段（如蚀变火成岩段 VClay 恒1.0）导致
        # profile 道与岩性道不一致；白云岩符号=错缝斜砖块
        (['VOL_ILLITE', 'VClay', 'VSH'], 'shale',     'Shale',     _lith_bg_color('shale'),     'ref'),
        (['VQuartz', 'VSAND'],           'sandstone', 'Sandstone', _lith_bg_color('sandstone'), 'ref'),
        (['VOL_CALCITE', 'VCalcite'],    'limestone', 'Limestone', _lith_bg_color('limestone'), 'ref'),
        (['VOL_DOLOM', 'VDolomite'],     'dolomite',  'Dolomite',  _lith_bg_color('dolomite'),  'ref'),
        # 【R196 2026-12-25 3-SPS-111D 用户要求"综合图带入元素结果"】玄武岩/
        # 硬石膏入矿物堆叠：元素（ELAN/ECS）交付的 VOL_BASALT/VOL_ANHY 是
        # 6912m 以下火成岩段最权威证据（此前列被误删，剖面道整段画灰岩）
        (['VOL_BASALT', 'VBasalt'],      'basalt',    'Basalt',    _lith_bg_color('basalt'),    'ref'),
        (['VOL_ANHY', 'VAnhydrite'],     'anhydrite', 'Anhydrite', _lith_bg_color('anhydrite'), 'ref'),
    ]

    # 【2026-10-19 机制化】删除 _sym_dots/_sym_dash/_sym_brick/_SYM 死代码：
    # 早期 profile 道图例自带一套 3x3 点阵几何（从未被调用），与统一核心
    # 并存即分叉隐患；图例统一走 draw_lithology_pattern_fig（同一几何核心）。
    ax.set_xlim(0, 1)
    ax.set_ylim(depth_max, depth_min)
    ax._lith_qc = 'profile'   # 【R52】图面纹理 QC 标记
    ax.tick_params(axis='x', which='both', bottom=False, top=False, labelbottom=False)
    ax.tick_params(axis='y', which='both', left=False, right=False,
                   labelleft=False, labelright=False)
    for sp in ax.spines.values():
        sp.set_visible(False)
    fig = ax.figure
    pos = ax.get_position()
    logger.info(f"PROFILE道位置: x0={pos.x0:.4f} x1={pos.x1:.4f} y0={pos.y0:.4f} y1={pos.y1:.4f}")
    # 【2026-10-30 R49 防复发】全图统一瓦片锚（与岩性道同一 _tile_anchor 语义）
    _tile_anchor = float(depth_min)
    _draw_border(fig, pos.x0, pos.x1, header_top_y, header_bottom_y)

    # ---------- 收集数据 ----------
    col_of = [next((c for c in cand if c in data.columns), None)
              for cand, _, _, _, _ in PROFILE_MINERALS]
    if not any(col_of):
        logger.warning("PROFILE道缺少矿物列（VQuartz/VClay等），跳过绘制")
        return
    t = data[(data.MD >= depth_min) & (data.MD <= depth_max)]
    if 'VALID_CURVES_COUNT' in t.columns:
        t = t[t.VALID_CURVES_COUNT >= 3]
    if len(t) < 2:
        return
    md = t['MD'].values.astype(float)
    # 【2026-10-08】孔隙度留白读显示列 PHI_DISP（非储层归0，仅第5/6道显示语义）；
    # 无显示列时回退原始 PHI。任何解释判断逻辑仍读原始 PHI/PHIE/Sw。
    _phi_src = (phi_col if phi_col else
                ('PHI_DISP' if 'PHI_DISP' in t.columns else 'PHI'))
    phi = (pd.to_numeric(t[_phi_src], errors='coerce').values
           if _phi_src in t.columns else np.zeros(len(t)))
    phi = np.clip(np.nan_to_num(phi, nan=0.0), 0.0, 1.0)
    liths = (t['LITHOLOGY'].astype(str).str.lower().str.strip().values
             if 'LITHOLOGY' in t.columns else np.array([''] * len(t)))
    k = len(PROFILE_MINERALS)
    mv = np.zeros((len(t), k))
    for j, cc in enumerate(col_of):
        if cc:
            mv[:, j] = np.clip(np.nan_to_num(
                pd.to_numeric(t[cc], errors='coerce').values), 0, 1)
    # 【2026-10-19 用户要求】4矿物之外的特殊岩性段（玄武岩/硬石膏/煤等），
    # 若其对应矿物候选列失效（如蚀变玄武岩段 VClay≈1 被回填，与真实岩性
    # 矛盾），清零该点全部 mv —— 让下方 s≤1e-9 分支退回 LITHOLOGY 整带
    # 符号（spec_present 路径），profile道与岩性道同一套符号数据。
    _lith2cand = {item[1]: item[0] for item in PROFILE_MINERALS}
    _special = [li for li in dict.fromkeys(str(v) for v in liths)
                if li and li not in _lith2cand and li in LITHOLOGY_TO_SYMBOL
                and li != 'casing']
    if _special:
        # 特殊岩性段：清 0 全部 4 矿物 mv，退回 LITHOLOGY 整带符号路径
        _sp_mask = np.isin(liths, _special)
        mv[_sp_mask, :] = 0.0

    # 【2026-10-20 用户定案 3-SPS-111D】次要矿物剔除：单点占比<10% 的
    # 矿物不绘制（元素反演噪声级分量，如 6905-6906m 泥岩段 5-7% 石英
    # 被画成一条砂质填充带，影响整体美观）。清零后带宽并入"岩性定名
    # 余量带"，不产生空白。主成分（≥10%）不受影响。
    _row_sum = mv.sum(axis=1)
    _minor = (mv > 0) & (_row_sum[:, None] > 0) \
        & (mv / np.maximum(_row_sum, 1e-9)[:, None] < 0.10)
    # 【2026-10-26 R25 用户反馈】泥质(j=0)豁免<10%剔除: R24-2 已按
    # ECS↔伽马关系补全全井连续 VSH, 但 6490m 以下 VSH 多为 0.05-0.08,
    # 仍被本规则清零 ⇒ 泥质带断续(用户复看未解决)。泥质带保留真实
    # 宽度(窄带按既有规则只画底色, 连续无空缺); 其余矿物维持<10%剔除
    # (泥岩段石英噪声带, 2026-10-20 定案不变)。
    _minor[:, 0] = False
    if _minor.any():
        mv[_minor] = 0.0
        logger.info("PROFILE道次要矿物剔除(<10%%): %d 个分量清零", int(_minor.sum()))

    # ---------- 累积边界【2026-10-19 用户规格】----------
    # ①先按岩性定名检查矿物组分与孔隙度：特殊岩性→孔隙度归0、整带按定名填
    #   （spec_present 路径）；Σmv≤0（矿物列失效）或定名主矿物占比<15%
    #   （组分与定名不符）→ 整带按岩性定名填充。
    # ②合格点：矿物带按**真实比例**累积（不放大），余量（1-Σmv-φ）为
    #   "岩性定名余量带"，孔隙度区留白（φ=PHI_DISP，与第5道同源）→
    #   组分+孔隙度恒=1，各成分之间无空白。
    # bounds 布局：[0,b1)=泥岩 [b1,b2)=砂岩 [b2,b3)=灰岩 [b3,b4)=白云岩
    #              [b4,b5)=余量(岩性定名填充) [b5,1)=孔隙度(留白)
    bounds = np.zeros((len(t), k + 2))
    lith2j = {item[1]: j for j, item in enumerate(PROFILE_MINERALS)}
    # 【2026-10-08 一致性→2026-10-20 用户定案】孔隙度留白与第5道**完全同源**：
    # 直接用 PHI_DISP（第5道绿色曲线同一列、同一归零口径），不再按
    # INTERPRETATION 二次过滤——否则第5道有孔隙度的地方 profile 道没有
    # （NonReservoir 储层岩性按归零口径保留真实 PHI，两端必须一致）。
    bounds = np.zeros((len(t), k + 2))
    lith2j = {item[1]: j for j, item in enumerate(PROFILE_MINERALS)}
    # 岩性定名 → 期望主矿物带序号（检查组分是否符合定名）
    _expected_j = {'shale': 0, 'mudstone': 0, '泥岩': 0, '页岩': 0,
                   'sandstone': 1, '砂岩': 1,
                   'limestone': 2, 'carbonate': 2, '灰岩': 2, '碳酸盐岩': 2,
                   'dolomite': 3, '白云岩': 3}
    for i in range(len(t)):
        named = liths[i]
        p = float(phi[i])
        p = min(max(p, 0.0), 1.0)
        s = float(mv[i].sum())
        ej = _expected_j.get(named)
        # 组分检查：矿物失效 / 定名主矿物占比<15% → 与定名不符
        bad = (named in _special or s <= 1e-9
               or (ej is not None and mv[i, ej] < 0.15 * s))
        if bad:
            # 【R148】6317-6318 / 6383-6384m 白纹根因：岩性定名是灰岩，但
            # 该点 VOL_CALCITE < 15%Σmv、VOL_DOLOM 反而 0.5-0.65。旧逻辑
            # 把 4 条矿物带全部清零，整点只剩"余量带"→ 只铺底色、没有
            # 砖纹，形成一条横贯全道的浅色/白纹。这里区分两种情况：
            #   ①矿物列仍有有效总和 s>0：按真实矿物比例归一绘制（谁主谁画，
            #     白云岩主就画白云岩），不再清空成整条底色；
            #   ②s<=0（矿物列全失效或特殊岩性）：才退回 LITHOLOGY 整带。
            if s > 1e-9:
                total = 1.0 - p
                scale = total / s
                acc = 0.0
                for j in range(k):
                    acc += mv[i, j] * scale
                    bounds[i, j + 1] = acc
                bounds[i, k + 1] = total
            else:
                bounds[i, 1:k + 1] = 0.0
                bounds[i, k + 1] = 1.0 - p
            continue
        total = 1.0 - p
        # 【2026-10-22 用户反馈修复】"灰岩和白云岩含量之后、孔隙度之前又出现
        # 灰岩符号"——根因：Σmv(清零次要矿物后) < (1-φ)，多出的宽度被"岩性
        # 定名余量带"占用，而余量带位置固定在**白云岩带之后** ⇒ 灰岩定名段
        # 出现"灰岩…白云岩…灰岩"夹心；余量带又窄（0.012~0.13）⇒ 时而只有
        # 底色、时而只有半截符号。
        # 修复：把保留矿物**重新归一到 (1-φ)**（被剔除次要矿物的体积按比例
        # 并入主矿物）⇒ 余量带宽度恒为 0、夹心消失、无空白；"整带按定名
        # 填充"仅保留给组分与定名确实不符的坏点（该情形余量带=整带，
        # 用户已认可"单独只有灰岩"的表现）。
        scale = total / s if s > 1e-9 else 1.0
        acc = 0.0
        for j in range(k):
            acc += mv[i, j] * scale
            bounds[i, j + 1] = acc
        bounds[i, k + 1] = total         # 余量带右界；其右为孔隙度留白
    for j in range(1, k + 2):
        bounds[:, j] = np.maximum(bounds[:, j], bounds[:, j - 1])

    # 【R147】连续底色：矿物带按 bounds 分段绘制时，段与段、矿物/余量带之间
    # 的夹缝会露出白底（6317-6318、6383-6384m 实见 1 个采样间隔白纹）。
    # 先在 [0, 固体总量] 铺一条按岩性连续延伸的底色（zorder=7，低于矿物带），
    # 孔隙度区仍留白；任何分段缝隙都显示岩石底色而不是白纸。
    _base_r = np.minimum(bounds[:, k + 1], 1.0)
    _n = len(md)
    _nodraw = np.array([v == 'casing' for v in liths])
    i0 = 0
    while i0 < _n:
        li = str(liths[i0])
        if _nodraw[i0] or li in _special:
            i0 += 1
            continue
        i1 = i0
        while (i1 + 1 < _n and not _nodraw[i1 + 1]
               and str(liths[i1 + 1]) == li):
            i1 += 1
        _end = (float(md[i1 + 1]) if i1 + 1 < _n
                else float(md[i1]) + (float(md[i1] - md[i1 - 1])
                                      if i1 > i0 else 0.1))
        _md_seg = np.r_[md[i0:i1 + 1], _end]
        _xr_seg = np.r_[_base_r[i0:i1 + 1], _base_r[i1]]
        try:
            ax.fill_betweenx(_md_seg, 0.0, _xr_seg,
                             color=_lith_bg_color(li), alpha=1.0, lw=0,
                             zorder=7)
        except Exception as _bfe:
            logger.warning('PROFILE 连续底色失败(跳过): %s', _bfe)
        i0 = i1 + 1

    # ---------- 逐矿物带 + 统一符号（与岩性道同一函数、同一物理间距） ----------
    # 【2026-10-08 用户要求】套管段不绘制（留白）：填充 where 跳过套管点，
    # 符号点同步跳过，整段空白
    _nodraw = np.array([v == 'casing' for v in liths])
    for j, (cand, lname, cname, color, kind) in enumerate(PROFILE_MINERALS):
        xl = bounds[:, j]
        xr = bounds[:, j + 1]
        if (xr - xl).max() <= 1e-4:
            continue
        ax.fill_betweenx(md, xl, xr, color=color, alpha=1.0, lw=0, zorder=8,
                         where=(~_nodraw))
        # 【2026-10-15 用户要求】岩性符号统一图片填充：逐行带调用统一入口
        # draw_lithology_pattern(fill_bg=False)——image类铺PNG瓦片（瓦片网格
        # 锚定全局 md.min()，相位接续不重复顶条），无图片岩性走点线，
        # 与岩性道同一函数同一符号
        scale = _axes_data_per_px(ax)
        if scale is not None:
            pitch = _lith_pitch_px(kind)   # 与图例/全程序同一来源（机制化）
            # 【2026-10-22】原生 motif 单元模式（砂/泥）：窄带判定按**单元
            # 像素宽**（瓦片实际宽）⇒ 单元模式下的窄带门槛与实体一致。
            _ref_f = _SYMBOL_REF_IMAGE.get(lname)
            if _ref_f and str(_ref_f) in _SYMBOL_REF_UNIT:
                pitch = _lith_ref_tile_size(_ref_f)[0]
            dy = max(pitch * abs(scale[1]), 1e-6)
        else:
            dy = max((md.max() - md.min()) / 200.0, 1e-6)
        if kind in ('brick', 'slant_brick', 'ref'):
            # 【2026-10-19 用户要求】灰岩/白云岩段：按连续段**整段**调用统一
            # 入口——竖缝纵贯行界与上下横线相连、斜线端点顶到横缝；横缝位于
            # 全局网格线上（tile_origin 锚定），段间接续无缝。逐行带调用会把
            # 竖缝截在半行内、斜线漂浮，profile道图案断裂。
            # 【2026-10-20】ref（参考图墨迹）同走整段：瓦片网格全局锚定，
            # 整段一次 imshow 优于逐行带多次 imshow（相位连续且更快）
            # 【2026-10-30 R50 用户定案：绘制总体规划，解耦逐点切分】旧逻辑
            # 按 bounds 漂移>0.02 切 0.3-0.7m 子段逐块 imshow——每块独立
            # 光栅化的亚像素映射相位逐块重置，跨块点间距忽大忽小（111D
            # 6493/6534/6629/6725 密集成黑、6598/6602/6779 间隔变大实测）。
            # 改为：仅按套管/窄带游程分段，每游程**整段一次**调用；可见性
            # clip 到逐点 bounds 线性多边形（锯齿边界保留、符号绝不越入
            # 孔隙度留白），瓦片相位由全局网格保证，纵横间距一致不加密。
            # 带宽不足 0.6×pitch 的窄带仍只画底色不画符号（防蒙皮伪迹）。
            _trk_px = _axes_px_width(ax)
            n_pts = len(md)
            i0 = 0
            while i0 < n_pts:
                if _nodraw[i0] or xr[i0] - xl[i0] < 0.012:
                    i0 += 1
                    continue
                i1 = i0
                while (i1 + 1 < n_pts and not _nodraw[i1 + 1]
                       and xr[i1 + 1] - xl[i1 + 1] >= 0.012):
                    i1 += 1
                # 【2026-10-30 R56 用户反馈】纹理资格**逐点化**：R54 按
                # "游程深度延伸"判断，但楔形渐变区（白云岩子带宽度在 0.8×dy
                # 上下渐变，111D 6631-6632 实测"有底色只有部分纹理"）同游程
                # 内薄处仍走纹理路径，clip 出半残瓦片行。改为：逐点宽度
                # ≥0.6×pitch 的**连续子段**且子段深度延伸≥0.8×dy 才画纹理
                # （整段一次调用+clip 多边形）；宽度/深度不足处只剩底色
                # （底色已在上方画好，无空白）——纹理要么完整要么纯底色，
                # 不再出现半截纹理。
                if _trk_px is None:
                    seg_z1 = float(md[i1]) + (float(md[i1] - md[i1 - 1])
                                              if i1 > i0 else dy / 2.0)
                    draw_lithology_pattern(
                        ax, lname, float(md[i0]), seg_z1,
                        x0=float(np.min(xl[i0:i1 + 1])),
                        x1=float(np.max(xr[i0:i1 + 1])), fill_bg=False,
                        zorder=10, tile_origin=_tile_anchor,
                        clip_patch=_lith_clip_path(
                            md[i0:i1 + 1], xl[i0:i1 + 1], xr[i0:i1 + 1], ax))
                else:
                    _wq = (((xr[i0:i1 + 1] - xl[i0:i1 + 1]) * _trk_px)
                           >= (2.0 if kind == 'ref' else 0.6 * pitch))
                    _m = i1 - i0 + 1
                    j0 = 0
                    while j0 < _m:
                        if not _wq[j0]:
                            j0 += 1
                            continue
                        j1 = j0
                        while j1 + 1 < _m and _wq[j1 + 1]:
                            j1 += 1
                        _ja, _jb = i0 + j0, i0 + j1
                        if _jb + 1 <= i1:
                            seg_z1 = float(md[_jb + 1])
                        elif _jb > _ja:
                            seg_z1 = float(md[_jb]) + float(md[_jb]
                                                             - md[_jb - 1])
                        else:
                            seg_z1 = float(md[_jb]) + dy / 2.0
                        _draw_pattern_seg(
                            ax, lname, kind, float(md[_ja]), seg_z1,
                            float(md[_jb]),
                            float(np.min(xl[_ja:_jb + 1])),
                            float(np.max(xr[_ja:_jb + 1])), dy,
                            _tile_anchor,
                            _lith_clip_path(md[_ja:_jb + 1],
                                            xl[_ja:_jb + 1],
                                            xr[_ja:_jb + 1], ax))
                        j0 = j1 + 1
                i0 = i1 + 1
            continue
        for dd in np.arange(md.min() + dy / 2.0, md.max(), dy):
            if _nodraw[int(np.argmin(np.abs(md - dd)))]:
                continue
            xll = float(np.interp(dd, md, xl))
            xrr = float(np.interp(dd, md, xr))
            if xrr - xll < 0.012:
                continue
            draw_lithology_pattern(ax, lname, dd - dy / 2.0, dd + dy / 2.0,
                                   x0=xll, x1=xrr, fill_bg=False, zorder=10,
                                   tile_origin=_tile_anchor)

    # ---------- 余量带【2026-10-19 用户规格】：矿物之外剩余按岩性定名填充 ----------
    # bounds[:,k]→bounds[:,k+1]；孔隙度区（bounds[:,k+1]→1）留白不填。
    # 特殊岩性段由 spec_present 整带绘制，此处跳过；套管段不绘制。
    xLr = bounds[:, k]
    xRr = bounds[:, k + 1]
    if (xRr - xLr).max() > 1e-4:
        scale = _axes_data_per_px(ax)
        _trk_px_r = _axes_px_width(ax)
        # 【2026-10-30 R48】dy_r 兜底初始化：全部点被跳过（套管/特殊岩性/
        # 余量带<0.012）时下方逐行带循环不再 UnboundLocalError 崩溃
        # （111D 纯灰岩+盐膏窗口复现实测，正式井靠特殊段侥幸避开）
        dy_r = max((md.max() - md.min()) / 200.0, 1e-6)
        # 背景：按岩性定名连续段填充（同段同色；brick/slant 段整段画符号）
        n_pts = len(md)
        i0 = 0
        while i0 < n_pts:
            li = str(liths[i0])
            if _nodraw[i0] or li in _special or xRr[i0] - xLr[i0] < 0.012:
                i0 += 1
                continue
            # 行带采样距按本段岩性 kind 取（与矿物带/_lith_pitch_px 同源，机制化）
            if scale is not None:
                dy_r = max(_lith_pitch_px(_lith_pattern_kind(li)) * abs(scale[1]), 1e-6)
            else:
                dy_r = max((md.max() - md.min()) / 200.0, 1e-6)
            i1 = i0
            while (i1 + 1 < n_pts and not _nodraw[i1 + 1]
                   and str(liths[i1 + 1]) == li
                   and xRr[i1 + 1] - xLr[i1 + 1] >= 0.012):
                i1 += 1
            ax.fill_betweenx(md[i0:i1 + 1], xLr[i0:i1 + 1], xRr[i0:i1 + 1],
                             color=_lith_bg_color(li), alpha=1.0, lw=0,
                             zorder=8)
            kind_r = _lith_pattern_kind(li)
            # 【2026-10-30 R56】同矿物带：纹理资格逐点化（连续宽度合格子段
            # 且子段深度延伸≥0.8×dy_r 才画纹理，其余只剩底色——防楔形过渡
            # 区半残纹理）
            if (kind_r in ('brick', 'slant_brick', 'ref')
                    and _trk_px_r is not None):
                _wq_r = (((xRr[i0:i1 + 1] - xLr[i0:i1 + 1]) * _trk_px_r)
                         >= (2.0 if kind_r == 'ref'
                             else 0.6 * _lith_pitch_px(kind_r)))
                _m = i1 - i0 + 1
                j0 = 0
                while j0 < _m:
                    if not _wq_r[j0]:
                        j0 += 1
                        continue
                    j1 = j0
                    while j1 + 1 < _m and _wq_r[j1 + 1]:
                        j1 += 1
                    _ja, _jb = i0 + j0, i0 + j1
                    if _jb + 1 <= i1:
                        seg_z1 = float(md[_jb + 1])
                    elif _jb > _ja:
                        seg_z1 = float(md[_jb]) + float(md[_jb] - md[_jb - 1])
                    else:
                        seg_z1 = float(md[_jb]) + dy_r / 2.0
                    _draw_pattern_seg(
                        ax, li, kind_r, float(md[_ja]), seg_z1,
                        float(md[_jb]),
                        float(np.min(xLr[_ja:_jb + 1])),
                        float(np.max(xRr[_ja:_jb + 1])), dy_r,
                        _tile_anchor,
                        _lith_clip_path(md[_ja:_jb + 1],
                                        xLr[_ja:_jb + 1],
                                        xRr[_ja:_jb + 1], ax))
                    j0 = j1 + 1
            elif kind_r in ('brick', 'slant_brick', 'ref'):
                # 无法换算像素宽（_trk_px_r 为 None）：退回整段绘制旧口径
                seg_z1 = float(md[i1]) + (float(md[i1] - md[i1 - 1])
                                          if i1 > i0 else dy_r / 2.0)
                _draw_pattern_seg(
                    ax, li, kind_r, float(md[i0]), seg_z1,
                    float(md[i1]),
                    float(np.min(xLr[i0:i1 + 1])),
                    float(np.max(xRr[i0:i1 + 1])), dy_r,
                    _tile_anchor,
                    _lith_clip_path(md[i0:i1 + 1], xLr[i0:i1 + 1],
                                    xRr[i0:i1 + 1], ax))
            i0 = i1 + 1
        # 符号：逐行带（点/横线/人字/倒L/图片类），边缘按深度插值
        for dd in np.arange(md.min() + dy_r / 2.0, md.max(), dy_r):
            ii = int(np.argmin(np.abs(md - dd)))
            if _nodraw[ii] or str(liths[ii]) in _special:
                continue
            if _lith_pattern_kind(str(liths[ii])) in ('brick', 'slant_brick', 'ref'):
                continue   # 已按连续段整段绘制
            xll = float(np.interp(dd, md, xLr))
            xrr = float(np.interp(dd, md, xRr))
            if xrr - xll < 0.012:
                continue
            draw_lithology_pattern(ax, str(liths[ii]), dd - dy_r / 2.0,
                                   dd + dy_r / 2.0, x0=xll, x1=xrr,
                                   fill_bg=False, zorder=10,
                                   tile_origin=_tile_anchor)

    # ---------- 特殊岩性非储层点：整带统一符号（与岩性道同一套数据/符号） ----------
    # 【2026-10-08】煤/碳质泥岩等不在4矿物表内的岩性，此前走 argmax(mv)
    # 兜底被填成砂岩/泥岩，与岩性道不一致。这里按 LITHOLOGY 列整带填统一
    # 背景色+符号，与岩性道完全同一套。
    # 【2026-10-08 用户要求】套管段不绘制不用符号 → spec_present 排除 casing
    spec_present = [li for li in dict.fromkeys(str(v) for v in liths)
                    if li and li not in lith2j
                    and li in LITHOLOGY_TO_SYMBOL and li != 'casing']
    if spec_present:
        # 【2026-10-09 符号一致】逐连续段整带直接调用统一入口
        # draw_lithology_pattern——与岩性道完全同一函数：点线类
        # (dots/dash/brick/coal)走像素等间距点阵，image类(碳质泥岩等)
        # 走PNG标准瓦片。此前 _lith_pattern_points 对image类返回空点、
        # k2 != 'image' 守卫整类跳过，profile道只剩灰底无符号，与岩性道
        # 的PNG符号不一致。套管段不在 spec_present，整段自然留白。
        n_pts = len(md)
        # 【2026-10-30 R49 防复发】特殊岩性整带分段收敛到唯一分段源
        # _contiguous_lith_runs（与岩性道共用同一游程逻辑）
        for _a, _b, li in _contiguous_lith_runs([str(v) for v in liths]):
            if li not in spec_present:
                continue
            # 段末取下一点MD（与岩性道 seg_end_md 同口径），单点段也有厚度
            # 【2026-10-20】段内若 PHI_DISP>0（与第5道同源），整带右端收缩
            # 出孔隙度留白（特殊岩性现口径 PHI_DISP=0，此为守卫）
            _p_seg = float(np.max(phi[_a:_b + 1])) if len(phi) else 0.0
            draw_lithology_pattern(ax, li, float(md[_a]),
                                   float(md[min(_b + 1, n_pts - 1)]),
                                   0.0, 1.0 - min(max(_p_seg, 0.0), 0.9),
                                   fill_bg=True,
                                   bg_color=_lith_bg_color(li), zorder=10,
                                   tile_origin=_tile_anchor)

    ax.plot([0, 0, 1, 1, 0],
            [md.min(), md.max(), md.max(), md.min(), md.min()],
            color='k', lw=0.5, zorder=12)

    # ---------- 图头图例：横向填满道宽、纵向叠置无间隙、文字居中 ----------
    # 【2026-10-08 用户要求】每个图例横向完全填充道宽，纵向上不留空白每个
    # 图例叠置，孔隙度图例空白，文字在图例中央居中
    hh = header_top_y - header_bottom_y
    vis = [j for j in range(k)
           if (bounds[:, j + 1] - bounds[:, j]).max() >= 0.05]
    # (标签, 颜色, 符号kind, 岩性名) —— 岩性名显式携带，避免循环变量残留
    items = [(PROFILE_MINERALS[j][2], PROFILE_MINERALS[j][3],
              PROFILE_MINERALS[j][4], PROFILE_MINERALS[j][1]) for j in vis]
    # 特殊岩性（煤/碳质泥岩等）出现在剖面中时追加图例（套管不绘制故无图例）
    # 【2026-10-14 十九轮定案】标签改英文（全图英文一致），与 fallback_colors 术语一致
    _SPEC_EN = {'coal': 'Coal', 'carbonaceous_shale': 'Carbonaceous Shale',
                'pyrite': 'Pyrite',
                'conglomerate': 'Conglomerate', 'volcanic': 'Volcanic',
                'basalt': 'Basalt', 'anhydrite': 'Anhydrite',
                'gypsum': 'Gypsum', 'halite': 'Halite'}
    for li in spec_present:
        items.append((_SPEC_EN.get(li, li), _lith_bg_color(li),
                      _lith_pattern_kind(li), li))
    items.append(('Porosity', 'white', 'blank', 'blank'))
    n = len(items)
    ih = hh / n          # 每项占满总高均分，纵向叠置无间隙
    tw = pos.x1 - pos.x0
    bx = pos.x0          # 横向完全填充道宽
    bw = tw
    for i, (label, color, kind, lith_name) in enumerate(items):
        by = header_top_y - (i + 1) * ih
        rect = plt.Rectangle((bx, by), bw, ih, transform=fig.transFigure,
                             facecolor=color, edgecolor='k', lw=0.6, zorder=6000)
        fig.add_artist(rect)
        # 【2026-10-19 机制化】图头图例全纹理填充：间距/样式一律由图例函数
        # 按 kind 从 SYMBOL_SPECS 取（与实体同一来源）——禁止调用点传参分叉
        draw_lithology_pattern_fig(fig, lith_name, bx, by, bw, ih,
                                   bg_color=color, zorder=6002)
        # 文字在图例中央居中
        # 【2026-10-14 用户定案】第7道图头所有图例文字：白底黑字方框
        # （此前仅泥岩，现扩展到该道全部图例项）
        _tb = dict(boxstyle='square,pad=0.25', facecolor='white',
                   edgecolor='black', lw=0.5)
        fig.text(bx + bw / 2.0, by + ih / 2.0, label, fontsize=8, ha='center',
                 va='center', fontfamily='Microsoft YaHei', color='black',
                 bbox=_tb, transform=fig.transFigure, zorder=6003)

def _paint_fluid_segment(ax, seg_start_md, seg_end_md, interpretation, colors, clip_rect=None):
    """【2026-10-13 用户要求】解释结论按 fluid_conclusions 图例思路绘制**整段**，
    【2026-10-13 二次定案】图例只占道宽左半 50%（x: 0~0.5），右半留给层编号。

    图例样式规则（与 symbol/fluid_conclusions 图标一致；坐标按 0~1 归一后
    经 _X() 映射到道内左半 0~0.5）：
      - 纯色结论（OIL/GAS/WATER/DRY/TIGHT/PROBABLE_*/POSSIBLE_*）→ 整段铺满该色
      - GAS_WATER / OIL_WATER / GAS_OIL → 斜对角（向右上→左下）分 2 半：
        左上半 = 前组分色，右下半 = 后组分色（如气水同层：左上半红=气、右下半蓝=水）
      - POOR_GAS / POOR_OIL（差气/差油层）→ 整段边框 + 左 1/3 组分色
      - GAS_BEARING_WATER / OIL_BEARING_WATER（含气/含水层）→ 左 20% 组分色 + 右 80% 水色
    """
    seg_h = float(seg_end_md - seg_start_md)
    if seg_h <= 0:
        return
    key = str(interpretation).upper().strip().replace(' ', '_').replace('-', '_')
    _X_R = 0.5  # 【2026-10-13】图例占道宽 50%（左半），右半绘制层编号

    def _X(u):
        # 归一 0~1 → 道内左半 0~_X_R
        return u * _X_R

    def _fill(x0, x1, color, alpha=0.85):
        if color is None:
            return
        p = ax.fill_betweenx([seg_start_md, seg_end_md], _X(x0), _X(x1),
                             color=color, alpha=alpha, zorder=2)
        if clip_rect is not None:
            p.set_clip_path(clip_rect)

    def _c(tag):
        # colors 键形态兼容：大写 / 标题 / 原始
        for k in (tag, tag.title(), tag.lower(), tag.capitalize()):
            if k in colors:
                return colors[k]
        return None

    # 斜对角分区：右上(浅端 x=_X_R) → 左下(深端 x=0)，左上半 vs 右下半
    def _fill_diag(color_upper, color_lower):
        _y = np.array([seg_start_md, seg_end_md], dtype=float)
        _diag_x = _X_R - (_y - seg_start_md) / seg_h * _X_R
        _pu = ax.fill_betweenx(_y, 0.0, _diag_x, color=color_upper, alpha=0.85, zorder=2)
        _pl = ax.fill_betweenx(_y, _diag_x, _X_R, color=color_lower, alpha=0.85, zorder=2)
        if clip_rect is not None:
            _pu.set_clip_path(clip_rect)
            _pl.set_clip_path(clip_rect)

    # 边框：整段矩形框（图例均为矩形框样式；probable/possible 图标无外框，也保留细框便于识别段边界）
    _box = plt.Rectangle((0, seg_start_md), _X_R, seg_h,
                         fill=False, edgecolor='black', lw=0.35, alpha=0.45, zorder=3)
    ax.add_patch(_box)
    if clip_rect is not None:
        _box.set_clip_path(clip_rect)

    if 'OIL_BEARING_WATER' in key or 'WATER_BEARING_OIL' in key:
        _fill(0.0, 0.2, _c('OIL'))
        _fill(0.2, 1.0, _c('WATER'))
    elif 'GAS_BEARING_WATER' in key or 'WATER_BEARING_GAS' in key:
        _fill(0.0, 0.2, _c('GAS'))
        _fill(0.2, 1.0, _c('WATER'))
    elif 'POOR_OIL' in key:
        _fill(0.0, 1.0 / 3.0, _c('OIL'))
    elif 'POOR_GAS' in key:
        _fill(0.0, 1.0 / 3.0, _c('GAS'))
    elif 'GAS_WATER' in key:
        _fill_diag(_c('GAS'), _c('WATER'))
    elif 'OIL_WATER' in key:
        _fill_diag(_c('OIL'), _c('WATER'))
    elif 'GAS_OIL' in key or 'OIL_GAS' in key:
        _fill_diag(_c('GAS'), _c('OIL'))
    else:
        # 纯色结论整段铺满
        _color = colors.get(key)
        if _color is None:
            _color = colors.get(interpretation)
        _fill(0.0, 1.0, _color)


def _well_info_json_path(well_dir, well_name=''):
    """<井名>info.json 路径（井文件夹下, 井名与 info 间无连字符）。"""
    wd = Path(well_dir)
    _name = str(well_name or wd.name or 'well').strip() or 'well'
    return wd / f"{_name}info.json"


def _flatten_well_info_cfg(cfg):
    """分组 json → 展平 dict（跳过 _ 开头说明键；仅保留非空值）。"""
    flat = {}
    if not isinstance(cfg, dict):
        return flat
    for _sec in cfg.values():
        if not isinstance(_sec, dict):
            continue
        for _k, _v in _sec.items():
            if _k.startswith('_') or _v is None:
                continue
            _sv = str(_v).strip()
            if _sv and not _sv.startswith('-999'):
                flat[_k] = _sv
    return flat


def _wellinfo_rec_rows(s):
    """<井名>info.json 钻头/套管字符串 → rows。

    【2026-10-14 用户定案】钻头/套管数据进 json 可人工修改：
    '20in 0-118ft; 13.375in 0-2630.97ft' → [{'size':'20','from':'0','to':'118'}, ...]
    （size/to 渲染端补单位, 与 LAS/录井图提取的 rows 形态一致）
    """
    import re as _re
    rows = []
    for pt in str(s or '').split(';'):
        pt = pt.strip()
        m = _re.match(
            r'^([0-9]+(?:\.[0-9]+)?)\s*(?:in|IN|")?\s+'
            r'([0-9]+(?:\.[0-9]+)?)\s*[-–]\s*'
            r'([0-9]+(?:\.[0-9]+)?)\s*(?:ft|FT|m|M)?$', pt)
        if m:
            rows.append({'size': m.group(1), 'from': m.group(2), 'to': m.group(3)})
    return rows


def _load_well_info_json(results):
    """供可视化读取: 从 results 定位 <井名>info.json 并展平（找不到→{}）。

    定位顺序: results['well_info_json']（logInt 收集时写入）→
    results['well_dir']/<井名>info.json。json 由 logInt 井信息收集模块
    生成/维护（人工可修改, 非空值优先生效）。
    """
    if not isinstance(results, dict):
        return {}
    _cands = []
    _p = results.get('well_info_json')
    if _p:
        _cands.append(Path(_p))
    _wd = results.get('well_dir')
    _wn = str((results.get('las_info') or {}).get('well', {}).get('well_name')
              or results.get('well_name') or '')
    if _wd:
        _cands.append(_well_info_json_path(_wd, _wn))
    for p in _cands:
        try:
            if p.exists():
                return _flatten_well_info_cfg(
                    json.loads(p.read_text(encoding='utf-8')))
        except Exception as e:
            logger.warning("井信息 json 读取失败 %s: %s", p, e)
    return {}


def _setup_interpretation_track(ax, data, depth, depth_min, depth_max, curve_height_ratio, header_bottom_y, header_top_y, has_enough_curves):
    """设置测井解释道（完整外框，有效曲线不足3条的井段留空白）"""
    ax.set_xlim(0, 1)
    ax.set_ylim(depth_max, depth_min)
    ax.tick_params(axis='x', which='both', bottom=False, top=False, labelbottom=False)
    
    # 隐藏所有spine（使用自定义边框）
    for spine in ax.spines.values():
        spine.set_visible(False)
    
    fig = ax.figure
    # 获取当前axes在figure中的位置
    pos = ax.get_position()
    ax_left = pos.x0
    ax_right = pos.x1
    
    # 边框已在主函数中统一绘制，这里不再单独绘制
    
    # 检查是否有足够的有效曲线
    has_valid_curves = False
    if 'VALID_CURVES_COUNT' in data.columns:
        has_valid_curves = data['VALID_CURVES_COUNT'].max() >= 3
    
    # 如果没有足够的有效曲线，只绘制道名，不绘制解释结论
    if not has_valid_curves:
        _draw_track_name(fig, ax_left, ax_right, header_top_y, header_bottom_y, 'INTERPRETATION', 'INTERPRETATION')
        return
    
    interpretation_colors = {
        # 【2026-10-13 统一流体图标色系】与 symbol/fluid_conclusions 图标一致：
        # oil=深绿#006400、gas=正红#ff0000、water=蓝#0066ff、dry/tight=灰#8a8a8a、
        # probable_oil=亮绿#22b14c、possible_oil=青#00c7c7、probable_gas=橙红#ff5500、possible_gas=洋红#ff00ff
        'Oil': '#006400',
        'Gas': '#ff0000',
        'Water': '#0066ff',
        'Dry': '#8a8a8a'
    }

    if has_enough_curves and 'INTERPRETATION' in data.columns:
        interp_color_map = {
            # 【2026-10-13 统一流体图标色系】与 symbol/fluid_conclusions 图标一致
            'OIL': '#006400',
            'GAS': '#ff0000',
            'WATER': '#0066ff',
            'DRY': '#8a8a8a',
            'TIGHT': '#8a8a8a',
            'OIL_POSSIBLE': '#00c7c7',
            'GAS_POSSIBLE': '#ff00ff',
            'OIL_PROBABLE': '#22b14c',
            'GAS_PROBABLE': '#ff5500',
            # 【R166】跨结论合并层
            'OIL_WATER': '#2aa198',
            'OIL_GAS': '#b5732a',
            'GAS_WATER': '#8e6fb0',
            'Undefined': 'gray',
            'Oil': '#006400',
            'Gas': '#ff0000',
            'Water': '#0066ff',
            'Dry': '#8a8a8a',
            '可疑层': 'palegreen'
        }
        
        # clip_rect：限制绘制范围在解释层道内。
        # 【2026-10-09 修复】原实现高度误用 curve_height_ratio（figure坐标比例，
        # 约0.9）作为 Axes 坐标高度，导致 Axes 顶部（井顶浅部约9%深度区间）被裁剪，
        # 编号1、2等井顶最浅的解释层不可见（BET-1 等 ft 井曲线区占比大，症状明显）。
        # Axes 高度单位是1.0，曲线区=整个Axes（header为figure坐标绘制），故高度取1.0。
        clip_rect = plt.Rectangle((0, 0), 1, 1.0, transform=ax.transAxes,
                                  clip_on=False, fill=False, edgecolor='none')
        ax.add_patch(clip_rect)
        
        # 第一步：逐段分组收集所有解释段（排除 Undefined/Non-Reservoir）
        n = len(data)
        i = 0
        raw_segments = []
        while i < n - 1:
            valid_count = data.iloc[i].get('VALID_CURVES_COUNT', 0)
            if valid_count < 3:
                i += 1
                continue
            
            interpretation = data.iloc[i]['INTERPRETATION']
            
            # 跳过空字符串的解释结论（有效曲线不足3条时不解释）
            if not interpretation or str(interpretation) == 'nan' or str(interpretation) == 'none':
                i += 1
                continue
                
            seg_start_md = data.iloc[i]['MD']
            
            j = i + 1
            while j < n:
                vc = data.iloc[j].get('VALID_CURVES_COUNT', 0)
                if vc < 3:
                    break
                if data.iloc[j]['INTERPRETATION'] != interpretation:
                    break
                j += 1
            
            seg_end_md = data.iloc[min(j, n - 1)]['MD']
            # NonReservoir作为分隔段保留（不绘制色块），但阻止合并跨越
            if interpretation not in ('Undefined', '', 'nan', 'none'):
                raw_segments.append((seg_start_md, seg_end_md, interpretation))
            i = j

        # 第二步：合并薄层到相邻大层（NonReservoir段不会被合并跨越）
        merged_segments = _merge_thin_layers(raw_segments)

        # 第二步半：【2026-10-09】同砂体同家族流体合并——一层砂岩只能
        # 一个水/油/气层（用户：6,7和8,9及11,12等在同一个砂体内需合并）。
        # 屏障判定基于隔层岩性连续厚度≥3个深度单位（泥质岩类/煤/盐膏），
        # 砂肩NonReservoir/DRY/薄泥岩条带(<3ft)不打断（与logInt分异整饰同口径）。
        merged_segments = _merge_same_body_fluid(merged_segments, data)

        # 第二步半之二：【2026-10-21 R18】解释结论框覆盖"整个岩层的孔隙度符合
        # 部分或解释部分"——用户："解释结论的框需要覆盖整个岩层的孔隙度符合部分
        # 或者解释部分，而不是像 1-3 层那样只覆盖很少部分"。
        # 根因：逐点 INTERPRETATION 分组被 NonReservoir/DRY 逐点噪声切碎，
        # 一个 7m 的含气砂层只画出 1m 宽的框（RP-13 层1 = 3726-3727 GAS）。
        merged_segments = _fuse_fluid_segments_by_reservoir_unit(merged_segments, data)

        # 【R163】图面解释道与解释层表同口径：层表已把“同岩性、无隔层、
        # 仅低孔致密段分开”的小层并成一层，并回写了 LAYER_ID/LAYER_LABEL。
        # 图面不能再按逐点 INTERPRETATION 自行切段（否则层表 8 层、图面 17 个框）。
        if 'LAYER_ID' in data.columns:
            _lidv = pd.to_numeric(data['LAYER_ID'], errors='coerce')
            if _lidv.notna().any():
                _segs = []
                for _v in sorted(_lidv.dropna().unique()):
                    _idx = data.index[_lidv == _v]
                    if len(_idx) == 0:
                        continue
                    _s = float(pd.to_numeric(data.loc[_idx, 'MD'],
                                             errors='coerce').min())
                    _e = float(pd.to_numeric(data.loc[_idx, 'MD'],
                                             errors='coerce').max())
                    if _e - _s <= 0.05:
                        continue
                    if 'LAYER_LABEL' in data.columns:
                        _labs = (data.loc[_idx, 'LAYER_LABEL'].astype(str)
                                 .str.strip().value_counts())
                        _lab = str(_labs.index[0]) if len(_labs) else ''
                    else:
                        _labs = (data.loc[_idx, 'INTERPRETATION'].astype(str)
                                 .str.strip().value_counts())
                        _lab = str(_labs.index[0]) if len(_labs) else ''
                    if _lab.upper() in ('', 'NAN', 'NONE', 'UNDEFINED',
                                        'NONRESERVOIR', 'NON-RESERVOIR',
                                        'DRY', 'TIGHT'):
                        continue
                    _segs.append((_s, _e, _lab))
                if _segs:
                    _segs.sort(key=lambda _x: _x[0])
                    merged_segments = _segs
                    logger.info('R163 图面解释道按层表出框: %d 段', len(_segs))

        # 第三步：绘制合并后的段，油气水层从顶到底统一编号
        # NonReservoir段留白不绘制（作为分隔屏障阻止合并，但不绘制任何色块/线）
        layer_num = 0
        hc_count = 0
        _num_log = []
        for seg_start_md, seg_end_md, interpretation in merged_segments:
            # 干层DRY不绘制
            if interpretation == 'DRY':
                continue
            # NonReservoir段留白，不绘制任何元素
            if interpretation in ('NonReservoir', 'Non-Reservoir'):
                continue
            hc_count += 1
            # 【2026-10-13 用户定案】解释结论按图例思路绘制**整段**，但图例只
            # 占道宽左半 50%（0~0.5，右半留给层编号），不在道中间放小矩形框/
            # 贴图标 png；复合结论（油水/气水/含油水/差油等）按 fluid_conclusions
            # 图例分区绘制。
            # 【2026-10-13 二次定案】图例区不再铺岩性符号细点填充——只按图例
            # 颜色绘制（纯色/斜对角复合色），岩性由左侧岩性道表达。
            _paint_fluid_segment(ax, seg_start_md, seg_end_md, interpretation,
                                 interp_color_map, clip_rect=clip_rect)

            # 统一编号：从井顶部到底部，每个油气水层依次编号
            layer_num += 1
            mid_md = (seg_start_md + seg_end_md) / 2.0
            _num_log.append((layer_num, round(float(mid_md), 2), str(interpretation)))
            # 【2026-10-13 用户要求】层编号不加外框, 字号与深度刻度数字一致(11)
            txt = ax.text(0.75, mid_md, str(layer_num),
                          ha='center', va='center', fontsize=11, fontweight='bold',
                          color='black', clip_on=True, zorder=5)
            txt.set_clip_path(clip_rect)

        logger.info(f'解释道绘制完成: 油气水层{hc_count}个; 编号序列前12: {_num_log[:12]}')


def _find_column(data, possible_names):
    """查找可能的列名"""
    for name in possible_names:
        if name in data.columns:
            return name
    return None


# 【2026-10-21 R18】井径候选列（RP-13 的 LAS 里井径叫 CAL_AVERAGE）
_CAL_CANDIDATES = ['CALS', 'CALI', 'CAL', 'CAL_AVERAGE', 'CAL-AVG', 'CALAVG',
                   'CAL_MEAN', 'CALMEAN', 'CALIPER', 'HCAL', 'CALX', 'CALY']

_PLOT_RANGE_CACHE = {}


def _load_plot_range_cfg():
    """读 logint.json → plot_range（模块级惰性读 + 缓存）。

    【2026-10-21 R18】综合图起点裁剪规则此前只在 log_visualizer 侧实现，
    logvis 的两种图都没接 ⇒ 快速解释图把导管/表层/未测段整段画成空白道。
    此处把同一配置项接进来。
    """
    import json as _json
    path = Path(__file__).parent / 'logint.json'
    key = str(path)
    if key not in _PLOT_RANGE_CACHE:
        cfg = {}
        try:
            if path.exists():
                cfg = (_json.loads(path.read_text(encoding='utf-8'))
                       .get('plot_range') or {})
        except Exception as e:
            logger.warning('plot_range 配置读取失败(用内置默认): %s', e)
        _PLOT_RANGE_CACHE[key] = cfg if isinstance(cfg, dict) else {}
    return dict(_PLOT_RANGE_CACHE[key])


def _blank_borehole_and_lowcurve(data, min_valid_curves=3, log_tag='图'):
    """绘图前置：把「套管/水泥块」与「有效曲线不足 N 条」的井段整段置空。

    【2026-10-21 R18 用户定案】"少于3条有效曲线或者在套管内就不绘制，
    只绘制在裸眼的井段图"。

    置空口径：MD 之外所有列 —— 数值→NaN、文本→''、布尔→False，并把
    VALID_CURVES_COUNT 显式置 0（留 NaN 时 `NaN<3` 为 False，会被误判成
    "有效曲线"而继续绘制）。
    ⚠️ 只在**绘图副本**上做，不得回写 processed.csv（否则伽玛族 VSH 刻度
    P10/P90 会变 → 段外结论被改判）。
    """
    d = data
    mask = pd.Series(False, index=d.index)
    if 'IS_CASING' in d.columns:
        mask |= d['IS_CASING'].fillna(False).astype(str).str.lower().isin(
            ('true', '1', '1.0'))
    for _bc in ('_BOREHOLE', 'BOREHOLE'):
        if _bc in d.columns:
            mask |= d[_bc].fillna('').astype(str).str.strip().isin(
                ('套管', '水泥块', 'casing', 'cement'))
    if 'VALID_CURVES_COUNT' in d.columns:
        _vc = pd.to_numeric(d['VALID_CURVES_COUNT'], errors='coerce')
        mask |= _vc.isna() | (_vc < int(min_valid_curves))
    if not bool(mask.any()):
        return d, 0
    d = d.copy()
    for c in d.columns:
        if c == 'MD':
            continue
        col = d[c]
        try:
            if pd.api.types.is_bool_dtype(col):
                d.loc[mask, c] = False
            elif pd.api.types.is_numeric_dtype(col):
                d.loc[mask, c] = np.nan
            else:
                d.loc[mask, c] = ''
        except Exception:
            continue
    if 'VALID_CURVES_COUNT' in d.columns:
        d.loc[mask, 'VALID_CURVES_COUNT'] = 0
    _md = d.loc[mask, 'MD']
    logger.info('%s 井筒/低有效曲线段置空: %d 点（%.1f-%.1f m）—— 该段不绘制',
                log_tag, int(mask.sum()),
                float(_md.min()) if len(_md) else float('nan'),
                float(_md.max()) if len(_md) else float('nan'))
    return d, int(mask.sum())


def _build_bs_from_hole_program(md, results):
    """由井眼程序（results['hole_program']）生成 BIT/BS 阶梯曲线。

    【2026-10-21 R18 用户口径】"在基础资料中很容易找到最后一个钻头是 8.5in 的，
    要以他为 bit 绘制 bit 曲线，之间的部分按统一的井径绘制规则由颜色冲填"
    —— 即：没有 BS 曲线时，用井眼程序（各段钻头尺寸 + 起止井深）合成一条
    阶梯状 BS 曲线；最后一段延伸到井底（最后钻头打到底）。

    返回 np.ndarray（与 md 等长，英寸）或 None。
    """
    hp = (results or {}).get('hole_program')
    if not hp or md is None or len(md) == 0:
        return None
    try:
        _md = np.asarray(md, dtype=float)
        _lo, _hi = float(_md.min()), float(_md.max())
        _seg = sorted((float(x['from_md']), float(x['to_md']), float(x['bit']))
                      for x in hp if x.get('bit') is not None)
        if not _seg:
            return None
        _bs = np.full(len(_md), np.nan, dtype=float)
        _last_bit = _seg[-1][2]
        _i = 0
        for _k, (_f, _t, _b) in enumerate(_seg):
            _end = max(_t, _hi) if _k == len(_seg) - 1 else _t
            while _i < len(_md) and _md[_i] < _f:
                _bs[_i] = _last_bit      # 井口以上（表层管外）用最后钻头
                _i += 1
            while _i < len(_md) and _md[_i] <= _end:
                _bs[_i] = _b
                _i += 1
        while _i < len(_md):
            _bs[_i] = _last_bit
            _i += 1
        if not np.isfinite(_bs).any():
            return None
        logger.info('由井眼程序合成 BS(BIT) 曲线: %d 段, 尺寸 %s, 井底延伸至 %.1fm',
                    len(_seg), [('%g' % x[2]) for x in _seg], _hi)
        return _bs
    except Exception as e:
        logger.warning('井眼程序合成 BS 曲线失败: %s', e)
        return None


# 流体结论归并用的"储层岩性"判定（非储层白名单同源：泥岩/煤/膏盐/火成岩…）
_NONRES_LITH_KEYS = frozenset({
    'shale', 'mudstone', 'claystone', 'silty_shale', 'carbonaceous_shale',
    'coal', 'pyrite', 'anhydrite', 'gypsum', 'salt', 'halite', 'evaporite',
    'volcanic', 'basalt', 'tuff', 'andesite', 'basement', 'granite',
    'casing', '未知', 'unknown', '泥岩', '页岩', '煤层', '煤', '硬石膏',
    '石膏', '盐岩', '膏盐', '火山岩', '玄武岩', '花岗岩', '黄铁矿', '水泥块',
    '套管', '凝灰岩', 'carbonate_shale',
})
# 视为"流体结论"的标签（NonReservoir / DRY / 空 不算）
_FLUID_TAGS = ('OIL', 'GAS', 'WATER', 'CONDENSATE',
               'OIL_POSSIBLE', 'GAS_POSSIBLE', 'OIL_PROBABLE', 'GAS_PROBABLE',
               'POOR_OIL', 'POOR_GAS', 'GAS_WATER', 'OIL_WATER', 'GAS_OIL',
               'OIL_GAS', 'GAS_BEARING_WATER', 'OIL_BEARING_WATER',
               'WATER_BEARING_OIL', 'WATER_BEARING_GAS')


def _fuse_fluid_segments_by_reservoir_unit(segments, data):
    """【2026-10-21 R18】解释结论按**储层段**归并（用户：框要覆盖整个岩层）。

    逐点 INTERPRETATION 分组会把一个完整砂层切碎成 1m 的碎框（相邻点被判
    NonReservoir/DRY 就断开）。这里改为：
      ① 找"储层段" = 连续且非非储层岩性的区间（泥岩/煤/膏盐/火成岩等断开）；
      ② 段内任一点是流体结论 → 整段出一个框，标签 = 段内流体结论**厚度占优者**
         （同厚度时油气优先于水）；
      ③ 框的顶底 = 段内**孔隙度达标点**（PHI_DISP>0）的首末深度；若段内无孔隙度
         达标点，退回段的首末深度（保底覆盖整层）；
      ④ 段内无任何流体结论 → 不产出（保持留白）；
      ⑤ 相邻段若流体标签相同则再合并一次（消除段边界处 1 个采样点的碎框）。

    【2026-10-30 R57c 用户定案】框逐簇化：严格跟随孔隙度截止值——相邻结论
    点之间夹"留空点"（POR<截止值不解释）即断簇，同标签簇间隔<=0.5m（与层表
    gap_break 同口径）才合并；簇顶底=结论点首末深度（不再 PHI_DISP>0 外扩）。
    图面框与解释层表严格同源：层表怎么分层，图上就怎么画框。

    返回: 归并后的段列表（NonReservoir 段被丢弃 —— 它们只是分隔屏障，不绘框）。
    """
    if not segments or data is None or 'MD' not in data.columns:
        return segments
    _md = pd.to_numeric(data['MD'], errors='coerce').to_numpy(dtype=float)
    n = len(_md)
    if n == 0:
        return segments

    if 'LITHOLOGY' in data.columns:
        _lith = (data['LITHOLOGY'].fillna('').astype(str).str.lower()
                 .str.strip().str.replace(r'\s+', '_', regex=True))
    else:
        _lith = pd.Series([''] * n, index=data.index)
    _phi = np.zeros(n)
    for c in ('PHI_DISP', 'PHI_LOG', 'PHI', 'PHIE'):
        if c in data.columns:
            _phi = pd.to_numeric(data[c], errors='coerce').fillna(0.0).to_numpy()
            break
    if 'VALID_CURVES_COUNT' in data.columns:
        _vc = (pd.to_numeric(data['VALID_CURVES_COUNT'], errors='coerce')
               .fillna(0).to_numpy())
    else:
        _vc = np.ones(n)
    # 储层点：有效曲线达标 且 岩性非非储层
    _res_pt = (_vc >= 3) & ~_lith.isin(_NONRES_LITH_KEYS).to_numpy()

    _units = []
    _i = 0
    while _i < n:
        if not _res_pt[_i]:
            _i += 1
            continue
        _j = _i
        while _j + 1 < n and _res_pt[_j + 1]:
            _j += 1
        _units.append((_i, _j))
        _i = _j + 1
    if not _units:
        return segments

    _itp = (data['INTERPRETATION'].fillna('').astype(str).str.upper().str.strip()
            if 'INTERPRETATION' in data.columns
            else pd.Series([''] * n, index=data.index))
    _HC_RANK = {'OIL': 3, 'GAS': 3, 'OIL_POSSIBLE': 2, 'GAS_POSSIBLE': 2,
                'OIL_PROBABLE': 2, 'GAS_PROBABLE': 2, 'CONDENSATE': 2,
                'WATER': 1}

    # 【2026-10-30 R57c 用户定案】解释框逐簇化——严格跟随孔隙度截止值：
    #   ① 簇 = 单元内连续的"结论点"（_FLUID_TAGS ∪ DRY，逐点阶段已达分井
    #      截止值，POR<截止值的点在逐点解释阶段已留空）；
    #   ② 相邻结论点之间只要夹有"留空点"（_itp==''）即断簇——截止值能分开
    #      的一定要分开，留空段不得被框进油气层（R18 旧版框取 PHI_DISP>0
    #      首末深度，曾把 111D 盐岩下 6489.9-6496.7 的 6.8m 低孔段整段框进
    #      1 号油层）；NonReservoir 逐点噪声不打断（R18 兼容，真隔层由岩性
    #      单元边界与 _merge_same_body_fluid 屏障负责）；
    #   ③ 同标签簇间隔 <= gap_break(0.5m，与 logInt 按层解释/层表 gap_break
    #      同口径) 再合并——图面框与解释层表严格同源（层表怎么分层图怎么画）；
    #   ④ 簇顶底 = 簇内结论点首末深度（不再 PHI_DISP>0 外扩覆盖低孔段）；
    #   ⑤ 簇标签 = 簇内流体结论多数票（油气优先于水），与层表多数票同口径。
    # 【2026-11-05 R60 用户"层要合并"】夹层合并容差 0.5 → 1.5m：
    # 与 logInt 层表 _INTERP_MERGE_GAP_M 同口径（层表怎么并层图就怎么
    # 并框）——<=1.5m 的低孔/留空夹层视为层内夹层，不再切断解释框；
    # 更厚的低孔段、岩性屏障仍照 R57c 断簇（截止值能分开的必分开）
    # 【2026-11-05 R60c】层表唯一源：logInt 已把 LAYER_ID 回写到逐点数据，
    # 图面直接按层表出框（同一层=一个框，标签=层内多数票，顶底=层内结论点
    # 首末深度），不再自行按标签聚类——否则框数与标签都和层表对不上
    if 'LAYER_ID' in data.columns and 'LAYER_LABEL' in data.columns:
        # 【2026-11-05 R60c2】标签=层表 LAYER_LABEL（严格同源，不做图面多数票
        # ——DRY 层内少数流体点曾被多数票画成框）；顶底=层内点首末深度
        _lid = pd.to_numeric(data['LAYER_ID'], errors='coerce').to_numpy()
        _lab_np = (data['LAYER_LABEL'].fillna('').astype(str).str.upper()
                   .str.strip().to_numpy())
        if np.isfinite(_lid).sum() > 0:
            _by = {}
            for _k in np.nonzero(np.isfinite(_lid))[0]:
                _by.setdefault(int(_lid[_k]), []).append(int(_k))
            _res_lid = []
            for _v in sorted(_by):
                _ks = _by[_v]
                _lab = ''
                for _k in _ks:
                    if _lab_np[_k]:
                        _lab = _lab_np[_k]
                        break
                if _lab not in _FLUID_TAGS:
                    continue    # DRY/非流体层不绘框（与层表口径一致）
                _t0, _b0 = float(_md[_ks[0]]), float(_md[_ks[-1]])
                if _b0 > _t0:
                    _res_lid.append((_t0, _b0, _lab))
            if _res_lid:
                _res_lid.sort(key=lambda t: t[0])
                return _res_lid
    _gap_break57c = 1.5
    _concl57c = set(_FLUID_TAGS) | {'DRY'}
    _itp_arr57c = _itp.to_numpy()
    out = []
    for (_a, _b) in _units:
        _pos57c = [k for k in range(_a, _b + 1) if _itp_arr57c[k] in _concl57c]
        if not _pos57c:
            continue
        _clusters57c = [[_pos57c[0], _pos57c[0]]]
        for _k in _pos57c[1:]:
            _between = _itp_arr57c[_clusters57c[-1][1] + 1:_k]
            if (_between == '').any():
                _clusters57c.append([_k, _k])       # 夹留空点 → 断簇
            else:
                _clusters57c[-1][1] = _k
        for _ca, _cb in _clusters57c:
            _cnt = {}
            for _k in range(_ca, _cb + 1):
                _t = _itp_arr57c[_k]
                if _t in _FLUID_TAGS:
                    _cnt[_t] = _cnt.get(_t, 0) + 1
            if not _cnt:
                continue    # 簇内只有 DRY → 干层不绘框
            _lab = max(_cnt.items(),
                       key=lambda kv: (kv[1], _HC_RANK.get(kv[0], 0)))[0]
            _top, _bot = float(_md[_ca]), float(_md[_cb])
            if _bot <= _top:
                continue
            if out and out[-1][2] == _lab \
                    and _top - out[-1][1] <= _gap_break57c:
                out[-1] = (out[-1][0], _bot, _lab)
            else:
                out.append((_top, _bot, _lab))
    return out if out else segments


def _find_gas_columns(gas_data):
    """识别气测数据中的气体组分列，按常见优先级排序（先精确匹配，再模糊匹配）
    
    Args:
        gas_data: 气测数据 DataFrame
        
    Returns:
        list: 识别到的气体组分列名列表（按优先级排序）
    """
    # 常见气测组分列名（按显示优先级排序）
    gas_candidates = [
        ['TG', 'TOTGAS', 'TOTALGAS', 'TOTAL_GAS', 'GAS_TOTAL', 'GAS', 'TOTAL', 'TOTG'],  # 全烃
        ['C1', 'C1PCT', 'METHANE', 'CH4', 'C1_PCT', 'C1%', 'METHAN', 'ME'],              # 甲烷
        ['C2', 'C2PCT', 'ETHANE', 'C2H6', 'C2_PCT', 'C2%', 'ETHAN', 'ET'],               # 乙烷
        ['C3', 'C3PCT', 'PROPANE', 'C3H8', 'C3_PCT', 'C3%', 'PROPAN', 'PR'],             # 丙烷
        ['C4', 'C4PCT', 'BUTANE', 'C4%', 'C4_PCT'],                                       # 总丁烷(C4)
        ['IC4', 'IC4PCT', 'I-C4', 'iC4', 'IC4_PCT'],                                      # 异丁烷
        ['NC4', 'NC4PCT', 'N-C4', 'nC4', 'NC4_PCT'],                                      # 正丁烷
        ['C5', 'C5PCT', 'PENTANE', 'C5%', 'C5_PCT'],                                      # 总戊烷(C5)
        ['IC5', 'IC5PCT', 'I-C5', 'iC5', 'IC5_PCT'],                                      # 异戊烷
        ['NC5', 'NC5PCT', 'N-C5', 'nC5', 'NC5_PCT'],                                      # 正戊烷
        ['C6', 'C6%', 'HEXANE', 'C6PCT'],                                                  # 己烷(C6)
        ['C7', 'C7%', 'HEPTANE', 'C7PCT'],                                                 # 庚烷(C7)
        ['C8', 'C8%', 'OCTANE', 'C8PCT'],                                                  # 辛烷(C8)
        ['MCH', 'METHYLCYCLOHEXANE', 'C7H14', '甲基环己烷'],                              # 甲基环己烷
        ['BZ', 'BENZENE', 'C6H6', '苯'],                                                    # 苯
        ['TL', 'TOLUENE', 'C7H8', '甲苯'],                                                  # 甲苯
        ['H2', 'HYDROGEN', 'HYDRO'],                                                        # 氢气
        ['CO2', 'CARBON_DIOXIDE', 'CARBONDIOXIDE'],                                        # 二氧化碳
        ['H2S', 'HYDROGEN_SULFIDE'],                                                        # 硫化氢
    ]
    
    logger.debug(f"气测数据列名: {list(gas_data.columns)}")
    
    found_cols = []
    for candidates in gas_candidates:
        # 1. 精确匹配
        col = _find_column(gas_data, candidates)
        # 2. 模糊匹配（列名中包含关键词）
        if col is None:
            col = next(
                (c for c in gas_data.columns
                 if any(keyword in c.upper().strip() for keyword in candidates)),
                None
            )
            if col:
                logger.debug(f"气测组分模糊匹配: {candidates[0]} ← {col}")
        if col and col not in found_cols:
            found_cols.append(col)
    
    logger.debug(f"气测组分识别结果: {found_cols}")
    return found_cols


def _run_selftest_main():
    """【R165】原 ``if __name__ == "__main__":`` 自检/示例块。

    该块原先落在文件中部（GUI 类之前），其中调用的 _any_col / resolve_track_layout
    等函数定义在它后面，`python logvis.py --selftest` 走到综合图渲染即 NameError。
    改为函数，在文件末尾统一调用，保证所有定义先就绪。
    """
    # 构造更有真实地质意义的模拟数据
    test_depth = np.arange(1000, 1200, 0.1)
    n_test = len(test_depth)
    
    # 构造沉积旋回：砂泥岩互层 + 部分碳酸盐岩夹层
    # 深度段划分：
    #   1000-1020: 泥岩段 (高粘土含量)
    #   1020-1050: 砂岩段 (高石英含量，孔隙度较高)
    #   1050-1070: 泥岩段
    #   1070-1100: 碳酸盐岩段 (高方解石/白云石含量)
    #   1100-1140: 砂泥岩互层
    #   1140-1160: 硬石膏段
    #   1160-1200: 砂岩段
    
    def get_lithology(depth):
        if depth < 1020:
            return 'shale'
        elif depth < 1050:
            return 'sandstone'
        elif depth < 1070:
            return 'shale'
        elif depth < 1100:
            return 'carbonate'
        elif depth < 1140:
            return 'mixed'
        elif depth < 1160:
            return 'carbonate'  # 硬石膏
        else:
            return 'sandstone'
    
    def get_facies(depth):
        if depth < 1020:
            return 'prodelta_mud'
        elif depth < 1050:
            return 'channel'
        elif depth < 1070:
            return 'flood_plain'
        elif depth < 1100:
            return 'carbonate_platform'
        elif depth < 1140:
            return 'mixed_fluvial'
        elif depth < 1160:
            return 'evaporite'
        else:
            return 'distributary_channel'
    
    def get_interp(depth):
        if depth < 1020:
            return 'WATER'
        elif depth < 1050:
            return 'OIL'
        elif depth < 1070:
            return 'WATER'
        elif depth < 1100:
            return 'DRY'
        elif depth < 1140:
            return 'OIL'
        elif depth < 1160:
            return 'DRY'
        else:
            return 'GAS'
    
    # 根据深度计算矿物含量（带有渐变过渡）
    def compute_mineral_composition(depth):
        """计算矿物含量，总量为1"""
        if depth < 1020:
            # 泥岩段
            qtz = 0.25 + 0.05 * np.sin((depth - 1000) * 0.3)
            clay = 0.60 + 0.05 * np.sin((depth - 1000) * 0.3 + 1)
            cal = 0.03 * np.sin((depth - 1000) * 0.2)
            dol = 0.02 * np.sin((depth - 1000) * 0.25)
            anh = 0.01
            phi = 0.10
        elif depth < 1050:
            # 砂岩段 - 高石英，高孔隙
            t = (depth - 1020) / 30  # 归一化
            qtz = 0.65 + 0.08 * np.sin(t * 4 * np.pi)
            clay = 0.12 + 0.03 * np.sin(t * 4 * np.pi + 2)
            cal = 0.04 * np.sin(t * 3 * np.pi)
            dol = 0.03 * np.sin(t * 3 * np.pi + 1)
            anh = 0.01
            phi = 0.18 + 0.04 * np.sin(t * 2 * np.pi)
        elif depth < 1070:
            # 泥岩段
            t = (depth - 1050) / 20
            qtz = 0.28 + 0.04 * np.sin(t * 5 * np.pi)
            clay = 0.58 + 0.04 * np.sin(t * 5 * np.pi + 2)
            cal = 0.04 * np.sin(t * 4 * np.pi)
            dol = 0.03
            anh = 0.02
            phi = 0.08
        elif depth < 1100:
            # 碳酸盐岩段 - 高方解石/白云石
            t = (depth - 1070) / 30
            qtz = 0.08 + 0.03 * np.sin(t * 3 * np.pi)
            clay = 0.08 + 0.02 * np.sin(t * 3 * np.pi + 1)
            cal = 0.55 + 0.08 * np.sin(t * 2 * np.pi)
            dol = 0.18 + 0.05 * np.sin(t * 2 * np.pi + 2)
            anh = 0.02 * np.sin(t * 5 * np.pi)
            phi = 0.09
        elif depth < 1140:
            # 砂泥岩互层
            t = (depth - 1100) / 40
            # 使用正弦波模拟砂泥岩交替
            sand_ratio = 0.5 + 0.4 * np.sin(t * 4 * np.pi)
            qtz = 0.30 + 0.35 * sand_ratio
            clay = 0.30 + 0.35 * (1 - sand_ratio)
            cal = 0.05
            dol = 0.05
            anh = 0.02
            phi = 0.15 + 0.05 * sand_ratio
        elif depth < 1160:
            # 硬石膏段
            t = (depth - 1140) / 20
            qtz = 0.05
            clay = 0.10
            cal = 0.05
            dol = 0.05
            anh = 0.65 + 0.10 * np.sin(t * 3 * np.pi)
            phi = 0.10
        else:
            # 砂岩段 - 气层
            t = (depth - 1160) / 40
            qtz = 0.70 + 0.05 * np.sin(t * 2 * np.pi)
            clay = 0.10 + 0.02 * np.sin(t * 2 * np.pi + 1)
            cal = 0.03
            dol = 0.03
            anh = 0.01
            phi = 0.16 + 0.03 * np.sin(t * 3 * np.pi)
        
        total = qtz + clay + cal + dol + anh + phi
        return {
            'qtz': qtz / total,
            'clay': clay / total,
            'cal': cal / total,
            'dol': dol / total,
            'anh': anh / total,
            'phi': phi / total
        }
    
    # 生成数据
    vqtz_list, vclay_list, vcal_list, vdol_list, vanh_list, phi_list = [], [], [], [], [], []
    lithology_list, facies_list, interp_list = [], [], []
    
    for d in test_depth:
        comp = compute_mineral_composition(d)
        vqtz_list.append(comp['qtz'])
        vclay_list.append(comp['clay'])
        vcal_list.append(comp['cal'])
        vdol_list.append(comp['dol'])
        vanh_list.append(comp['anh'])
        phi_list.append(comp['phi'])
        lithology_list.append(get_lithology(d))
        facies_list.append(get_facies(d))
        interp_list.append(get_interp(d))
    
    vqtz = np.array(vqtz_list)
    vclay = np.array(vclay_list)
    vcal = np.array(vcal_list)
    vdol = np.array(vdol_list)
    vanh = np.array(vanh_list)
    phi = np.array(phi_list)
    
    # 生成测井曲线（基于岩性的真实响应）
    # GR: 泥岩高，砂岩中等，碳酸盐岩低
    gr_base = np.zeros(n_test)
    for i, d in enumerate(test_depth):
        if d < 1020:
            gr_base[i] = 140 + 20 * np.sin(d * 0.2)
        elif d < 1050:
            gr_base[i] = 60 + 15 * np.sin(d * 0.15)
        elif d < 1070:
            gr_base[i] = 150 + 15 * np.sin(d * 0.2)
        elif d < 1100:
            gr_base[i] = 30 + 10 * np.sin(d * 0.1)
        elif d < 1140:
            gr_base[i] = 50 + 80 * (0.5 + 0.5 * np.sin(d * 0.1))
        elif d < 1160:
            gr_base[i] = 20 + 10 * np.sin(d * 0.3)
        else:
            gr_base[i] = 55 + 10 * np.sin(d * 0.1)
    
    # DEN: 砂岩~2.65，泥岩~2.55，碳酸盐~2.70，硬石膏~2.95
    den_base = 2.65 - 0.15 * vclay + 0.08 * vcal + 0.22 * vanh - 0.15 * phi + np.random.normal(0, 0.01, n_test)
    
    # CNL: 泥岩高，孔隙度高
    nphi_base = 0.35 * vclay + 0.05 * vqtz + 0.02 * vcal + 0.20 * phi + np.random.normal(0, 0.02, n_test)
    
    # AC: 砂岩~55，泥岩~80，碳酸盐~45，孔隙度增加
    dt_base = 55 * vqtz + 80 * vclay + 45 * (vcal + vdol) + 120 * phi + np.random.normal(0, 1.5, n_test)
    
    # PE: 砂岩~1.8，泥岩~3.5，碳酸盐~5，硬石膏~5
    pe_base = 1.8 * vqtz + 3.5 * vclay + 5.0 * (vcal + vdol) + 5.0 * vanh + np.random.normal(0, 0.1, n_test)
    
    # RT: 水层低阻，油层高阻，气层中阻
    rt_base = np.zeros(n_test)
    for i, d in enumerate(test_depth):
        if d < 1020:  # 水层泥岩
            rt_base[i] = 10 + np.random.normal(0, 2)
        elif d < 1050:  # 油层砂岩
            rt_base[i] = 80 + np.random.normal(0, 15)
        elif d < 1070:  # 水层泥岩
            rt_base[i] = 8 + np.random.normal(0, 2)
        elif d < 1100:  # 干层碳酸盐
            rt_base[i] = 200 + np.random.normal(0, 50)
        elif d < 1140:  # 油水层
            rt_base[i] = 30 + 80 * (0.5 + 0.5 * np.sin(d * 0.1)) + np.random.normal(0, 5)
        elif d < 1160:  # 干层硬石膏
            rt_base[i] = 500 + np.random.normal(0, 100)
        else:  # 气层砂岩
            rt_base[i] = 150 + np.random.normal(0, 30)
    
    # 构造完整的测井数据
    test_data = pd.DataFrame({
        'MD': test_depth,
        'GR': gr_base,
        'SP': -50 + 30 * np.sin(test_depth * 0.1) + np.random.normal(0, 3, n_test),
        'CAL': 8 + 0.3 * np.sin(test_depth * 0.05) + np.random.normal(0, 0.1, n_test),
        'LLD': rt_base,
        'LLS': rt_base * 0.85 + np.random.normal(0, 2, n_test),
        'MSFL': rt_base * 0.6 + np.random.normal(0, 1, n_test),
        'RHOB': den_base,
        'NPHI': nphi_base,
        'DT': dt_base,
        'PE': pe_base,
        'Sw': np.where(rt_base > 50, 0.3 + np.random.normal(0, 0.05), 
                      0.85 + np.random.normal(0, 0.05)),
        'LITHOLOGY': lithology_list,
        'FACIES': facies_list,
        'INTERPRETATION': interp_list,
        'VALID_CURVES_COUNT': 5,
        'VQuartz': vqtz,
        'VClay': vclay,
        'VCalcite': vcal,
        'VDolomite': vdol,
        'VAnhydrite': vanh,
        'PHI': phi,
    })
    
    # 在顶部0-5米段设置无效曲线（测试跳过逻辑）
    test_data.loc[test_data['MD'] < 1005, 'VALID_CURVES_COUNT'] = 0
    
    # 在底部最后3米设置无效曲线
    test_data.loc[test_data['MD'] > 1197, 'VALID_CURVES_COUNT'] = 0
    
    # 创建气测数据
    gas_depth = np.arange(1000, 1200, 0.1)
    gas_data = pd.DataFrame({
        'MD': gas_depth,
        'GAS': np.random.uniform(100, 50000, len(gas_depth)),
        'C1': np.random.uniform(50, 30000, len(gas_depth)),
        'C2': np.random.uniform(10, 5000, len(gas_depth)),
        'C3': np.random.uniform(5, 2000, len(gas_depth)),
        'IC4': np.random.uniform(1, 500, len(gas_depth)),
        'NC4': np.random.uniform(1, 500, len(gas_depth)),
        'IC5': np.random.uniform(0.5, 100, len(gas_depth)),
        'NC5': np.random.uniform(0.5, 100, len(gas_depth)),
        'CO2': np.random.uniform(0.1, 50, len(gas_depth))
    })
    
    test_results = {
        'well_name': 'TestWell_Header',
        'output_dir': 'output'
    }
    
    print("正在生成测试综合测井图（无气测数据）...")
    result = visualize_composite_log(test_data, test_results)
    if result:
        print(f"测试图已生成: {result}")
    
    print("\n正在生成测试综合测井图（含气测数据）...")
    result2 = visualize_composite_log(test_data, test_results, gas_data=gas_data)
    if result2:
        print(f"气测测试图已生成: {result2}")
    else:
        print("生成失败")


# ============================================================================
# 流体交会图与深度单位适配（2026-10-14 由 visualization_fluid.py 原生并入）
#   可视化统一由 logvis 实现，不再依赖外部模块与猴子补丁：
#   patch_depth_unit('ft')            —— 深度道单位设置（直调 set_depth_unit）
#   visualize_fluid_crossplots(...)   —— 油绿/气红/水蓝 交会图，按层号标注
# ============================================================================
_DEPTH_UNIT = {'m': 'm', 'ft': 'ft', '米': 'm', '英尺': 'ft'}


def setup_chinese_font(font_names=('Microsoft YaHei', 'SimHei', 'SimSun')):
    """注册系统中文字体并设为 matplotlib 默认。返回实际使用的字体名。"""
    import matplotlib
    import matplotlib.font_manager as fm

    win_fonts = [r'C:\Windows\Fonts\msyh.ttc', r'C:\Windows\Fonts\msyhbd.ttc',
                 r'C:\Windows\Fonts\simhei.ttf', r'C:\Windows\Fonts\simsun.ttc']
    for p in win_fonts:
        if os.path.exists(p):
            try:
                fm.fontManager.addfont(p)
            except Exception:
                pass

    available = {f.name for f in fm.fontManager.ttflist}
    for name in font_names:
        if name in available:
            matplotlib.rcParams['font.sans-serif'] = [name]
            matplotlib.rcParams['axes.unicode_minus'] = False
            return name
    # 兜底：模糊匹配
    for f in fm.fontManager.ttflist:
        if any(k in f.name for k in ('YaHei', 'SimHei', 'SimSun', 'DengXian')):
            matplotlib.rcParams['font.sans-serif'] = [f.name]
            matplotlib.rcParams['axes.unicode_minus'] = False
            return f.name
    print('[可视化] 警告：未找到中文字体，图中中文可能乱码')
    return None


def cjk_table_family():
    """交汇图右侧层段清单用的字体族（返回 None = 用 rcParams 默认中文字体）。

    2026-10-06 实测：matplotlib 虽然能扫到 NSimSun / SimSun 字族名，但这两个
    .ttc 在 matplotlib 里取不到中文字形，一旦指定 family= 就会把"层号/流体/
    顶深/底深"整列中文吞掉（只剩 ASCII 还能显示），表现为乱码/空白。
    因此这里统一返回 None，使用 setup_chinese_font() 配置好的默认中文字体
    （微软雅黑），中文与数字都能正常显示；列对齐靠格式串中的固定空格。
    """
    return None


# ---------------------------------------------------------------------------
# 流体分类（与 visualize_composite_log 的 interp_color_map 体系配套）
# ---------------------------------------------------------------------------
FLUID_CLASS = {
    'OIL':            ['Oil', 'OIL', 'oil'],
    'GAS':            ['Gas', 'GAS', 'gas'],
    'OIL_POSSIBLE':   ['OIL_POSSIBLE', 'Poor Oil', 'PoorOil'],
    'GAS_POSSIBLE':   ['GAS_POSSIBLE', 'Possible Gas'],
    'WATER':          ['Water', 'WATER', 'Water_Bearing', 'Oil-Bearing Water'],
    'DRY':            ['Dry', 'DRY', 'Tight'],
    # 【R166】跨结论合并层（油+水/油+气/气+水）
    'OIL_WATER':      ['OIL_WATER', 'Oil_Water', 'OIL-WATER', '油水同层'],
    'OIL_GAS':        ['OIL_GAS', 'Oil_Gas', 'OIL-GAS', '油气同层'],
    'GAS_WATER':      ['GAS_WATER', 'Gas_Water', 'GAS-WATER', '气水同层'],
}
FLUID_COLOR = {
    'OIL':          '#1a9850',   # 绿
    'GAS':          '#d73027',   # 红
    'OIL_POSSIBLE': '#a6d96a',   # 浅绿
    'GAS_POSSIBLE': '#fc8d59',   # 橙
    'WATER':        '#00a8f8',   # 蓝——取自 symbol/water.png 水层符号主色(用户2026-10-09)
    'DRY':          '#bdbdbd',   # 灰
    # 【R166】合并层配色=两侧流体色相过渡，保证与单流体区分
    'OIL_WATER':    '#2aa198',   # 油水同层：青绿偏蓝
    'OIL_GAS':      '#b5732a',   # 油气同层：橙棕
    'GAS_WATER':    '#8e6fb0',   # 气水同层：紫
}
FLUID_LABEL_CN = {
    'OIL': '油层',
    'GAS': '气层',
    'OIL_POSSIBLE': '弱油/油水过渡',
    'GAS_POSSIBLE': '含气可能',
    'WATER': '水层',
    'DRY': '致密/干层',
    'OTHER': '非储层',
    'OIL_WATER': '油水同层',
    'OIL_GAS': '油气同层',
    'GAS_WATER': '气水同层',
}
_LOOKUP = {}
for _k, _v in FLUID_CLASS.items():
    for _s in _v:
        _LOOKUP[str(_s).strip().lower()] = _k


def classify_fluid(interp_value):
    """把 INTERPRETATION 值映射为流体类别。

    Returns
    -------
    str: OIL / GAS / OIL_POSSIBLE / GAS_POSSIBLE / WATER / DRY / OTHER
    """
    if interp_value is None:
        return 'OTHER'
    s = str(interp_value).strip()
    if s == '' or s.lower() in ('nan', 'none', 'undefined', 'nonreservoir',
                                'non-reservoir'):
        return 'OTHER'
    return _LOOKUP.get(s.lower(), 'OTHER')


def _build_segments(data, min_thickness=3.0):
    """把逐点 INTERPRETATION 归并成层段。

    Returns
    -------
    list of dict: {no, fluid, top, bot, thick, cls}
        no      层号（自上而下，从 1 开始）
        fluid   流体类别
        top/bot 起止深度
        cls     该段中部点所在的行索引（用于取代表值）
    """
    if 'MD' not in data.columns or 'INTERPRETATION' not in data.columns:
        return []

    md = pd.to_numeric(data['MD'], errors='coerce').values
    labels = [classify_fluid(v) for v in data['INTERPRETATION'].values]
    n = len(data)

    # 收集连续同类段
    raw = []
    i = 0
    while i < n:
        lab = labels[i]
        if pd.isna(md[i]):
            i += 1
            continue
        j = i + 1
        while j < n and labels[j] == lab:
            j += 1
        raw.append((lab, md[i], md[max(j - 1, i)], i, j))
        i = j

    # 合并薄层到相邻同类段（不同类之间不合并，避免把油气水混在一起）
    merged = []
    for lab, t, b, i0, j0 in raw:
        if merged and merged[-1]['fluid'] == lab:
            merged[-1]['bot'] = b
            merged[-1]['i1'] = j0
        else:
            merged.append({'fluid': lab, 'top': t, 'bot': b, 'i0': i0, 'i1': j0})

    # 厚度过滤 + 统一编号（自上而下）
    out = []
    for seg in merged:
        seg['thick'] = seg['bot'] - seg['top']
        if seg['thick'] < min_thickness:
            continue
        seg['cls'] = (seg['i0'] + seg['i1']) // 2
        out.append(seg)
    for k, seg in enumerate(out):
        seg['no'] = k + 1
    return out


# ---------------------------------------------------------------------------
# 交会图组合表
# (x列候选, y列候选, x标签, y标签, 物理含义, 着色模式)
# 注意 Sw 的候选顺序：SW_A（本次 Archie 重算）优先于 SW/Sw（logInt 或厂家预置）。
# 原因：本井 LAS 自带 SW 全段 100%（厂家在非储层置满），直接用会把所有点判为水层。
# 着色模式（2026-10-08 统一岩性符号）：'fluid'=按流体类型（FLUID_COLOR）；
#   'lith'=按岩性着色，颜色由 LITH_BG_COLORS 提供，
#   与综合图岩性道/PROFILE道/图例完全同一套。
# ---------------------------------------------------------------------------
CROSSPLOTS = [
    (['RT', 'RD', 'LLD', 'R90'], ['PHI_DN', 'PHI', 'PHIE', 'POR', 'PHI_DN_c'],
     '电阻率 RT (Ω·m, 对数)', '孔隙度 φ (%)', '储集岩物性：电阻率-孔隙度', 'fluid'),
    (['SW_A', 'SW', 'Sw'], ['PHI_DN_c', 'PHI', 'PHIE', 'POR'],
     '含水饱和度 Sw (%)', '孔隙度 φ (%)', '含油气性：含水饱和度-孔隙度', 'fluid'),
    (['GR', 'GR_XMAC'], ['DEN', 'ZDEN', 'RHOB'],
     '自然伽马 GR (API)', '密度 DEN (g/cm³)', '岩性识别：伽马-密度', 'lith'),
    (['GR', 'GR_XMAC'], ['CNL', 'CNCF', 'NPHI'],
     '自然伽马 GR (API)', '中子 CNL (%)', '岩性识别：伽马-中子', 'lith'),
    (['RT', 'RD'], ['VSH_GR', 'VSH', 'VSHALE'],
     '电阻率 RT (Ω·m, 对数)', '泥质含量 Vsh (%)', '储层评价：电阻率-泥质', 'fluid'),
]


def _pick_column(data, cands):
    for c in cands:
        if c in data.columns:
            return c
    return None


def _pct(series, lo, hi):
    """按分位数设轴范围，避免离群点压扁主体。"""
    v = pd.to_numeric(series, errors='coerce').dropna()
    if len(v) == 0:
        return (0, 1)
    a, b = np.percentile(v, [lo, hi])
    if b <= a:
        b = a + 1
    pad = (b - a) * 0.05
    return (max(a - pad, 0 if a >= 0 else a - pad), b + pad)

def _pct_robust(series, lo, hi):
    """【2026-10-29 R41 用户定案】岩性面板稳健截轴。

    先 IQR 围栏（P25-5×IQR, P75+5×IQR）剔除物理不可能的饱和/哨兵值
    （如 CNL=1371.8 的坏点占 1.15%>0.5%，单次 P99.5 本身被污染——
    伽马-中子面板 y 轴曾被拉到 1400%），再取 P0.5-P99.5 分位截断。
    仅岩性面板（mode=lith，数据含全部岩性点）使用；流体面板数据
    已经储层过滤，沿用单次 _pct。
    """
    v = pd.to_numeric(series, errors='coerce').dropna()
    if len(v) == 0:
        return (0, 1)
    p25, p75 = np.percentile(v, [25, 75])
    iqr = p75 - p25
    if iqr > 0:
        _v = v[(v >= p25 - 5 * iqr) & (v <= p75 + 5 * iqr)]
        if len(_v) >= 10:      # 围栏几乎全剔时退回原值（防误杀窄分布）
            v = _v
    a, b = np.percentile(v, [lo, hi])
    if b <= a:
        b = a + 1
    pad = (b - a) * 0.05
    return (max(a - pad, 0 if a >= 0 else a - pad), b + pad)


def _segment_table(segs, d, xv, yv, unit='ft'):
    """生成右侧层段清单文本。"""
    lines = ['层号  流体      顶深     底深     厚度    %s' % unit,
             '-' * 46]
    shown = 0
    for s in segs:
        if s['fluid'] == 'OTHER':
            continue
        i = s['cls']
        a = xv.iloc[i]
        b = yv.iloc[i]
        fa = '-' if pd.isna(a) else '%.3g' % a
        fb = '-' if pd.isna(b) else '%.3g' % b
        lines.append('%-4d  %-9s %-7.0f  %-7.0f  %-6.1f  %s / %s'
                     % (s['no'], FLUID_LABEL_CN.get(s['fluid'], s['fluid'])[:4],
                        s['top'], s['bot'], s['thick'], fa, fb))
        shown += 1
        if shown >= 34:
            lines.append('... 其余见成果表')
            break
    if shown == 0:
        lines.append('（无可解释的油气水层段）')
    return '\n'.join(lines)


def _now():
    return datetime.datetime.now().strftime('%Y%m%d_%H%M%S')


def patch_depth_unit(unit='ft', major_step=None, minor_step=None, scale_den=None):
    """设置深度道单位（'ft' / 'm'）。

    【2026-10-14 融合】logvis 原生 _setup_depth_track 已支持 m/ft：
    单位由 DEPTH_UNIT 全局控制，主/次刻度步长读图版 depth_scale，
    比例尺读 figure.curve_scale（英制 1:240 / 公制 1:200），
    因此不再猴子补丁替换 _setup_depth_track，仅直调 set_depth_unit。
    major_step/minor_step/scale_den 参数仅为兼容旧调用签名保留，不再使用。
    """
    unit = _DEPTH_UNIT.get(str(unit).lower(), 'ft')
    set_depth_unit(unit)
    _ms = _tpl_depth_steps(unit)[0]
    print('[可视化] 深度道已适配为 %s（主刻度 %g %s）' % (unit, _ms, unit))
    return True


def visualize_fluid_crossplots(data, results=None, output_dir='output',
                               depth_unit='ft', min_thickness=3.0,
                               gas_data=None, dpi=150, verbose=True,
                               lith_colors=None, lith_cn=None,
                               crossplots=None, figsize=None,
                               fluid_templates=None, fluid_constraints=None):
    """生成流体交会图（气红 / 油深绿 / 水蓝，info.json 流体颜色组可改，按层号标注）。

    Parameters
    ----------
    data : DataFrame
        需含 MD、INTERPRETATION 两列，以及交会图所需的曲线列
        （RT/RD、PHI/POR、SW、GR、DEN、CNL、VSH 等，列名可多选）
    lith_colors : dict, optional
        岩性→颜色映射（logvis.LITH_BG_COLORS，统一符号表）。
        提供时岩性识别交会图按 LITHOLOGY 列着色，与综合图同一套颜色。
    lith_cn : dict, optional
        岩性英文→中文名映射（logInt LITHOLOGY_RULES 的 cn），用于岩性图例。
    results : dict, optional
        含 well_name、output_dir 等，用于图头标注
    output_dir : str
        输出目录，将按井名创建子目录
    depth_unit : str
        深度单位标签，仅用于轴标注
    min_thickness : float
        层段最小厚度（小于该值不参与编号，避免碎层）
    gas_data : DataFrame, optional
        气测数据，若提供则与气层段合并成图版（副图）
    dpi : int
        输出分辨率
    crossplots : list[dict], optional
        交会图组合表（cppt.json 图版 crossplots）：每项
        {x_curves, y_curves, x_label, y_label, purpose, mode}；
        None 用内置 CROSSPLOTS。
    figsize : tuple, optional
        画布尺寸（英寸）；None 用内置 (11.5, 8.6)。
    fluid_templates : dict, optional
        【R197b】油气水模板锚点 {类型: {Sw, PHI, RT}}（logInt 传来的解释依据）；
        提供时在流体面板叠加模板锚点（★）。
    fluid_constraints : dict, optional
        【R197b】约束条件阈值 {rt_gas, rt_oil, rt_water, sw_hc, sw_deny, por_hc}；
        提供时在流体面板叠加约束虚线——图版即解释依据（三原则=距离/相似性/反向惩罚）。

    Returns
    -------
    list[str]: 生成的图片路径
    """
    from matplotlib.lines import Line2D

    if data is None or 'MD' not in data.columns:
        print('[交会图] 数据缺少 MD 列，无法生成')
        return []

    results = results or {}

    # 【2026-10-14 用户定案】流体家族统一色：气=红 / 油=深绿 / 水=蓝（与全局一致）。
    # <井名>info.json "流体颜色"组非空值优先（gas_color/oil_color/water_color，
    # 人工修改后直接生效）；OIL/OIL_POSSIBLE→油色, GAS/GAS_POSSIBLE→气色,
    # WATER→水色, DRY 保持灰
    _xw = _load_well_info_json(results)
    _fam_color = {
        'OIL':          str(_xw.get('oil_color') or '').strip() or '#1a9850',
        'OIL_POSSIBLE': str(_xw.get('oil_color') or '').strip() or '#1a9850',
        'GAS':          str(_xw.get('gas_color') or '').strip() or '#d73027',
        'GAS_POSSIBLE': str(_xw.get('gas_color') or '').strip() or '#d73027',
        'WATER':        str(_xw.get('water_color') or '').strip() or '#00a8f8',
        'DRY':          '#bdbdbd',
    }
    well = str(results.get('well_name', 'Unknown'))
    # 【2026-10-14 修复】调用方(logInt Step6/quicklook)传来的 output_dir 已是
    # 井目录(output/<井名>)，原无条件再追加井名致双嵌套 output/<井名>/<井名>/
    # (旧版PNG同样错位，PDF成为唯一交付物后暴露)——已带井名时不再追加
    if os.path.basename(os.path.normpath(str(output_dir))).lower() == well.lower():
        outdir = str(output_dir)
    else:
        outdir = os.path.join(output_dir, well)
    os.makedirs(outdir, exist_ok=True)

    d = data.copy().sort_values('MD').reset_index(drop=True)
    segs = _build_segments(d, min_thickness=min_thickness)
    if verbose:
        print('[交会图] 识别层段 %d 个' % len(segs))
        cnt = {}
        for s in segs:
            cnt[s['fluid']] = cnt.get(s['fluid'], 0) + 1
        for k, v in sorted(cnt.items()):
            print('        %-14s %3d 段  (%s)' % (FLUID_LABEL_CN.get(k, k), v, k))

    # 每个层段的代表点（取段中部，避免边界效应）
    xs, ys, ns, fs, tops, bots = [], [], [], [], [], []
    for s in segs:
        m = (d.MD >= s['top']) & (d.MD <= s['bot'])
        if not m.any():
            continue
        xs.append(s['cls'])
        ys.append(s['cls'])
        ns.append(s['no'])
        fs.append(s['fluid'])
        tops.append(s['top'])
        bots.append(s['bot'])

    paths = []
    # 【2026-10-14 只出一次 PDF】各交会图 PNG 为中间产物写临时目录，
    # 循环结束后合并为单文件多页 PDF 交付
    _xp_tmpdir = None

    # 【2026-10-10 图版化】交会图组合表可配：crossplots 参数（cppt.json 图版）
    # 未传时用内置 CROSSPLOTS（5 组：RT-PHI流体 / SW-PHI流体 / GR-DEN岩性 / GR-CNL岩性 / RT-VSH流体）
    _plots = crossplots or CROSSPLOTS
    _figsize_use = figsize or (11.5, 8.6)

    for _cp in _plots:
        if isinstance(_cp, dict):
            xc = _cp.get('x_curves') or []
            yc = _cp.get('y_curves') or []
            xlab = _cp.get('x_label') or ''
            ylab = _cp.get('y_label') or ''
            purpose = _cp.get('purpose') or ''
            mode = _cp.get('mode') or 'fluid'
        else:
            xc, yc, xlab, ylab, purpose, mode = _cp
        # 【R37 用户定案】面板级开关：包含非储层点——煤/碳质泥岩判别
        # 面板需要泥岩基线与煤/碳质泥岩点本身（默认交会图只绘储层数据）
        include_nonres = (bool(_cp.get('include_nonres'))
                          if isinstance(_cp, dict) else False)
        cx = _pick_column(d, xc)
        cy = _pick_column(d, yc)
        if cx is None or cy is None:
            if verbose:
                print('[交会图] 跳过 ' + str(purpose) + '（缺列: ' + str(cx) + ' / ' + str(cy) + '）')
            continue

        xlog = '对数' in xlab
        xv = pd.to_numeric(d[cx], errors='coerce')
        yv = pd.to_numeric(d[cy], errors='coerce')
        # 百分数化：SW/GR/VSH 若为 0-1 小数则乘 100
        for arr, cols in ((xv, xc), (yv, yc)):
            pass
        if xv.max(skipna=True) and xv.max(skipna=True) <= 1.01:
            xv = xv * 100
        if yv.max(skipna=True) and yv.max(skipna=True) <= 1.01:
            yv = yv * 100

        fig, ax = plt.subplots(figsize=_figsize_use)
        fig.subplots_adjust(top=0.885, bottom=0.085, left=0.085, right=0.975)

        # 【2026-10-15 用户定案】交会图只用储层数据——泥岩等非储层点不画
        # （此前灰色底色点已去除，INTERPRETATION∈{OIL,GAS,WATER,DRY,*_POSSIBLE}
        # 才上图；other 掩码仍用于岩性交会图 _res_mask 过滤）
        if include_nonres:
            other = pd.Series(False, index=d.index)   # 非储层点也上图
        else:
            other = d['INTERPRETATION'].map(classify_fluid) == 'OTHER'

        _seen = []
        if mode == 'lith' and lith_colors and 'LITHOLOGY' in d.columns:
            # 【2026-10-08 统一岩性符号】岩性交会图按 LITHOLOGY 着色，
            # 颜色来自 LITH_BG_COLORS —— 与岩性道/PROFILE道/
            # 图例完全同一套（一处一功能：颜色只维护一份）
            _liths = d['LITHOLOGY'].astype(str).str.lower().str.strip()
            _res_mask = ~other
            for lk in _liths[_res_mask].value_counts().index:
                m = (_liths == lk) & _res_mask
                if not m.any():
                    continue
                _seen.append(lk)
                ax.scatter(xv[m], yv[m], s=13,
                           c=lith_colors.get(lk, '#D3D3D3'),
                           alpha=0.80, lw=0.3, edgecolors='k',
                           label='%s (%s)' % ((lith_cn or {}).get(lk, lk), lk),
                           zorder=3)
        else:
            # 三类流体
            order = ['OIL', 'GAS', 'OIL_POSSIBLE', 'GAS_POSSIBLE', 'WATER', 'DRY']
            for fk in order:
                m = d['INTERPRETATION'].map(classify_fluid) == fk
                if not m.any():
                    continue
                ax.scatter(xv[m], yv[m], s=13, c=_fam_color[fk], alpha=0.80,
                           lw=0.3, edgecolors='k',
                           label='%s (%s)' % (FLUID_LABEL_CN[fk], fk), zorder=3)

        # 层号标注（按层段中点，深度递增向上排）
        ann = []
        for k, s in enumerate(segs):
            i = s['cls']
            xv_i, yv_i = xv.iloc[i], yv.iloc[i]
            if pd.isna(xv_i) or pd.isna(yv_i):
                continue
            if s['fluid'] == 'OTHER':
                continue
            ann.append((xv_i, yv_i, s['no'], s['fluid'], s['top'], s['bot']))
        for xv_i, yv_i, no, fk, tp, bt in ann:
            ax.annotate(str(no), (xv_i, yv_i), fontsize=7.5,
                        fontweight='bold', color='k', ha='center', va='center',
                        zorder=6,
                        bbox=dict(boxstyle='circle,pad=0.18', fc='white',
                                  ec=_fam_color[fk], lw=1.1, alpha=0.92))

        if xlog:
            ax.set_xscale('log')
        ax.set_xlabel(xlab, fontsize=11)
        ax.set_ylabel(ylab, fontsize=11)
        ax.grid(alpha=0.3, lw=0.5)

        # 【R197b】流体面板叠加油气水模板锚点（★）与约束条件虚线——
        # 图版即解释依据：三原则（距离/相似性/反向惩罚）+ 约束条件。
        _tpl_anchor_handles = []
        if mode == 'fluid':
            _pct_ax = ('%' in ylab)
            _is_rt_panel = '电阻率' in xlab
            _is_sw_panel = '含水饱和度' in xlab
            if fluid_templates:
                _anchor_xy = []
                for tk, tv in (fluid_templates or {}).items():
                    _c = _fam_color.get(tk, '#888888')
                    if _is_rt_panel and tv.get('RT'):
                        _ax_, _ay_ = float(tv['RT']), float(tv['PHI']) * 100.0
                    elif _is_sw_panel and tv.get('Sw'):
                        _ax_, _ay_ = float(tv['Sw']) * 100.0, float(tv['PHI']) * 100.0
                    else:
                        continue
                    ax.scatter(_ax_, _ay_, marker='*', s=200, c=_c,
                               edgecolors='k', linewidths=0.8, zorder=8)
                    ax.annotate(tk, (_ax_, _ay_), fontsize=7.5, color=_c,
                                ha='left', va='center', xytext=(4, 0),
                                textcoords='offset points', zorder=8)
                    _anchor_xy.append(tk)
                if _anchor_xy:
                    _tpl_anchor_handles.append(Line2D(
                        [0], [0], marker='*', color='w', markerfacecolor='#bbb',
                        markeredgecolor='k', markersize=12, label='模板锚点'))
            if fluid_constraints:
                _fc = fluid_constraints
                if _is_rt_panel:
                    _bl = __import__('matplotlib.transforms',
                                     fromlist=['blended_transform_factory']
                                     ).blended_transform_factory(
                        ax.transData, ax.transAxes)
                    for ck, cl in (('rt_gas', 'rt_gas'), ('rt_oil', 'rt_oil'),
                                   ('rt_water', 'rt_water')):
                        if _fc.get(cl):
                            cv = float(_fc[cl])
                            ax.axvline(cv, color='#666', ls='--', lw=1.0,
                                       alpha=0.8, zorder=2)
                            ax.text(cv, 0.01, ' %s' % cl, fontsize=7,
                                    color='#666', ha='left', va='bottom',
                                    transform=_bl, zorder=2)
                elif _is_sw_panel:
                    for ck, cl in (('sw_hc', 'sw_hc'), ('sw_deny', 'sw_deny')):
                        if _fc.get(cl):
                            ax.axvline(float(_fc[cl]) * 100.0, color='#666',
                                       ls='--', lw=1.0, alpha=0.8, zorder=2)
                    if _fc.get('por_hc'):
                        ax.axhline(float(_fc['por_hc']) * 100.0, color='#666',
                                   ls='--', lw=1.0, alpha=0.8, zorder=2)
                    ax.text(0.99, 0.02, '虚线: sw_hc/sw_deny/por_hc 约束',
                            transform=ax.transAxes, fontsize=7.5, color='#666',
                            ha='right', va='bottom')
                elif _pct_ax:
                    pass

        # 【R41 用户定案】岩性面板（含全部数据，可能有饱和坏点）用稳健截轴；
        # 流体面板（只绘储层数据）维持单次分位截断
        if mode == 'lith':
            ax.set_xlim(_pct_robust(xv, 0.5, 99.5))
            ax.set_ylim(_pct_robust(yv, 0.5, 99.5))
        else:
            ax.set_xlim(_pct(xv, 0.5, 99.5))
            ax.set_ylim(_pct(yv, 0.5, 99.5))

        # 右侧层段清单
        txt = _segment_table(segs, d, xv, yv, depth_unit)
        ax.text(1.012, 0.5, txt, transform=ax.transAxes, fontsize=7.2,
                va='center', ha='left', family=cjk_table_family(),
                bbox=dict(boxstyle='round,pad=0.5', fc='#fbfbfb', ec='#999'))

        # 图例按 mode 分支：【2026-10-08 统一岩性符号】lith 模式用方形+岩性色
        # （与综合图岩性道/PROFILE道同一套 LITH_BG_COLORS），流体模式保持原样
        if mode == 'lith' and _seen:
            handles = [Line2D([0], [0], marker='s', color='w',
                              markerfacecolor=lith_colors.get(k, '#D3D3D3'),
                              markeredgecolor='k', markersize=9,
                              label='%s (%s)' % ((lith_cn or {}).get(k, k), k))
                       for k in _seen]
            _legend_title = '岩性'
        else:
            handles = [Line2D([0], [0], marker='o', color='w',
                              markerfacecolor=_fam_color[k],
                              markeredgecolor='k', markersize=9, label=FLUID_LABEL_CN[k])
                       for k in FLUID_COLOR if k in cnt]
            handles += _tpl_anchor_handles
            _legend_title = '流体类型'
        ax.legend(handles=handles, loc='upper left', fontsize=8.5,
                  title=_legend_title, title_fontsize=9, framealpha=0.92)

        fig.suptitle('%s  %s' % (well, purpose), fontsize=14, y=0.975)
        if mode == 'lith':
            _note = ('点色 = 岩性（与综合图岩性道同一套图例颜色）；'
                     '圆圈内数字为层号（自上而下）')
        else:
            _note = ('油 = 深绿，气 = 红，水 = 蓝；圆圈内数字为层号（自上而下）；'
                     '★=油气水模板锚点，虚线=约束条件【解释依据：距离/相似性/反向惩罚三原则】')
        fig.text(0.5, 0.935, _note,
                 ha='center', fontsize=9.5, color='#444')
        fig.text(0.5, 0.912,
                 '数据源：%s　层段最小厚度 %.1f %s　共 %d 个可解释层段'
                 % (cx, min_thickness, depth_unit, len(segs)),
                 ha='center', fontsize=8.5, color='#777')

        ts = results.get('timestamp') or _now()
        # 文件名带轴名，避免同"用途"的多个交会图相互覆盖
        slug = '%s-%s' % (purpose.split('：')[0], '%s_vs_%s' % (cx, cy))
        slug = ''.join(ch if ch.isalnum() or ch in '-_.' else '_'
                       for ch in slug)
        fn = '%s_fluid_crossplot_%s_%s.png' % (well, slug, ts)
        # 【2026-10-14 只出一次 PDF】PNG 写临时目录（中间产物）
        if _xp_tmpdir is None:
            _xp_tmpdir = tempfile.mkdtemp(prefix='%s_xplot_' % well)
        p = os.path.join(_xp_tmpdir, fn)
        fig.savefig(p, dpi=dpi, bbox_inches='tight')
        plt.close(fig)
        paths.append(p)
        if verbose:
            logger.debug('[交会图] %s 中间图已生成: %s',
                         purpose, os.path.basename(p))

    # ---- 【2026-10-14 只出一次 PDF】合并为单文件多页 PDF ----
    # 页面尺寸 = 各交会图 px/dpi*72pt 物理尺寸（与综合图/快速解释图同口径）
    _pdf_out = None
    try:
        import fitz as _fitz
        from PIL import Image as _PILx
        _PILx.MAX_IMAGE_PIXELS = None
        _pdf_out = os.path.join(outdir, '%s_crossplot_%s.pdf' % (well, ts))
        _doc = _fitz.open()
        for _p in paths:
            if not _p or not os.path.exists(_p):
                continue
            _imx = _PILx.open(_p)
            _wpx, _hpx = _imx.size
            _imx.close()
            _wp = _wpx * 72.0 / float(dpi or 150)
            _hp = _hpx * 72.0 / float(dpi or 150)
            _pg = _doc.new_page(width=_wp, height=_hp)
            _pg.insert_image(_fitz.Rect(0, 0, _wp, _hp), filename=_p)
        if _doc.page_count:
            _doc.save(_pdf_out, deflate=True)
            _doc.close()
        else:
            _doc.close()
            _pdf_out = None
    except Exception as _pe:
        logger.warning('交会图 PDF 合并失败(保留PNG): %s', _pe)
        _pdf_out = None
    if _pdf_out:
        # PDF 成功：中间 PNG 随临时目录一并删除，只交付一个 PDF
        shutil.rmtree(_xp_tmpdir, ignore_errors=True) if _xp_tmpdir else None
        paths = [_pdf_out]
        if verbose:
            print('[交会图] 已保存: %s' % _pdf_out)
    else:
        # PDF 失败兜底：中间 PNG 移入输出目录，避免零交付
        _moved = []
        for _p in paths:
            try:
                if _p and os.path.exists(_p):
                    _dst = os.path.join(outdir, os.path.basename(_p))
                    shutil.move(_p, _dst)
                    _moved.append(_dst)
            except Exception:
                pass
        if _moved:
            paths = _moved
            if verbose:
                print('[交会图] PDF 生成失败, 已保留 PNG %d 张' % len(paths))

    return paths


def enhance_visualization(data, results, gas_data=None,
                          output_dir=None, depth_unit='ft'):
    """logInt 的一站式扩展：深度单位适配 + 流体交会图。

    在 logInt 的可视化步骤后调用即可（见 logInt 中 visualize_all 扩展点）。
    """
    out = output_dir or results.get('output_dir', 'output')
    setup_chinese_font()
    patch_depth_unit(depth_unit)
    return visualize_fluid_crossplots(
        data, results, output_dir=out, depth_unit=depth_unit,
        gas_data=gas_data)


def visualize_fluid(data, results, output_dir=None, gas_data=None,
                    depth_unit='auto', min_thickness=3.0,
                    fluid_templates=None, fluid_constraints=None):
    """logvis 的流体交会图入口（功能已于 2026-10-14 原生并入本模块）。

    【2026-10-08 统一岩性符号】岩性交会图的着色/图例传 入 LITH_BG_COLORS
    （与岩性道/PROFILE道/图头图例同一套颜色）与 logInt.LITHOLOGY_RULES
    的中文岩性名。logInt 顶层 import 本模块，故这里必须延迟 import 防循环。
    【R197b】fluid_templates/fluid_constraints 未传时自动从 logInt 取默认
    模板与激活截止值——每口井的油气水图版都带解释依据（模板锚点+约束线）。
    """
    setup_chinese_font()
    if depth_unit and str(depth_unit).lower() in ('m', 'ft'):
        patch_depth_unit(str(depth_unit).lower())
    out = output_dir or results.get('output_dir', 'output')
    # 岩性统一符号传参（延迟 import 避免与 logInt 循环导入）
    _lith_colors = LITH_BG_COLORS
    _lith_cn = {}
    try:
        from logInt import LITHOLOGY_RULES
        _lith_cn = {r['key']: r['cn'] for r in LITHOLOGY_RULES if 'cn' in r}
    except Exception as _e:
        logger.debug('读取 LITHOLOGY_RULES 中文岩性名失败: %s', _e)
    _lith_cn.setdefault('volcanic', '火山岩')
    _lith_cn.setdefault('basalt', '玄武岩')
    # 【R197b】油气水模板锚点 + 约束条件（解释依据入图）
    if fluid_templates is None or fluid_constraints is None:
        try:
            from logInt import (FLUID_TEMPLATES_DEFAULT as _FTD,
                                get_active_cutoffs as _gac)
            _ftpl = fluid_templates or dict(_FTD)
            _fcon = fluid_constraints or dict(_gac())
        except Exception as _e:
            logger.debug('读取油气水模板/截止值失败: %s', _e)
            _ftpl = fluid_templates
            _fcon = fluid_constraints
    else:
        _ftpl, _fcon = fluid_templates, fluid_constraints
    # 【2026-10-10 图版化】交汇图直接调用 templates/cppt.json 图版：
    # crossplots（组合表）/ figure.figsize / figure.dpi / min_thickness 可配
    _tpl = load_plot_template('cppt') or {}
    _tpl_fig = _tpl.get('figure') or {}
    _crossplots = _tpl.get('crossplots') or None
    _figsize = _tpl_fig.get('figsize') or None
    _dpi = _tpl_fig.get('dpi') or None
    _mt = _tpl.get('min_thickness')
    if isinstance(_mt, (int, float)):
        min_thickness = float(_mt)
    return visualize_fluid_crossplots(
        data, results, output_dir=out, depth_unit=depth_unit or 'ft',
        gas_data=gas_data, min_thickness=min_thickness,
        lith_colors=_lith_colors, lith_cn=_lith_cn,
        crossplots=_crossplots, figsize=_figsize, dpi=_dpi,
        fluid_templates=_ftpl, fluid_constraints=_fcon)


# ============================================================================
# 【R81 合并自 logsys/logview/track_spec.py】
# ============================================================================

"""道（track）与曲线（curve）的配置数据结构 + 布局解析。

【R80 交互绘图（logvis）】
本模块是**道布局的唯一解析入口**，同时供两类消费方使用：
  1. 静态出图（logvis.py 的快速图 / 综合图）；
  2. 交互画布（logvis 内的多道交互测井图）。
两者共用同一套解析逻辑，杜绝"交互画布与甲方交付图版式分叉"。

原则（沿用手册 §0.3「单一裁决/单一来源」）：
- **模板是布局的唯一源头**：`templates/<kind>.json` 的 `track.layout`；
- 代码里的 FALLBACK_LAYOUT 只是**模板缺失时的兜底**，数值逐一对齐
  `logvis.py` 的两处硬编码（quicklook / composite），保证老模板出图像素级不变；
- 解析结果带 `from_template` 标志，出图时打日志说明布局来源，
  避免再出现"改了模板没反应还不知道为什么"。

字段命名对齐 templates/*.json 现有风格（英文小写下划线）。
"""


# --------------------------------------------------------------------------
# 道 ID → 显示条件。None 表示无条件显示；字符串键表示依赖该运行时标志。
# --------------------------------------------------------------------------
TRACK_CONDITIONS = {
    'RES_TRAD':  'has_res_trad',
    'RES_ARRAY': 'has_res_array',
    'GAS':       'has_gas',
    'CALIB':     'has_calib',
    # 【R196 2026-12-25 3-SPS-111D】核磁道：有 MR 交付曲线（MBVM/MPHE/MPHS）
    # 才开道——综合图带入核磁解释结果（用户要求）
    'NMR':       'has_nmr',
}

#: 硬编码兜底布局：与 logvis.py 中 quicklook / composite 两处构造逐一对齐。
#: 仅当模板缺失 track.layout 时使用，保证老模板出图结果完全不变。
#: 注意：quicklook 默认不再含 POR2（PHI_DISP 已在第5道重复绘制）
#: 与 CALIB（3-SPS-109 无 XRD/XRF/CORE 曲线，空道应舍去）。
FALLBACK_LAYOUT: dict[str, list] = {
    'qlpt': [
        ('LITHO', 1.2),
        ('RES_TRAD', 1.4),
        ('RES_ARRAY', 1.4),
        ('POR', 1.0),
        ('DEPTH', 0.30),
        ('SW', 0.6),
        ('GAS', 'gas'),
        ('PROFILE', 1.0),
        ('INTERP', 0.42),
    ],
    'cmpt': [
        ('LITHO', 1.0),
        ('RES_TRAD', 1.4),
        ('RES_ARRAY', 1.4),
        ('POR', 1.25),
        ('DEPTH', 0.5),
        ('SWPOR', 1.0),
        ('NMR', 1.0),
        ('GAS', 'gas'),
        ('LITHO_FILL', 1.0),
        ('FACIES', 1.0),
        ('PROFILE', 1.0),
        ('INTERP', 1.0),
    ],
}

#: 道 ID → 中文道名（道头显示）
TRACK_NAMES = {
    'FORM':       '地层道',
    'LITHO':      '岩性道',
    'RES_TRAD':   '电阻率道(传统)',
    'RES_ARRAY':  '电阻率道(阵列)',
    'POR':        '孔隙度道',
    'DEPTH':      '深度道',
    'SW':         '含水饱和度道',
    'SWPOR':      '含水饱和度道',
    'POR2':       '孔隙度道(2)',
    'CALIB':      '标定道',
    'NMR':        '核磁道',
    'GAS':        '气测道',
    'PROFILE':    '剖面道',
    'LITHO_FILL': '岩性填充道',
    'FACIES':     '沉积相道',
    'INTERP':     '解释结论道',
}

#: 道 ID → 绘制类型与默认候选曲线。
#: 只描述"道怎么画"，不描述"有哪些道、多宽"——后者由 resolve_track_layout 解析。
TRACK_KINDS = {
    'LITHO':      ('lithology',      []),
    'RES_TRAD':   ('curve',          ['RT', 'LLD', 'MSFL']),
    'RES_ARRAY':  ('curve',          ['AT10', 'AT20', 'AT30', 'AT60', 'AT90']),
    'POR':        ('curve',          ['DEN', 'NPHI', 'AC']),
    'DEPTH':      ('depth',          []),
    'SW':         ('curve',          ['Sw']),
    'SWPOR':      ('curve',          ['Sw']),
    'POR2':       ('curve',          ['porosity']),
    'CALIB':      ('curve',          []),
    # 【R196】核磁道：MR 交付曲线 MBVM(可动)/MPHS(总孔隙度)/PERM(渗透率)；
    # MPHE 与 PHI 高度重复（PHIE←MPHE）不入道
    'NMR':        ('curve',          ['MBVM', 'MPHS', 'PERM']),
    'GAS':        ('gas',            ['TG']),
    'PROFILE':    ('profile',        []),
    'LITHO_FILL': ('lithology',      []),
    'FACIES':     ('facies',         []),
    'INTERP':     ('interpretation', []),
}

#: 道 ID → 期望的曲线族（按族挑曲线是 Techlog 的做法：族优先于固定列名）。
#: 固定列名候选为空时，用这里的族回退。
TRACK_FAMILY_HINTS = {
    'RES_TRAD':   ('深电阻率', '浅电阻率', '电阻率', '侵入带电阻率'),
    'RES_ARRAY':  ('阵列电阻率',),
    'POR':        ('孔隙度', '有效孔隙度'),
    'POR2':       ('孔隙度', '有效孔隙度'),
    'SW':         ('含水饱和度',),
    'SWPOR':      ('含水饱和度', '孔隙度'),
    'GAS':        ('总烃', '气测'),
    'CALIB':      ('岩心', '取心'),
}

#: 道 ID → 列名子串候选（族也匹配不到时用；子串为不区分大小写包含匹配）
TRACK_NAME_PATTERNS = {
    'RES_ARRAY':  ('AT10', 'AT20', 'AT30', 'AT60', 'AT90', 'AF10', 'M2R'),
    'GAS':        ('TG', 'GAS'),
    'CALIB':      ('CORE', 'XRD', 'XRF', 'CALC'),
}


def _pick_by_family(track_id: str, columns, column_family: dict | None,
                    limit: int = 3) -> list[str]:
    """按族挑默认曲线（族名取自 project_model.classify_variable）。"""
    if not column_family:
        return []
    hints = TRACK_FAMILY_HINTS.get(track_id) or ()
    if not hints:
        return []
    by_family: dict[str, list[str]] = {}
    for col, fam in column_family.items():
        if fam:
            by_family.setdefault(fam, []).append(col)
    out: list[str] = []
    for fam in hints:
        for col in sorted(by_family.get(fam, [])):
            if col not in out:
                out.append(col)
            if len(out) >= limit:
                return out
    return out


def _pick_by_pattern(track_id: str, columns, limit: int = 3) -> list[str]:
    """按列名子串挑默认曲线（族匹配不到时的最后回退）。"""
    pats = TRACK_NAME_PATTERNS.get(track_id) or ()
    if not pats:
        return []
    out: list[str] = []
    for col in columns:
        up = str(col).upper()
        if any(p.upper() in up for p in pats):
            if col not in out:
                out.append(col)
            if len(out) >= limit:
                break
    return out


# 【R192】密度 / 中子族：这两族凑成一对时，道头合并成一行"交会刻度"
DN_FAMILY = {'DEN': 'den', 'RHOB': 'den', 'ZDEN': 'den', 'RHOZ': 'den',
             'CNL': 'neu', 'NPHI': 'neu', 'TNPH': 'neu', 'CNCF': 'neu'}


def dn_family(column: str) -> str:
    """列名 → 'den' / 'neu' / ''（道头合并交会行与叠加刻度预设共用）。"""
    return DN_FAMILY.get(str(column or '').strip().upper(), '')


@dataclass
class CurveSpec:
    """道内一条曲线的绘制规格。"""
    column: str                      # DataFrame 列名，如 'GR' / 'RT' / 'Sw'
    label: str = ''                  # 道头显示名（空则用 column）
    color: str = ''                  # 空 = 取变量库该分支变量的默认色
    linestyle: str = '-'
    linewidth: float = 0.9
    scale: str = 'lin'               # 'lin' | 'log'
    xmin: float | None = None        # None = 自动（百分位）
    xmax: float | None = None
    fill_to: float | None = None     # 填充到该 x 值（如 Vsh 填到 0）
    fill_color: str | None = None
    # 【R189】两曲线之间填充（对齐 TechLog fill）：对端曲线 + 填充方式
    fill_to_curve: str = ''          # 对端曲线列名；'' = 不按曲线填（仍可用 fill_to 填常量边）
    fill_mode: str = 'solid'         # solid | cross | gradient | by_curve | hatch
    fill_color2: str = ''            # 第二色：cross 的另一侧 / gradient 的终点色
    fill_alpha: float = 0.25         # 填充透明度
    fill_curve: str = ''             # by_curve：按哪条曲线取值上色（第三条曲线）
    fill_cmap: str = 'jet'           # by_curve 的色标
    fill_hatch: str = '///'          # hatch：网纹图案
    fill_bands: int = 24             # gradient / by_curve 的纵向分段数
    # 【R177】道内横向占位（0–1，占道宽比例）：x0<x1；默认整道 0..1（多曲线叠绘）
    x0: float = 0.0
    x1: float = 1.0
    # 【R195】显示滤波（对齐 TechLog curve filter）：只改画法，不动数据与成果
    smooth: int = 0                  # 平滑窗口点数；0/1=关，偶数自动+1（3–31）
    smooth_mode: str = 'mean'        # mean 均值平滑 | median 中值去尖峰
    # 【R195】截止线（对齐 TechLog cutoff）：道内竖线 + 超限充填
    # [{value, color, style, fill(none|right|left|between), alpha, label}, ...]
    cutoffs: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> 'CurveSpec':
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in (d or {}).items() if k in known})


@dataclass
class TrackSpec:
    """一道（track）的配置。"""
    id: str                          # 'LITHO' / 'RES_TRAD' / 'POR' / 'DEPTH' ...
    name: str = ''                   # 中文道名，道头显示
    kind: str = 'curve'              # curve|lithology|depth|interpretation|profile|gas|facies
    width: float = 1.0
    curves: list[CurveSpec] = field(default_factory=list)
    array_key: str = ''              # 【R82】二维数据键（kind 为 nmr/waveform/image 时）
    show_grid: bool = True
    header_lines: int = 3            # 道头占几行文字高度
    # 【R120】深度道比例尺：分母（1:N）与主刻度间距；0=自动（公制 1:200 / 英制 1:240）
    depth_scale_den: float = 0.0
    depth_step: float = 0.0
    #: 启停：True/False 显式开关，'auto' 按运行时标志判定（沿用模板 reg_tracks 既有约定）
    enabled: bool | str = 'auto'
    # 【R168】归一化堆叠（kind='profile'）：True 时逐深度把各分量归一到 100% 再横向堆叠
    normalize: bool = True
    # 【R168】注释道（kind='note'）：[{md, text, x(0~1), style}]，符号与文字按深度锚定
    notes: list = field(default_factory=list)
    # 【R167】波形道（kind='waveform'）：变密度底图 + 线状波形叠加
    wiggle: bool = True              # 是否叠加线状波形（False=只看变密度图）
    wiggle_gain: float = 1.0         # 波形增益（1.0=道宽约一个采样间隔）
    wiggle_polarity: str = 'normal'  # normal | reverse（反转极性）
    wiggle_max: int = 40             # 窗口内最多画几道，按深度均匀抽取

    def to_dict(self) -> dict:
        d = asdict(self)
        d['curves'] = [c.to_dict() for c in self.curves]
        return d

    @classmethod
    def from_dict(cls, d: dict) -> 'TrackSpec':
        cs = [CurveSpec.from_dict(c) for c in (d or {}).get('curves', [])]
        known = {f for f in cls.__dataclass_fields__}
        kw = {k: v for k, v in (d or {}).items() if k in known and k != 'curves'}
        return cls(curves=cs, **kw)


# 【R168】道类型统一：按 TechLog 口径收敛成八类，旧 kind 全部走别名映射，
# 旧模板/旧 json 不改字段即可继续用。
TRACK_KIND_CANON = ('curve', 'depth', 'zone', 'array', 'nmr', 'lith', 'profile', 'note')
TRACK_KIND_ALIAS = {
    'curve': 'curve', 'depth': 'depth', 'zone': 'zone', 'array': 'array',
    'nmr': 'nmr', 'lith': 'lith', 'profile': 'profile', 'note': 'note',
    'lithology': 'lith', 'facies': 'zone', 'interpretation': 'zone',
    'gas': 'curve', 'image': 'array', 'waveform': 'array',
    'porosity': 'curve', 'resistivity': 'curve',
    'annotation': 'note', 'text': 'note',
}
TRACK_KIND_CN = {
    'curve': '常规道', 'depth': '深度道', 'zone': '分层道', 'array': '二维数组道',
    'nmr': '核磁谱道', 'lith': '岩性道', 'profile': '合成变量道', 'note': '注释道',
}


def canonical_track_kind(kind: str) -> str:
    """旧 kind → 八类规范名；未知类型按常规道处理。"""
    return TRACK_KIND_ALIAS.get(str(kind or 'curve').strip().lower(), 'curve')


def resolve_track_layout(tpl, kind: str, flags: dict, gas_track_width: float = 1.0):
    """解析出道布局：[(道ID, 宽度float), ...]。

    参数
    ----
    tpl   : logvis.load_plot_template(kind) 的返回（可为 None）
    kind  : 'qlpt'（快速解释）| 'cmpt'（综合图）
    flags : {'has_res_trad': bool, 'has_res_array': bool, 'has_gas': bool}
            运行时可用道判定，对应代码里的 trad_res_cols / array_res_cols / has_gas
    gas_track_width : 气测道实算宽度，用于替换模板里的 "gas" 占位

    优先级
    ------
    模板 track.layout（有效项）→ FALLBACK_LAYOUT[kind]（应急兜底）

    约定
    ----
    width 可为数字，或字符串 "gas"（表示用 gas_track_width 实算值）；
    enabled 可为 true/false，或 "auto"（按 flags 判定，缺省即 auto）。
    """
    cfg = ((tpl or {}).get('track') or {}).get('layout')
    raw = cfg if isinstance(cfg, list) and cfg else FALLBACK_LAYOUT.get(kind, [])
    from_template = isinstance(cfg, list) and bool(cfg)

    out: list[tuple[str, float]] = []
    for it in raw:
        if isinstance(it, dict):
            tid = it.get('id')
            width = it.get('width', 1.0)
            enabled = it.get('enabled', 'auto')
        else:                       # 兜底布局是 (id, width) 元组
            if not it:
                continue
            tid, width, enabled = it[0], it[1], 'auto'
        if not tid:
            continue
        # enabled: false → 显式关闭；true → 强制开启；auto → 按运行时标志判定
        if enabled is False:
            continue
        if enabled == 'auto':
            cond = TRACK_CONDITIONS.get(tid)
            if cond and not (flags or {}).get(cond):
                continue
        if width == 'gas':
            if not (flags or {}).get('has_gas'):
                continue
            width = gas_track_width
        try:
            out.append((str(tid), float(width)))
        except (TypeError, ValueError):
            continue

    if not out:                     # 模板写了但全被禁用 → 回落兜底
        return resolve_track_layout(None, kind, flags, gas_track_width)[0], False
    return out, from_template


def _default_scale(column: str, column_family: dict | None) -> str:
    """默认曲线刻度：电阻率族用对数，其余线性。

    电阻率动态范围可达 0.2~5000 ohm.m，线性轴会把整条曲线压成一条平线。
    """
    fam = (column_family or {}).get(column) or ''
    if '电阻率' in fam or '电导率' in fam:
        return 'log'
    return 'lin'


def build_tracks(tpl, kind: str, flags: dict, gas_track_width: float = 1.0,
                 available_columns=None, curve_overrides=None,
                 column_family=None) -> list[TrackSpec]:
    """从模板解析布局 → 组装成 TrackSpec 列表。

    与 logvis 静态出图调用同一个 resolve_track_layout，
    因此交互画布与甲方交付图的道顺序、道宽、启停状态永远一致。

    curve_overrides : {track_id: [CurveSpec, ...]} —— 交互态用户手工增减的曲线，
                      优先于模板/默认曲线。
    column_family   : {列名: 族显示名} —— 用于按族挑默认曲线（缺省则只认固定列名）。
    """
    layout, _from_tpl = resolve_track_layout(tpl, kind, flags, gas_track_width)
    track_cfg = ((tpl or {}).get('track') or {})
    defs = track_cfg.get('track_defs') or {}
    names = {}
    for t in (track_cfg.get('layout') or []):
        if isinstance(t, dict) and t.get('id'):
            names[t['id']] = t.get('name')
    cols = set(available_columns or [])
    overrides = curve_overrides or {}

    out: list[TrackSpec] = []
    for tid, width in layout:
        d = defs.get(tid, {}) or {}
        tk, default_curves = TRACK_KINDS.get(tid, ('curve', []))
        if tid in overrides:
            curves = list(overrides[tid])
        else:
            curves = [CurveSpec(**c) for c in (d.get('curves') or [])]
            if not curves:
                # 模板未定义曲线 → ①固定列名候选 ②按族 ③按列名子串
                picked = [c for c in default_curves if not cols or c in cols]
                if not picked:
                    picked = _pick_by_family(tid, available_columns or [],
                                             column_family)
                if not picked:
                    picked = _pick_by_pattern(tid, available_columns or [])
                curves = [CurveSpec(column=c, scale=_default_scale(c, column_family))
                          for c in picked]
        # 【R114/R115】未指定颜色 → 变量库分支色；道头显示名用标准写法（So/Sg/Sw）
        for c in curves:
            if not c.color:
                c.color = vc.variable_color(c.column)
            if not c.label:
                c.label = (vc.classify(c.column).get('display_key')
                           or c.column)
        # 【R119】同一条道内不出现两条同色曲线（阵列/气测组分自动分色）
        assign_distinct_curve_colors(curves)
        out.append(TrackSpec(
            id=tid,
            name=names.get(tid) or d.get('name') or TRACK_NAMES.get(tid, tid),
            kind=d.get('kind', tk),
            width=width,
            curves=curves,
            show_grid=d.get('show_grid', True),
        ))
    return out


def default_quicklook_tracks(available_columns=None) -> list[TrackSpec]:
    """模板完全不可用时的最后兜底（快速图版式）。"""
    return build_tracks(
        None, 'qlpt',
        {'has_res_trad': True, 'has_res_array': False, 'has_gas': False},
        available_columns=available_columns)


def default_composite_tracks(available_columns=None) -> list[TrackSpec]:
    """模板完全不可用时的最后兜底（综合图版式）。"""
    return build_tracks(
        None, 'cmpt',
        {'has_res_trad': True, 'has_res_array': False, 'has_gas': False},
        available_columns=available_columns)


def tracks_to_dicts(tracks) -> list[dict]:
    """TrackSpec 列表 → 可 JSON 化的 dict 列表（供模板/工程文件持久化）。"""
    return [t.to_dict() for t in tracks]


def save_static_logvis_layout(well_name: str, output_dir, data, quicklook: bool,
                              tpl=None, overwrite: bool = False) -> str:
    """【R118/R144】解释图（快速图/综合图）出图时落一份 logvis 可编辑布局。

    R144 用户要求：**每次出图除 PDF 外都要有 logvis 可编辑格式**。
    策略：
      - 首次出图写 `<井>logvis.json`；
      - 已有 `<井>logvis.json`（用户可能在 logvis 里手工改过）不覆盖，
        而是另存一份带时间戳的 `<井>logvis_YYYYMMDD_HHMMSS.json`，
        保证本次 PDF 对应一份可继续编辑、出正式图的工程；
      - `overwrite=True` 时才直接覆盖基础布局。
    布局包含道/曲线/刻度、图头、页脚开关、网格和标注，可直接在 logvis 打开。
    """
    try:
        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        base_path = out / f'{well_name}{LAYOUT_FILE_SUFFIX}'
        path = base_path
        if base_path.exists() and not overwrite:
            from datetime import datetime as _dt
            path = out / f'{well_name}logvis_{_dt.now().strftime("%Y%m%d_%H%M%S")}.json'
            logger.info('已有用户可编辑布局，保留 %s；本次出图另存 %s',
                        base_path.name, path.name)
        cols_obj = getattr(data, 'columns', None)
        cols = list(cols_obj) if cols_obj is not None else []
        flags = {
            'has_res_trad': bool(_any_col(cols, ['RT', 'LLD', 'MSFL', 'RTD', 'ILD'])),
            'has_res_array': bool(_any_col(cols, ['AT10', 'AT20', 'AT30', 'AT60', 'AT90',
                                                  'M2R1', 'AF10'])),
            'has_gas': bool(_any_col(cols, ['TG', 'C1TG', 'GAS', 'TOTAL_GAS'])),
            'has_nmr': bool(_any_col(cols, ['MBVM', 'MPHE', 'MPHS'])),
            'has_calib': bool(_any_col(cols, ['XRD_CAL', 'XRD_DOL', 'XRD_QTZ',
                                              'XRF_AL', 'CORE_LITH',
                                              'CALC_LIME_CO2', 'CALC_DOL_CO2'])),
        }
        kind = 'qlpt' if quicklook else 'cmpt'
        tracks = build_tracks(tpl if tpl is not None else load_plot_template(kind),
                              kind, flags, available_columns=cols)
        if not tracks:
            return ''
        payload = {
            'well_name': well_name,
            'kind': kind,
            'tracks': tracks_to_dicts(tracks),
            'shapes': [],
        }
        # 【R144】网格设置随布局落盘，logvis 打开即为出图时的网格
        try:
            payload['grid'] = GridSpec().to_dict()
        except Exception:
            payload['grid'] = {}
        # 【R122】首次出图也带一份可编辑图头（读同目录 <井>info.json）
        try:
            info = {}
            p_info = out / f'{well_name}info.json'
            if p_info.exists():
                info = json.loads(p_info.read_text(encoding='utf-8-sig'))
            payload['header'] = default_header_block(
                info if isinstance(info, dict) else {}, kind, well_name, 'm').to_dict()
        except Exception:
            payload['header'] = default_header_block({}, kind, well_name, 'm').to_dict()
        # 【R125】页脚=道头区复制，默认关闭；用户打开后随布局保存
        try:
            payload['footer'] = default_footer_block(info, well_name).to_dict()
        except Exception:
            payload['footer'] = default_footer_block({}, well_name).to_dict()
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        logger.info('logvis 可编辑布局已保存: %s', path)
        return str(path)
    except Exception as e:
        logger.warning('logvis 可编辑布局保存失败（不影响出图）: %s', e, exc_info=True)
        return ''


_LEGACY_AUTO_COLORS = {'#1f77b4', '#ff0000', '#00ff00'}

# 【R119】一道多曲线（阵列 AT/M2R、气测 C1/C2/TG 等）自动配色：
# 优先保留变量库给的首选色，若与道内已有曲线撞色，就按这组高对比色板取下一个。
AUTO_CURVE_PALETTE = (
    '#1f77b4', '#ff7f0e', '#2ca02c', '#d62728',
    '#9467bd', '#8c564b', '#e377c2', '#17becf',
    '#bcbd22', '#7f7f7f', '#393b79', '#637939',
    '#8c6d31', '#843c39', '#7b4173', '#3182bd',
)


def _color_key(color) -> str:
    return str(color or '').strip().lower()


def _next_distinct_curve_color(curves, preferred: str = '') -> str:
    """给一条曲线选颜色：首选色空闲就用，撞色则从高对比色板取未用色。"""
    used = {_color_key(getattr(c, 'color', '')) for c in (curves or [])}
    used.discard('')
    p = _color_key(preferred)
    if p and p not in used:
        return preferred
    for cand in AUTO_CURVE_PALETTE:
        if cand.lower() not in used:
            return cand
    # 色板也用完：按黄金角生成一个稳定、可区分的 HSV 色
    i = max(len(used), 1)
    r, g, b = colorsys.hsv_to_rgb((i * 0.61803398875) % 1.0, 0.62, 0.86)
    return '#%02x%02x%02x' % (int(r * 255), int(g * 255), int(b * 255))


def assign_distinct_curve_colors(curves) -> int:
    """【R119】保证同一道内每条曲线颜色不同（保留首个占用该色的曲线）。

    返回被改色的曲线数。用于自动生成道、载入旧布局和拖入新曲线三个入口。
    """
    changed = 0
    seen = set()
    for c in curves or []:
        cur = _color_key(getattr(c, 'color', ''))
        if cur and cur not in seen:
            seen.add(cur)
            continue
        c.color = _next_distinct_curve_color(
            [x for x in curves if x is not c], cur)
        seen.add(_color_key(c.color))
        changed += 1
    return changed


def _adopt_variable_colors(tracks) -> int:
    """【R114】把旧版占位默认色（蓝/红/绿）换成变量库分支默认色。

    只迁移历史自动配色，手工选过的其它颜色原样保留；返回迁移条数。
    """
    n = 0
    for t in tracks or []:
        for c in getattr(t, 'curves', []) or []:
            old = str(getattr(c, 'color', '') or '').lower()
            if old not in _LEGACY_AUTO_COLORS:
                continue
            new = vc.variable_color(getattr(c, 'column', '') or '')
            if new and new.lower() != old:
                c.color = new
                n += 1
    return n


def tracks_from_dicts(items) -> list[TrackSpec]:
    """dict 列表 → TrackSpec 列表（旧默认色自动改用变量库颜色）。"""
    tracks = [TrackSpec.from_dict(it) for it in (items or [])]
    # 【R128】深度道必须有道名；空名布局载入时自动补默认名
    for t in tracks:
        if getattr(t, 'kind', '') == 'depth' and not (t.name or '').strip():
            t.name = TRACK_NAMES.get(t.id, t.id)
    _adopt_variable_colors(tracks)
    # 【R119】旧布局里同道同色的阵列/气测组分，载入时也自动分开
    for t in tracks:
        assign_distinct_curve_colors(getattr(t, 'curves', []))
    return tracks


# ============================================================================
# 【R81 合并自 logsys/logview/decimate.py】
# ============================================================================

"""深度视窗内的包络降采样。

【R80 交互绘图】
测井曲线的尖峰（薄层、扩径、煤层响应）是关键地质信息，
**均值抽稀会抹平**，必须取 min/max 包络。

目标：把 4 万行数据压到 ~2×画布像素高度的点数，且保留尖峰。
"""



def envelope_decimate(values, n_bins: int):
    """返回 (抽稀后的值数组, 对应的原始索引数组)。

    每个 bin 取 min 和 max 两点，并按原始先后顺序排列，
    保证连线形状忠实于原曲线的包络。
    全 NaN 的 bin 跳过（不产生伪值）。
    """
    v = np.asarray(values, dtype=float)
    n = v.size
    if n_bins <= 0 or n <= n_bins * 2:
        idx = np.arange(n)
        return v, idx

    edges = np.linspace(0, n, n_bins + 1).astype(int)
    out_v: list[float] = []
    out_i: list[int] = []
    for a, b in zip(edges[:-1], edges[1:]):
        if b <= a:
            continue
        seg = v[a:b]
        if seg.size == 0:
            continue
        finite = seg[~np.isnan(seg)]
        if finite.size == 0:
            continue                      # 全 NaN 的 bin 跳过，不产生伪值
        with np.errstate(invalid='ignore'):
            seg2 = np.where(np.isnan(seg), np.nan, seg)
            imin = int(np.nanargmin(seg2))
            imax = int(np.nanargmax(seg2))
        for k in sorted({imin, imax}):
            out_v.append(seg[k])
            out_i.append(a + k)
    if not out_v:
        idx = np.arange(n)
        return v, idx
    return np.asarray(out_v), np.asarray(out_i)


def depth_window_slice(depth, top, bottom):
    """返回深度落在 [top, bottom] 内的布尔掩码（深度轴假定单调）。"""
    d = np.asarray(depth, dtype=float)
    lo, hi = (top, bottom) if top <= bottom else (bottom, top)
    return (d >= lo) & (d <= hi)


def decimate_for_pixels(values, depth, top, bottom, pixel_height: int,
                        min_bins: int = 40, max_bins: int = 2000):
    """按画布像素高度决定抽稀档位，并只取深度窗口内的点。

    返回 (值数组, 深度数组, 原始索引数组)。
    """
    v = np.asarray(values, dtype=float)
    d = np.asarray(depth, dtype=float)
    if v.size == 0 or d.size == 0:
        return v, d, np.arange(v.size)
    mask = depth_window_slice(d, top, bottom)
    if not mask.any():
        return v[:0], d[:0], np.arange(0)
    idx_all = np.nonzero(mask)[0]
    vw = v[idx_all]
    dw = d[idx_all]
    n_bins = int(max(min_bins, min(max_bins, pixel_height * 0.75)))
    dv, di = envelope_decimate(vw, n_bins)
    return dv, dw[di], idx_all[di]


# ============================================================================
# 【R195】曲线显示滤波与统计（对齐 TechLog：curve filter / cutoff / histogram）
# 这一节全部是**纯函数**：只做数值换算，不碰 GUI、不写文件，
# 交互画布与自检脚本共用同一份实现。
# ============================================================================
SMOOTH_MODE_CN = {'mean': '均值平滑', 'median': '中值去尖峰'}
SMOOTH_WINDOWS = (0, 3, 5, 7, 9, 11, 15)
CUTOFF_FILL_CN = {'none': '不填充', 'right': '填右侧（超上限）',
                  'left': '填左侧（低于下限）', 'between': '填曲线与线之间'}
CUTOFF_Styles = ('--', '-', '-.', ':')


def smooth_values(values, window=0, mode='mean'):
    """【R195】显示平滑/去尖峰：只用于画图，**不改数据、不写成果**。

    TechLog 的 curve filter 就是这个定位：客户要"看着干净"，但不能改原始
    曲线与解释结果。这里用 pandas 居中滑动窗（min_periods=窗长一半），
    NaN 段不会被均值"补"出来（少于 min_periods 个有效值的位置仍是 NaN），
    保证井筒/空曲线段在图上不开天窗。
    """
    v = np.asarray(values, dtype=float)
    try:
        w = int(window or 0)
    except (TypeError, ValueError):
        w = 0
    if w <= 1 or v.size < 3:
        return v
    w = min(w, 31)
    if w % 2 == 0:                      # 居中窗必须奇数，否则中心偏一格
        w += 1
    mp = max(1, w // 2)
    s = pd.Series(v)
    try:
        if str(mode or 'mean').lower() == 'median':
            out = s.rolling(w, center=True, min_periods=mp).median()
        else:
            out = s.rolling(w, center=True, min_periods=mp).mean()
    except Exception:                   # 极端输入（object dtype 等）原样返回
        return v
    return out.to_numpy(dtype=float)


def cutoff_entry(value, color='', fill='none', style='--', alpha=0.18, label=''):
    """【R195】规范化一条截止线配置（对话框/菜单/布局还原共用一套字段）。"""
    try:
        val = float(value)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(val):
        return None
    fl = str(fill or 'none').lower()
    if fl not in CUTOFF_FILL_CN:
        fl = 'none'
    st = str(style or '--')
    if st not in CUTOFF_Styles:
        st = '--'
    try:
        a = float(alpha)
    except (TypeError, ValueError):
        a = 0.18
    return {'value': val,
            'color': str(color or '#d62728'),
            'fill': fl,
            'style': st,
            'alpha': max(0.0, min(1.0, a)),
            'label': str(label or '')}


def normalize_cutoffs(items) -> list:
    """截止线列表去脏：非数值/重复值丢弃，按值升序（与刻度方向无关）。"""
    out, seen = [], set()
    for it in (items or []):
        if isinstance(it, dict):
            e = cutoff_entry(it.get('value'), it.get('color', ''),
                             it.get('fill', 'none'), it.get('style', '--'),
                             it.get('alpha', 0.18), it.get('label', ''))
        else:
            e = cutoff_entry(it)
        if e is None:
            continue
        key = round(e['value'], 9)
        if key in seen:
            continue
        seen.add(key)
        out.append(e)
    out.sort(key=lambda d: d['value'])
    return out


def numeric_series(series) -> np.ndarray:
    """列 → float 数组：布尔 / True-False / 数字文本都按数值对待。

    【R195】成果 LAS 里混进布尔或文本列（`True`/`False`、`'0.0'`）时，旧实现
    直接 `to_numpy(dtype=float)` 抛 `ValueError`，**整幅图都打不开**；这里改成
    "能转就转、不能转就当空值"，脏列只影响自己那条线，别的道照画。
    """
    try:
        if pd.api.types.is_bool_dtype(series):
            return series.to_numpy(dtype=float)
    except Exception:
        pass
    try:
        arr = pd.to_numeric(series, errors='coerce').to_numpy(dtype=float)
    except Exception:
        arr = np.full(len(series), np.nan)
    if arr.size and np.all(~np.isfinite(arr)):
        try:
            m = {'true': 1.0, 'false': 0.0, 'yes': 1.0, 'no': 0.0,
                 '是': 1.0, '否': 0.0, 'y': 1.0, 'n': 0.0}
            arr = (series.astype(str).str.strip().str.lower().map(m)
                   .astype(float).to_numpy(dtype=float))
        except Exception:
            pass
    return arr


def curve_stats(values, scale='lin', bins=40):
    """【R195】曲线统计：样本数/极值/均值/中位/P10/P50/P90 + 直方图。

    对数刻度只统计正值（与 `_curve_x_to_unit` 的口径一致，否则 log10 无意义）；
    直方图分箱在对数轴上按 logspace 均分，线性轴按 linspace 均分，
    保证"画出来的柱宽"与"道上的刻度宽度"观感一致。
    """
    v = np.asarray(values, dtype=float).ravel()
    v = v[np.isfinite(v)]
    is_log = str(scale or '').lower() == 'log'
    if is_log:
        v = v[v > 0]
    out = {'n': int(v.size), 'scale': 'log' if is_log else 'lin',
           'min': None, 'max': None, 'mean': None, 'median': None,
           'p10': None, 'p50': None, 'p90': None,
           'edges': np.array([]), 'counts': np.array([]), 'hist_x': np.array([])}
    if v.size == 0:
        return out
    try:
        p10, p50, p90 = np.nanpercentile(v, [10, 50, 90])
    except Exception:
        p10 = p50 = p90 = float(np.nanmedian(v))
    out.update({'min': float(np.nanmin(v)), 'max': float(np.nanmax(v)),
                'mean': float(np.nanmean(v)), 'median': float(np.nanmedian(v)),
                'p10': float(p10), 'p50': float(p50), 'p90': float(p90)})
    lo, hi = out['min'], out['max']
    if not np.isfinite(lo) or not np.isfinite(hi):
        return out
    nb = max(4, min(200, int(bins or 40)))
    if hi <= lo:                        # 常量曲线：给一根占满的柱
        pad = abs(lo) * 0.05 or 1.0
        lo, hi = lo - pad, hi + pad
    if is_log:
        edges = np.logspace(np.log10(lo), np.log10(hi), nb + 1)
    else:
        edges = np.linspace(lo, hi, nb + 1)
    counts, edges = np.histogram(v, bins=edges)
    out['edges'] = edges
    out['counts'] = counts
    out['hist_x'] = (edges[:-1] + edges[1:]) / 2.0
    return out


# ============================================================================
# 【R81 合并自 logsys/logview/datasource.py】
# ============================================================================

"""交互绘图的井数据装配。

【R80 交互绘图】
把一口井的"可画的东西"装配成一个对象：
  - 曲线表（解释曲线集 processed.csv；缺失时回退原始 LAS）
  - 层段表（interpretation_layers.csv）
  - 井信息（<井名>info.json，图头字段的来源）

装配路径与 `logsys/rerender.py` 的最小闭环一致：
    processed.csv + info.json → 出图
这样交互画布与静态出图读的是同一份数据，不会出现"两套数据分叉"。
"""



DEPTH_COLUMN = 'MD'
INFO_SUFFIX = 'info.json'


# ==========================================================================
# 【R82】二维测井数据（核磁 T2 谱 / 阵列声波波形 / 成像）
# 一维曲线的容器是 DataFrame（深度 × 单值）；二维则是「深度 × 采样/bin」的
# 强度矩阵，单独放在 WellData.arrays 里，避免污染一维目录与静态出图。
# ==========================================================================

#: 单个二维数组的元素上限（约 32MB/阵）；超限按「保峰值」降采样，避免 1.5GB 巨阵
MAX_ARRAY_ELEMENTS = 4_000_000
MAX_ARRAY_DEPTH = 20_000
MAX_ARRAY_COLS = 2_000


def _decimate_array_2d(mat, depth, axis):
    """二维保峰值降采样：深度/列两方向按块取「绝对值最大」的整行/整列。"""
    m = np.asarray(mat, dtype=float)
    d = np.asarray(depth, dtype=float)
    a = np.asarray(axis, dtype=float)
    for _ in range(12):
        changed = False
        if m.shape[0] > MAX_ARRAY_DEPTH:
            n = int(np.ceil(m.shape[0] / MAX_ARRAY_DEPTH))
            idx = []
            for st in range(0, m.shape[0], n):
                en = min(st + n, m.shape[0])
                block = m[st:en]
                finite = np.where(np.isfinite(block), np.abs(block), -np.inf)
                idx.append(st + int(np.nanargmax(finite)))
            m, d = m[idx], d[idx]
            changed = True
        if m.shape[1] > MAX_ARRAY_COLS:
            n = int(np.ceil(m.shape[1] / MAX_ARRAY_COLS))
            idx = []
            for st in range(0, m.shape[1], n):
                en = min(st + n, m.shape[1])
                block = m[:, st:en]
                finite = np.where(np.isfinite(block), np.abs(block), -np.inf)
                idx.append(st + int(np.nanargmax(np.nanmax(finite, axis=0))))
            m, a = m[:, idx], a[idx]
            changed = True
        if not changed or m.size <= MAX_ARRAY_ELEMENTS:
            break
    return m, d, a


#: 核磁 T2 bin 的默认起止（ms）——与 NMR20260318 的 logspace 约定一致
NMR_T2_MIN_MS = 0.3
NMR_T2_MAX_MS = 3000.0

#: nmr_results CSV 的 7 个区间列名（区间中值作为轴）
_NMR_BIN_RANGES = (
    ('0.3-1ms', 0.55), ('1-10ms', 3.16), ('10-33ms', 18.2),
    ('33-100ms', 57.4), ('100-300ms', 173.2), ('300-1000ms', 547.7),
    ('1000-3000ms', 1732.1),
)


@dataclass
class ArrayData:
    """一个二维测井数组：depth(n) × axis(m) 的强度矩阵。"""
    key: str                          # 唯一标识，如 'T2_DIST' / 'DWF1'
    label: str = ''
    data: object = None               # np.ndarray (n_depth, n_axis)
    depth: object = None              # np.ndarray (n_depth)
    axis: object = None               # np.ndarray (n_axis)：T2(ms)/时间/sample
    axis_label: str = ''
    unit: str = ''
    kind: str = 'nmr'                 # nmr | waveform | image
    source: str = ''                  # '解释曲线集' | 'DLIS' | 'nmr_results'
    scale: str = 'log'                # 色标：log | linear | symmetric
    cmap: str = 'jet'
    note: str = ''

    @property
    def shape(self) -> tuple:
        return tuple(self.data.shape) if self.data is not None else (0, 0)

    @property
    def valid(self) -> bool:
        return (self.data is not None and self.depth is not None
                and np.asarray(self.data).ndim == 2
                and np.asarray(self.data).size > 0
                and len(self.depth) == np.asarray(self.data).shape[0])

    def window(self, top: float, bottom: float):
        """按深度窗口切片 → (matrix, depth, axis)；无数据返回 (None, None, axis)。"""
        if not self.valid:
            return None, None, self.axis
        d = np.asarray(self.depth, dtype=float)
        lo, hi = min(top, bottom), max(top, bottom)
        mask = (d >= lo) & (d <= hi)
        if not mask.any():
            mask = np.zeros(d.shape, dtype=bool)
            mask[np.argmin(np.abs(d - (lo + hi) / 2))] = True
        return (np.asarray(self.data, dtype=float)[mask], d[mask], self.axis)


def arrays_from_waveform_wide(df, depth, prefix: str = '', dt_us: float = 10.0) -> dict[str, ArrayData]:
    """【R167】把宽表里的波形列折叠成波形 ArrayData。

    接受两种命名：`WF[0]..WF[n]`（与 T2_DIST 同款方括号）或
    `WF_000..WF_199`（DLIS 导出常用的下划线位数）。prefix 为空时自动
    找第一组可用前缀。轴为采样序号 × dt（默认 10 µs，可改）。
    """
    out: dict[str, ArrayData] = {}
    if df is None or depth is None or len(depth) == 0:
        return out
    groups: dict[str, list] = {}
    for col in df.columns:
        name = str(col)
        if prefix and not name.startswith(prefix):
            continue
        # WF[12]
        if name.endswith(']') and '[' in name:
            base, idx = name[:name.rindex('[')], name[name.rindex('[') + 1:-1]
            if idx.isdigit():
                groups.setdefault(base, []).append((int(idx), col))
                continue
        # WF_012 / DWF1_012
        if '_' in name:
            base, tail = name.rsplit('_', 1)
            if tail.isdigit() and len(tail) >= 2:
                groups.setdefault(base, []).append((int(tail), col))
    for base, pairs in groups.items():
        if len(pairs) < 8:
            continue
        pairs.sort(key=lambda x: x[0])
        try:
            mat = np.column_stack([df[c].to_numpy(dtype=float) for _, c in pairs])
        except Exception:
            continue
        n = mat.shape[1]
        axis = np.arange(n, dtype=float) * float(dt_us)
        key = f'{base}_WF'
        out[key] = ArrayData(
            key=key, label=f'波形 {base}', data=mat,
            depth=np.asarray(depth, dtype=float), axis=axis,
            axis_label=f'时间 (µs)', unit='', kind='waveform',
            source='解释曲线集', scale='symmetric', cmap='seismic',
            note=f'{n} 个采样点，折叠自宽表 {base}[0..{n - 1}]')
    return out


def arrays_from_wide_csv(df, depth, prefix: str = 'T2_DIST') -> dict[str, ArrayData]:
    """把宽表的 `prefix[0]..prefix[n]` 折叠成一个二维 ArrayData。

    processed.csv 里的核磁 T2_DIST 就是这样存的（64 列），此前被曲线目录
    当成 64 条独立一维曲线。折叠后才是一张真正的「深度 × T2」谱。
    """
    out: dict[str, ArrayData] = {}
    if df is None or depth is None or len(depth) == 0:
        return out
    pairs = []
    for col in df.columns:
        name = str(col)
        if not (name.startswith(prefix + '[') and name.endswith(']')):
            continue
        try:
            idx = int(name[len(prefix) + 1:-1])
        except (ValueError, TypeError):
            continue
        pairs.append((idx, col))
    if not pairs:
        return out
    pairs.sort(key=lambda x: x[0])
    try:
        mat = np.column_stack([df[c].to_numpy(dtype=float) for _, c in pairs])
    except Exception:
        return out
    n = mat.shape[1]
    axis = np.logspace(np.log10(NMR_T2_MIN_MS), np.log10(NMR_T2_MAX_MS), n)
    out[prefix] = ArrayData(
        key=prefix, label=f'核磁 T2 谱（{prefix}）', data=mat,
        depth=np.asarray(depth, dtype=float), axis=axis,
        axis_label='T2 (ms)', unit='%', kind='nmr', source='解释曲线集',
        scale='log', cmap='jet', note=f'{n} 个 bin，折叠自宽表 {prefix}[0..{n-1}]')
    return out


def arrays_from_nmr_csv(path: str) -> dict[str, ArrayData]:
    """读 `*_nmr_results_*.csv` 的 7 个 T2 区间 → 二维 ArrayData。"""
    out: dict[str, ArrayData] = {}
    if not path or not os.path.exists(path):
        return out
    df = _read_csv(path)
    if df is None or df.empty or 'Depth' not in df.columns:
        return out
    cols = [c for c, _mid in _NMR_BIN_RANGES if c in df.columns]
    if not cols or 'Depth' not in df.columns:
        return out
    try:
        mat = df[cols].to_numpy(dtype=float)
        depth = df['Depth'].to_numpy(dtype=float)
    except Exception:
        return out
    axis = np.array([mid for c, mid in _NMR_BIN_RANGES if c in cols], dtype=float)
    out['NMR_BINS'] = ArrayData(
        key='NMR_BINS', label='核磁 T2 谱（区间孔隙度）', data=mat, depth=depth,
        axis=axis, axis_label='T2 (ms)', unit='%', kind='nmr', source='nmr_results',
        scale='linear', cmap='jet',
        note=f'{len(cols)} 个区间：' + '、'.join(cols))
    return out


def arrays_from_dlis(path: str) -> dict[str, ArrayData]:
    """从 DLIS 读 2D 通道（DWF 声波波形 / T2_DIST / T2W）→ ArrayData。

    这里**不碰** dlis_tool 的一维 DataFrame 逻辑（R58 教训：多维通道曾让整帧
    被丢弃），独立读取、容错、只读。
    """
    out: dict[str, ArrayData] = {}
    if not path or not os.path.exists(path):
        return out
    try:
        from logint.dlis_tool import _load_logical_files
        pf, lfs = _load_logical_files(path)
    except Exception:
        return out
    try:
        for lf in lfs:
            for fr in lf.frames:
                try:
                    cv = fr.curves(strict=False)
                except Exception:
                    continue
                names = list(cv.dtype.names or [])
                if not names:
                    continue
                # 深度列：优先 MD/DEPT/TDEP/DEPTH，否则取帧的第一个 1D 通道
                dname = None
                # 严格优先真正的深度通道名（大小写不敏感），避免把 FRAMENO 误当深度
                up = {nm.upper(): nm for nm in names}
                for cand in ('MD', 'DEPT', 'TDEP', 'DEPTH', 'DEPTH_MD', 'DEPTH_M',
                             'MEASURED_DEPTH', 'TVD'):
                    nm = up.get(cand)
                    if nm is not None and getattr(cv[nm], 'ndim', 0) == 1:
                        dname = nm
                        break
                if dname is None:
                    # 名字里含 DEP 的也认（如 DEPTH1 / MD_CORR）
                    for nm in names:
                        nu = nm.upper()
                        if 'DEP' in nu and getattr(cv[nm], 'ndim', 0) == 1:
                            dname = nm
                            break
                if dname is None:
                    for nm in names:
                        if getattr(cv[nm], 'ndim', 0) == 1:
                            dname = nm
                            break
                if dname is None:
                    continue
                try:
                    depth = np.asarray(cv[dname], dtype=float)
                except Exception:
                    continue
                for nm in names:
                    arr = cv[nm]
                    if getattr(arr, 'ndim', 0) != 2:
                        continue
                    try:
                        mat = np.asarray(arr, dtype=float)
                    except Exception:
                        continue
                    if mat.shape[0] != len(depth) or mat.size == 0:
                        # 转置可救（bin × depth 的存储顺序）
                        if mat.shape[1] == len(depth) and mat.size > 0:
                            mat = mat.T
                        else:
                            continue
                    upper = nm.upper()
                    if any(k in upper for k in ('DWF', 'WF', 'ECHO', 'WAVE', 'SSCAN')):
                        kind, axis_label, scale, cmap = 'waveform', 'Sample', 'symmetric', 'seismic'
                    else:
                        kind, axis_label, scale, cmap = 'nmr', 'T2 (ms)', 'log', 'jet'
                    axis = (np.logspace(np.log10(NMR_T2_MIN_MS),
                                        np.log10(NMR_T2_MAX_MS), mat.shape[1])
                            if kind == 'nmr' else np.arange(mat.shape[1], dtype=float))
                    # 超大阵（如 22307×8393 ≈ 1.5GB）保峰值降采样到可控尺寸
                    if mat.size > MAX_ARRAY_ELEMENTS:
                        mat, depth, axis = _decimate_array_2d(mat, depth, axis)
                    out[nm] = ArrayData(
                        key=nm, label=f'{nm}（{kind}）', data=mat, depth=depth,
                        axis=axis, axis_label=axis_label, unit='', kind=kind,
                        source='DLIS', scale=scale, cmap=cmap,
                        note=f'DLIS 帧 {fr.name} 的 2D 通道 {mat.shape}')
    finally:
        try:
            if pf is not None:
                pf.close()
        except Exception:
            pass
    return out


def _align_arrays_to_depth(arrays: dict, depth) -> dict:
    """把与主井深度无交集的二维数组按比例对齐到主井深度范围。

    不同测次（如 LWD 随钻 MD 与电缆 MD）常用不同深度基准/单位，若不处理，
    二维道落不进画布窗口而显示空白。这里按首尾线性映射到主井深度区间，
    并在 note 里标注，便于追溯。已有交集的数组（如主井 T2_DIST）不动。
    """
    if depth is None or len(depth) < 2:
        return arrays
    main_lo, main_hi = float(depth[0]), float(depth[-1])
    if main_hi <= main_lo:
        return arrays
    for arr in arrays.values():
        d = getattr(arr, 'depth', None)
        if d is None or len(d) < 2:
            continue
        a_lo, a_hi = float(d[0]), float(d[-1])
        if a_hi < main_lo or a_lo > main_hi:
            # 注意保持原顺序（可能降序）
            d = np.asarray(d, dtype=float)
            if a_lo <= a_hi:
                mapped = main_lo + (d - a_lo) / (a_hi - a_lo) * (main_hi - main_lo)
            else:
                mapped = main_lo + (a_hi - d) / (a_hi - a_lo) * (main_hi - main_lo)
            arr.depth = mapped
            arr.note = (arr.note + '；' if arr.note else '') +                 f'深度已按比例对齐到主井 MD {main_lo:.1f}–{main_hi:.1f}'
    return arrays


def collect_well_arrays(out_dir: str = '', source_dir: str = '', depth=None,
                        df=None) -> dict[str, ArrayData]:
    """汇总一口井的二维数据：宽表折叠 + nmr_results + DLIS 2D 通道。"""
    arrays: dict[str, ArrayData] = {}
    # DLIS 先装（可能提供独立二维数据，即使没有一维曲线集）
    if source_dir and os.path.isdir(source_dir):
        try:
            import glob as _glob
            for p in sorted(_glob.glob(os.path.join(source_dir, '*.dlis')))[:3]:
                arrays.update(arrays_from_dlis(p))
        except Exception:
            pass
    if out_dir and os.path.isdir(out_dir):
        try:
            import glob as _glob
            for p in sorted(_glob.glob(os.path.join(out_dir, '*_nmr_results_*.csv')))[:2]:
                arrays.update(arrays_from_nmr_csv(p))
        except Exception:
            pass
    # 宽表折叠最后覆盖同名 key：它的深度与一维 df 严格对齐，画布共享深度轴不打架
    arrays.update(arrays_from_wide_csv(df, depth))
    # 【R167】波形宽表（WF[..] / WF_000）也折叠成二维波形道
    try:
        for _k, _v in arrays_from_waveform_wide(df, depth).items():
            arrays.setdefault(_k, _v)
    except Exception:
        pass
    return _align_arrays_to_depth(arrays, depth)


@dataclass
class WellData:
    """一口井的绘图数据。"""
    well_name: str = ''
    df: object = None                # pandas.DataFrame
    depth: np.ndarray = field(default_factory=lambda: np.array([], dtype=float))
    layers: object = None            # pandas.DataFrame（层段表）
    info: dict = field(default_factory=dict)
    depth_unit: str = 'm'
    out_dir: str = ''                # 产物目录
    source_dir: str = ''             # 原始资料目录
    origin: str = ''                 # 'processed' | 'las' | ''
    las_path: str = ''               # 【R190】实际读取的 LAS 路径
    note: str = ''
    arrays: dict[str, ArrayData] = field(default_factory=dict)   # 【R82】二维数据

    @property
    def has_data(self) -> bool:
        if self.df is not None and len(self.df) > 0:
            return True
        return any(getattr(a, 'valid', False) for a in self.arrays.values())

    @property
    def columns(self) -> list[str]:
        if self.df is None:
            return []
        return [str(c) for c in self.df.columns]

    @property
    def depth_range(self) -> tuple[float, float]:
        if self.depth.size == 0:
            for a in self.arrays.values():
                if getattr(a, 'valid', False) and a.depth is not None and len(a.depth):
                    return (float(a.depth[0]), float(a.depth[-1]))
            return (0.0, 1.0)
        return (float(self.depth[0]), float(self.depth[-1]))

    def series(self, column: str):
        """取一列的数值数组（缺列返回空数组；布尔/文本列按 0/1 或 NaN）。"""
        if self.df is None or column not in self.df.columns:
            return np.array([], dtype=float)
        return numeric_series(self.df[column])


# --------------------------------------------------------------------------
# 定位
# --------------------------------------------------------------------------

def _dir_has_outputs(d: str) -> bool:
    """目录里是否有解释产物（曲线集 / 信息 / 层表）。"""
    if not d or not os.path.isdir(d):
        return False
    for pat in ('*_processed.csv', '*info.json', '*_interpretation_layers.csv'):
        try:
            if any(Path(d).glob(pat)):
                return True
        except Exception:
            pass
    return False


def _output_root_of(root: str) -> str:
    """处理结果根：优先读项目配置的 `output_root`，否则程序 `output`。"""
    try:
        from logsys import project_config as _pcfg
        d = _pcfg.output_root(root)
        if d:
            return d
    except Exception:
        pass
    return _legacy_output_root()


def _legacy_output_root() -> str:
    """程序自带产物根（`<src>/output`）—— 这就是“处理结果”目录。"""
    try:
        return os.path.join(os.path.dirname(os.path.abspath(__file__)), 'output')
    except Exception:
        return ''


def _original_well_name(root: str, well_name: str) -> str:
    """井目录 info.json 里记录的原始井名（项目井名可改，原始名不变）。"""
    if not root or not well_name:
        return ''
    d = os.path.join(root, well_name)
    p = _first_existing(d, ['*info.json'])
    if not p:
        return ''
    info = _read_json(p)
    if not isinstance(info, dict):
        return ''
    sec = info.get('井信息')
    if isinstance(sec, dict) and str(sec.get('well_name') or '').strip():
        return str(sec['well_name']).strip()
    return str(info.get('well_name') or '').strip()


def find_output_dir(root: str, well_name: str) -> str:
    """定位某井的**处理结果**目录。

    【R183】源与结果分开：
      - 源：`<项目>/<井>/`（原始资料，只认这里）
      - 结果：`<程序>/output/<井>/`（曲线集、层表、图、报告）
    项目里的井名被改过时，结果目录可能还挂着原始井名（如 Curacao-2 的
    `output/3-SPS-109`），按 info.json 里的原始井名再找一次。
    """
    if not well_name:
        return ''
    out_root = _output_root_of(root)
    cands = []
    if out_root:
        cands.append(os.path.join(out_root, well_name))
    orig = _original_well_name(root, well_name)
    if out_root and orig and orig.lower() != well_name.lower():
        cands.append(os.path.join(out_root, orig))
    if root:
        cands.append(os.path.join(root, 'output', well_name))
    # 1) 有产物的目录优先
    for c in cands:
        if _dir_has_outputs(c):
            return c
    # 2) 退一步：只要目录存在（空壳也是这口井的结果目录）
    for c in cands:
        if os.path.isdir(c):
            return c
    return ''


def ensure_well_out_dir(root: str, well_name: str) -> str:
    """取（必要时创建）井的处理结果目录 `<程序>/output/<井>/`。"""
    if not well_name:
        return ''
    out_root = _output_root_of(root)
    if not out_root:
        return ''
    d = os.path.join(out_root, well_name)
    try:
        os.makedirs(d, exist_ok=True)
        return d
    except Exception:
        return ''


def _first_existing(dirpath: str, patterns: list[str]) -> str:
    if not dirpath or not os.path.isdir(dirpath):
        return ''
    for pat in patterns:
        hits = sorted(Path(dirpath).glob(pat))
        if hits:
            return str(hits[0])
    return ''


def find_processed_csv(out_dir: str, well_name: str) -> str:
    return _first_existing(out_dir, [f'{well_name}_processed.csv', '*_processed.csv'])


def find_well_las(out_dir: str, well_name: str) -> str:
    """【R190】按井名定位成果 LAS：<井名>.las 优先，兼容 _interpreted.LAS。"""
    if not out_dir or not well_name:
        return ''
    return _first_existing(out_dir, [
        f'{well_name}.las', f'{well_name}.LAS',
        f'{well_name}_interpreted.LAS', f'{well_name}_interpreted.las',
    ])


def find_layers_csv(out_dir: str, well_name: str) -> str:
    return _first_existing(out_dir, [
        f'{well_name}_interpretation_layers.csv',
        '*_interpretation_layers.csv',
        '*_interpretation_layers_ML.csv',
    ])


def find_info_json(out_dir: str, well_name: str) -> str:
    return _first_existing(out_dir, [f'{well_name}{INFO_SUFFIX}', f'*{INFO_SUFFIX}'])


# --------------------------------------------------------------------------
# 读取
# --------------------------------------------------------------------------

def _read_csv(path: str):
    if not path:
        return None
    try:
        import pandas as pd
        return pd.read_csv(path, low_memory=False)
    except Exception:
        return None


def _read_json(path: str) -> dict:
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, 'r', encoding='utf-8-sig') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _depth_unit_of(info: dict, df) -> str:
    """深度单位：井信息优先；缺失按米（与 logvis._detect_depth_unit 一致，不再按数值猜）。"""
    for key in ('depth_unit', 'unit'):
        v = (info or {}).get(key)
        if v:
            s = str(v).strip().lower()
            if s in ('m', 'ft', 'meters', 'feet'):
                return 'ft' if s.startswith('f') else 'm'
    return 'm'


def load_well_data(well_name: str, out_dir: str = '', source_dir: str = '',
                   las_file: str = '', prefer_las: bool = True) -> WellData:
    """装配一口井的绘图数据。

    【R190】默认优先从井名 LAS（`<井名>.las`）读数据出图；无成果 LAS 时
    回退解释曲线集 processed.csv，再回退 las_file / 原始 LAS。
    显式传 ``prefer_las=False`` 可恢复旧的 CSV 优先口径。
    """
    import pandas as pd

    wd = WellData(well_name=well_name, out_dir=out_dir or '', source_dir=source_dir or '')

    p_csv = find_processed_csv(out_dir, well_name) if out_dir else ''
    p_layers = find_layers_csv(out_dir, well_name) if out_dir else ''
    p_info = find_info_json(out_dir, well_name) if out_dir else ''
    # 【R182】「数据加载」进井的数据集（如 `<项目>/sources/<井>/…_processed.csv`）
    # 也是这口井的曲线来源：井目录还没产物时从原始资料目录里认曲线集。
    if not p_csv and source_dir:
        p_csv = find_processed_csv(source_dir, well_name)
        wd.note = '曲线集来自数据加载的资料目录' if p_csv else ''
    if not p_layers and source_dir:
        p_layers = find_layers_csv(source_dir, well_name)
    if not p_info and source_dir:
        p_info = find_info_json(source_dir, well_name)

    wd.info = _read_json(p_info)
    wd.layers = _read_csv(p_layers)

    p_las = las_file if (las_file and os.path.isfile(las_file)) else (
        find_well_las(out_dir, well_name) if prefer_las else '')
    df = None
    las_index_name = ''
    if p_las:
        try:
            las = read_las_sanitized(p_las)
            ldf = las.df()
            las_index_name = str(ldf.index.name or '')
            df = ldf.reset_index()
            wd.las_path = p_las
            wd.note = ('曲线来自井名 LAS 产物' if os.path.basename(p_las).lower()
                       == f'{well_name}.las'.lower() else '曲线来自 LAS')
        except Exception as e:
            wd.note = f'LAS 读取失败：{e}'

    if df is None or df.empty:
        df = _read_csv(p_csv) if p_csv else None
        if df is not None and df.empty:
            df = None
    if df is None and las_file and os.path.exists(las_file) and las_file != p_las:
        try:
            las = read_las_sanitized(las_file)
            ldf = las.df()
            las_index_name = str(ldf.index.name or '')
            df = ldf.reset_index()
            wd.las_path = las_file
            wd.note = '曲线来自原始 LAS（无解释曲线集）'
        except Exception as e:
            wd.note = f'LAS 读取失败：{e}'

    if df is None:
        wd.note = wd.note or '未找到解释曲线集或 LAS（仅显示源资料中的二维数据）'
        # 【R82】即使没有一维曲线集，DLIS 里的二维波形/T2 谱仍可独立显示
        try:
            wd.arrays = collect_well_arrays(out_dir=out_dir, source_dir=source_dir,
                                            depth=None, df=None)
        except Exception as e:
            wd.note = (wd.note + '；' if wd.note else '') + f'二维数据装配失败：{e}'
        return wd

    # 深度列：优先 MD，其次常见深度列名与 LAS 索引名
    depth_col = None
    for cand in (DEPTH_COLUMN, 'DEPT', 'DEPTH', 'MD_', 'DEPTH_M', 'DEPTH_FT',
                 las_index_name):
        if cand and cand in df.columns:
            depth_col = cand
            break
    if depth_col is None:
        wd.note = '曲线表缺少深度列'
        return wd

    df = df.sort_values(depth_col).reset_index(drop=True)
    wd.df = df
    wd.depth = df[depth_col].to_numpy(dtype=float)
    wd.depth_unit = _depth_unit_of(wd.info, df)
    wd.origin = 'las' if wd.las_path else ('processed' if p_csv else 'las')
    # 【R82】二维装配：宽表折叠 / nmr_results / 源 DLIS 的 2D 通道
    try:
        wd.arrays = collect_well_arrays(out_dir=out_dir, source_dir=source_dir,
                                        depth=wd.depth, df=wd.df)
    except Exception as e:
        wd.note = (wd.note + '；' if wd.note else '') + f'二维数据装配失败：{e}'
    return wd


def save_info_json(path: str, info: dict) -> bool:
    """写回井信息 JSON（保留原有键，仅覆盖传入项）。"""
    if not path:
        return False
    data = _read_json(path)
    data.update(info or {})
    try:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False


# ============================================================================
# 【R81 合并自 logsys/logview/catalog.py】
# ============================================================================

"""曲线目录：把井里"能画的曲线"整理成可拖拽的清单。

【R80 交互绘图】
沿用 `logsys/project_model.py` 的 Techlog 三色语义：
  黑色 = 既有 family 又有 unit；灰色 = 缺其一；红色 = 两者皆缺。
分类逻辑直接复用 `classify_variable`，不在本模块另立一套判定。

除原始/派生曲线外，还把**快速图与综合图里的定性道**也登记进来
（岩性、解释结论、沉积相、层号），这样交互画布里就能像 Techlog 那样
把"结论道"当作可加可减的对象来摆布。
"""




#: 【R114】不再按族给色（一族多曲线会同色混淆）；
#: 默认色由变量库中**分支变量自己的 color** 决定，见 vc.variable_color()。
_DEFAULT_COLOR = '#1f77b4'
_QUAL_COLOR = '#7a5aa8'


def curve_color(spec: 'CurveSpec') -> str:
    """【R114】曲线实际绘制色：优先曲线自身颜色，空则取变量库分支变量默认色。"""
    col = str(getattr(spec, 'color', '') or '')
    if col:
        return col
    return vc.variable_color(getattr(spec, 'column', '') or '') or _DEFAULT_COLOR


@dataclass
class CurveItem:
    """目录里的一条曲线（【R87】族语义来自变量库）。"""
    column: str
    label: str = ''
    family: str = ''          # 【R87】族名（深度族/电阻率族/岩性族/解释结论族…）
    branch: str = ''          # 【R87】分支变量显示名（如 GR → 自然伽马）
    unit: str = ''
    scale: str = 'linear'     # linear | log | qualitative
    kind: str = 'curve'       # curve | qualitative | nmr | waveform | image
    is_array: bool = False    # 【R82】二维数据条目
    array_key: str = ''       # 【R82】对应 WellData.arrays 的键
    color: str = _DEFAULT_COLOR
    status: str = 'ok'        # ok | warn | error（Techlog 三色）
    source: str = '曲线集'
    vmin: float | None = None
    vmax: float | None = None
    note: str = ''
    # ---- R87：族 / 绘图方式 / 图例 ----
    group_id: str = ''
    draw_mode: str = 'linear'
    legend_id: str = ''

    @property
    def display(self) -> str:
        """列表显示文本：名 + 单位。"""
        return f'{self.label or self.column} ({self.unit})' if self.unit else (self.label or self.column)

    @property
    def key(self) -> str:
        return self.column


def _color_for(family: str, scale: str, status: str) -> str:
    if status == 'error':
        return '#c0392b'
    if status == 'warn':
        return '#8a8a8a'
    if scale == 'qualitative':
        return _QUAL_COLOR
    try:
        return vc.default_variable_color(family or '')
    except Exception:
        return _DEFAULT_COLOR


def build_catalog(well_data) -> list[CurveItem]:
    """扫描井数据 → 曲线目录。"""
    if well_data is None or not getattr(well_data, 'has_data', False):
        return []

    # 【R121】只有二维资料（DLIS/成像/核磁）的井 df=None：
    # has_data 由 arrays 支撑，但一维目录必须按“空表”处理，不能对 None 取 .columns。
    df = well_data.df if well_data.df is not None else pd.DataFrame()
    items: list[CurveItem] = []
    # 【R82】被折叠成二维矩阵的宽表列不再单独出现在曲线目录
    folded = set()
    for arr in (getattr(well_data, 'arrays', {}) or {}).values():
        if arr.source == '解释曲线集' and arr.key:
            folded.update(str(c) for c in (df.columns if df is not None else [])
                          if str(c).startswith(arr.key + '[') and str(c).endswith(']'))
    for col in df.columns:
        name = str(col)
        if name.upper() == 'MD' or name in folded:
            continue
        info = pm.classify_variable(name)
        kind = info.get('kind', 'unknown')
        if kind == 'internal':
            continue
        # 【R87】族语义来自变量库：目录按「族」分组，绘制按 draw_mode 分派，
        # 岩性族 / 解释结论族带 legend_id，绘图时调用对应图例。
        group = info.get('group') or '未分类'
        branch = info.get('family') or name
        unit = info.get('unit') or ''
        scale = info.get('scale') or 'linear'
        draw_mode = info.get('draw_mode') or 'linear'
        legend_id = info.get('legend_id') or ''
        status = info.get('color', 'error')
        if status == 'muted':
            continue
        try:
            vals = df[name].to_numpy(dtype=float)
            finite = vals[np.isfinite(vals)]
        except Exception:
            finite = np.array([], dtype=float)
        vmin = float(finite.min()) if finite.size else None
        vmax = float(finite.max()) if finite.size else None
        items.append(CurveItem(
            column=name,
            label=info.get('display_key') or name,
            family=group,
            branch=branch,
            unit=unit,
            scale=scale,
            kind='qualitative' if scale in ('qualitative', 'flag') else 'curve',
            color=info.get('var_color') or _color_for(branch, scale, status),
            status=status,
            source='曲线集',
            vmin=vmin, vmax=vmax,
            group_id=info.get('group_id') or '',
            draw_mode=draw_mode, legend_id=legend_id,
        ))
    # 【R82】二维数组作为独立条目；【R87】族名取自变量库，与一维曲线同口径
    for key, arr in (getattr(well_data, 'arrays', {}) or {}).items():
        if not getattr(arr, 'valid', False):
            continue
        gid = {'nmr': 'nmr', 'waveform': 'porosity', 'image': 'image'}.get(arr.kind, 'image')
        g = vc.group(gid) or {}
        fam = g.get('name') or '二维数据族'
        items.append(CurveItem(
            column=key, label=arr.label or key, family=fam,
            branch=arr.label or key,
            unit=arr.axis_label, scale='matrix', kind=arr.kind,
            is_array=True, array_key=key,
            color=vc.variable_color(arr.label or key), status='ok', source=arr.source,
            group_id=gid, draw_mode=g.get('draw_mode') or 'matrix',
            note=arr.note))
    return items


def catalog_groups(items: list[CurveItem]) -> list[tuple[str, list[CurveItem]]]:
    """按族分组（有族按族，无族归「未分类」），组内按名称排序。"""
    buckets: dict[str, list[CurveItem]] = {}
    for it in items:
        key = it.family or '未分类'
        buckets.setdefault(key, []).append(it)
    out = []
    for key in sorted(buckets, key=lambda k: (k == '未分类', k)):
        group = sorted(buckets[key], key=lambda i: i.column.lower())
        out.append((key, group))
    return out


def find_curve(items: list[CurveItem], column: str) -> CurveItem | None:
    """按列名找曲线（大小写不敏感）。"""
    if not column:
        return None
    for it in items:
        if it.column == column:
            return it
    low = column.lower()
    for it in items:
        if it.column.lower() == low:
            return it
    return None


def suggest_curve_color(items: list[CurveItem], column: str) -> str:
    """给新加入的曲线选色：优先沿用目录中的族色，否则按列名稳定取色。"""
    it = find_curve(items, column)
    if it:
        return it.color
    palette = ['#1f77b4', '#d62728', '#2ca02c', '#ff7f0e', '#9467bd',
               '#8c564b', '#e377c2', '#7f7f7f', '#bcbd22', '#17becf']
    h = sum(ord(c) for c in (column or ''))
    return palette[h % len(palette)]


def suggest_scale(items: list[CurveItem], column: str) -> str:
    """【R87】新加入曲线的绘图方式由变量库的族 ``draw_mode`` 分派。

    * 岩性族 / 解释结论族（qualitative、flag）→ 离散代码道，调用对应图例；
    * 电阻率族（log、单位含 ohm）→ 对数刻度；
    * 其余数值族 → 线性刻度。
    未登记的曲线退回按列名/单位推断（变量库里改族即刻生效）。
    """
    it = find_curve(items, column)
    if it is None:
        info = pm.classify_variable(column)
        if info.get('draw_mode') in ('qualitative', 'flag'):
            return 'qualitative'
        return 'log' if (info.get('scale') == 'log'
                         or 'ohm' in (info.get('unit') or '').lower()) else 'lin'
    mode = it.draw_mode or ''
    if mode in ('qualitative', 'flag') or it.scale in ('qualitative', 'flag'):
        return 'qualitative'
    if mode == 'log' or it.scale == 'log' or 'ohm' in (it.unit or '').lower():
        return 'log'
    return 'lin'


# ============================================================================
# 【R81 合并自 logsys/logview/header.py】
# ============================================================================

"""绘图区图头（header）的字段化读写。

【R80 交互绘图】
井信息文件 `<井名>info.json` 按**中文分组**组织，是图头文字的天然来源：

    井信息/  日期/  坐标/  海拔/  钻机/  人员/  井深/
    地质设计/  泥浆信息/  测量记录/  图表标题/  免责声明/

本模块负责：
  - 把分组井信息展平成"可编辑字段清单"（label + 取值路径）；
  - 写回时**保持原有分组结构**，只覆盖被编辑的那个键；
  - 提供扁平视图供画布顶部图头条实时显示。

与静态出图同源：`logvis._load_well_info_json` 每次出图都重读本文件，
所以这里改完，交互画布与后续的快速图/综合图**同时生效**。
"""


#: 字段键 → 中文标签（未登记的字段回退显示键名本身）
FIELD_LABELS = {
    # 井信息
    'company': '业主公司', 'well_name': '井名', 'field_name': '区块',
    'area': '区域', 'country': '国家', 'classification': '井别',
    'service_company_name': '服务公司', 'state_or_province': '州/省',
    'permanent_datum': '永久基准面',
    # 日期
    'spud_date': '开钻日期', 'td_date': '完钻日期', 'log_date': '测井日期',
    'process_date': '处理日期',
    # 坐标
    'latitude': '纬度', 'longitude': '经度',
    'x_coordinate': 'X 坐标', 'y_coordinate': 'Y 坐标',
    # 海拔
    'elevation_gl': '地面海拔', 'elevation_kb': '补心海拔', 'elevation_df': '海拔偏移',
    # 钻机
    'rig_name': '钻机名', 'logging_unit': '测井单位', 'equipment_no': '设备号',
    # 人员
    'processed_by': '解释工程师', 'corrected_by': '校正工程师',
    'field_recorded_by': '记录人', 'field_witnessed_by': '见证人',
    # 井深
    'start_depth': '起始深度', 'stop_depth': '终止深度',
    'total_depth_driller': '钻井总深', 'total_depth_logger': '测井总深',
    # 地质设计
    'target_formation': '目的层', 'well_type': '井型',
    'designed_td': '设计井深', 'structure': '构造位置',
    # 泥浆
    'drilling_fluid_type': '泥浆类型', 'drilling_fluid_density': '泥浆密度',
    'drilling_fluid_viscosity': '泥浆粘度', 'drilling_fluid_ph': '泥浆 PH',
    'drilling_fluid_loss': '失水',
    'rm_meas_temp': '测量温度电阻率', 'rmf_meas_temp': '滤液电阻率',
    'rmc_meas_temp': '泥饼电阻率', 'rm_bht': '井底温度电阻率',
    # 测量记录
    'bit_size': '钻头尺寸', 'time_since_circulation': '循环时间',
    'max_record_temp': '最高记录温度',
    'casing_record': '套管记录', 'borehole_record': '井眼记录',
    # 图表标题
    'ql_title': '快速图标题', 'cmpt_title': '综合图标题',
    'xplot_title': '交会图标题', 'footer_text': '页脚文字',
    # 免责声明
    'disclaimer': '免责声明',
}

#: 这些分组在图头编辑面板中优先展示（其余分组仍可编辑，只是排在后面）
PRIORITY_SECTIONS = ('井信息', '日期', '井深', '图表标题', '坐标', '海拔',
                      '钻机', '人员', '地质设计', '泥浆信息', '测量记录', '免责声明')


class HeaderField:
    """一个可编辑的图头字段。"""

    __slots__ = ('section', 'key', 'label', 'value', 'group')

    def __init__(self, section: str, key: str, label: str, value: str, group: str = ''):
        self.section = section
        self.key = key
        self.label = label
        self.value = value
        self.group = group

    @property
    def path(self) -> str:
        return f'{self.section}/{self.key}'

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f'<HeaderField {self.path}={self.value!r}>'


def flatten_info(info: dict) -> dict:
    """分组井信息 → 扁平 dict（跳过 _ 开头的说明键与空值）。

    与 `logvis._flatten_well_info_cfg` 语义一致，保证交互画布取到的值
    与静态出图取到的值相同。
    """
    out: dict = {}
    if not isinstance(info, dict):
        return out
    for sec, vals in info.items():
        if sec.startswith('_') or not isinstance(vals, dict):
            continue
        for k, v in vals.items():
            if k.startswith('_'):
                continue
            if v is None or v == '':
                continue
            out[k] = v
    return out


# ============================================================================
# 【R122】图头块（独立于道/曲线）：Techlog 式 title block
# ============================================================================
@dataclass
class HeaderSectionSpec:
    """图头里的一张表：cells 是任意行列文本矩阵。

    ``align='label_value'`` 时偶数格按标签左对齐、奇数格按值加粗左对齐；
    ``align='grid'`` 用于表3（Size/From/To）这类规则网格。
    """
    title: str = ''
    rows: list = field(default_factory=list)
    align: str = 'label_value'
    bold_rows: list = field(default_factory=list)
    # 【R165】跨列合并：[(row, col_start, span), ...]，用于表3 把 BOREHOLE RECORD /
    #   CASING RECORD 两条记录并成一张 6 列表（各跨 3 列、标题居中）。
    merges: list = field(default_factory=list)

    def ncols(self) -> int:
        return max((len(r) for r in (self.rows or [])), default=0)

    def to_dict(self) -> dict:
        return {'title': self.title, 'rows': [list(r) for r in (self.rows or [])],
                'align': self.align, 'bold_rows': list(self.bold_rows or []),
                'merges': [list(m) for m in (self.merges or [])]}

    @classmethod
    def from_dict(cls, d) -> 'HeaderSectionSpec':
        if not isinstance(d, dict):
            return cls()
        return cls(title=str(d.get('title') or ''),
                   rows=[[str(c) if c is not None else '' for c in (r or [])]
                         for r in (d.get('rows') or []) if isinstance(r, (list, tuple))],
                   align=str(d.get('align') or 'label_value'),
                   bold_rows=[int(x) for x in (d.get('bold_rows') or [])
                              if str(x).lstrip('-').isdigit()],
                   merges=[[int(m[0]), int(m[1]), int(m[2])]
                           for m in (d.get('merges') or [])
                           if isinstance(m, (list, tuple)) and len(m) >= 3
                           and all(str(v).lstrip('-').isdigit() for v in m[:3])])


@dataclass
class HeaderBlockSpec:
    """整块图头：标题 + 若干张表 + 图例，完全独立于道/曲线布局。"""
    enabled: bool = True
    style: str = 'quicklook'          # quicklook | composite | custom
    title: str = ''
    subtitle: str = ''
    well_name: str = ''
    scale: str = ''
    font_size: float = 6.6
    show_border: bool = True
    sections: list = field(default_factory=list)
    legend_enabled: bool = True
    legend_title: str = 'LEGEND'
    legend_items: list = field(default_factory=list)
    legend_image: str = ''            # 非空=用图片整体替换图例
    legend_cols: int = 1
    auto_info: bool = True            # True：井信息改动后自动重建默认表
    company_logo: str = ''            # 【R125】油公司图标；空=symbol/company.png
    contractor_logo: str = ''         # 【R125】服务商图标；空=symbol/contractor.png

    def to_dict(self) -> dict:
        return {
            'enabled': bool(self.enabled), 'style': self.style,
            'title': self.title, 'subtitle': self.subtitle,
            'well_name': self.well_name, 'scale': self.scale,
            'font_size': float(self.font_size),
            'show_border': bool(self.show_border),
            'sections': [s.to_dict() for s in (self.sections or [])],
            'legend_enabled': bool(self.legend_enabled),
            'legend_title': self.legend_title,
            'legend_items': list(self.legend_items or []),
            'legend_image': self.legend_image,
            'legend_cols': int(self.legend_cols or 1),
            'auto_info': bool(self.auto_info),
            'company_logo': self.company_logo,
            'contractor_logo': self.contractor_logo,
        }

    @classmethod
    def from_dict(cls, d) -> 'HeaderBlockSpec':
        if not isinstance(d, dict):
            return cls()
        obj = cls(
            enabled=bool(d.get('enabled', True)),
            style=str(d.get('style') or 'custom'),
            title=str(d.get('title') or ''),
            subtitle=str(d.get('subtitle') or ''),
            well_name=str(d.get('well_name') or ''),
            scale=str(d.get('scale') or ''),
            font_size=float(d.get('font_size') or 6.6),
            show_border=bool(d.get('show_border', True)),
            sections=[HeaderSectionSpec.from_dict(x) for x in (d.get('sections') or [])],
            legend_enabled=bool(d.get('legend_enabled', True)),
            legend_title=str(d.get('legend_title') or 'LEGEND'),
            legend_items=[str(x) for x in (d.get('legend_items') or [])],
            legend_image=str(d.get('legend_image') or ''),
            legend_cols=max(int(d.get('legend_cols') or 2), 1),
            auto_info=bool(d.get('auto_info', True)),
            company_logo=str(d.get('company_logo') or ''),
            contractor_logo=str(d.get('contractor_logo') or ''),
        )
        # 【R129】旧快速图默认标题迁移；副标题为空时用比例尺（居中显示）
        if obj.style == 'quicklook':
            legacy = {'QUICK LOOK LOG', 'QUICKLOOK LOG', 'QUICK LOG', ''}
            if obj.well_name and obj.title.strip().upper() in legacy:
                obj.title = f'{obj.well_name} QUICKLOOK PLOT'
            obj.title = obj.title.strip().upper()
            if not obj.subtitle.strip() and obj.scale:
                obj.subtitle = obj.scale
            _migrate_quicklook_t3(obj)
        return obj


def _migrate_quicklook_t3(block) -> None:
    """【R165】旧布局的表3 是「BOREHOLE / CASING 两段纵向堆叠」的 3 列表，
    载入时自动并成一张 6 列表（两段表名各跨 3 列、数据左右并列）。

    只迁移明确是旧形态的表（无 merges、含两段表名、列数 ≤3），
    已存在的数据行原样带回，人工改过的值不丢。
    """
    for sec in (getattr(block, 'sections', []) or []):
        rows = list(getattr(sec, 'rows', []) or [])
        if not rows or (getattr(sec, 'merges', []) or []):
            continue
        if max((len(r) for r in rows), default=0) > 3:
            continue
        idx_bh = idx_cs = -1
        for i, r in enumerate(rows):
            head = str(r[0]).strip().upper() if r else ''
            if head == 'BOREHOLE RECORD' and idx_bh < 0:
                idx_bh = i
            elif head == 'CASING RECORD' and idx_cs < 0:
                idx_cs = i
        if idx_bh < 0 or idx_cs < 0 or idx_cs < idx_bh:
            continue

        def _take(i0, i1):
            out = []
            for r in rows[i0:i1]:
                head = str(r[0]).strip().upper() if r else ''
                if head in ('SIZE(IN)', 'SIZE', 'FROM', 'TO'):
                    continue
                cells = [str(x) for x in list(r)] + ['', '', '']
                out.append(cells[:3])
            return out

        bh = _take(idx_bh + 1, idx_cs)
        cs = _take(idx_cs + 1, len(rows))
        n = max(len(bh), len(cs), 1)
        bh += [['', '', ''] for _ in range(n - len(bh))]
        cs += [['', '', ''] for _ in range(n - len(cs))]
        new_rows = [['BOREHOLE RECORD', '', '', 'CASING RECORD', '', ''],
                    ['Size(in)', 'From', 'To', 'Size(in)', 'From', 'To']]
        new_rows += [a + b for a, b in zip(bh, cs)]
        sec.rows = new_rows
        sec.align = 'grid'
        sec.bold_rows = [0, 1]
        sec.merges = [[0, 0, 3], [0, 3, 3]]


@dataclass
class FooterBlockSpec:
    """【R125】底部页脚：只保留一个开关。

    开启时把顶部道头区原样复制到图底；关闭时不占任何图面。
    不存文字/对齐/字号等额外配置，避免两套页脚语义。
    """
    enabled: bool = False

    def to_dict(self) -> dict:
        return {'enabled': bool(self.enabled)}

    @classmethod
    def from_dict(cls, d) -> 'FooterBlockSpec':
        if not isinstance(d, dict):
            return cls()
        return cls(enabled=bool(d.get('enabled', False)))


def default_footer_block(info: dict = None, well_name: str = '') -> FooterBlockSpec:
    """默认关闭；页脚内容完全由道头区复制，不再从井信息取文字。"""
    return FooterBlockSpec(enabled=False)


# ============================================================================
# 【R135】图内网格：深度横线 + 线性道十分割 + 对数道按 decade 分割
# ============================================================================
@dataclass
class GridSpec:
    """图内网格设置（可编辑、随布局保存）。

    depth_interval=0 表示按当前深度范围自动取整（约 10 格）；
    深度道、lithology/profile/facies/interpretation 道不画任何网格；
    enabled=False 为总开关关闭，任何网格线都不画。
    """
    depth_enabled: bool = True
    depth_interval: float = 10.0      # m；测井习惯：主深度网格 10m
    linear_enabled: bool = True
    linear_divisions: int = 10        # 线性道等分数（10=9 条内部分割线）
    log_enabled: bool = True
    log_minor: bool = True            # 对数道 decade 内 2..9 小网格（0.3/0.4…）
    enabled: bool = True              # 网格总开关；关闭时三类线全部不画
    color: str = '#8c8c8c'
    linewidth: float = 0.35

    def to_dict(self) -> dict:
        return {
            'enabled': bool(self.enabled),
            'depth_enabled': bool(self.depth_enabled),
            'depth_interval': float(self.depth_interval),
            'linear_enabled': bool(self.linear_enabled),
            'linear_divisions': int(self.linear_divisions),
            'log_enabled': bool(self.log_enabled),
            'log_minor': bool(self.log_minor),
            'color': str(self.color),
            'linewidth': float(self.linewidth),
        }

    @classmethod
    def from_dict(cls, d) -> 'GridSpec':
        if not isinstance(d, dict):
            return cls()
        try:
            div = int(d.get('linear_divisions') or 10)
        except (TypeError, ValueError):
            div = 10
        try:
            interval = float(d.get('depth_interval', 10.0))
        except (TypeError, ValueError):
            interval = 10.0
        try:
            lw = float(d.get('linewidth') or 0.35)
        except (TypeError, ValueError):
            lw = 0.35
        return cls(
            enabled=bool(d.get('enabled', True)),
            depth_enabled=bool(d.get('depth_enabled', True)),
            depth_interval=max(interval, 0.0),
            linear_enabled=bool(d.get('linear_enabled', True)),
            linear_divisions=min(max(div, 2), 50),
            log_enabled=bool(d.get('log_enabled', True)),
            log_minor=bool(d.get('log_minor', True)),
            color=str(d.get('color') or '#8c8c8c'),
            linewidth=min(max(lw, 0.1), 3.0),
        )


def _nice_depth_interval(span: float, target: int = 10) -> float:
    """把深度跨度分成 ~target 格，取 1/2/5×10^n 的整齐刻度。"""
    try:
        span = float(span)
    except (TypeError, ValueError):
        return 10.0
    if not math.isfinite(span) or span <= 0:
        return 10.0
    raw = span / max(int(target), 1)
    exp = 10.0 ** math.floor(math.log10(raw))
    for m in (1.0, 2.0, 5.0, 10.0):
        if m * exp >= raw - 1e-9:
            return float(m * exp)
    return float(10.0 * exp)


def _hfmt(v) -> str:
    if v is None or str(v).strip() == '':
        return ''
    try:
        return f'{float(v):.2f}'
    except (ValueError, TypeError):
        return str(v)


def _header_legend_items(info: dict) -> list:
    flat = flatten_info(info)
    parts = []
    for key, default in (('lithology_legend', 'Sandstone,Shale,Limestone,Dolomite'),
                         ('facies_legend', 'Channel,Floodplain,Delta Front,Prodelta'),
                         ('interpretation_legend', 'Oil,Gas,Water')):
        vals = [s.strip() for s in str(flat.get(key) or default).split(',') if s.strip()]
        parts.extend(vals)
    return parts


# 【R170】图头模板库：模板与井同级、按地区分目录。
# 模板只存"版式"（表结构、对齐、跨列合并、字号、图例）；井名与表里的
# 数值（钻头/套管/钻井液记录）属于井参数，套用时从当前井的图头里回填。
HEADER_TPL_REL = os.path.join('templates', 'header')


def header_template_root(base_dir: str = '') -> str:
    root = os.path.join(base_dir or os.getcwd(), HEADER_TPL_REL)
    try:
        os.makedirs(root, exist_ok=True)
    except Exception:
        pass
    return root


def list_header_templates(base_dir: str = '') -> dict:
    """→ {地区: [模板json路径, ...]}；根目录下的散装模板归到「未分组」。"""
    root = header_template_root(base_dir)
    out: dict = {}
    try:
        for name in sorted(os.listdir(root)):
            p = os.path.join(root, name)
            if os.path.isdir(p):
                files = sorted(os.path.join(p, f) for f in os.listdir(p)
                               if f.endswith('.json'))
                if files:
                    out[name] = files
        bare = sorted(os.path.join(root, f) for f in os.listdir(root)
                      if f.endswith('.json'))
        if bare:
            out['未分组'] = bare
    except Exception:
        pass
    return out


def merge_header_template(tpl: 'HeaderBlockSpec', cur: 'HeaderBlockSpec') -> 'HeaderBlockSpec':
    """模板版式 + 本井参数：表结构/对齐/合并/样式取模板，数值取当前井。

    井名、标题、比例尺永远跟随当前井；label_value 表只替换"值"格（奇数列），
    标签格保留模板；网格表（表3 钻头/套管）按行取当前井的值，行数不够则保留模板。
    """
    import copy
    new = copy.deepcopy(tpl)
    new.well_name = cur.well_name or tpl.well_name
    new.title = cur.title or tpl.title
    new.subtitle = cur.subtitle or tpl.subtitle
    new.scale = cur.scale or tpl.scale
    new.auto_info = False            # 套模板后按手工版式，不再被 info 自动覆盖
    for i, ts in enumerate(new.sections or []):
        if i >= len(cur.sections or []):
            break
        cs = cur.sections[i]
        if ts.align != cs.align or ts.ncols() != cs.ncols():
            continue
        if ts.align == 'label_value':
            rows = []
            for r_i, trow in enumerate(ts.rows or []):
                crow = cs.rows[r_i] if r_i < len(cs.rows or []) else []
                row = []
                for c_i, cell in enumerate(trow):
                    if (c_i % 2 == 1 and c_i < len(crow)
                            and str(crow[c_i]).strip()):
                        row.append(str(crow[c_i]))
                    else:
                        row.append(str(cell))
                rows.append(row)
            ts.rows = rows
        else:
            take = [list(r) for r in (cs.rows or [])][:len(ts.rows or [])]
            if take:
                ts.rows = take
    return new


def default_header_block(info: dict, kind: str = 'qlpt', well_name: str = '',
                         depth_unit: str = 'm', scale: str = '') -> HeaderBlockSpec:
    """按井信息生成默认图头（快速图 表1-3 / 综合图 LAS 信息区）。"""
    flat = flatten_info(info)
    du = (depth_unit or 'm').upper()
    # 【R180】井名以**项目里的井名**为准（调用方传入），info.json 里残留的
    #   旧井名只作兜底：同一井产物可能沿用历史井名，图头标题允许手工改。
    well = (str(well_name or '').strip()
            or str(flat.get('well_name') or '').strip())
    scale_text = str(scale or ('1:200' if du == 'M' else '1:240'))
    title = str(flat.get('ql_title' if kind == 'qlpt' else 'cmpt_title') or '')
    if kind == 'qlpt':
        # 【R129】默认图名 = 井名 + QUICKLOOK PLOT（全大写，可手工改）
        if not title:
            title = f'{well} QUICKLOOK PLOT'.strip()
        title = title.strip().upper()
        subtitle = scale_text          # 快速图副标题默认放比例尺，居中显示
    else:
        if not title:
            title = 'COMPOSITE LOG'
        subtitle = str(flat.get('field_name') or '')
    block = HeaderBlockSpec(
        style='quicklook' if kind == 'qlpt' else 'composite',
        title=title,
        subtitle=subtitle,
        well_name=well,
        scale=scale_text,
        legend_items=_header_legend_items(info),
        legend_cols=2,
        auto_info=True,
    )
    if kind == 'cmpt':
        fields = [
            ('Company', flat.get('company', '')),
            ('Country', flat.get('country', '')),
            ('Contractor', flat.get('service_company_name', '')),
            ('Field', flat.get('field_name', '')),
            ('Well Name', well or flat.get('well_name', '')),
            ('State/Prov', flat.get('state_or_province', '')),
            ('Log Date', flat.get('log_date', '')),
            ('Datum', flat.get('permanent_datum', '')),
            ('TD Driller', _hfmt(flat.get('total_depth_driller', ''))),
            ('TD Logger', _hfmt(flat.get('total_depth_logger', ''))),
            ('Start Depth', _hfmt(flat.get('start_depth', ''))),
            ('Stop Depth', _hfmt(flat.get('stop_depth', ''))),
            ('Bit Size', _hfmt(flat.get('bit_size', ''))),
            ('Casing Size', _hfmt(flat.get('current_casing_size', ''))),
            ('Mud Type', _last_mud_type(flat.get('drilling_fluid_type', ''))),
            ('Mud Density', _hfmt(flat.get('drilling_fluid_density', ''))),
            ('Mud Viscosity', _hfmt(flat.get('drilling_fluid_viscosity', ''))),
            ('Mud Loss', _hfmt(flat.get('drilling_fluid_loss', ''))),
        ]
        rows = []
        for i in range(0, len(fields), 4):
            row = []
            for lab, val in fields[i:i + 4]:
                row.extend([lab, val])
            rows.append(row)
        block.sections = [HeaderSectionSpec(
            title='LAS INFORMATION', rows=rows, align='label_value')]
        block.font_size = 5.8
        block.legend_cols = 2
        return block

    # quick look：表1 井位信息（15）、表2 钻井液/参数（12）、表3 井眼/套管
    coord = str(flat.get('well_coordinate') or '')
    if not coord and (flat.get('x_coordinate') or flat.get('y_coordinate')):
        coord = f"X:{flat.get('x_coordinate', '')} Y:{flat.get('y_coordinate', '')}"
    if not coord and (flat.get('latitude') or flat.get('longitude')):
        coord = f"Lat:{flat.get('latitude', '')} Long:{flat.get('longitude', '')}"
    _d0 = _hfmt(flat.get('start_depth', ''))
    _d1 = _hfmt(flat.get('stop_depth', ''))
    _interval = ('%s-%s %s' % (_d0, _d1, du)) if (_d0 or _d1) else ''
    t1 = [
        ('Company', flat.get('company', '')),
        ('Field', flat.get('field_name', '')),
        ('Well Coordinate', coord),
        ('Spud Date', flat.get('spud_date', '')),
        ('TD Date', flat.get('td_date', '')),
        ('Log Date', flat.get('log_date', '')),
        ('Process Date', flat.get('process_date', '')),
        ('Logged Interval', _interval),
        ('Ele. KB', flat.get('elevation_kb', '')),
        ('Ele. GL', flat.get('elevation_gl', '')),
        ('Well Type', flat.get('well_type', '')),
        ('Equip. NO.', flat.get('equipment_no', '')),
        ('RIG Name', flat.get('rig_name', '')),
        ('Processed By', flat.get('processed_by', '')),
        ('Corrected BY', flat.get('corrected_by', '')),
    ]
    _bit = _hfmt(flat.get('bit_size', ''))
    t2 = [
        ('Bit Size', ('%s IN' % _bit) if _bit else ''),
        ('Type of Fluid', _last_mud_type(flat.get('drilling_fluid_type', ''))),
        ('Density / Viscosity',
         '%s / %s' % (_hfmt(flat.get('drilling_fluid_density', '')),
                      _hfmt(flat.get('drilling_fluid_viscosity', '')))),
        ('PH / Fluid Loss',
         '%s / %s' % (_hfmt(flat.get('drilling_fluid_ph', '')),
                      _hfmt(flat.get('drilling_fluid_loss', '')))),
        ('RM at Meas. Temp.', flat.get('rm_meas_temp', '')),
        ('RMF at Meas. Temp.', flat.get('rmf_meas_temp', '')),
        ('RMC at Meas. Temp.', flat.get('rmc_meas_temp', '')),
        ('RM at BHT', flat.get('rm_bht', '')),
        ('Time Since Circ.', flat.get('time_since_circulation', '')),
        ('Max. Record Temp.', flat.get('max_record_temp', '')),
        ('Field Recorded By', flat.get('field_recorded_by', '')),
        ('Field Witnessed By', flat.get('field_witnessed_by', '')),
    ]
    def _pair_rows(items, npair=2):
        rows = []
        for i in range(0, len(items), npair):
            row = []
            for a, b in items[i:i + npair]:
                row.extend([a, b])
            rows.append(row)
        return rows
    # 【R165】表3 钻头/套管合并成一张表：BOREHOLE | CASING 两个表名各跨 3 列、
    #   两组 Size/From/To 数据左右并列（原来两段纵向堆叠，表名挤在第一列）。
    _bh_rows = [[str(r.get('size', '')), str(r.get('from', '')), str(r.get('to', ''))]
                for r in _wellinfo_rec_rows(flat.get('borehole_record', ''))]
    _cs_rows = [[str(r.get('size', '')), str(r.get('from', '')), str(r.get('to', ''))]
                for r in _wellinfo_rec_rows(flat.get('casing_record', ''))]
    _n_data = max(len(_bh_rows), len(_cs_rows), 1)
    _bh_rows += [['', '', ''] for _ in range(_n_data - len(_bh_rows))]
    _cs_rows += [['', '', ''] for _ in range(_n_data - len(_cs_rows))]
    t3 = [['BOREHOLE RECORD', '', '', 'CASING RECORD', '', ''],
          ['Size(in)', 'From', 'To', 'Size(in)', 'From', 'To']]
    for _b, _c in zip(_bh_rows, _cs_rows):
        t3.append(_b + _c)
    block.sections = [
        HeaderSectionSpec(title='表1  井位信息', rows=_pair_rows(t1, 2)),
        HeaderSectionSpec(title='表2  钻井液 / 测量参数', rows=_pair_rows(t2, 2)),
        HeaderSectionSpec(title='表3  井眼 / 套管记录', rows=t3,
                          align='grid', bold_rows=[0, 1],
                          merges=[[0, 0, 3], [0, 3, 3]]),
    ]
    block.font_size = 5.6
    block.legend_cols = 2
    return block


def load_header_fields(info: dict) -> list[HeaderField]:
    """井信息 → 可编辑字段清单（按优先级分组排序）。"""
    fields: list[HeaderField] = []
    if not isinstance(info, dict):
        return fields
    for sec, vals in info.items():
        if sec.startswith('_') or not isinstance(vals, dict):
            continue
        for k, v in vals.items():
            if k.startswith('_'):
                continue
            fields.append(HeaderField(
                section=sec, key=k,
                label=FIELD_LABELS.get(k, k),
                value='' if v is None else str(v),
                group=sec))
    order = {s: i for i, s in enumerate(PRIORITY_SECTIONS)}
    fields.sort(key=lambda f: (order.get(f.section, 99), f.section, f.key))
    return fields


def save_header_field(info_path: str, section: str, key: str, value: str) -> bool:
    """写回单个图头字段（保持分组结构，其余字段不动）。"""
    if not info_path or not section or not key:
        return False
    data: dict = {}
    if os.path.exists(info_path):
        try:
            with open(info_path, 'r', encoding='utf-8-sig') as f:
                data = json.load(f)
        except Exception:
            data = {}
    if not isinstance(data, dict):
        data = {}
    grp = data.get(section)
    if not isinstance(grp, dict):
        grp = {}
    grp[key] = value
    data[section] = grp
    try:
        with open(info_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False


# ============================================================================
# 【R81 合并自 logsys/logview/canvas.py】
# ============================================================================

"""多道交互测井图画布。

【R80 交互绘图】
交互约定（对齐行业通用测井图交互习惯，非任何单一厂商专有交互）：
    滚轮        = 以光标所在深度为锚点缩放
    左键拖拽    = 平移深度窗口
    右键拖拽    = 框选深度区间放大
    中键单击    = 复位到全井
    鼠标移动    = 跨道深度游标 + 实时读值
    双击        = 复位到全井

所有道共享深度轴（sharey），保证任意缩放级别下严格深度对齐。
曲线用**包络降采样**绘制（见 decimate.py），薄层尖峰不失真。
"""




#: 版面比例
FIG_HEADER_FRAC = 0.085     # 图头条（井名/图题/深度范围/比例尺）
HEADER_BLOCK_TITLE_H = 0.040  # 【R122】可编辑图头：标题区高度
HEADER_BLOCK_TITLE_H_QL = 0.076  # 【R129】快速图标题行更高：主标题 + 居中比例尺
HEADER_BLOCK_ROW_H = 0.022    # 图头表格每行高度（fig 比例）
HEADER_BLOCK_PAD = 0.010      # 图头底部留白
HEADER_BLOCK_MAX_FRAC = 0.36  # 图头最高占比（防止把曲线区压没）
TRACK_HEADER_FRAC = 0.105   # 道头带（道名 + 曲线名 + 左右刻度/单位）
HEADER_ROW_STEP = 0.038     # 【R190】道头每条曲线刻度线的固定行距（全部道统一）
HEADER_BASE_GAP = 0.020     # 【R190】最下面一条刻度线距曲线区顶边的距离（留单位行）
HEADER_MAX_FRAC = 0.315     # 【R190】道头最大高度（曲线特别多时封顶；行距加大后同步抬高）
HEADER_NAME_OFFSET = 0.0076  # 【R190】曲线名在刻度线上方的高度（字放大后相应上移）
HEADER_UNIT_OFFSET = 0.0076  # 【R190】单位在刻度线下方的高度
HEADER_LABEL_SCALE = 1.45   # 【R190】曲线名字号放大系数（只放大曲线名，刻度数字不动）
LEFT_MARGIN = 0.012
RIGHT_MARGIN = 0.988
BOTTOM_MARGIN = 0.012
# 【R134】道/曲线区框线：外框与道间分割线统一口径（颜色/线宽单一来源）
TRACK_FRAME_COLOR = 'black'
TRACK_FRAME_LW = 0.8         # 整图外框（左/右/上/下）
TRACK_DIVIDER_LW = 0.6       # 道间纵向分割线（含道头带）

MIN_SPAN = 2.0               # 最小可视深度跨度，防止无限放大
CURSOR_COLOR = '#e74c3c'

#: 岩性/解释道的定性列候选
LITH_COLUMNS = ('LITHOLOGY', 'LITHOLOGY_MC', 'CORE_LITH', 'lithology_identification')
INTERP_COLUMNS = ('INTERPRETATION', 'fluid_identification', 'LITH_MC_CONF')


def _fluid_colors() -> dict:
    """流体色表（合并后与静态出图同文件，直接引用）。"""
    return dict(FLUID_COLOR)


def _fluid_labels() -> dict:
    return dict(FLUID_LABEL_CN)


# ============================================================================
# 【R187】可编辑解释层：图面层 ↔ 逐点数据 ↔ 层表 CSV ↔ 成果 LAS 同源
# ----------------------------------------------------------------------------
# 用户诉求："能选择测井解释的层，拖动改变其厚度和右键改变其结论或可以删除，
# 结果存入 las，编号自动更新"。
# 设计要点：
#   ① 画布持有唯一一份层列表 ``TrackCanvas.layers``（[{id,top,base,label,lith}]），
#      窗口与画布共用同一个 list 对象 —— 拖动、右键改结论、删除都在同一份数据上；
#   ② 层号 = 按顶深排序后的序号，任何增删/拖边界之后统一重编号（1..N 连续）；
#   ③ 落盘三件：层表 CSV（人看的表）、`*_layers_edit.json`（图面留档，重开图
#      优先读它，避免改不了 1.6 MB 的 `*_processed.csv`）、成果 LAS（含逐点
#      LAYER_ID / LAYER_LABEL / LAYER_TOP / LAYER_BASE / LAYER_THICK 曲线）。
# ============================================================================

#: 右键可改的结论（顺序即菜单顺序）
LAYER_EDIT_TAGS = ('OIL', 'GAS', 'OIL_GAS', 'OIL_WATER', 'GAS_WATER',
                   'WATER', 'DRY', 'NonReservoir')
LAYER_TAG_CN = {'OIL': '油层', 'GAS': '气层', 'OIL_GAS': '油气同层',
                'OIL_WATER': '油水同层', 'GAS_WATER': '气水同层',
                'WATER': '水层', 'DRY': '致密/干层', 'NonReservoir': '非储层'}
#: 判为"可编辑储层层"的标签（NonReservoir 是背景，不参与选层/编号）
LAYER_STORE_TAGS = ('OIL', 'GAS', 'OIL_GAS', 'OIL_WATER', 'GAS_WATER',
                    'WATER', 'DRY', 'CONDENSATE')
_LAYER_BACKUP_DONE: set = set()     # 本进程已备份过的文件（避免刷屏 .bak）


def normalize_layer_tag(value) -> str:
    """任意结论写法 → 内部标签（OIL / GAS / OIL_GAS / … / NonReservoir / ''）。"""
    s = str(value if value is not None else '').strip()
    if not s or s.lower() in ('nan', 'none', 'null', 'undefined'):
        return ''
    up = s.upper().replace('-', '_').replace(' ', '_')
    if up in LAYER_EDIT_TAGS:
        return up
    if up in ('NONRESERVOIR', 'NON_RESERVOIR', 'NONRES', 'NR'):
        return 'NonReservoir'
    key = _LOOKUP.get(s.lower()) or _LOOKUP.get(s.lower().replace('-', '_'))
    if key:
        return key
    for cn, tag in LAYER_TAG_CN.items():     # 中文结论（油层/气层/油水同层…）
        if cn and cn in s:
            return tag
    return up


def layer_tag_cn(tag) -> str:
    """内部标签 → 中文显示名。"""
    t = normalize_layer_tag(tag)
    return LAYER_TAG_CN.get(t, t or '—')


def layer_base_name(out_dir: str, well_name: str) -> str:
    """结果文件前缀：沿用已存在的 `*_processed.csv` / `*_interpretation_layers.csv`。"""
    if out_dir:
        for path, suffix in ((find_processed_csv(out_dir, well_name), '_processed'),
                             (find_layers_csv(out_dir, well_name),
                              '_interpretation_layers')):
            if path:
                stem = os.path.splitext(os.path.basename(path))[0]
                if stem.lower().endswith(suffix.lower()):
                    return stem[:-len(suffix)]
                return stem
    return str(well_name or 'WELL')


def _layer_step_of(df, depth_col='MD') -> float:
    """采样步长（拖层界时按它吸附，保证边界落在采样点上）。"""
    try:
        md = pd.to_numeric(df[depth_col], errors='coerce').to_numpy(dtype=float)
        d = np.diff(md[np.isfinite(md)])
        d = d[np.isfinite(d) & (d > 0)]
        if d.size:
            return float(np.median(d))
    except Exception:
        pass
    return 0.125


def layers_from_well_data(wd) -> list:
    """井数据 → 可编辑层列表（按顶深排序、id 从 1 连续编号）。

    优先级：编辑留档 ``*_layers_edit.json`` → 层表 CSV → 逐点 ``LAYER_ID``。
    留档优先，是为了让"图面上改过的层"在重开图后仍然是改后的样子
    （既不回写 1.6 MB 的 processed.csv，也不丢改动）。
    """
    df = getattr(wd, 'df', None)
    out_dir = str(getattr(wd, 'out_dir', '') or '')
    well = str(getattr(wd, 'well_name', '') or '')
    base = layer_base_name(out_dir, well) if out_dir else ''
    out: list = []

    # ① 图面留档
    if out_dir and base:
        side = _read_json(os.path.join(out_dir, f'{base}_layers_edit.json'))
        rows = side.get('layers') if isinstance(side, dict) else None
        for r in (rows or []):
            try:
                top, bb = float(r.get('top')), float(r.get('base'))
            except (TypeError, ValueError):
                continue
            tag = normalize_layer_tag(r.get('label'))
            if bb <= top or tag not in LAYER_STORE_TAGS:
                continue
            out.append({'top': top, 'base': bb, 'label': tag,
                        'lith': str(r.get('lith') or ''),
                        'group': str(r.get('group') or '')})

    # ② 层表（logInt 产出的 `*_interpretation_layers.csv`）
    if not out:
        tbl = getattr(wd, 'layers', None)
        if tbl is not None and len(tbl):
            cols = {str(c).strip().upper(): c for c in tbl.columns}
            c_top = cols.get('TOP_MD') or cols.get('TOP')
            c_base = cols.get('BASE_MD') or cols.get('BOTTOM_MD') or cols.get('BASE')
            c_itp = cols.get('INTERPRETATION') or cols.get('CONCLUSION')
            c_lith = cols.get('LITHOLOGY')
            if c_top and c_base:
                for _, r in tbl.iterrows():
                    try:
                        top, bb = float(r[c_top]), float(r[c_base])
                    except (TypeError, ValueError, KeyError):
                        continue
                    tag = normalize_layer_tag(r.get(c_itp) if c_itp else '')
                    if bb <= top or tag not in LAYER_STORE_TAGS:
                        continue
                    out.append({'top': top, 'base': bb, 'label': tag,
                                'lith': str(r.get(c_lith) or '') if c_lith else '',
                                'group': str(r.get(cols.get('GROUP_NAME')) or '')
                                if cols.get('GROUP_NAME') else ''})

    # ③ 逐点 LAYER_ID（没有层表时按逐点连续分组还原）
    if not out and df is not None and len(df) and 'MD' in df.columns \
            and 'LAYER_ID' in df.columns:
        md = pd.to_numeric(df['MD'], errors='coerce').to_numpy(dtype=float)
        lid = pd.to_numeric(df['LAYER_ID'], errors='coerce').to_numpy(dtype=float)
        lab = (df['LAYER_LABEL'].fillna('').astype(str).to_numpy()
               if 'LAYER_LABEL' in df.columns else np.array([''] * len(df), object))
        step = _layer_step_of(df)
        runs: list = []
        for i in range(len(md)):
            if not np.isfinite(lid[i]):
                continue
            if runs and runs[-1][0] == lid[i] and runs[-1][2] == i - 1:
                runs[-1][2] = i
            else:
                runs.append([lid[i], i, i])
        for _k, i0, i1 in runs:
            tag = ''
            for j in range(i0, i1 + 1):
                tag = normalize_layer_tag(lab[j])
                if tag:
                    break
            if tag not in LAYER_STORE_TAGS:
                continue
            top = float(md[i0])
            bb = float(md[i1]) + step
            if bb > top:
                out.append({'top': top, 'base': bb, 'label': tag, 'lith': ''})

    out.sort(key=lambda L: (float(L['top']), float(L['base'])))
    for i, L in enumerate(out, start=1):
        L['id'] = i
    return out


def apply_layers_to_df(df, layers, depth_col='MD', base_label='NonReservoir'):
    """把层列表写回逐点数据：LAYER_ID / LAYER_LABEL / INTERPRETATION + 顶底厚度。

    层外点（含被删除层的原范围）统一回到 ``base_label``（默认非储层），
    这样"删一层"在下游（报告 / 快速图 / 复算）就是真的删掉，不是留着旧框。
    """
    if df is None or getattr(df, 'empty', True) or depth_col not in df.columns:
        return df
    md = pd.to_numeric(df[depth_col], errors='coerce').to_numpy(dtype=float)
    n = len(md)
    order = sorted(layers or [], key=lambda L: (float(L['top']), float(L['base'])))
    lid = np.full(n, np.nan)
    lab = np.array([''] * n, dtype=object)
    ltop = np.full(n, np.nan)
    lbase = np.full(n, np.nan)
    lthick = np.full(n, np.nan)
    for i, L in enumerate(order, start=1):
        t, b = float(L['top']), float(L['base'])
        if b <= t:
            continue
        m = (md >= t - 1e-9) & (md < b - 1e-9)
        if i == len(order):                       # 最后一层含底端点
            m |= np.isclose(md, b, atol=1e-9)
        lid[m] = float(i)
        lab[m] = str(L.get('label') or '')
        ltop[m] = t
        lbase[m] = b
        lthick[m] = b - t
    out = df.copy()
    out['LAYER_ID'] = pd.array(np.where(np.isfinite(lid), lid, np.nan),
                               dtype='Float64')
    out['LAYER_LABEL'] = pd.Series(lab, index=out.index, dtype=object)
    out['LAYER_TOP'] = ltop
    out['LAYER_BASE'] = lbase
    out['LAYER_THICK'] = lthick
    itp = np.array([base_label] * n, dtype=object)
    fin = np.isfinite(lid)
    itp[fin] = lab[fin]
    out['INTERPRETATION'] = pd.Series(itp, index=out.index, dtype=object)
    return out


def layers_to_table(layers, df=None, depth_col='MD'):
    """层列表 → 层表 DataFrame（列与 logInt 的 `*_interpretation_layers.csv` 对齐）。"""
    md = None
    phi = rt = sw = None
    if df is not None and depth_col in getattr(df, 'columns', []):
        md = pd.to_numeric(df[depth_col], errors='coerce').to_numpy(dtype=float)

        def _col(*names):
            for nm in names:
                if nm in df.columns:
                    return pd.to_numeric(df[nm], errors='coerce').to_numpy(dtype=float)
            return None

        phi = _col('PHI', 'POR', 'PHI_DISP')
        rt = _col('RT', 'RTI')
        sw = _col('SW', 'SW_DISP', 'Sw')

    rows = []
    order = sorted(layers or [], key=lambda L: (float(L['top']), float(L['base'])))
    for i, L in enumerate(order, start=1):
        t, b = float(L['top']), float(L['base'])
        row = {'LAYER_ID': i,
               'GROUP_ID': L.get('gid', ''),
               'GROUP_NAME': L.get('group', ''),
               'TOP_MD': round(t, 3),
               'BASE_MD': round(b, 3),
               'THICKNESS': round(b - t, 3),
               'LITHOLOGY': L.get('lith', ''),
               'INTERPRETATION': L.get('label', ''),
               'POINTS': 0, 'PHI_MEAN': '', 'RT_MEAN': '', 'SW_MEAN': '',
               'COMBINED': 'NO', 'SUB_LAYERS': ''}
        if md is not None:
            m = (md >= t - 1e-9) & (md < b - 1e-9)
            row['POINTS'] = int(np.count_nonzero(m))
            for key, arr in (('PHI_MEAN', phi), ('RT_MEAN', rt), ('SW_MEAN', sw)):
                if arr is None or not m.any():
                    continue
                v = arr[m]
                v = v[np.isfinite(v)]
                row[key] = round(float(np.mean(v)), 4) if v.size else ''
        rows.append(row)
    return pd.DataFrame(rows)


def _las_ascii(text, limit: int = 0) -> str:
    """LAS 文本安全化：非 ASCII 字符去掉、空白并成下划线。

    LAS 2.0 按空白分列、且下游读取器常按 latin-1 解码：中文 UTF-8 字节里
    可能出现 0xA0/0x85 这类"看起来是空白"的字节，会让一行被拆成多列，
    整份文件列数错位（lasio 直接报 Cannot reshape）。所以结论列/表头一律
    落成 ASCII，中文只留在 CSV 层表和图面上。
    """
    s = str(text if text is not None else '')
    s = ''.join(ch if ord(ch) < 128 else '' for ch in s)
    s = re.sub(r'\s+', '_', s).strip('_')
    if limit and len(s) > limit:
        s = s[:limit]
    return s


def write_las_from_df(df, path, well='', info=None, depth_col='MD',
                      null_value=-999.25):
    """把 DataFrame 写成 LAS 2.0（数值曲线 + 文本结论列），含层号/层顶底。

    与 logInt 的成果 LAS 同格式：解释结论列按文本原样写出（其它软件读回
    INTERPRETATION / LAYER_LABEL 仍是字符串），层号与层顶底写成数值曲线，
    换软件或在 logvis 里重开都能直接还原层框。
    """
    if df is None or getattr(df, 'empty', True):
        raise ValueError('数据为空，无法写 LAS')
    if depth_col not in df.columns:
        for cand in ('DEPT', 'DEPTH', 'MD_'):
            if cand in df.columns:
                depth_col = cand
                break
    if depth_col not in df.columns:
        raise ValueError('数据缺深度列（MD/DEPT）')
    md = pd.to_numeric(df[depth_col], errors='coerce')
    if md.isna().all():
        raise ValueError('深度列全为空')

    num_cols, txt_cols = [], []
    for c in df.columns:
        if c == depth_col or str(c).startswith('_'):
            continue
        s = df[c]
        try:
            if pd.api.types.is_numeric_dtype(s) and not pd.api.types.is_bool_dtype(s):
                num_cols.append(c)
            elif pd.api.types.is_object_dtype(s) or pd.api.types.is_string_dtype(s):
                if s.fillna('').astype(str).str.strip().ne('').any():
                    txt_cols.append(c)
        except Exception:
            continue

    info = info if isinstance(info, dict) else {}
    sec = info.get('井信息') if isinstance(info.get('井信息'), dict) else {}
    well_nm = _las_ascii(info.get('well_name') or sec.get('well_name') or well
                         or 'WELL', 40) or 'WELL'
    comp = _las_ascii(info.get('company') or sec.get('company') or '', 40)
    fld = _las_ascii(info.get('field_name') or sec.get('field') or '', 40)
    loc = _las_ascii(info.get('country') or info.get('location') or '', 40)
    unit = 'ft' if str(info.get('depth_unit', 'm')).lower().startswith('f') else 'm'
    step = float(np.nanmedian(np.diff(md.to_numpy(dtype=float)))) if len(md) > 1 else 0.0
    step = step if np.isfinite(step) and step > 0 else 0.125

    units = {'GR': 'GAPI', 'DT': 'us/ft', 'DTC': 'us/ft', 'PE': 'b/e',
             'DEN': 'g/cc', 'RHOB': 'g/cc', 'ZDEN': 'g/cc', 'CNL': 'v/v',
             'NPHI': 'v/v', 'CALI': 'in', 'BS': 'in', 'MD': unit,
             'LAYER_TOP': unit, 'LAYER_BASE': unit, 'LAYER_THICK': unit}
    for _c in num_cols:
        if _c.upper() in ('AT10', 'AT20', 'AT30', 'AT60', 'AT90', 'RT', 'RTI',
                          'RES', 'LLD', 'LLS', 'MSFL'):
            units.setdefault(_c, 'ohmm')
        elif _c.upper().startswith('SW') or _c.upper() in ('VSH', 'VCLAY', 'PHI',
                                                          'POR', 'SO', 'SG'):
            units[_c] = 'v/v'
        elif _c.endswith('_ID'):
            units.setdefault(_c, '')

    lines = ['~VERSION INFORMATION',
             ' VERS.   2.0 : CWLS LOG ASCII STANDARD - VERSION 2.0',
             ' WRAP.   NO  : ONE LINE PER DEPTH STEP',
             '~WELL INFORMATION BLOCK',
             '#MNEM.UNIT       DATA           DESCRIPTION',
             ' STRT.%s       %.4f     : START DEPTH' % (unit, float(np.nanmin(md))),
             ' STOP.%s       %.4f     : STOP DEPTH' % (unit, float(np.nanmax(md))),
             ' STEP.%s       %.6f     : STEP' % (unit, step),
             ' NULL.         %.2f     : NULL VALUE' % null_value,
             ' COMP.         %s : COMPANY' % str(comp)[:40],
             ' WELL.         %s : WELL' % str(well_nm)[:40],
             ' FLD.          %s : FIELD' % str(fld)[:40],
             ' LOC.          %s : LOCATION' % str(loc)[:40],
             ' DATE.         %s : DATE' % datetime.datetime.now().strftime('%Y-%m-%d'),
             ' CMT._INTERP_LAYERS_EDITED_BY_LOGVIS_R187 : LAYER_ID RE-NUMBERED BY TOP, '
             'INTERPRETATION/LAYER_LABEL = LAYER RESULT, LAYER_TOP/BASE/THICK = BOUNDS',
             '~CURVE INFORMATION',
             '#MNEM.UNIT       API CODE       DESCRIPTION']
    for c in [depth_col] + num_cols + txt_cols:
        lines.append(' %-16s%-12s : %s' % (str(c) + '.', units.get(c, ''),
                                           'LAYER EDIT' if c in txt_cols else ''))
    lines.append('~A  ' + ' '.join(['%-16s' % str(c) for c in
                                    [depth_col] + num_cols + txt_cols]))

    def _fmt(c, v):
        if v is None or (isinstance(v, float) and not np.isfinite(v)):
            return str(null_value)
        if c in txt_cols:
            s = _las_ascii(v)
            return s if s else str(null_value)
        try:
            f = float(v)
        except (TypeError, ValueError):
            return str(v)
        if not np.isfinite(f):
            return str(null_value)
        if c.endswith('_ID'):
            return '%.0f' % f
        return '%.4f' % f

    cols = [depth_col] + num_cols + txt_cols
    values = {c: df[c].to_numpy() for c in df.columns}
    for i in range(len(df)):
        parts = []
        for k, c in enumerate(cols):
            s = _fmt(c, values[c][i])
            parts.append(s if k == 0 else s.rjust(12))
        lines.append(' ' + ' '.join(parts))

    out_dir = os.path.dirname(os.path.abspath(path))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write('\n'.join(lines) + '\n')
    return str(path)


def _backup_once(path: str) -> str:
    """首次写某文件前留一份 `.bak-时间戳`（同进程只备一次，避免刷屏）。"""
    if not path or not os.path.exists(path) or path in _LAYER_BACKUP_DONE:
        return ''
    try:
        stamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
        dst = f'{path}.bak-{stamp}'
        shutil.copy2(path, dst)
        _LAYER_BACKUP_DONE.add(path)
        return dst
    except Exception:
        return ''


def save_layer_edits(out_dir, well_name, layers, df=None, depth_col='MD',
                     info=None):
    """把编辑后的层落盘：层表 CSV + 图面留档 JSON + 成果 LAS。

    返回 {'table':…, 'json':…, 'las':…, 'las_written':bool}；目录不可写时
    对应项为空串，不抛异常（图面编辑不能因为落盘失败而丢）。
    """
    res = {'table': '', 'json': '', 'las': '', 'error': ''}
    out_dir = str(out_dir or '')
    if not out_dir or not os.path.isdir(out_dir):
        res['error'] = '结果目录不存在，未落盘'
        return res
    base = layer_base_name(out_dir, well_name) or str(well_name or 'WELL')
    order = sorted(layers or [], key=lambda L: (float(L['top']), float(L['base'])))
    for i, L in enumerate(order, start=1):
        L['id'] = i

    # ① 层表 CSV（人看/报告用）
    try:
        tbl = layers_to_table(order, df, depth_col=depth_col)
        table_path = os.path.join(out_dir, f'{base}_interpretation_layers.csv')
        _backup_once(table_path)
        tbl.to_csv(table_path, index=False, encoding='utf-8-sig')
        res['table'] = table_path
    except Exception as e:
        res['error'] = f'层表写盘失败：{e}'

    # ② 图面留档（重开图时优先读，processed.csv 不动）
    try:
        side_path = os.path.join(out_dir, f'{base}_layers_edit.json')
        payload = {'version': 1,
                   'well': str(well_name or ''),
                   'saved': datetime.datetime.now().isoformat(timespec='seconds'),
                   'layers': [{'id': int(L.get('id', i + 1)),
                               'top': round(float(L['top']), 4),
                               'base': round(float(L['base']), 4),
                               'label': str(L.get('label') or ''),
                               'lith': str(L.get('lith') or ''),
                               'group': str(L.get('group') or '')}
                              for i, L in enumerate(order)]}
        with open(side_path, 'w', encoding='utf-8') as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        res['json'] = side_path
    except Exception as e:
        res['error'] = (res['error'] + '；' if res['error'] else '') + f'留档写盘失败：{e}'

    # ③ 成果 LAS（本模块的最终交付：层号/层顶底/结论都在里面）
    # 【R190】主产物按井名命名 <井名>.las，供 logvis 直接读取出图；
    # 同步 _interpreted.LAS 兼容副本，不破坏既有索引/清单引用。
    las_path = _first_existing(out_dir, [f'{base}.las', f'{base}.LAS',
                                         f'{base}_interpreted.LAS',
                                         f'{base}_interpreted.las'])
    if not las_path:
        las_path = os.path.join(out_dir, f'{base}.las')
    try:
        out_df = apply_layers_to_df(df, order, depth_col=depth_col) if df is not None else None
        if out_df is not None:
            _backup_once(las_path)
            write_las_from_df(out_df, las_path, well=well_name, info=info,
                              depth_col=depth_col)
            compat = os.path.join(out_dir, f'{base}_interpreted.LAS')
            if os.path.abspath(las_path) != os.path.abspath(compat):
                try:
                    shutil.copy2(las_path, compat)
                except OSError:
                    pass
            res['las'] = las_path
            res['las_written'] = True
    except Exception as e:
        res['las_written'] = False
        res['error'] = (res['error'] + '；' if res['error'] else '') + f'LAS 写盘失败：{e}'
    return res


class TrackCanvas(FigureCanvasQTAgg):
    """多道交互测井图画布（PyQt5 / FigureCanvasQTAgg）。

    【R83】由 tkinter 迁移到 PyQt5：
      - FigureCanvasQTAgg 本身即 QWidget，无单独的 tkcanvas 子控件；
      - ``self.widget`` 保留为画布自身，兼容窗口/测试里的既有引用；
      - 曲线拖入用 Qt 原生 DnD（dragEnterEvent/dropEvent），落点用 Qt 坐标；
      - matplotlib 的 mpl_connect 事件与后端无关，绘制逻辑全部不动。
    """

    def __init__(self, parent=None, **kwargs):
        width = kwargs.pop('width', None)
        height = kwargs.pop('height', None)
        self.figure = Figure(facecolor='white')
        super().__init__(self.figure)
        if parent is not None:
            self.setParent(parent)
        self.widget = self                   # Qt 下画布自身就是控件
        self._array_axes: dict = {}          # 【R82】二维道 → (ArrayData, axis)
        if width:
            self.setMinimumWidth(int(width))
        if height:
            self.setMinimumHeight(int(height))
        self.setMouseTracking(True)
        self.setAcceptDrops(True)            # 允许曲线拖入
        self.setFocusPolicy(Qt.StrongFocus)  # 滚轮/键盘（PageUp/Down、Esc）不需先点别处
        self.well_data = None
        self.catalog = []                    # 曲线目录（窗口每次刷新时同步过来，取单位用）
        self.tracks: list[TrackSpec] = []
        self.axes: list = []
        self.top = 0.0
        self.bottom = 1.0
        self.hzoom = 1.0      # 横向放大倍数（>1 时可左右拖/滚）
        self.hshift = 0.0     # 图幅横向偏移（0..span*(hzoom-1)）
        self.full_top = 0.0
        self.full_bottom = 1.0
        self.header_lines: list[str] = []
        self.header_block = None             # 【R122】可编辑图头（独立于道/曲线）
        self.footer_block = None             # 【R125】页脚=道头区复制开关
        self.grid_spec = GridSpec()          # 【R135】深度/线性/对数网格
        self.scale_text = ''
        self._drag = None
        self._cursor_lines = []
        self._layout_sig = None
        self._cursor_depth = None
        self.selected_track_id = ''          # 【R122】当前选中道（拖放/加曲线目标）
        self._selection_artist = None
        self._drop_hover_id = ''
        self._drop_hover_artist = None
        self._header_artists = []            # 【R122】图头文字/线/图例，重绘前清理
        self._footer_artists = []             # 【R125】页脚道头副本 artist，重绘前清理
        # 【R110】可视化标注形状（矩形 / 直线 / 多边形），坐标为 深度 + 图幅横向比例
        self.shapes: list[dict] = []
        self.shape_mode = ''
        self._shape_start = None
        self._shape_pts: list[tuple[float, float]] = []
        self._shape_preview = None
        self.on_shapes_changed = None    # 形状增删后回调（窗口保存布局用）
        self.on_tracks_resized = None    # 【R175】拖拽改道宽后回调（窗口标脏/存布局）
        self.on_curves_reordered = None   # 【R176】道内曲线拖拽换序后回调
        self.on_curve_spans_changed = None  # 【R177】曲线横向占位变化后回调
        self._curve_drag = None           # 【R176】道头曲线名拖动状态
        self._curve_ghost = []            # 【R176】拖动时的提示 artist
        self._resize_hover = (None, '')   # 悬停中的道边界 (idx, side)
        # 【R187】可编辑解释层：窗口与本画布共用同一个 list 对象（就地改，不复制）
        self.layers: list[dict] = []
        self.layer_sel = -1               # 当前选中层在 self.layers 中的下标
        self.layer_show_label = True      # 层内是否显示"油层/气层"文字
        self.on_layers_changed = None     # 层被拖动/改结论/删除后的回调（窗口落盘）
        self.on_layer_menu = None         # (layer_index, global_pos) 右键菜单
        self._layer_drag = None           # 拖层界时的锚定信息
        self._layer_hover = (None, '')    # 悬停中的层界 (idx, 'top'/'base')
        self._layer_tip = []              # 拖动时跟随鼠标的深度提示

        # 回调（由窗口注入）
        self.on_cursor = None       # (depth, values:dict)
        self.on_range = None        # (top, bottom)
        self.on_track_click = None  # (track_id, x_data) —— 供拖放落点判定
        self.on_header_click = None  # (track_id) —— 点道头刻度条即打开该道属性编辑
        self.on_track_menu = None    # (track_id, index, global_pos) —— 道右键菜单
        # 【R191】道头填充行：点一下直接改这条填充；右键给快捷菜单
        self.on_fill_row_click = None   # (track_id, column)
        self.on_fill_row_menu = None    # (track_id, column, global_pos)
        # 【R192】密度-中子交会合并行：点一下改两套刻度 + 填充
        self.on_pair_row_click = None   # (track_id, column_a)
        self.on_pair_row_menu = None    # (track_id, column_a, global_pos)
        self.on_hzoom = None         # 横向缩放变化回调（窗口同步横向滚动条）
        self.on_drop = None         # (column, track_id) —— Qt 拖放落点
        # 【R94】(payload_json, track_id) —— 从项目树拖整份数据（LAS/气测…）进来
        self.on_drop_dataset = None

        self.mpl_connect('scroll_event', self._on_scroll)
        self.mpl_connect('button_press_event', self._on_press)
        self.mpl_connect('motion_notify_event', self._on_motion)
        self.mpl_connect('button_release_event', self._on_release)
        self.mpl_connect('figure_leave_event', lambda e: self._clear_cursor())

    # ------------------------------------------------------------------
    # Qt 原生拖放：曲线目录 → 画布（R83）
    # ------------------------------------------------------------------
    def dragEnterEvent(self, event):
        md = event.mimeData()
        if md is not None and (md.hasFormat('application/x-logvis-curve')
                               or md.hasFormat('application/x-logint-dataset')):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        md = event.mimeData()
        if md is not None and (md.hasFormat('application/x-logvis-curve')
                               or md.hasFormat('application/x-logint-dataset')):
            try:
                p = event.pos()
                self.set_drop_hover(self.track_at_pixel(p.x(), p.y()))
            except Exception:
                pass
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self.clear_drop_hover()
        event.accept()

    def dropEvent(self, event):
        md = event.mimeData()
        if md is None:
            event.ignore()
            return
        pos = event.pos()               # QWidget 坐标（原点左上，像素）
        track_id = self.track_at_pixel(pos.x(), pos.y()) or ''
        self.clear_drop_hover()
        if md.hasFormat('application/x-logint-dataset'):
            # 【R94】整份数据拖入（项目树里的测井 LAS / 气测数据节点）
            try:
                payload = bytes(md.data('application/x-logint-dataset')).decode('utf-8')
            except Exception:
                payload = ''
            if self.on_drop_dataset and payload:
                self.on_drop_dataset(payload, track_id)
                event.acceptProposedAction()
                return
        if not md.hasFormat('application/x-logvis-curve'):
            event.ignore()
            return
        column = bytes(md.data('application/x-logvis-curve')).decode('utf-8')
        if self.on_drop and column:
            self.on_drop(column, track_id)
        event.acceptProposedAction()

    # ------------------------------------------------------------------
    # 数据装载
    # ------------------------------------------------------------------
    def set_well_data(self, well_data):
        """装载井数据并按当前道配置绘制。

        【R133】首次装载默认整井全显（旧默认只给 3/4 井段且最少 300m，
        用户反馈"深度范围太窄"）。同一份井数据被重新装载（如并入新 LAS
        通道）时保留用户已调好的深度窗口，不再跳回初始窗口。
        """
        _prev = (float(self.full_top), float(self.full_bottom),
                 float(self.top), float(self.bottom))
        self.well_data = well_data
        if well_data is not None and getattr(well_data, 'depth', None) is not None \
                and len(well_data.depth) > 0:
            self.full_top = float(well_data.depth[0])
            self.full_bottom = float(well_data.depth[-1])
            if self.full_bottom < self.full_top:
                self.full_top, self.full_bottom = self.full_bottom, self.full_top
            full = self.full_bottom - self.full_top
            same_full = (abs(self.full_top - _prev[0]) < 1e-9
                         and abs(self.full_bottom - _prev[1]) < 1e-9
                         and _prev[1] > _prev[0] > -1e18)
            keep_view = (same_full and _prev[3] > _prev[2]
                         and _prev[2] >= self.full_top - 1e-9
                         and _prev[3] <= self.full_bottom + 1e-9)
            if keep_view:
                self.top, self.bottom = _prev[2], _prev[3]
            elif full > 0:
                self.top, self.bottom = self.full_top, self.full_bottom
            else:
                self.top, self.bottom = self.full_top, self.full_top + MIN_SPAN
        else:
            self.full_top, self.full_bottom = 0.0, 1.0
            self.top, self.bottom = 0.0, 1.0
        self._clamp()
        self.render()

    def set_tracks(self, tracks: list[TrackSpec]):
        """设置道配置（道集合/宽度变化 → 重建坐标系）。"""
        self.tracks = list(tracks or [])
        # 【R119】无论来自模板、旧布局还是程序构造，同道同色一律自动分开
        for _t in self.tracks:
            assign_distinct_curve_colors(getattr(_t, 'curves', []))
        self.render()

    def set_header(self, lines: list[str], scale_text: str = ''):
        """设置图头条文本（井名/图题/深度范围/比例尺）。"""
        self.header_lines = [str(x) for x in (lines or []) if str(x).strip()]
        self.scale_text = scale_text or ''
        self.render()

    def set_header_block(self, block):
        """【R122】设置可编辑图头块（与道/曲线完全解耦）。"""
        self.header_block = block
        if block is not None:
            self.header_lines = []
        self.render()

    def set_footer_block(self, block):
        """【R125】设置页脚开关；开启=把道头区复制到图底。"""
        self.footer_block = block
        self.render()

    def set_grid_spec(self, spec):
        """【R135】设置图内网格（深度/线性/对数），立即重绘。"""
        self.grid_spec = spec if isinstance(spec, GridSpec) else GridSpec()
        self.render()

    def release_resources(self):
        """【R121】窗口关闭时释放 matplotlib 画布与井数据引用。

        FigureCanvasQTAgg 内嵌图窗不经过 pyplot 全局注册，但 axes 上的图像、
        事件回调与绘图对象仍会持有大数组；逐个图窗销毁而不清理，反复开关
        会累积内存并让 Qt 退出迟迟不结束。
        """
        try:
            self.figure.clear()
        except Exception:
            pass
        self.well_data = None
        self.tracks = []
        self.catalog = []

    # ------------------------------------------------------------------
    # 道与曲线的增删
    # ------------------------------------------------------------------
    def track_index(self, track_id: str) -> int:
        for i, t in enumerate(self.tracks):
            if t.id == track_id:
                return i
        return -1

    def add_curve(self, track_id: str, column: str, color: str = '',
                  scale: str = 'lin', xmin=None, xmax=None) -> bool:
        """往某道加一条曲线（拖入绘图区即走这里）。

        【R96】``xmin/xmax`` 来自变量库里登记的显示刻度范围；None 则绘图时
        按分位数自动定范围（与原来的自动行为一致）。
        """
        idx = self.track_index(track_id)
        if idx < 0 or not column:
            return False
        if any(c.column == column for c in self.tracks[idx].curves):
            return False
        preferred = color or vc.variable_color(column)
        spec = CurveSpec(
            column=column, label=vc.classify(column).get('display_key') or column,
            color='', scale=scale, xmin=xmin, xmax=xmax)
        # 【R178】默认最高优先：新拖入的曲线一律整道叠绘（x0=0,x1=1）。
        #   分列后拖新曲线进来也回到整道，避免继承到半幅列宽看不懂。
        spec.x0, spec.x1 = 0.0, 1.0
        # 【R119】拖入曲线时若与道内已有曲线撞色，自动换一个可区分的颜色
        spec.color = _next_distinct_curve_color(self.tracks[idx].curves, preferred)
        self.tracks[idx].curves.append(spec)
        self.render()
        return True

    def set_array(self, track_id: str, array_key: str, kind: str = 'nmr') -> bool:
        """【R82】把二维数组设到某道（拖入或双击即走这里）。

        二维数组可能来自**不同测次/不同深度基准**（如 LWD 随钻 MD 与电缆 MD
        单位不同），与画布深度窗口无交集时自动切到该数组自己的深度范围，
        否则用户会看到空白道却不知原因。
        """
        idx = self.track_index(track_id)
        wd = self.well_data
        arr = getattr(wd, 'arrays', {}).get(array_key) if wd is not None else None
        if idx < 0 or not array_key or arr is None or not getattr(arr, 'valid', False):
            return False
        t = self.tracks[idx]
        t.kind = kind
        t.array_key = array_key
        t.curves = []                # 二维道不混一维曲线（轴语义不同）
        # 深度基准不一致的二维数组在装配阶段已按比例对齐到主井深度，
        # 这里不再改全局窗口（否则所有一维道会跟着错位/空白）。
        self.render()
        return True

    def remove_curve(self, track_id: str, column: str) -> bool:
        idx = self.track_index(track_id)
        if idx < 0:
            return False
        curves = self.tracks[idx].curves
        for i, c in enumerate(curves):
            if c.column == column:
                curves.pop(i)
                self.render()
                return True
        return False

    def add_track(self, track_id: str, name: str | None = None, width: float = 1.0,
                  kind: str = 'curve') -> bool:
        """加一道（追加到末尾）；name 传空串表示道头不显示道名。"""
        if self.track_index(track_id) >= 0:
            return False
        name = track_id if name is None else name
        if kind == 'depth' and not (name or '').strip():
            name = TRACK_NAMES.get(track_id, track_id)
        self.tracks.append(TrackSpec(id=track_id, name=name,
                                     kind=kind, width=width))
        self.render()
        return True

    def insert_track(self, index: int, track_id: str, name: str | None = None,
                     width: float = 1.0, kind: str = 'curve') -> bool:
        """【R117】在指定位置插入新道；name 传空串表示道头不显示道名。"""
        if self.track_index(track_id) >= 0:
            return False
        index = max(0, min(int(index), len(self.tracks)))
        name = track_id if name is None else name
        if kind == 'depth' and not (name or '').strip():
            name = TRACK_NAMES.get(track_id, track_id)
        self.tracks.insert(index, TrackSpec(id=track_id, name=name,
                                            kind=kind, width=width))
        self.render()
        return True

    def remove_track(self, track_id: str) -> bool:
        idx = self.track_index(track_id)
        if idx < 0 or len(self.tracks) <= 1:
            return False
        self.tracks.pop(idx)
        self.render()
        return True

    # ------------------------------------------------------------------
    # 绘制
    # ------------------------------------------------------------------
    def _layout_signature(self):
        return (round(self.hzoom, 4), round(self.hshift, 5),
                round(self._figure_header_frac(), 4),
                round(self._figure_footer_frac(), 4),
                round(self._header_frac(), 4)) + \
            tuple((t.id, round(float(t.width), 4)) for t in self.tracks)

    def _header_row_h(self) -> float:
        """图头行高随字号缩放，避免用户把字号调大后叠字。"""
        b = getattr(self, 'header_block', None)
        size = float(getattr(b, 'font_size', 5.6) or 5.6) if b is not None else 5.6
        return max(0.017, min(0.045, size * 0.004))

    def _header_title_h(self) -> float:
        """【R129】标题行高度：快速图更高（主标题 + 居中比例尺），综合图沿用旧高。"""
        b = getattr(self, 'header_block', None)
        if b is not None and getattr(b, 'style', '') == 'quicklook':
            return HEADER_BLOCK_TITLE_H_QL
        return HEADER_BLOCK_TITLE_H

    def _figure_header_frac(self) -> float:
        """【R122】可编辑图头的高度：标题 + 最高表格行数 + 图例。"""
        b = getattr(self, 'header_block', None)
        if b is None:
            return FIG_HEADER_FRAC
        if not getattr(b, 'enabled', True):
            return 0.0
        sections = [s for s in (getattr(b, 'sections', []) or [])
                    if s is not None and (s.rows or s.title)]
        legend_on = bool(getattr(b, 'legend_enabled', False) and
                         (getattr(b, 'legend_image', '') or getattr(b, 'legend_items', [])))
        if not sections and not legend_on:
            return 0.0
        rows = max((len(s.rows or []) for s in sections), default=0)
        if legend_on:
            if getattr(b, 'legend_image', ''):
                rows = max(rows, 4)
            elif getattr(b, 'legend_items', []):
                cols = max(int(getattr(b, 'legend_cols', 2) or 2), 1)
                rows = max(rows, int((len(b.legend_items) + cols - 1) / cols) + 1)
        h = self._header_title_h() + max(rows, 1) * self._header_row_h() + HEADER_BLOCK_PAD
        return min(max(h, FIG_HEADER_FRAC), HEADER_BLOCK_MAX_FRAC)

    def _figure_footer_frac(self) -> float:
        """【R125】页脚=道头区副本：高度恒等于道头高度，关闭时为 0。"""
        b = getattr(self, 'footer_block', None)
        if b is None or not getattr(b, 'enabled', False):
            return 0.0
        if not getattr(self, 'tracks', None):
            return 0.0
        return self._header_frac()

    def _axes_bottom(self) -> float:
        """曲线区底边：有页脚时上移，给页脚留位置。"""
        return BOTTOM_MARGIN + self._figure_footer_frac()

    def _data_top(self) -> float:
        """道头+曲线区顶边；图头关闭时仍留一点上边距，避免框线贴图边。"""
        hf = self._figure_header_frac()
        pad = 0.0 if hf > 0 else 0.008
        return 1.0 - hf - self._header_frac() - pad

    def _header_row_count(self, t) -> int:
        """【R192】该道道头占几行：曲线行 + 交会合并行 + 填充行（与绘制同一口径）。"""
        if getattr(t, 'kind', '') == 'depth':
            return 0
        cnt = len(getattr(t, 'curves', []) or [])
        a, b = self._header_pair(t)
        skip = {self._curve_pos(t, a), self._curve_pos(t, b)} if a is not None else set()
        if a is not None:
            cnt -= max(1, len(skip)) - 1        # 两条曲线合成一行
        for fr in self._header_fill_rows(t):
            if int(fr[0]) not in skip:
                cnt += 1
        if getattr(t, 'kind', '') in ('nmr', 'waveform', 'image') and getattr(t, 'array_key', ''):
            cnt += 1
        return max(cnt, 0)

    def _header_frac(self) -> float:
        """【R116】道头高度随"一道内最多几行"增长。

        基础高度 0.105；每多一行加 HEADER_ROW_STEP（0.038），保证每条曲线
        都有自己的刻度线、左右刻度和曲线名，不互相压字。
        """
        n = 1
        for t in self.tracks:
            n = max(n, self._header_row_count(t))
        return min(TRACK_HEADER_FRAC + max(0, n - 1) * HEADER_ROW_STEP,
                   HEADER_MAX_FRAC)

    def _build_axes(self):
        """按道宽比例横向排布，全部 sharey 到第一道。"""
        self.figure.clear()
        self.axes = []
        if not self.tracks:
            return
        widths = [max(float(t.width), 0.05) for t in self.tracks]
        total = sum(widths)
        data_top = self._data_top()
        span = RIGHT_MARGIN - LEFT_MARGIN
        unit = span * self.hzoom / total
        x = LEFT_MARGIN - self.hshift
        first = None
        for t, w in zip(self.tracks, widths):
            frac = w * unit
            ax = self.figure.add_axes([x, self._axes_bottom(), frac,
                                       data_top - self._axes_bottom()])
            if first is None:
                first = ax
            else:
                try:
                    ax.sharey(first)
                except Exception:
                    pass
            ax.set_xticks([])
            ax.tick_params(left=False, labelleft=False)
            for sp in ax.spines.values():
                sp.set_visible(False)
            self.axes.append(ax)
            x += frac
        self._layout_sig = self._layout_signature()

    def render(self):
        """按当前道配置与深度窗口重绘。"""
        if self._layout_signature() != self._layout_sig:
            self._build_axes()
        self._array_axes = {}
        for ax in self.axes:
            ax.clear()
            ax.set_xticks([])
            ax.tick_params(left=False, labelleft=False)
            for sp in ax.spines.values():
                sp.set_visible(False)
        # 【R186】深度窗口必须在**画道之前**落到坐标轴上：岩性/剖面符号的
        # 格距按"设备像素→数据单位"换算（_axes_data_per_px 读 ax.get_ylim()），
        # 旧序把 _apply_ylim() 放在画完道之后 ⇒ 渲染时用的是上一帧的深度窗口，
        # 缩放后符号格距与屏幕像素脱钩（深缩放时一行被拉成竖条、浅缩放时
        # 密到一起，泥岩横线间距看着忽大忽小）。
        self._apply_ylim()
        if self.well_data is not None and getattr(self.well_data, 'has_data', False) \
                and self.axes:
            px_h = max(int(self.figure.get_size_inches()[1] *
                           self.figure.dpi * (1 - self._figure_header_frac() - self._header_frac())), 120)
            for ax, t in zip(self.axes, self.tracks):
                self._draw_track(ax, t, px_h)
        elif self.axes:
            self._draw_no_data()
        self._draw_header_band()
        self._begin_header_draw()
        self._draw_figure_header()
        self._end_header_draw()
        self._begin_footer_draw()
        self._draw_footer_block()
        self._end_footer_draw()
        self._draw_grid()
        self._draw_track_frames()
        self._draw_track_selection()
        self._apply_ylim()
        self._draw_shapes()
        self.draw_idle()
        if self.on_range:
            try:
                self.on_range(self.top, self.bottom)
            except Exception:
                pass

    def _apply_ylim(self):
        for ax in self.axes:
            try:
                ax.set_ylim(self.bottom, self.top)   # 深度向下递增 → 反向
            except Exception:
                pass

    def _begin_header_draw(self):
        """【R122】清掉上一帧的图头文字/框线/图例，防止滚动重绘时叠字。"""
        for a in getattr(self, '_header_artists', []) or []:
            try:
                a.remove()
            except Exception:
                pass
        self._header_artists = []
        self._header_snapshot = (
            {id(a) for a in self.figure.artists},
            {id(t) for t in self.figure.texts},
            {id(ax) for ax in self.figure.axes},
        )

    def _end_header_draw(self):
        snap = getattr(self, '_header_snapshot', None)
        if snap is None:
            return
        ids_a, ids_t, ids_ax = snap
        self._header_artists = [
            a for a in list(self.figure.artists) + list(self.figure.texts) + list(self.figure.axes)
            if id(a) not in ids_a and id(a) not in ids_t and id(a) not in ids_ax
        ]
        self._header_snapshot = None

    def _begin_footer_draw(self):
        for a in getattr(self, '_footer_artists', []) or []:
            try:
                a.remove()
            except Exception:
                pass
        self._footer_artists = []
        self._footer_snapshot = (len(self.figure.texts), len(self.figure.artists))

    def _end_footer_draw(self):
        snap = getattr(self, '_footer_snapshot', None)
        if snap is None:
            return
        n_text, n_art = snap
        self._footer_artists = (list(self.figure.texts[n_text:]) +
                                list(self.figure.artists[n_art:]))

    def _draw_footer_block(self):
        """【R125】页脚=把顶部道头区整套复制到图底；开关关闭时完全不画。"""
        b = getattr(self, 'footer_block', None)
        if b is None or not getattr(b, 'enabled', False):
            return
        if not self.axes:
            return
        y0 = BOTTOM_MARGIN
        y1 = self._axes_bottom()
        left = min(ax.get_position().x0 for ax in self.axes)
        right = max(ax.get_position().x1 for ax in self.axes)
        # 页脚带外框（与道头带同粗细：上 1.2 / 下 0.8）
        self.figure.add_artist(matplotlib.lines.Line2D(
            [left, right], [y1, y1], color=TRACK_FRAME_COLOR,
            linewidth=TRACK_FRAME_LW,
            transform=self.figure.transFigure, zorder=8))
        self.figure.add_artist(matplotlib.lines.Line2D(
            [left, right], [y0, y0], color=TRACK_FRAME_COLOR,
            linewidth=TRACK_FRAME_LW,
            transform=self.figure.transFigure, zorder=8))
        # 道间竖分隔线（只画页脚带内）
        for ax in self.axes:
            px = ax.get_position().x0
            self.figure.add_artist(matplotlib.lines.Line2D(
                [px, px], [y0, y1], color=TRACK_FRAME_COLOR,
                linewidth=TRACK_DIVIDER_LW,
                transform=self.figure.transFigure, zorder=5))
        self.figure.add_artist(matplotlib.lines.Line2D(
            [right, right], [y0, y1], color=TRACK_FRAME_COLOR,
            linewidth=TRACK_DIVIDER_LW,
            transform=self.figure.transFigure, zorder=5))
        # 整套道头内容平移到页脚带（base_y 是页脚底边）
        self._draw_track_headers(base_y=y0)

    def _draw_figure_header(self):
        """图头条：兼容旧文本行；有 HeaderBlockSpec 时画完整可编辑图头。"""
        if getattr(self, 'header_block', None) is not None:
            self._draw_header_block()
            return
        if not self.header_lines:
            return
        y = 1.0 - FIG_HEADER_FRAC / 2
        x = LEFT_MARGIN + 0.004
        n = len(self.header_lines)
        for i, line in enumerate(self.header_lines[:4]):
            weight = 'bold' if i == 0 else 'normal'
            size = 11 if i == 0 else 9
            self.figure.text(x, y - (i - 0.5) * (FIG_HEADER_FRAC / max(n, 2)),
                             line, ha='left', va='center',
                             fontsize=size, weight=weight, color='black')

    def _header_legend_color(self, item: str, i: int) -> str:
        low = str(item).strip().lower()
        for k, v in FLUID_COLOR.items():
            if low == str(k).lower():
                return v
        c = LITH_BG_COLORS.get(low)
        if c:
            return c
        return AUTO_CURVE_PALETTE[i % len(AUTO_CURVE_PALETTE)]

    @staticmethod
    def _clip_text(s: str, max_chars: int) -> str:
        s = '' if s is None else str(s)
        return s if len(s) <= max_chars else s[:max(1, max_chars - 1)] + '…'

    @staticmethod
    def _wrap_text(s: str, max_chars: int, max_lines: int = 2) -> str:
        """按估算字符宽度折行；超出 max_lines 时最后一行加省略号。"""
        s = '' if s is None else str(s)
        max_chars = max(int(max_chars), 3)
        words = s.split(' ')
        lines, cur = [], ''
        for w in words:
            cand = w if not cur else cur + ' ' + w
            if len(cand) <= max_chars:
                cur = cand
                continue
            if cur:
                lines.append(cur)
                cur = ''
            while len(w) > max_chars:
                lines.append(w[:max_chars])
                w = w[max_chars:]
            cur = w
        if cur:
            lines.append(cur)
        if not lines:
            return ''
        if len(lines) > max_lines:
            lines = lines[:max_lines]
            lines[-1] = lines[-1][:max(1, max_chars - 1)] + '…'
        return '\n'.join(lines)

    def _draw_header_logo(self, path: str, side: str, y_top: float,
                          h: float = 0.024) -> float:
        """【R125】在图头标题行左右画油公司/服务商图标，返回图宽（figure 比例）。"""
        try:
            from PIL import Image
            p = Path(path) if path else (Path(SYMBOL_DIR) /
                                         ('company.png' if side == 'left'
                                          else 'contractor.png'))
            if not p.exists():
                return 0.0
            im = Image.open(str(p)).convert('RGBA')
            aspect = float(im.width) / max(float(im.height), 1.0)
            fig_w, fig_h = self.figure.get_size_inches()
            w = min(h * float(fig_h) * aspect / max(float(fig_w), 1e-6), 0.13)
            x = (LEFT_MARGIN + 0.002 if side == 'left'
                 else RIGHT_MARGIN - 0.002 - w)
            ax = self.figure.add_axes([x, y_top - h, w, h])
            ax.imshow(im)
            ax.set_axis_off()
            return w
        except Exception:
            return 0.0

    def _draw_header_block(self):
        """【R122】画标题 + 表格 + 图例；图例可用图片整体替换。"""
        from matplotlib.lines import Line2D
        from matplotlib.patches import Rectangle
        b = self.header_block
        if b is None or not getattr(b, 'enabled', True):
            return
        sections = [s for s in (getattr(b, 'sections', []) or [])
                    if s is not None and (s.rows or s.title)]
        if not sections and not getattr(b, 'legend_enabled', False):
            return
        hf = self._figure_header_frac()
        x0 = LEFT_MARGIN + 0.002
        x1 = RIGHT_MARGIN - 0.002
        size = max(float(getattr(b, 'font_size', 6.4) or 6.4), 4.0)
        fig_w = max(float(self.figure.get_size_inches()[0]), 6.0)
        title_h = self._header_title_h()
        # ---- 标题区：快速图第一页左右带油公司/服务商图标 ----
        left_logo_w = right_logo_w = 0.0
        is_quick = getattr(b, 'style', '') == 'quicklook'
        if is_quick:
            # 【R129】标题居中放在两个图标之间；井名+QUICKLOOK PLOT，全大写
            left_logo_w = self._draw_header_logo(
                getattr(b, 'company_logo', ''), 'left', 0.988, h=0.030)
            right_logo_w = self._draw_header_logo(
                getattr(b, 'contractor_logo', ''), 'right', 0.988, h=0.030)
            tx0 = x0 + (left_logo_w + 0.008 if left_logo_w else 0.0)
            tx1 = x1 - (right_logo_w + 0.008 if right_logo_w else 0.0)
            cx = (tx0 + tx1) / 2.0
            title_text = str(getattr(b, 'title', '') or '').strip().upper()
            if title_text:
                self.figure.text(cx, 0.972, title_text, ha='center', va='center',
                                 fontsize=16.0, weight='bold', color='black')
            # 副标题居中，位于图名下方；副标题为空时用比例尺，允许两者都为空
            sub_title = str(getattr(b, 'subtitle', '') or '').strip()
            sub_line = sub_title or str(getattr(b, 'scale', '') or '').strip()
            if sub_line:
                self.figure.text(cx, 0.940, sub_line, ha='center', va='center',
                                 fontsize=8.2, weight='bold', color='#222222')
        else:
            tx0 = x0
            tx1 = x1
            self.figure.text(tx0, 0.986, str(getattr(b, 'title', '') or ''),
                             ha='left', va='top', fontsize=11.5, weight='bold', color='black')
            sub = str(getattr(b, 'subtitle', '') or '')
            if sub:
                self.figure.text(tx0, 1.0 - title_h + 0.006, sub,
                                 ha='left', va='bottom', fontsize=7.2, color='#333333')
            right1 = str(getattr(b, 'well_name', '') or '')
            if right1:
                self.figure.text(tx1, 0.986, right1, ha='right', va='top',
                                 fontsize=9.2, weight='bold', color='black')
            right2 = str(getattr(b, 'scale', '') or '')
            if right2:
                self.figure.text(tx1, 1.0 - title_h + 0.006, right2,
                                 ha='right', va='bottom', fontsize=7.2, color='#333333')
        # ---- 面板：所有表 + 图例横排 ----
        panels = list(sections)
        legend_panel = bool(getattr(b, 'legend_enabled', False) and
                            (getattr(b, 'legend_image', '') or
                             getattr(b, 'legend_items', [])))
        weights = [max(int(s.ncols()), 1) for s in sections]
        if legend_panel:
            weights.append(2)
        if not weights:
            return
        tw = sum(weights)
        table_top = 1.0 - title_h
        table_bottom = 1.0 - hf + 0.004
        row_h = self._header_row_h()
        max_rows = max([len(s.rows or []) for s in sections] or [1])
        if legend_panel:
            if getattr(b, 'legend_image', ''):
                max_rows = max(max_rows, 4)
            else:
                lc = max(int(getattr(b, 'legend_cols', 2) or 2), 1)
                max_rows = max(max_rows, int((len(b.legend_items) + lc - 1) / lc) + 1)
        # 表格区实际高度：按行数算，多余高度留在标题下方，避免行被拉太高
        table_need = max_rows * row_h + 0.022
        table_top = min(table_top, table_bottom + table_need)
        x = x0
        for idx, sec in enumerate(sections):
            w = (x1 - x0) * weights[idx] / tw
            self._draw_header_section(sec, x, table_top, x + w, table_bottom,
                                      max_rows, size, fig_w,
                                      getattr(b, 'show_border', True))
            if getattr(b, 'show_border', True):
                self.figure.add_artist(Line2D([x, x], [table_bottom, table_top],
                                              color='black', linewidth=0.45,
                                              transform=self.figure.transFigure))
            x += w
        if legend_panel:
            w = (x1 - x0) * weights[-1] / tw
            self._draw_header_legend(b, x, table_top, x + w, table_bottom, hf, x1, size)
            if getattr(b, 'show_border', True):
                self.figure.add_artist(Line2D([x, x], [table_bottom, table_top],
                                              color='black', linewidth=0.45,
                                              transform=self.figure.transFigure))
        # 外框 + 图头底线
        if getattr(b, 'show_border', True):
            self.figure.add_artist(Line2D([x0, x1], [table_top, table_top],
                                          color='black', linewidth=0.5,
                                          transform=self.figure.transFigure))
            self.figure.add_artist(Line2D([x0, x1], [table_bottom, table_bottom],
                                          color='black', linewidth=0.8,
                                          transform=self.figure.transFigure))
            self.figure.add_artist(Line2D([x1, x1], [table_bottom, table_top],
                                          color='black', linewidth=0.45,
                                          transform=self.figure.transFigure))

    def _draw_header_section(self, sec, x0, y_top, x1, y_bottom, max_rows,
                             size, fig_w, show_border=True):
        from matplotlib.lines import Line2D
        ncols = max(int(sec.ncols()), 1)
        rows = list(sec.rows or [])
        cell_w = max((x1 - x0) / ncols, 1e-6)
        # 标题条：【R165】表名在面板内居中（原左对齐在 x0+0.002）
        title_h = min(0.018, max(y_top - y_bottom, 0.001))
        if sec.title:
            self.figure.text((x0 + x1) / 2.0, y_top - 0.002, str(sec.title),
                             ha='center', va='top', fontsize=size + 0.5,
                             weight='bold', color='black')
            if show_border:
                self.figure.add_artist(Line2D([x0, x1], [y_top - title_h, y_top - title_h],
                                              color='black', linewidth=0.4,
                                              transform=self.figure.transFigure))
        body_top = y_top - title_h
        cell_h = (body_top - y_bottom) / max(max_rows, 1)
        # 【R165】跨列合并：row → [(起始列, 跨列数)]，用于表3 的 BOREHOLE/CASING 表名
        merges: dict = {}
        for item in (getattr(sec, 'merges', []) or []):
            try:
                _r, _c, _sp = int(item[0]), int(item[1]), int(item[2])
            except Exception:
                continue
            if _sp > 1 and 0 <= _c < ncols:
                merges.setdefault(_r, []).append((_c, min(_sp, ncols - _c)))
        for r, row in enumerate(rows):
            bold = r in set(getattr(sec, 'bold_rows', []) or [])
            y = body_top - (r + 0.5) * cell_h
            covered: dict = {}
            for _c, _sp in merges.get(r, []):
                for _k in range(_c, _c + _sp):
                    covered[_k] = (_c, _sp)
            c = 0
            while c < ncols:
                if c in covered:
                    cc, sp = covered[c]
                else:
                    cc, sp = c, 1
                c = cc + sp
                val = str(row[cc]) if cc < len(row) else ''
                span_w = cell_w * sp
                if sp > 1:
                    # 合并表名：整段居中加粗
                    ha, weight = 'center', 'bold'
                elif getattr(sec, 'align', 'label_value') == 'grid':
                    ha = 'center'
                    weight = 'bold' if bold or r == 0 else 'normal'
                else:
                    # 【R125】字段名靠左，字段值居中；值仍加粗
                    ha = 'left' if cc % 2 == 0 else 'center'
                    weight = 'bold' if (cc % 2 == 1 or bold) else 'normal'
                max_chars = max(int(span_w * fig_w * 72 / max(size * 0.53, 1.0)), 3)
                _lines = self._wrap_text(val, max_chars, 2)
                # 【R165】两行文字超出单行高时按比例缩字号（下限 0.78×），
                #   避免像 "Density / Viscosity" 这类长标签压到相邻行
                _fs = size
                _nl = str(_lines).count('\n') + 1
                if _nl > 1 and cell_h > 0:
                    _need = _nl * size * 1.06 / 72.0
                    if _need > cell_h:
                        _fs = max(size * cell_h / _need, size * 0.78)
                self.figure.text(x0 + cc * cell_w + (0.0015 if ha == 'left' else span_w / 2),
                                 y, _lines,
                                 ha=ha, va='center', fontsize=_fs,
                                 weight=weight, color='black', clip_on=False,
                                 linespacing=0.92)
            if show_border:
                self.figure.add_artist(Line2D([x0, x1], [body_top - (r + 1) * cell_h] * 2,
                                              color='black', linewidth=0.3,
                                              transform=self.figure.transFigure))
        # 竖向网格：按行画，跳过被合并掉的列间分隔线（空白区画满网格）
        if show_border:
            n_drawn = min(len(rows), max_rows)
            for r in range(n_drawn):
                skip = set()
                for _c, _sp in merges.get(r, []):
                    skip.update(range(_c + 1, _c + _sp))
                ry0 = body_top - (r + 1) * cell_h
                ry1 = body_top - r * cell_h
                for c in range(1, ncols):
                    if c in skip:
                        continue
                    xx = x0 + c * cell_w
                    self.figure.add_artist(Line2D([xx, xx], [ry0, ry1],
                                                  color='black', linewidth=0.3,
                                                  transform=self.figure.transFigure))
            if n_drawn < max_rows:
                y_lo = body_top - n_drawn * cell_h
                for c in range(1, ncols):
                    xx = x0 + c * cell_w
                    self.figure.add_artist(Line2D([xx, xx], [y_bottom, y_lo],
                                                  color='black', linewidth=0.3,
                                                  transform=self.figure.transFigure))

    def _draw_header_legend(self, b, x0, y_top, x1, y_bottom, hf, x1_fig, size):
        from matplotlib.lines import Line2D
        from matplotlib.patches import Rectangle
        img_path = str(getattr(b, 'legend_image', '') or '')
        if img_path and os.path.exists(img_path):
            try:
                from PIL import Image
                ax = self.figure.add_axes([x0 + 0.003, y_bottom + 0.003,
                                           max(x1 - x0 - 0.006, 0.01),
                                           max(y_top - y_bottom - 0.006, 0.01)])
                ax.imshow(Image.open(img_path))
                ax.set_axis_off()
                return
            except Exception:
                pass
        items = [str(s) for s in (getattr(b, 'legend_items', []) or []) if str(s).strip()]
        title_h = 0.018
        if getattr(b, 'legend_title', ''):
            self.figure.text(x0 + 0.002, y_top - 0.002, str(b.legend_title),
                             ha='left', va='top', fontsize=size + 0.5,
                             weight='bold', color='black')
            self.figure.add_artist(Line2D([x0, x1], [y_top - title_h, y_top - title_h],
                                          color='black', linewidth=0.4,
                                          transform=self.figure.transFigure))
        cols = max(int(getattr(b, 'legend_cols', 2) or 2), 1)
        rows = max(int((len(items) + cols - 1) / cols), 1)
        body_top = y_top - title_h
        row_h = (body_top - y_bottom) / max(rows, 1)
        item_w = max((x1 - x0) / cols, 1e-6)
        for i, item in enumerate(items):
            r, c = divmod(i, cols)
            yy = body_top - (r + 0.5) * row_h
            sw = min(max(item_w * 0.22, 0.005), 0.014)
            sh = min(row_h * 0.55, 0.010)
            self.figure.add_artist(Rectangle(
                (x0 + c * item_w + 0.002, yy - sh / 2), sw, sh,
                transform=self.figure.transFigure,
                facecolor=self._header_legend_color(item, i),
                edgecolor='black', linewidth=0.25))
            self.figure.text(x0 + c * item_w + 0.002 + sw + 0.002, yy, str(item),
                             ha='left', va='center', fontsize=max(size - 0.3, 4.0),
                             color='black')

    def _curve_header_bounds(self, c, ax):
        """【R116】单条曲线自己的刻度端点。

        优先用曲线配置里的 xmin/xmax；没有配置就按当前深度窗口内该曲线的
        2%–98% 分位计算（对数曲线只看正值），再退回整道坐标轴范围。
        """
        try:
            xmin = getattr(c, 'xmin', None)
            xmax = getattr(c, 'xmax', None)
            # 【R130】允许反向刻度（左大右小）：不再要求 xmax > xmin，
            # 只要两端都有值且不相等，就按配置原样返回；左端映射 0、右端映射 1。
            if xmin is not None and xmax is not None and float(xmax) != float(xmin):
                return float(xmin), float(xmax)
            df = getattr(getattr(self, 'well_data', None), 'df', None)
            if df is not None and c.column in df.columns:
                vals = pd.to_numeric(df[c.column], errors='coerce').to_numpy(dtype=float)
                top = getattr(self, 'top', None)
                bot = getattr(self, 'bottom', None)
                if getattr(self, 'depth_col', None) in df.columns and top is not None and bot is not None:
                    dep = pd.to_numeric(df[self.depth_col], errors='coerce').to_numpy(dtype=float)
                    mask = np.isfinite(dep) & (dep >= min(top, bot)) & (dep <= max(top, bot))
                    vals = vals[mask]
                vals = vals[np.isfinite(vals)]
                if getattr(c, 'scale', '') == 'log':
                    vals = vals[vals > 0]
                if vals.size >= 8:
                    lo, hi = np.nanpercentile(vals, [2, 98])
                    if np.isfinite(lo) and np.isfinite(hi) and hi > lo:
                        if getattr(c, 'scale', '') != 'log':
                            pad = (hi - lo) * 0.04
                            lo, hi = lo - pad, hi + pad
                        return float(lo), float(hi)
        except Exception:
            pass
        try:
            return tuple(float(v) for v in ax.get_xlim())
        except Exception:
            return 0.0, 1.0

    @staticmethod
    def _curve_pos(t, spec):
        """曲线在道内的位置（按对象身份，不按值相等——dataclass 值相等会误命中）。"""
        for i, c in enumerate(getattr(t, 'curves', []) or []):
            if c is spec:
                return i
        return -1

    def _header_pair(self, t):
        """【R192】密度-中子交会对：A 填到 B 且两族正好是 den+neu → (A, B)。

        这样的一对不再各占一行刻度，而是合并成道头里的一行双刻度（TechLog 的
        密度-中子交会道就是一排刻度、两端各两组数字）。
        """
        for c in (getattr(t, 'curves', []) or []):
            other = str(getattr(c, 'fill_to_curve', '') or '').strip()
            if not other:
                continue
            b = self._fill_partner_spec(t, other)
            if b is None or b is c:
                continue
            if {dn_family(c.column), dn_family(b.column)} == {'den', 'neu'}:
                return (c, b)
        return (None, None)

    def _header_rows(self, t, ax=None):
        """【R192】道头行排布（自下而上）：曲线刻度行 → 交会合并行 → 填充行。

        返回 [{'kind': 'curve'|'pair'|'fill', ...}]，绘制与点击命中共用同一份
        排布，保证"看到第几行"和"点到第几行"永远对得上。
        """
        a, b = self._header_pair(t)
        skip = {self._curve_pos(t, a), self._curve_pos(t, b)} if a is not None else set()
        rows = []
        raw = self._header_curve_rows(t, ax)
        for idx, r in enumerate(raw):
            if idx < len(getattr(t, 'curves', []) or []) and idx in skip:
                continue
            rows.append({'kind': 'curve', 'row': r, 'ci': idx})
        if a is not None:
            rows.append({'kind': 'pair', 'a': a, 'b': b, 'ci': min(skip)})
        for fr in self._header_fill_rows(t):
            if a is not None and int(fr[0]) in skip:
                continue
            rows.append({'kind': 'fill', 'row': fr, 'ci': int(fr[0])})
        return rows

    def _draw_pair_header_row(self, pos, y: float, a, b, ax, fs: float,
                              fs_name: float, budget: int):
        """【R192】交会合并行：一条刻度线，两端各两套数字（A 在线上、B 在线下上沿）。

        行中间画真实填充色块 + `DEN → CNL`，一眼看出这是什么交会、填成什么样。
        """
        from matplotlib.patches import Rectangle as _Rect
        lo_a, hi_a = self._curve_header_bounds(a, ax)
        lo_b, hi_b = self._curve_header_bounds(b, ax)
        ca, cb = curve_color(a) or '#c62828', curve_color(b) or '#1565c0'
        xl, xr = pos.x0 + 0.002, pos.x1 - 0.002
        self.figure.add_artist(matplotlib.lines.Line2D(
            [xl, xr], [y, y], color=ca, linewidth=0.78,
            transform=self.figure.transFigure, zorder=6, alpha=0.95))
        box = dict(facecolor='white', edgecolor='none', pad=0.10)
        nb = max(4, int(max(xr - xl, 1e-6) * 120))
        # A：线上数字（左/右）
        self.figure.text(xl + 0.0016, y, _truncate(_fmt_short(lo_a, a.scale == 'log'), nb),
                         ha='left', va='center', fontsize=fs, color=ca, zorder=8, bbox=box)
        self.figure.text(xr - 0.0016, y, _truncate(_fmt_short(hi_a, a.scale == 'log'), nb),
                         ha='right', va='center', fontsize=fs, color=ca, zorder=8, bbox=box)
        # B：同一行稍高一点，左/右各一个
        yy = y + HEADER_ROW_STEP * 0.34
        self.figure.text(xl + 0.0016, yy, _truncate(_fmt_short(lo_b, b.scale == 'log'), nb),
                         ha='left', va='center', fontsize=max(3.4, fs * 0.95),
                         color=cb, zorder=8, bbox=box)
        self.figure.text(xr - 0.0016, yy, _truncate(_fmt_short(hi_b, b.scale == 'log'), nb),
                         ha='right', va='center', fontsize=max(3.4, fs * 0.95),
                         color=cb, zorder=8, bbox=box)
        # 中间：填充色块 + A → B
        label = '%s → %s' % (a.label or a.column, b.label or b.column)
        label = _truncate(label, budget)
        tw = 0.00105 * float(fs_name) * max(len(label), 3)
        cx = (xl + xr) / 2.0
        sw = min(0.011, max(0.0055, pos.width * 0.085))
        sx = cx - tw / 2.0 - sw - 0.0035
        hh = min(0.0038, HEADER_ROW_STEP * 0.24)
        mode = str(getattr(a, 'fill_mode', 'solid') or 'solid').lower()
        c1 = a.fill_color or ca
        c2 = str(getattr(a, 'fill_color2', '') or '') or '#ffffff'
        alpha = min(1.0, max(0.10, float(getattr(a, 'fill_alpha', 0.35) or 0.35)))
        if mode == 'cross':
            self.figure.add_artist(_Rect((sx, y - hh), sw / 2.0, hh * 2.0, facecolor=c1,
                                         edgecolor='none', alpha=alpha,
                                         transform=self.figure.transFigure, zorder=8))
            self.figure.add_artist(_Rect((sx + sw / 2.0, y - hh), sw / 2.0, hh * 2.0,
                                         facecolor=c2, edgecolor='none', alpha=alpha,
                                         transform=self.figure.transFigure, zorder=8))
        elif mode == 'hatch':
            self.figure.add_artist(_Rect((sx, y - hh), sw, hh * 2.0, facecolor='none',
                                         edgecolor=c1, hatch='///', linewidth=0.0,
                                         alpha=alpha, transform=self.figure.transFigure,
                                         zorder=8))
        else:
            self.figure.add_artist(_Rect((sx, y - hh), sw, hh * 2.0, facecolor=c1,
                                         edgecolor='none', alpha=alpha,
                                         transform=self.figure.transFigure, zorder=8))
        self.figure.add_artist(_Rect((sx, y - hh), sw, hh * 2.0, facecolor='none',
                                     edgecolor='#666666', linewidth=0.3,
                                     transform=self.figure.transFigure, zorder=8))
        self.figure.text(sx + sw + 0.0030, y, label, ha='left', va='center',
                         fontsize=fs_name, color='#222222', weight='bold',
                         zorder=8, bbox=box)

    def _header_fill_rows(self, t):
        """【R191】道头里的填充行：该道每设一条填充就占一行，像一条曲线的刻度行。

        返回 [(曲线序号, A 名, B 名, 方式, 主色, 次色, 色标), ...]；A 是记着填充的那条曲线。
        """
        rows = []
        for ci, c in enumerate(getattr(t, 'curves', []) or []):
            other = str(getattr(c, 'fill_to_curve', '') or '').strip()
            fill_to = getattr(c, 'fill_to', None)
            if not other and fill_to is None:
                continue
            a = str(getattr(c, 'label', '') or c.column or '')
            if other:
                b = other
                bc = self._fill_partner_spec(t, other)
                if bc is not None:
                    b = str(getattr(bc, 'label', '') or bc.column or b)
            else:
                try:
                    b = '边 %g' % float(fill_to)
                except (TypeError, ValueError):
                    b = '道边'
            mode = str(getattr(c, 'fill_mode', 'solid') or 'solid').lower()
            col1 = c.fill_color or curve_color(c)
            col2 = str(getattr(c, 'fill_color2', '') or '') or '#ffffff'
            rows.append((int(ci), a, b, mode, col1, col2,
                         str(getattr(c, 'fill_cmap', 'jet') or 'jet')))
        return rows

    def _draw_fill_header_row(self, pos, y: float, a: str, b: str, mode: str,
                             col1: str, col2: str, fs: float, budget: int,
                             cmap_name: str = 'jet'):
        """【R191】画一行填充：左边一小块真实填充样式色块，右边 A → B + 方式。

        注意：微软雅黑没有 ⇄（U+21C4）字形，图里只能用 →（U+2192），
        Qt 控件里的 ⇄ 不受影响。
        """
        from matplotlib.patches import Rectangle as _Rect
        x0 = pos.x0 + max(0.0035, pos.width * 0.055)
        sw = min(0.0125, max(0.0055, pos.width * 0.095))
        hh = min(0.0040, HEADER_ROW_STEP * 0.26)
        tf = self.figure.transFigure
        alpha = min(1.0, max(0.10, float(0.55)))
        if mode == 'cross':
            self.figure.add_artist(_Rect((x0, y - hh), sw / 2.0, hh * 2.0, facecolor=col1,
                                         edgecolor='none', alpha=alpha, transform=tf, zorder=8))
            self.figure.add_artist(_Rect((x0 + sw / 2.0, y - hh), sw / 2.0, hh * 2.0,
                                         facecolor=col2, edgecolor='none', alpha=alpha,
                                         transform=tf, zorder=8))
        elif mode == 'gradient':
            for k in range(5):
                self.figure.add_artist(_Rect((x0 + sw * k / 5.0, y - hh), sw / 5.0, hh * 2.0,
                                             facecolor=_mix_color(col1, col2, k / 4.0),
                                             edgecolor='none', alpha=alpha,
                                             transform=tf, zorder=8))
        elif mode == 'by_curve':
            try:
                cmap = plt.get_cmap(str(cmap_name or 'jet'))
            except Exception:
                cmap = plt.get_cmap('jet')
            for k in range(5):
                self.figure.add_artist(_Rect((x0 + sw * k / 5.0, y - hh), sw / 5.0, hh * 2.0,
                                             facecolor=cmap(k / 4.0), edgecolor='none',
                                             alpha=alpha, transform=tf, zorder=8))
        elif mode == 'hatch':
            self.figure.add_artist(_Rect((x0, y - hh), sw, hh * 2.0, facecolor='none',
                                         edgecolor=col1, hatch='///', linewidth=0.0,
                                         alpha=alpha, transform=tf, zorder=8))
        else:
            self.figure.add_artist(_Rect((x0, y - hh), sw, hh * 2.0, facecolor=col1,
                                         edgecolor='none', alpha=alpha, transform=tf, zorder=8))
        self.figure.add_artist(_Rect((x0, y - hh), sw, hh * 2.0, facecolor='none',
                                     edgecolor='#666666', linewidth=0.3,
                                     transform=tf, zorder=8))
        short = {'cross': '交叉', 'gradient': '渐变', 'by_curve': '着色', 'hatch': '网纹'}
        txt = '%s → %s  %s' % (a, b, short.get(mode, '实色'))
        self.figure.text(x0 + sw + 0.0028, y, _truncate(txt, max(4, budget)),
                         ha='left', va='center', fontsize=fs, color='#333333',
                         weight='bold', zorder=8)

    def _header_curve_rows(self, t, ax):
        """【R116】一道内每条曲线一行：曲线名、曲线色、左/右刻度、单位。"""
        rows = []
        for c in getattr(t, 'curves', []) or []:
            label = str(c.label or c.column or '')
            color = curve_color(c) or '#444444'
            unit = getattr(c, 'unit', '') or self._curve_unit(c.column) or ''
            ls = getattr(c, 'linestyle', '') or 'solid'
            if getattr(c, 'scale', '') == 'qualitative':
                rows.append((label, color, '定性', '', unit or '图例', ls,
                             *self._curve_span(c)))
                continue
            lo, hi = self._curve_header_bounds(c, ax)
            is_log = getattr(c, 'scale', '') == 'log'
            left = _fmt_short(lo, is_log)
            right = _fmt_short(hi, is_log)
            mid = ('对数 ' if is_log else '') + unit
            rows.append((label, color, left, right, mid.strip(), ls,
                         *self._curve_span(c)))
        if getattr(t, 'kind', '') in ('nmr', 'waveform', 'image') and getattr(t, 'array_key', ''):
            try:
                lo, hi = ax.get_xlim()
                left, right = _fmt_short(lo, ax.get_xscale() == 'log'), _fmt_short(hi, ax.get_xscale() == 'log')
            except Exception:
                left, right = '', ''
            rows.append((f'[{t.array_key}]', '#444444', left, right, '', 'solid',
                         0.0, 1.0))
        return rows

    def _draw_track_headers(self, base_y: float = None):
        """道头（Techlog logview 式）：道名 + 每条曲线各自的刻度线/刻度名/左右刻度。

        【R116】多曲线道不再共用一条刻度线：一条曲线占用道头里的一行，
        行内包含曲线名（曲线色）、该曲线自己的水平刻度线（带 1/4 短刻线）、
        左/右端点值；刻度线、曲线名、端点数字统一使用曲线颜色。
        【R125】传入 base_y 可把整套道头平移复制到图底，作 footer。
        """
        hf = self._header_frac()
        for ax, t in zip(self.axes, self.tracks):
            pos = ax.get_position()
            yb = pos.y1 if base_y is None else float(base_y)
            cx = pos.x0 + pos.width / 2
            tiny = pos.width < 0.050
            b_title = max(3, int(pos.width * 70)) if tiny else max(3, int(pos.width * 82))
            b_curve = max(3, int(pos.width * 68))
            title = (t.name or '').strip()
            if getattr(t, 'kind', '') == 'depth' and not title:
                # 【R128】深度道必须显示道名；数据异常为空时用默认名兜底
                title = TRACK_NAMES.get(t.id, t.id)
            if getattr(t, 'kind', '') == 'depth' and title and '(' not in title and '（' not in title:
                u = getattr(self.well_data, 'depth_unit', 'm') or 'm'
                title = f'{title}({u})'
            if getattr(t, 'kind', '') == 'depth':
                # 深度道通常很窄：宽道一行"深度(m)"，窄道拆两行"深度"/"(m)"
                if title:
                    if pos.width >= 0.060 or ('(' not in title and '（' not in title):
                        self.figure.text(cx, yb + hf * 0.84, title, ha='center', va='center',
                                         fontsize=6.0 if pos.width >= 0.060 else 5.2,
                                         weight='bold', color='black')
                    else:
                        base, _, rest = title.partition('(')
                        base = base.rstrip('道') or base
                        self.figure.text(cx, yb + hf * 0.86, base,
                                         ha='center', va='center', fontsize=5.6,
                                         weight='bold', color='black')
                        self.figure.text(cx, yb + hf * 0.52, '(' + rest,
                                         ha='center', va='center', fontsize=5.2,
                                         color='#333333')
                # 【R120】深度道比例尺（可编辑分母），贴在最底刻度线同一水平高度
                du = (getattr(self.well_data, 'depth_unit', 'm') or 'm').lower()
                den = float(getattr(t, 'depth_scale_den', 0) or 0)
                if den <= 0:
                    den = 240.0 if du in ('ft', '英尺') else 200.0
                self.figure.text(cx, yb + HEADER_BASE_GAP, f'1:{den:g}',
                                 ha='center', va='center', fontsize=4.7 if tiny else 5.4,
                                 color='#333333', zorder=8,
                                 bbox=dict(facecolor='white', edgecolor='none', pad=0.12))
            else:
                if title:
                    self.figure.text(cx, yb + hf * 0.93, _truncate(title, b_title),
                                     ha='center', va='center',
                                     fontsize=5.2 if tiny else (6.0 if pos.width < 0.09 else 7.8),
                                     weight='bold', color='black')
                rows = self._header_rows(t, ax)
                if rows:
                    n = len(rows)
                    if tiny:
                        fs = 3.4
                    elif n >= 4:
                        fs = 3.6
                    elif n == 3:
                        fs = 4.3
                    elif n == 2:
                        fs = 5.0
                    else:
                        fs = 5.8
                    if not tiny and pos.width < 0.065:
                        fs = max(3.2, min(fs - 1.2, 3.9))
                    # 【R190】曲线名单独放大便于辨认：按行数基数放大 1.45 倍，
                    # 上限 9 pt（行距 0.038 下不会压到上一行的单位），窄道收到 7 pt。
                    fs_name = min(9.0, fs * HEADER_LABEL_SCALE)
                    if pos.width < 0.070:
                        fs_name = min(fs_name, 7.0)
                    if tiny:
                        fs_name = min(fs_name, 5.4)
                    fs_name = max(fs_name, 4.2)
                    # 【R118】所有道共用同一条最底刻度线基准，多条等间距向上，
                    # 保证跨道横向对齐；单曲线道永远在最下面一条。
                    row_base = yb + HEADER_BASE_GAP
                    fs_fill = max(4.4, min(7.6, fs_name * 0.92))
                    for i, rd in enumerate(rows):
                        y_line = row_base + i * HEADER_ROW_STEP
                        if rd['kind'] == 'pair':
                            # 【R192】密度-中子交会：一行双刻度（不再拆成两行）
                            self._draw_pair_header_row(pos, y_line, rd['a'], rd['b'],
                                                       ax, fs, fs_name * 0.95, b_curve)
                            continue
                        if rd['kind'] == 'fill':
                            fr = rd['row']
                            self._draw_fill_header_row(pos, y_line, fr[1], fr[2], fr[3],
                                                       fr[4], fr[5], fs_fill, b_curve, fr[6])
                            continue
                        (label, color, left, right, mid, ls, cx0, cx1) = rd['row']
                        line_ls = ls if str(ls) not in ('none', 'None', '') else 'solid'
                        # 【R177】本曲线占位 → 道内横向子区间（分列时各自一段）
                        _xl = pos.x0 + pos.width * float(cx0)
                        _xr = pos.x0 + pos.width * float(cx1)
                        _xc = (_xl + _xr) / 2.0
                        _xw = max(_xr - _xl, 1e-6)
                        # 该曲线自己的刻度线（线型跟随曲线线型）
                        self.figure.add_artist(matplotlib.lines.Line2D(
                            [_xl, _xr], [y_line, y_line], color=color,
                            linewidth=0.78, linestyle=line_ls,
                            transform=self.figure.transFigure,
                            zorder=6, alpha=0.95))
                        if n <= 3:
                            for k in range(1, 4):
                                tx = _xl + _xw * k / 4.0
                                self.figure.add_artist(matplotlib.lines.Line2D(
                                    [tx, tx], [y_line - 0.0060, y_line],
                                    color=color, linewidth=0.45,
                                    linestyle=line_ls,
                                    transform=self.figure.transFigure, zorder=6, alpha=0.9))
                        box = dict(facecolor='white', edgecolor='none', pad=0.12)
                        # 【R131】曲线名放在刻度线上方，避免被刻度线/刻度值穿过；
                        # 单位仍在刻度线下方，左/右端点仍在线上。
                        self.figure.text(_xc, y_line + HEADER_NAME_OFFSET,
                                         _truncate(label, b_curve),
                                         ha='center', va='bottom', fontsize=fs_name,
                                         color=color, weight='bold', zorder=8, bbox=box)
                        # 左/右刻度也在刻度线上
                        self.figure.text(_xl + 0.0016, y_line,
                                         _truncate(left, max(4 if tiny else 7,
                                                             int(_xw * 120))),
                                         ha='left', va='center', fontsize=fs,
                                         color=color, zorder=8, bbox=box)
                        self.figure.text(_xr - 0.0016, y_line,
                                         _truncate(right, max(4 if tiny else 6,
                                                             int(_xw * 120))),
                                         ha='right', va='center', fontsize=fs,
                                         color=color, zorder=8, bbox=box)
                        # 单位在刻度线下方，与曲线名居中对齐
                        if mid:
                            self.figure.text(_xc, y_line - HEADER_UNIT_OFFSET,
                                             _truncate(mid, max(3, int(_xw * 60))),
                                             ha='center', va='top',
                                             fontsize=max(3.4, fs - 0.9), color=color, zorder=8)
            # 道间竖分隔线（仅顶部道头带；footer 副本自己画带框）
            if base_y is None:
                self.figure.add_artist(matplotlib.lines.Line2D(
                    [pos.x0, pos.x0], [self._axes_bottom(), pos.y1 + hf],
                    color='black', linewidth=0.6, transform=self.figure.transFigure,
                    zorder=5))

    def _draw_header_band(self):
        """重绘道头带（含道头、两条水平分隔线），并记录本轮 artist 供下次清理。"""
        self._clear_header_artists()
        n_text, n_art = len(self.figure.texts), len(self.figure.artists)
        self._draw_track_headers()
        hf = self._header_frac()
        top = self._data_top() + hf
        for yy in (top, top - hf):
            self.figure.add_artist(matplotlib.lines.Line2D(
                [LEFT_MARGIN, RIGHT_MARGIN], [yy, yy], color=TRACK_FRAME_COLOR,
                linewidth=TRACK_FRAME_LW, transform=self.figure.transFigure,
                zorder=8))
        self._header_arts = list(self.figure.texts[n_text:]) + list(self.figure.artists[n_art:])

    def _draw_grid(self):
        """【R135】测井习惯图内网格。

        - 深度横线：默认每 10m 一条（可改；空/0=按窗口自动取整到约 10 格）；
        - 线性曲线道：道宽 10 等分（9 条内部分割线，可改等分数）；
        - 对数曲线道：按十进制 decade（0.1/1/10/100…）画主竖线，并画
          decade 内 2..9 小竖线（0.3/0.4…，可关）；
        - 深度道、岩性/剖面/相/解释道不画任何网格（深度道连横线也不画），
          避免切碎深度刻度、色块和岩性纹理；
        - GridSpec.enabled=False 为总开关，关闭时全部不画。
        网格线画在各 axes 内、zorder=3（在填充与曲线之下），不会盖住曲线。
        """
        spec = getattr(self, 'grid_spec', None) or GridSpec()
        if not getattr(spec, 'enabled', True):
            return
        if not self.axes:
            return
        span = abs(float(self.bottom) - float(self.top))
        try:
            step = float(spec.depth_interval or 0.0)
        except (TypeError, ValueError):
            step = 0.0
        if step <= 0:
            step = _nice_depth_interval(span, 10)
        depth_zs = []
        if spec.depth_enabled and step > 0 and span > 0:
            lo, hi = sorted((float(self.top), float(self.bottom)))
            eps = max(step * 1e-6, 1e-9)
            k = int(math.ceil((lo + eps) / step))
            while k * step <= hi - eps:
                depth_zs.append(k * step)
                k += 1
        _no_grid = {'lithology', 'profile', 'facies', 'interpretation', 'depth'}
        for ax, t in zip(self.axes, self.tracks):
            kind = str(getattr(t, 'kind', '') or '')
            if kind in _no_grid:
                continue
            # 深度横线
            if depth_zs:
                for z in depth_zs:
                    try:
                        ax.axhline(z, color=spec.color,
                                   linewidth=spec.linewidth, zorder=3)
                    except Exception:
                        pass
            if kind == 'depth':
                continue
            # 纵向分割线
            curves = list(getattr(t, 'curves', []) or [])
            if not curves:
                continue
            log_curves = [c for c in curves
                          if str(getattr(c, 'scale', '') or '') == 'log']
            if log_curves and spec.log_enabled:
                c0 = log_curves[0]
                try:
                    lo, hi = self._curve_header_bounds(c0, ax)
                    if lo > 0 and hi > 0 and hi != lo:
                        p_lo, p_hi = math.log10(lo), math.log10(hi)
                        k0 = int(math.ceil(min(p_lo, p_hi)))
                        k1 = int(math.floor(max(p_lo, p_hi)))
                        for k in range(k0, k1 + 1):
                            u = (k - p_lo) / (p_hi - p_lo)
                            if 0.001 < u < 0.999:
                                ax.axvline(u, color=spec.color,
                                           linewidth=spec.linewidth, zorder=3)
                        # 【R136】decade 内 2..9 小网格：0.3/0.4…0.9、3/4…9、
                        # 30/40…90……，按对数位置摆；用细一档的线，和主 decade
                        # 区分。用户反馈电阻率道只有 1/10/100/1000 太粗。
                        if getattr(spec, 'log_minor', True):
                            minor_lw = max(float(spec.linewidth) * 0.55, 0.10)
                            kk0 = int(math.floor(min(p_lo, p_hi))) - 1
                            kk1 = int(math.ceil(max(p_lo, p_hi)))
                            for kk in range(kk0, kk1 + 1):
                                base = 10.0 ** kk
                                for m in range(2, 10):
                                    v = m * base
                                    u = ((math.log10(v) - p_lo) /
                                         (p_hi - p_lo))
                                    if 0.001 < u < 0.999:
                                        ax.axvline(
                                            u, color=spec.color,
                                            linewidth=minor_lw,
                                            alpha=0.62, zorder=3)
                except Exception:
                    pass
            elif spec.linear_enabled:
                div = max(2, min(int(spec.linear_divisions or 10), 50))
                for i in range(1, div):
                    try:
                        ax.axvline(i / float(div), color=spec.color,
                                   linewidth=spec.linewidth, zorder=3)
                    except Exception:
                        pass


    def _draw_track_frames(self):
        """【R134】道/曲线区统一框线：外框 + 道间纵向分割线（贯穿道头带）。

        旧版只有道头带上下两条横线，没有道间竖线，最右侧解释道因此缺右边框；
        第一道还叠着蓝色"选中框"，外框颜色/粗细不统一。本函数按单一常量
        画黑框：外框 0.8、道间 0.6，颜色均为 TRACK_FRAME_COLOR；选中态只在
        左侧道树显示，不再改画布外框。
        """
        for a in getattr(self, '_track_frame_artists', None) or []:
            try:
                a.remove()
            except Exception:
                pass
        self._track_frame_artists = []
        if not self.axes:
            return
        y_top = self._data_top() + self._header_frac()
        y_bot = self._axes_bottom()
        left, right = LEFT_MARGIN, RIGHT_MARGIN

        def _line(xs, ys, lw):
            art = matplotlib.lines.Line2D(
                xs, ys, color=TRACK_FRAME_COLOR, linewidth=lw,
                transform=self.figure.transFigure, zorder=9,
                solid_capstyle='butt')
            self.figure.add_artist(art)
            self._track_frame_artists.append(art)

        # 整图外框（横纵闭合，右边界固定 RIGHT_MARGIN）
        _line([left, right], [y_top, y_top], TRACK_FRAME_LW)
        _line([left, right], [y_bot, y_bot], TRACK_FRAME_LW)
        _line([left, left], [y_bot, y_top], TRACK_FRAME_LW)
        _line([right, right], [y_bot, y_top], TRACK_FRAME_LW)
        # 道间纵向分割线：取每道右边界；与右边框重合/越界的跳过
        for ax in self.axes[:-1]:
            px = float(ax.get_position().x1)
            if px <= left + 1e-6 or px >= right - 1e-6:
                continue
            _line([px, px], [y_bot, y_top], TRACK_DIVIDER_LW)


    def _reposition_axes(self):
        """只按当前横向偏移挪动已有 axes（不重算曲线，左右拖动才跟手）。"""
        if not self.axes:
            return
        widths = [max(float(t.width), 0.05) for t in self.tracks]
        total = max(sum(widths), 1e-9)
        span = RIGHT_MARGIN - LEFT_MARGIN
        unit = span * self.hzoom / total
        data_top = self._data_top()
        x = LEFT_MARGIN - self.hshift
        for ax, w in zip(self.axes, widths):
            ax.set_position([x, self._axes_bottom(), w * unit,
                             data_top - self._axes_bottom()])
            x += w * unit

    def _clear_header_artists(self):
        """移除上一轮道头带上的 figure 级文字/线条（防止重绘叠加、越滚越慢）。"""
        for a in getattr(self, '_header_arts', None) or []:
            try:
                a.remove()
            except Exception:
                pass
        self._header_arts = []

    def _curve_unit(self, column: str) -> str:
        """从曲线目录取该列单位（CurveSpec 未带单位时的兜底）。"""
        for it in self.catalog or []:
            if getattr(it, 'column', '') == column:
                return str(getattr(it, 'unit', '') or '')
        return ''

    @staticmethod
    def _fmt_scale(v, is_log: bool = False) -> str:
        """刻度值格式化：线性 3 位有效数字，对数用科学计数/常规小数。"""
        try:
            fv = float(v)
        except (TypeError, ValueError):
            return ''
        if is_log or abs(fv) >= 1e5 or (fv != 0 and abs(fv) < 1e-3):
            return f'{fv:.3g}'
        return f'{fv:.4g}'

    def _draw_no_data(self):
        """无曲线数据时的占位提示（避免一片空白让人以为程序坏了）。"""
        note = (getattr(self.well_data, 'note', '') or '') if self.well_data else ''
        msg = '（该井暂无解释曲线集或 LAS，无法绘图）'
        if note:
            msg += f'\n{note}'
        self.figure.text(0.5, 0.5, msg, ha='center', va='center', fontsize=11,
                         color='#888888')

    def _draw_track(self, ax, t: TrackSpec, px_h: int):
        # 【R168】八类道统一分发；旧 kind（interpretation/facies/gas/lithology/
        # waveform/image）经别名映射后仍走原渲染器，行为不变。
        kind = canonical_track_kind(t.kind)
        if kind == 'depth':
            self._draw_depth_track(ax, t)
        elif kind == 'lith':
            self._draw_lithology_track(ax)
        elif kind == 'zone':
            self._draw_interp_track(ax)
        elif kind == 'profile':
            self._draw_profile_track(ax)
        elif kind in ('array', 'nmr'):
            self._draw_array_track(ax, t, px_h)
        elif kind == 'note':
            self._draw_note_track(ax, t)
        else:
            self._draw_curve_track(ax, t, px_h)

    def _draw_note_track(self, ax, t: TrackSpec):
        """【R168】注释道：按深度锚定文字/符号（断层、不整合、油气显示、试油）。"""
        ax.set_xlim(0, 1)
        notes = getattr(t, 'notes', None) or []
        if not notes:
            ax.text(0.5, 0.5, '（注释道：暂无标注）', transform=ax.transAxes,
                    ha='center', va='center', fontsize=6.5, color='#999999',
                    rotation=90)
            return
        for nt in notes:
            try:
                md = float(nt.get('md'))
            except (TypeError, ValueError):
                continue
            if md < min(self.top, self.bottom) or md > max(self.top, self.bottom):
                continue
            x = float(nt.get('x', 0.5) or 0.5)
            txt = str(nt.get('text', '') or '')
            col = str(nt.get('color', '#333333') or '#333333')
            size = float(nt.get('size', 6.0) or 6.0)
            ax.annotate(txt, xy=(x, md), xytext=(0, 0), textcoords='offset points',
                        fontsize=size, color=col, ha='center', va='center',
                        zorder=6)
            ax.axhline(md, color=col, lw=0.4, ls=(0, (3, 2)), alpha=0.7, zorder=3)

    def _draw_array_track(self, ax, t: TrackSpec, px_h: int):
        """【R82】二维矩阵道：深度(纵) × bin/采样(横) 的伪彩图。

        与一维道共享深度轴（y 反向、深度向下递增）；x 轴为该道的 bin/采样轴，
        刻度紧凑显示在道底。无效值（NaN/Inf、核磁负值）统一掩码，避免色标溢出。
        """
        wd = self.well_data
        arr = getattr(wd, 'arrays', {}).get(t.array_key)
        if arr is None or not getattr(arr, 'valid', False):
            ax.text(0.5, 0.5, f'（二维数据 {t.array_key or "未指定"} 不可用）',
                    transform=ax.transAxes, ha='center', va='center',
                    fontsize=7, color='#999999')
            ax.set_xlim(0, 1)
            return
        mat, dep, axis = arr.window(self.top, self.bottom)
        if mat is None or mat.size == 0 or dep is None or len(dep) < 2:
            ax.text(0.5, 0.5, '（窗口内无二维数据）', transform=ax.transAxes,
                    ha='center', va='center', fontsize=7, color='#999999')
            ax.set_xlim(0, 1)
            return
        data = np.array(mat, dtype=float, copy=True)
        invalid = ~np.isfinite(data)
        if arr.kind == 'nmr' and arr.scale == 'log':
            invalid |= data <= 0
            data[invalid] = np.nan
            vmax = np.nanpercentile(data[~np.isnan(data)], 98) if np.isfinite(data).any() else 1.0
            if not np.isfinite(vmax) or vmax <= 0:
                vmax = 1.0
            norm = matplotlib.colors.LogNorm(vmin=max(vmax / 500.0, 1e-9), vmax=vmax)
        elif arr.scale == 'symmetric':
            data[invalid] = np.nan
            finite = data[np.isfinite(data)]
            lim = float(np.nanpercentile(np.abs(finite), 98)) if finite.size else 1.0
            if not np.isfinite(lim) or lim <= 0:
                lim = 1.0
            norm = matplotlib.colors.Normalize(vmin=-lim, vmax=lim)
        else:
            data[invalid] = np.nan
            finite = data[np.isfinite(data)]
            vmax = float(np.nanpercentile(finite, 98)) if finite.size else 1.0
            if not np.isfinite(vmax) or vmax <= 0:
                vmax = 1.0
            norm = matplotlib.colors.Normalize(vmin=0.0, vmax=vmax)
        # 深度纵轴从 top 到 bottom（render 里 set_ylim 会反向）
        ax.pcolormesh(np.asarray(axis, dtype=float), dep, data,
                      cmap=arr.cmap, norm=norm, shading='auto', rasterized=True)
        ax.set_xlim(float(np.min(axis)), float(np.max(axis)))
        # 【R167】波形道：在变密度底图之上叠加线状波形（可关、可调增益/极性/密度）
        if arr.kind == 'waveform':
            self._draw_waveform_wiggles(ax, data, dep, axis, t)
        ax.set_xticks([])
        if t.show_grid:
            ax.grid(axis='y', ls=':', lw=0.4, color='#cccccc', alpha=0.5)
        self._array_axes[t.id] = (arr, axis)

    def _draw_waveform_wiggles(self, ax, data, dep, axis, t: TrackSpec):
        """【R167】波形道：把二维矩阵按深度抽道，叠加成线状波形。

        窗口内最多 ``t.wiggle_max`` 道（按深度均匀抽取），横向仍为采样轴，
        纵向偏移 = 归一化振幅 × 行距 × 0.45 × 增益，极性可反转。
        底图保留变密度，二者叠加即 TechLog 常见的「变密度 + 波形」显示。
        """
        if not getattr(t, 'wiggle', True):
            return
        try:
            gmax = float(np.nanpercentile(np.abs(data), 99))
        except Exception:
            return
        if not np.isfinite(gmax) or gmax <= 0:
            return
        x = np.asarray(axis, dtype=float)
        if x.size != data.shape[1] or x.size < 2 or data.shape[0] < 2:
            return
        n = data.shape[0]
        step = max(1, int(np.ceil(n / max(1, int(getattr(t, 'wiggle_max', 40) or 40)))))
        pol = -1.0 if str(getattr(t, 'wiggle_polarity', 'normal')).lower() in (
            'reverse', 'rev', '-1') else 1.0
        gain = float(getattr(t, 'wiggle_gain', 1.0) or 1.0)
        dz = abs(float(np.median(np.diff(np.asarray(dep, dtype=float)))))
        span = dz * step * 0.45 * gain * pol
        for i in range(0, n, step):
            row = np.nan_to_num(data[i], nan=0.0)
            if not np.isfinite(row).any():
                continue
            ax.plot(x, float(dep[i]) + row / gmax * span, lw=0.35,
                    color='#1a1a1a', alpha=0.85, solid_capstyle='round', zorder=4)

    def _draw_array_headers(self):
        """二维道头副标题显示轴标签（T2 ms / Sample）。"""
        out = []
        for t in self.tracks:
            if t.kind in ('nmr', 'waveform', 'image') and t.array_key:
                arr = getattr(self.well_data, 'arrays', {}).get(t.array_key)
                if arr is not None:
                    out.append(f'{t.id}: {arr.axis_label}')
        return out

    def _draw_qualitative_series(self, ax, series, depth, curve: CurveSpec):
        """【R85/R87】把定性变量（岩性定名/解释结论/离散代码）画成深度色块道。

        【R87】颜色与中文标签来自变量库里该族绑定的**图例**：
        岩性族 → 岩性图例，解释结论族 → 解释结论图例，层段族 → 标志图例。
        图例代码可在主界面「变量库」里增删改。未命中图例的类别按稳定哈希
        取色（同名类别全井一致），空值留白；道内直接绘制本道实际用到的
        类别图例，类似 Techlog 的定性道图例。
        """
        from matplotlib.patches import Patch
        mask = depth_window_slice(depth, self.top, self.bottom)
        dd = np.asarray(depth)[mask]
        raw = series.iloc[mask].astype(str).str.strip() if hasattr(series, 'iloc') else series
        vals = raw.to_numpy() if hasattr(raw, 'to_numpy') else np.asarray(raw)
        if dd.size == 0:
            return
        legend_id = getattr(curve, 'legend_id', '') or vc.legend_for(curve.column)
        codes = vc.legend_codes(legend_id) if legend_id else {}
        fluid = _fluid_colors()
        fluid_labels = _fluid_labels()
        lith_palette = ['#c0392b', '#d35400', '#f39c12', '#27ae60', '#16a085',
                        '#2980b9', '#8e44ad', '#7f8c8d', '#795548', '#607d8b']

        def _color_label(v: str):
            """→ (颜色, 中文标签, 是否参与图例)。"""
            up = v.upper()
            if not up or up in ('NAN', 'NONE'):
                return '#ffffff', '', False
            for k in (up, v, v.strip()):
                if k in codes:
                    label, color = codes[k]
                    return color, label, True
            if up in fluid:
                return fluid[up], fluid_labels.get(up, v), True
            h = sum(ord(ch) for ch in v)
            return lith_palette[h % len(lith_palette)], v, True

        # 游程合并：相邻同类画成一个矩形
        cur, z0 = None, None
        runs = []
        for i, v in enumerate(vals):
            v = '' if v is None else str(v)
            if v != cur:
                if cur is not None:
                    runs.append((z0, float(dd[i]), cur))
                cur, z0 = v, float(dd[i])
        if cur is not None:
            runs.append((z0, float(dd[-1]), cur))
        used: dict[str, str] = {}
        for z0, z1, v in runs:
            c, lab, valid = _color_label(v)
            _qx0, _qx1 = self._curve_span(curve)
            ax.fill_betweenx([z0, z1], _qx0, _qx1, color=c, alpha=0.85, linewidth=0)
            if valid and lab:
                used.setdefault(lab, c)
        ax.set_xlim(0, 1)
        ax.set_xticks([])
        # 【R87】调用相应图例：只列出本道实际出现的类别
        if used:
            handles = [Patch(facecolor=c, edgecolor='none', label=lab)
                       for lab, c in sorted(used.items())]
            ax.legend(handles=handles, loc='upper right', fontsize=6,
                      framealpha=0.8, handlelength=1.0, handleheight=0.7,
                      borderpad=0.3, labelspacing=0.25)

    def _draw_curve_track(self, ax, t: TrackSpec, px_h: int):
        # 【R121】仅有二维资料（DLIS/成像/核磁）的井 df 为 None：
        # 空曲线道必须画“（无曲线）”，不能对 None 取 .columns。
        df = getattr(self.well_data, 'df', None) if self.well_data is not None else None
        depth = (getattr(self.well_data, 'depth', None) if self.well_data is not None
                 else None)
        if depth is None:
            depth = np.array([], dtype=float)
        if df is None:
            cols = []
        else:
            # 注意：这里要的是**列名**，不是 CurveSpec 对象
            cols = [c.column for c in t.curves if c.column in df.columns]
        if not cols:
            ax.text(0.5, 0.5, '（无曲线）', transform=ax.transAxes, ha='center',
                    va='center', fontsize=7, color='#999999')
            ax.set_xlim(0, 1)
            return
        has_qual = False
        for c in t.curves:
            if c.column not in df.columns:
                continue
            # 【R85】定性(岩性定名/解释结论/矿物类别)曲线 → 离散代码道：
            # 字符串列 to_numpy(float) 全变 NaN 画不出东西，按深度游程画色块。
            if c.scale == 'qualitative':
                self._draw_qualitative_series(ax, df[c.column], depth, c)
                has_qual = True
                continue
            raw = numeric_series(df[c.column])
            # 【R195】显示滤波：先在全分辨率上滤，再按像素抽稀，
            # 否则先抽稀（包络）再滤会把薄层尖峰当成噪声抹掉。
            if int(getattr(c, 'smooth', 0) or 0) > 1:
                raw = smooth_values(raw, c.smooth, getattr(c, 'smooth_mode', 'mean'))
            vals, dvals, _ = decimate_for_pixels(raw, depth, self.top, self.bottom, px_h)
            if vals.size == 0:
                continue
            if c.scale == 'log':
                vals = np.where(vals <= 0, np.nan, vals)
            # 【R123】道内每条曲线按自己的刻度映射到 0–1，再叠加到同一道：
            # 以前所有曲线共用一条 ax.set_xlim(union) —— DEN(1.85–2.85) 和
            # CNL(7–27) 同处一道时会被压到 0–60 的极小一段，看起来像贴左边的
            # 直线。这里逐曲线归一化，曲线仍共用深度轴和道框。
            lo, hi = self._curve_header_bounds(c, ax)
            xnorm = self._curve_x_to_unit(vals, c.scale, lo, hi)
            if xnorm is None:
                continue
            # 【R177】按曲线自身的横向占位 [x0,x1] 落到道内，多曲线可分列并排
            _c0, _c1 = self._curve_span(c)
            xnorm = _c0 + np.asarray(xnorm, dtype=float) * (_c1 - _c0)
            # 【R189】填充：两曲线之间（TechLog fill 口径）/ 填到常量边，五种样式
            self._draw_curve_fill(ax, df, depth, c, xnorm, dvals,
                                  lo, hi, _c0, _c1, t)
            ax.plot(xnorm, dvals, color=curve_color(c), ls=c.linestyle, lw=c.linewidth)
            # 【R195】截止线/超限充填：画在曲线之上，值按本条曲线自己的刻度换算
            self._draw_curve_cutoffs(ax, c, lo, hi, _c0, _c1, xnorm, dvals)
        if has_qual:
            ax.set_xlim(0, 1)
            ax.set_xticks([])
            if t.show_grid:
                ax.grid(axis='y', ls=':', lw=0.4, color='#cccccc', alpha=0.5)
            return
        # 每一条曲线的 x 已归一化到道宽 0–1，不再用多曲线并集当轴范围
        ax.set_xlim(0, 1)
        ax.set_xscale('linear')
        if t.show_grid:
            ax.grid(axis='x', ls=':', lw=0.4, color='#cccccc', alpha=0.7)
        ax.set_xticks([])

    # ------------------------------------------------------------------
    # 【R189】道内填充（TechLog fill）：两曲线之间 / 填到道边，五种样式
    # ------------------------------------------------------------------
    _FILL_MODE_CN = {
        'solid': '实色填充',
        'cross': '交叉双色（相交换色）',
        'gradient': '渐变填充',
        'by_curve': '按曲线着色',
        'hatch': '网纹填充',
    }

    def _fill_partner_spec(self, t, column: str):
        """【R191】找填充对端曲线的 CurveSpec：先本道，再全图（老布局只存列名）。"""
        col = str(column or '')
        if not col:
            return None
        for x in (getattr(t, 'curves', []) or []):
            if str(x.column) == col:
                return x
        for tt in (getattr(self, 'tracks', []) or []):
            for x in (getattr(tt, 'curves', []) or []):
                if str(x.column) == col:
                    return x
        return None

    def _draw_curve_fill(self, ax, df, depth, c: CurveSpec, xnorm, dvals,
                         lo: float, hi: float, c0: float, c1: float, t=None):
        """把一条曲线与其对端（另一条曲线 / 常量边）之间的区域填上。

        【R191】对端曲线按**它自己绘制时的刻度与占位**换算，填充区就是画面上
        两条线之间的那块——这正是 TechLog 的 fill 口径。R189 曾把对端按 A 的
        刻度换算（"一道一刻度"），密度 g/cc 与中子 v/v 这种不同量纲的叠加
        会把对端全挤到道左边、填满整道；只有两条同刻度曲线（BS/CALI）才等价。
        """
        other = str(getattr(c, 'fill_to_curve', '') or '').strip()
        if not other and c.fill_to is None:
            return
        d = np.asarray(dvals, dtype=float)
        xa = np.asarray(xnorm, dtype=float)
        if d.size < 2 or xa.size != d.size:
            return
        # A 超出自己刻度的部分同样贴道边，避免填充面跑出道框
        if c1 - c0 > 1e-9:
            xa = c0 + np.clip((xa - c0) / (c1 - c0), 0.0, 1.0) * (c1 - c0)
        if other:
            bvals = self._sample_curve_at(df, other, d, depth)
            if bvals is None:
                return
            # 【R191】对端按它自己绘制时的刻度/占位换算（不同量纲也能对齐画面）
            b = self._fill_partner_spec(t, other)
            if b is not None:
                lo_b, hi_b = self._curve_header_bounds(b, ax)
                b0, b1 = self._curve_span(b)
                bscale = str(getattr(b, 'scale', 'lin') or 'lin')
            else:
                lo_b, hi_b, bscale = lo, hi, str(getattr(c, 'scale', 'lin') or 'lin')
                b0, b1 = c0, c1
            if bscale == 'log':
                bvals = np.where(bvals > 0, bvals, np.nan)
            bn = self._curve_x_to_unit(bvals, bscale, lo_b, hi_b)
            if bn is None:
                return
            bn = np.clip(np.asarray(bn, dtype=float), 0.0, 1.0)   # 超出刻度的部分贴道边
            xb = b0 + bn * (b1 - b0)
        else:
            fn = self._curve_x_to_unit(np.array([float(c.fill_to)], dtype=float),
                                       c.scale, lo, hi)
            if fn is None:
                return
            xb = np.full(d.shape, c0 + float(fn[0]) * (c1 - c0), dtype=float)

        mode = str(getattr(c, 'fill_mode', 'solid') or 'solid').lower()
        alpha = float(getattr(c, 'fill_alpha', 0.25) or 0.25)
        alpha = min(1.0, max(0.03, alpha))
        col1 = c.fill_color or curve_color(c)
        col2 = str(getattr(c, 'fill_color2', '') or '') or '#ffffff'
        ok = np.isfinite(xa) & np.isfinite(xb) & np.isfinite(d)
        if not ok.any():
            return
        bands = max(2, int(getattr(c, 'fill_bands', 24) or 24))

        if mode == 'cross':
            # 两条曲线相交处换色：A 在 B 右侧一色、左侧另一色（密度-中子经典用法）
            m1 = np.where(ok & (xa > xb), True, False)
            m2 = np.where(ok & (xa <= xb), True, False)
            ax.fill_betweenx(d, xa, xb, where=m1, color=col1, alpha=alpha,
                             linewidth=0)
            ax.fill_betweenx(d, xa, xb, where=m2, color=col2, alpha=alpha,
                             linewidth=0)
            return

        if mode == 'gradient':
            # 沿深度从 col1 渐变到 col2：分成若干段各自取中间色，视觉上连续
            cut = np.linspace(0, d.size - 1, bands + 1)
            for k in range(bands):
                i0, i1 = int(round(cut[k])), int(round(cut[k + 1]))
                if i1 <= i0:
                    continue
                seg = slice(i0, min(i1 + 1, d.size))
                if not ok[seg].any():
                    continue
                ax.fill_betweenx(d[seg], xa[seg], xb[seg],
                                 color=_mix_color(col1, col2, k / max(bands - 1, 1)),
                                 alpha=alpha, linewidth=0)
            return

        if mode == 'by_curve':
            # 按第三条曲线的值上色（色标带）；没指定/取不到就退回实色
            src = str(getattr(c, 'fill_curve', '') or '').strip()
            vals = self._sample_curve_at(df, src, d, depth) if src else None
            if vals is not None and np.isfinite(vals).any():
                finite = vals[np.isfinite(vals)]
                if finite.size >= 8:
                    v0, v1 = np.nanpercentile(finite, [2, 98])
                else:
                    v0, v1 = float(np.nanmin(finite)), float(np.nanmax(finite))
                if not (np.isfinite(v0) and np.isfinite(v1)) or v1 <= v0:
                    v1 = v0 + 1.0
                try:
                    cmap = plt.get_cmap(str(getattr(c, 'fill_cmap', '') or 'jet'))
                except Exception:
                    cmap = plt.get_cmap('jet')
                # 按深度分段取该段中值上色：逐点取色遇到噪声大的参考曲线
                # （GR 之类）会碎成横条，分段中值才是连贯的色标带
                cut = np.linspace(0, d.size - 1, bands + 1)
                for k in range(bands):
                    i0, i1 = int(round(cut[k])), int(round(cut[k + 1]))
                    if i1 < i0:
                        continue
                    seg = slice(i0, min(i1 + 1, d.size))
                    if not ok[seg].any():
                        continue
                    vv = vals[seg]
                    vv = vv[np.isfinite(vv)]
                    if vv.size == 0:
                        continue
                    t = (float(np.median(vv)) - v0) / (v1 - v0)
                    ax.fill_betweenx(d[seg], xa[seg], xb[seg],
                                     color=cmap(min(1.0, max(0.0, t))),
                                     alpha=alpha, linewidth=0)
                return

        if mode == 'hatch':
            ax.fill_betweenx(d, xa, xb, facecolor='none', edgecolor=col1,
                             hatch=str(getattr(c, 'fill_hatch', '') or '///'),
                             linewidth=0.0, alpha=alpha)
            return

        # solid：最基本的"两条曲线之间填充"
        ax.fill_betweenx(d, xa, xb, color=col1, alpha=alpha, linewidth=0)

    # ------------------------------------------------------------------
    # 【R195】截止线（TechLog cutoff）：道内竖线 + 超限充填 + 数值签
    # ------------------------------------------------------------------
    def _draw_curve_cutoffs(self, ax, c: CurveSpec, lo: float, hi: float,
                            c0: float, c1: float, xnorm=None, dvals=None) -> int:
        """把 CurveSpec.cutoffs 画成本条曲线刻度上的竖线，返回实际画了几条。

        换算口径：截止值 → `_curve_x_to_unit` →（含反向刻度）→ 道内占位
        `c0..c1`，所以与曲线本身"同一把尺子"，改刻度时截止线自动跟着走。
        超出刻度范围的值不画（TechLog 同样不画，避免线贴在道框上冒充边界）。
        """
        cuts = normalize_cutoffs(getattr(c, 'cutoffs', None) or [])
        if not cuts:
            return 0
        scale = str(getattr(c, 'scale', 'lin') or 'lin')
        y0, y1 = float(self.top), float(self.bottom)
        ymin, ymax = min(y0, y1), max(y0, y1)
        drawn = 0
        for cut in cuts:
            val = float(cut['value'])
            xu = self._curve_x_to_unit(np.array([val], dtype=float), scale, lo, hi)
            if xu is None or not np.isfinite(xu[0]):
                continue
            u = float(xu[0])
            if u < -0.001 or u > 1.001:      # 落在刻度外 → 不画
                continue
            u = min(1.0, max(0.0, u))
            x = c0 + u * (c1 - c0)
            col = str(cut.get('color') or '#d62728')
            alpha = float(cut.get('alpha') or 0.18)
            fill = str(cut.get('fill') or 'none')
            if fill == 'right' and c1 - x > 1e-6:
                ax.fill_betweenx([ymin, ymax], x, c1, color=col, alpha=alpha,
                                 linewidth=0, zorder=1.5)
            elif fill == 'left' and x - c0 > 1e-6:
                ax.fill_betweenx([ymin, ymax], c0, x, color=col, alpha=alpha,
                                 linewidth=0, zorder=1.5)
            elif fill == 'between' and xnorm is not None and dvals is not None:
                xa = np.asarray(xnorm, dtype=float)
                dd = np.asarray(dvals, dtype=float)
                if xa.size == dd.size and xa.size > 1:
                    # 只填"曲线已越过截止线的那一侧"，曲线侧按点取，NaN 自动断段
                    left = np.minimum(xa, x)
                    right = np.maximum(xa, x)
                    ax.fill_betweenx(dd, left, right, color=col, alpha=alpha,
                                     linewidth=0, zorder=1.6)
            ax.axvline(x, color=col, ls=str(cut.get('style') or '--'),
                       lw=0.8, alpha=0.95, zorder=5)
            lab = str(cut.get('label') or '').strip() or f'{val:g}'
            try:
                ax.text(x + 0.008, ymin, lab, rotation=90, fontsize=5.2,
                        color=col, ha='left', va='top', zorder=6,
                        bbox=dict(fc='white', ec='none', pad=0.4, alpha=0.75),
                        clip_on=True)
            except Exception:
                pass
            drawn += 1
        return drawn

    @staticmethod
    def _sample_curve_at(df, column: str, depths, depth_axis):
        """把一条曲线插值到给定深度序列上，保证两曲线逐点可对齐填充。"""
        if df is None or not column:
            return None
        try:
            if column not in getattr(df, 'columns', ()):
                return None
            arr = np.asarray(df[column].to_numpy(dtype=float), dtype=float)
        except Exception:
            return None
        dep = np.asarray(depth_axis, dtype=float)
        if arr.size != dep.size or arr.size < 3:
            return None
        okd = np.isfinite(dep)
        if okd.sum() < 3:
            return None
        dep, arr = dep[okd], arr[okd]
        order = np.argsort(dep)
        dep, arr = dep[order], arr[order]
        keep = np.concatenate(([True], np.diff(dep) > 0))
        dep, arr = dep[keep], arr[keep]
        if dep.size < 3:
            return None
        tgt = np.asarray(depths, dtype=float)
        out = np.interp(tgt, dep, arr)
        out[(tgt < dep[0]) | (tgt > dep[-1])] = np.nan
        return out

    @staticmethod
    def _curve_span(c) -> tuple[float, float]:
        """【R177】曲线横向占位 → (x0, x1)，占道宽比例；非法值回退整道。"""
        try:
            a = float(getattr(c, 'x0', 0.0) or 0.0)
            b = float(getattr(c, 'x1', 1.0) if getattr(c, 'x1', None) is not None else 1.0)
        except Exception:
            return (0.0, 1.0)
        a = max(0.0, min(1.0, a))
        b = max(0.0, min(1.0, b))
        if b - a < 0.02:
            return (0.0, 1.0)
        return (a, b)

    @staticmethod
    def _curve_x_to_unit(vals, scale: str, lo: float, hi: float):
        """曲线值 → 道内 0–1 归一化位置；对数刻度按 log10 映射。

        【R130】支持反向刻度（lo > hi）：lo 对应左端 0，hi 对应右端 1；
        例如中子孔隙度 60→0、声波 240→40，曲线仍按道宽正常铺开。
        """
        try:
            lo = float(lo)
            hi = float(hi)
            if not np.isfinite(lo) or not np.isfinite(hi) or hi == lo:
                return None
            v = np.asarray(vals, dtype=float)
            if str(scale or '') == 'log':
                if lo <= 0 or hi <= 0:
                    return None
                v = np.where(v > 0, v, np.nan)
                return (np.log10(v) - np.log10(lo)) / (np.log10(hi) - np.log10(lo))
            return (v - lo) / (hi - lo)
        except Exception:
            return None

    def _set_xlim_by_curves(self, ax, t: TrackSpec, cols: list[str]):
        lo = [c.xmin for c in t.curves if c.xmin is not None]
        hi = [c.xmax for c in t.curves if c.xmax is not None]
        if lo and hi:
            ax.set_xlim(min(lo), max(hi))
            return
        df = self.well_data.df
        mask = depth_window_slice(self.well_data.depth, self.top, self.bottom)
        vals = []
        for c in cols:
            try:
                v = df.loc[mask, c].to_numpy(dtype=float)
                v = v[np.isfinite(v)]
            except Exception:
                v = np.array([], dtype=float)
            if v.size:
                vals.append(v)
        if vals:
            allv = np.concatenate(vals)
            a, b = np.nanpercentile(allv, [2, 98])
            pad = (b - a) * 0.08 or max(abs(b) * 0.05, 1e-6)
            lo, hi = a - pad, b + pad
            if any(c.scale == 'log' for c in t.curves):
                try:
                    ax.set_xscale('log')
                    if lo <= 0:
                        pos = allv[allv > 0]
                        lo = float(pos.min()) if pos.size else 1e-3
                    if hi <= lo:
                        hi = lo * 10
                except Exception:
                    pass
            ax.set_xlim(lo, hi)
        else:
            ax.set_xlim(0, 1)

    def _draw_depth_track(self, ax, t: TrackSpec | None = None):
        """深度道：刻度随窗口跨度自适应（也可在道属性里手改刻度间距）。"""
        unit = getattr(self.well_data, 'depth_unit', 'm') or 'm'
        span = abs(self.bottom - self.top)
        custom = float(getattr(t, 'depth_step', 0) or 0) if t is not None else 0.0
        step = custom if custom > 0 else 1.0
        if custom <= 0:
            for target in (1000, 500, 200, 100, 50, 20, 10, 5, 2, 1):
                if span / target >= 4:
                    step = float(target)
                    break
        lo, hi = min(self.top, self.bottom), max(self.top, self.bottom)
        ticks = np.arange(np.ceil(lo / step) * step, hi + step, step)
        ax.set_xlim(0, 1)
        ax.set_xticks([])
        for tv in ticks:
            ax.axhline(tv, color='#999999', lw=0.5)
            ax.text(0.5, tv, f'{tv:g}', ha='center', va='center', fontsize=6.5,
                    color='#222222',
                    bbox=dict(fc='white', ec='none', pad=0.8), zorder=6)

    def _lith_column(self):
        df = getattr(self.well_data, 'df', None) if self.well_data is not None else None
        if df is None:
            return None
        for c in LITH_COLUMNS:
            if c in df.columns:
                return c
        return None

    def _draw_lithology_track(self, ax):
        """岩性道：复用 logvis 的统一岩性符号绘制（与静态出图一致）。"""
        df = getattr(self.well_data, 'df', None) if self.well_data is not None else None
        depth = (getattr(self.well_data, 'depth', None) if self.well_data is not None
                 else None)
        if depth is None:
            depth = np.array([], dtype=float)
        col = self._lith_column()
        ax.set_xlim(0, 1)
        ax.set_xticks([])
        if col is None or df is None:
            ax.text(0.5, 0.5, '（无岩性列）', transform=ax.transAxes, ha='center',
                    va='center', fontsize=7, color='#999999')
            return
        mask = depth_window_slice(depth, self.top, self.bottom)
        lith = df.loc[mask, col].astype(str).to_numpy()
        dd = depth[mask]
        runs = []
        cur_name, cur_z0, cur_z1 = None, None, None
        for i, name in enumerate(lith):
            if name != cur_name:
                if cur_name is not None:
                    runs.append((cur_z0, cur_z1, cur_name))
                cur_name, cur_z0, cur_z1 = name, dd[i], dd[i]
            else:
                cur_z1 = dd[i]
        if cur_name is not None:
            runs.append((cur_z0, cur_z1, cur_name))
        for z0, z1, name in runs:
            if z1 <= z0:
                continue
            if draw_lithology_pattern is not None:
                try:
                    draw_lithology_pattern(ax, name, z0, z1, x0=0.0, x1=1.0)
                    continue
                except Exception:
                    pass
            ax.axhspan(z0, z1, color='#dddddd', lw=0)
            ax.text(0.5, (z0 + z1) / 2, name, ha='center', va='center', fontsize=6)

    def _draw_profile_track(self, ax):
        """剖面道：矿物/岩性按体积比例堆叠，孔隙度在右端留白。

        与岩性道明确区分：
        - 岩性道：整道铺一种岩性符号（按 LITHOLOGY 定名逐段）；
        - PROFILE 道：VClay/VQuartz/VCalcite/VDolomite 等矿物按体积占比横向
          堆叠；组分与定名不符/特殊岩性时退回 LITHOLOGY 整带填充；最右侧
          (1-Σ矿物) 为孔隙度留白。与静态出图 `_setup_profile_track` 同一口径：
          储层矿物归一到 (1-φ)，非储层 φ=0 矿物铺满。
        """
        df = getattr(self.well_data, 'df', None) if self.well_data is not None else None
        depth = (getattr(self.well_data, 'depth', None) if self.well_data is not None
                 else None)
        if depth is None:
            depth = np.array([], dtype=float)
        ax.set_xlim(0, 1)
        ax.set_xticks([])
        if df is None or len(depth) == 0:
            return
        col_of = [next((c for c in cand if c in df.columns), None)
                  for cand, _, _, _, _ in PROFILE_MINERALS]
        if not any(col_of):
            ax.text(0.5, 0.5, '（无矿物比例列）', transform=ax.transAxes,
                    ha='center', va='center', fontsize=7, color='#999999')
            return
        mask = depth_window_slice(depth, self.top, self.bottom)
        md = np.asarray(depth[mask], dtype=float)
        if len(md) < 2:
            return
        t = df.loc[mask]
        # 孔隙度优先 PHI_DISP（与孔隙度道绿色曲线同源），再回退 PHI/PHIE/POR
        phi_col = next((c for c in ('PHI_DISP', 'PHI', 'PHIE', 'POR')
                        if c in t.columns), None)
        phi = (np.clip(np.nan_to_num(
            pd.to_numeric(t[phi_col], errors='coerce').to_numpy(dtype=float),
            nan=0.0), 0.0, 1.0)
            if phi_col else np.zeros(len(md)))
        liths = (t['LITHOLOGY'].astype(str).str.lower().str.strip().to_numpy()
                 if 'LITHOLOGY' in t.columns else np.array([''] * len(md)))
        k = len(PROFILE_MINERALS)
        mv = np.zeros((len(md), k), dtype=float)
        for j, cc in enumerate(col_of):
            if cc:
                mv[:, j] = np.clip(np.nan_to_num(
                    pd.to_numeric(t[cc], errors='coerce').to_numpy(dtype=float),
                    nan=0.0), 0.0, 1.0)
        # 无效曲线点整带留白（不参与比例；避免把坏点画成整条矿物）
        valid = np.ones(len(md), dtype=bool)
        if 'VALID_CURVES_COUNT' in t.columns:
            valid = (pd.to_numeric(t['VALID_CURVES_COUNT'], errors='coerce')
                     .fillna(0).to_numpy(dtype=float) >= 3)

        # 次要矿物噪声剔除（<10% 体积；泥质带豁免，与静态出图同口径）
        row_sum = mv.sum(axis=1)
        minor = (mv > 0) & (row_sum[:, None] > 0) \
            & (mv / np.maximum(row_sum, 1e-9)[:, None] < 0.10)
        if k:
            minor[:, 0] = False
        mv[minor] = 0.0

        # 特殊岩性（煤/玄武岩/盐膏等）或矿物列失效时，退回 LITHOLOGY 整带
        _lith2cand = {item[1]: item[0] for item in PROFILE_MINERALS}
        special = [li for li in dict.fromkeys(str(v) for v in liths)
                   if li and li not in _lith2cand and li in LITHOLOGY_TO_SYMBOL
                   and li != 'casing']
        if special:
            mv[np.isin(liths, special), :] = 0.0
        expected = {'shale': 0, 'mudstone': 0, '泥岩': 0, '页岩': 0,
                    'sandstone': 1, '砂岩': 1,
                    'limestone': 2, 'carbonate': 2, '灰岩': 2, '碳酸盐岩': 2,
                    'dolomite': 3, '白云岩': 3}
        # bounds: [0,b1)=泥质 … [b(k-1),bk)=白云石 [bk,bk+1)=定名余量
        #         [bk+1,1)=孔隙度留白
        bounds = np.zeros((len(md), k + 2), dtype=float)
        for i in range(len(md)):
            if not valid[i]:
                continue
            named = liths[i]
            if named == 'casing':
                continue
            p = float(phi[i])
            s = float(mv[i].sum())
            ej = expected.get(named)
            bad = (named in special or s <= 1e-9
                   or (ej is not None and mv[i, ej] < 0.15 * s))
            if bad:
                # 整带按 LITHOLOGY 定名填充，右侧留孔隙度
                bounds[i, 1:k + 1] = 0.0
                bounds[i, k + 1] = 1.0 - p
            else:
                total = 1.0 - p
                scale = total / s if s > 1e-9 else 1.0
                acc = 0.0
                for j in range(k):
                    acc += mv[i, j] * scale
                    bounds[i, j + 1] = acc
                bounds[i, k + 1] = total
        for j in range(1, k + 2):
            bounds[:, j] = np.maximum(bounds[:, j], bounds[:, j - 1])

        step = float(np.median(np.diff(md))) if len(md) > 1 else 1.0
        if not np.isfinite(step) or step <= 0:
            step = 1.0

        def _band(xl, xr, lname, zorder=2, md_seg=None):
            """填一条矿物/岩性带。

            【R152】余量带是按“岩性游程”切片传入的（xl/xr 只有该段长度），
            若仍用整段 md 调 fill_betweenx，就会出现
            ``'y' has size 1976, but 'x1' has an unequal size of 9``。
            这里统一用与 xl/xr 等长的深度段 md_seg，长度不一致时按最短截齐。
            """
            if lname is None or str(lname).strip() == '':
                return
            _md = np.asarray(md if md_seg is None else md_seg, dtype=float)
            _xl = np.asarray(xl, dtype=float)
            _xr = np.asarray(xr, dtype=float)
            _n = min(_md.size, _xl.size, _xr.size)
            if _n == 0:
                return
            _md, _xl, _xr = _md[:_n], _xl[:_n], _xr[:_n]
            if float(np.nanmax(_xr - _xl)) < 1e-4:
                return
            color = _lith_bg_color(lname)
            ax.fill_betweenx(_md, _xl, _xr, color=color, alpha=1.0, lw=0,
                             zorder=zorder)
            # 与岩性道/图例共用统一符号；整段一次画，用逐点边界多边形裁切，
            # 保证锯齿边界、符号不越进孔隙度留白，也不逐块重置相位。
            if (draw_lithology_pattern is not None
                    and float(np.nanmax(_xr - _xl)) >= 0.012):
                try:
                    clip = _lith_clip_path(_md, _xl, _xr, ax)
                    draw_lithology_pattern(
                        ax, lname, float(_md[0]), float(_md[-1] + step),
                        x0=float(np.nanmin(_xl)), x1=float(np.nanmax(_xr)),
                        fill_bg=False, zorder=zorder + 1,
                        tile_origin=float(self.top), clip_patch=clip)
                except Exception:
                    pass

        for j, (_cand, lname, _cn, _color, _kind) in enumerate(PROFILE_MINERALS):
            _band(bounds[:, j], bounds[:, j + 1], lname)
        # 余量带：矿物之外剩余宽度按 LITHOLOGY 定名连续段填充；
        # 孔隙度区（bounds[:,k+1]~1）留白。
        xLr, xRr = bounds[:, k], bounds[:, k + 1]
        i0 = 0
        while i0 < len(md):
            if (not valid[i0] or liths[i0] == 'casing'
                    or xRr[i0] - xLr[i0] < 1e-4):
                i0 += 1
                continue
            li = liths[i0]
            i1 = i0
            while (i1 + 1 < len(md) and valid[i1 + 1]
                   and liths[i1 + 1] == li
                   and xRr[i1 + 1] - xLr[i1 + 1] >= 1e-4):
                i1 += 1
            _band(xLr[i0:i1 + 1], xRr[i0:i1 + 1], li,
                  md_seg=md[i0:i1 + 1])
            i0 = i1 + 1

    def _draw_interp_track(self, ax):
        """解释结论道：按流体类别着色（色值取 logvis 的 FLUID_COLOR）。

        【R187】有可编辑层（``self.layers``）时按**层列表**出块——层号/顶底/
        结论全部来自可编辑层，拖动边界后即时反映；没有层列表才回退到旧口径
        （直接按逐点 INTERPRETATION 切段）。
        """
        df = getattr(self.well_data, 'df', None) if self.well_data is not None else None
        depth = (getattr(self.well_data, 'depth', None) if self.well_data is not None
                 else None)
        if depth is None:
            depth = np.array([], dtype=float)
        ax.set_xlim(0, 1)
        ax.set_xticks([])
        colors = _fluid_colors()
        # ---- ① 可编辑层（R187 主路径）----
        if self.layers:
            self._draw_layer_blocks(ax, colors)
            return
        col = None
        if df is not None:
            for c in INTERP_COLUMNS:
                if c in df.columns:
                    col = c
                    break
        if col is None or df is None:
            ax.text(0.5, 0.5, '（无解释结论列）', transform=ax.transAxes, ha='center',
                    va='center', fontsize=7, color='#999999')
            return
        mask = depth_window_slice(depth, self.top, self.bottom)
        vals = df.loc[mask, col].astype(str).to_numpy()
        dd = depth[mask]
        cur_name, cur_z0, cur_z1 = None, None, None
        segs = []
        for i, v in enumerate(vals):
            if v != cur_name:
                if cur_name is not None:
                    segs.append((cur_z0, cur_z1, cur_name))
                cur_name, cur_z0, cur_z1 = v, dd[i], dd[i]
            else:
                cur_z1 = dd[i]
        if cur_name is not None:
            segs.append((cur_z0, cur_z1, cur_name))
        no = 0
        for z0, z1, name in segs:
            if z1 <= z0:
                continue
            # 【R132】只画真正的流体/干层结论；泥岩等 NonReservoir、空值、
            # Undefined 等非储层段一律留白，不再用灰色铺满整个解释道。
            key = classify_fluid(name)
            if key == 'OTHER':
                continue
            # 【R136】色块只占道宽 50%（用户要求 40%–60%），左侧半幅着色，
            # 右侧半幅留白显示层号；层号按自上而下的有效层统一编号（1、2…），
            # 非储层留白段不参与编号、也不占号。
            no += 1
            ax.axhspan(z0, z1, xmin=0.0, xmax=0.5,
                       color=colors.get(key, '#bdbdbd'), lw=0)
            span = max(abs(float(self.bottom) - float(self.top)), 1e-9)
            h_frac = abs(float(z1) - float(z0)) / span
            # 全井压缩时薄层只有几个像素；层高不足窗口 0.15% 时跳过文字
            # （编号仍保留，放大后自动显示），避免层号连成黑块。
            if h_frac >= 0.0015:
                ax.text(0.76, (z0 + z1) / 2.0, str(no),
                        ha='center', va='center', fontsize=6.0,
                        color='#222222', zorder=6, clip_on=True)

    # ------------------------------------------------------------------
    # 【R187】可编辑解释层：出块 / 命中 / 拖边界 / 选中
    # ------------------------------------------------------------------
    def zone_axis_index(self):
        """解释结论道（kind=zone）在 self.axes 里的下标；没有返回 None。"""
        for i, t in enumerate(self.tracks):
            try:
                if canonical_track_kind(t.kind) == 'zone':
                    return i
            except Exception:
                continue
        return None

    def _draw_layer_blocks(self, ax, colors=None):
        """按层列表绘制色块 + 层号 + 结论文字；选中层画边界手柄。"""
        colors = colors or _fluid_colors()
        span = max(abs(float(self.bottom) - float(self.top)), 1e-9)
        top, bot = float(self.top), float(self.bottom)
        for i, L in enumerate(self.layers):
            try:
                z0, z1 = float(L['top']), float(L['base'])
            except (TypeError, ValueError, KeyError):
                continue
            if z1 <= top or z0 >= bot:
                continue
            tag = normalize_layer_tag(L.get('label'))
            key = classify_fluid(tag)
            color = colors.get(key, '#bdbdbd')
            sel = (i == self.layer_sel)
            # 色块占道宽 50%（沿用 R136 口径：左半幅着色、右半幅放层号）
            ax.axhspan(z0, z1, xmin=0.0, xmax=0.5, color=color, lw=0,
                       alpha=1.0 if key != 'OTHER' else 0.55, zorder=2)
            h_frac = abs(z1 - z0) / span
            if h_frac >= 0.0012:
                ax.text(0.56, (z0 + z1) / 2.0, str(L.get('id', i + 1)),
                        ha='left', va='center', fontsize=6.0,
                        color='#222222', zorder=6, clip_on=True)
                # 结论文字只在层够厚时出（薄层放大后自然显示），水平排在层号右侧
                if self.layer_show_label and h_frac >= 0.006:
                    ax.text(0.76, (z0 + z1) / 2.0, layer_tag_cn(tag),
                            ha='left', va='center', fontsize=5.4,
                            color='#333333', zorder=6, clip_on=True)
            if sel:
                for z in (z0, z1):
                    ax.axhline(z, color='#d62728', lw=1.1, ls=(0, (4, 2)),
                               zorder=9, clip_on=True)
                # 左缘两只手柄：给"可以拖"一个看得见的抓手
                for z in (z0, z1):
                    ax.plot([0.03], [z], marker='s', ms=4.2, mew=0,
                            color='#d62728', zorder=10, clip_on=True)

    def event_top_px(self, event) -> float:
        """matplotlib 事件 y（显示坐标、原点左下）→ 控件像素（原点左上）。

        注意：Qt 后端的 ``event.y`` 已经是"图高 - 控件 y"，与
        ``depth_at_px`` / ``ytop_px_at_depth`` 用的左上原点相反，凡是拿
        event.y 去做像素级命中的地方都必须先过这一步。
        """
        try:
            return float(self.height()) - float(event.y)
        except Exception:
            return float('nan')

    def ytop_px_at_depth(self, depth: float, ax=None):
        """深度 → 画布控件像素 y（原点左上）；无坐标轴返回 None。"""
        try:
            ax = ax or (self.axes[0] if self.axes else None)
            if ax is None:
                return None
            fy = ax.transData.transform((0.0, float(depth)))[1]
            fy /= max(float(self.figure.bbox.height), 1e-9)
            return (1.0 - fy) * float(self.height())
        except Exception:
            return None

    def layer_at_pixel(self, px: float, py: float, tol: float = 5.0):
        """控件像素 → (层下标, 'top'/'base'/'body')；不在层上返回 (None, '')。"""
        zi = self.zone_axis_index()
        if zi is None or not self.layers or zi >= len(self.axes):
            return (None, '')
        ax = self.axes[zi]
        try:
            bb = ax.bbox
            # ax.bbox 是"图幅显示坐标"（原点左下），鼠标 py 是控件像素（原点左上）
            fy_px = float(self.height()) - float(py)
            if not (float(bb.x0) - 2 <= float(px) <= float(bb.x1) + 2):
                return (None, '')
            if not (float(bb.y0) - 2 <= fy_px <= float(bb.y1) + 2):
                return (None, '')
        except Exception:
            return (None, '')
        d = self.depth_at_px(py)
        if d is None:
            return (None, '')
        # 边界优先（±tol 像素内即判为拖边界，薄层也能抓住）
        best_edge, best_dy = (None, ''), 1e9
        for i, L in enumerate(self.layers):
            for side in ('top', 'base'):
                try:
                    y = self.ytop_px_at_depth(float(L[side]), ax=ax)
                except (KeyError, TypeError, ValueError):
                    continue
                if y is None:
                    continue
                dy = abs(float(py) - y)
                if dy <= tol and dy < best_dy:
                    best_edge, best_dy = (i, side), dy
        if best_edge[0] is not None:
            return best_edge
        for i, L in enumerate(self.layers):
            try:
                if float(L['top']) <= d <= float(L['base']):
                    return (i, 'body')
            except (KeyError, TypeError, ValueError):
                continue
        return (None, '')

    def _clear_layer_tip(self):
        for a in self._layer_tip:
            try:
                a.remove()
            except Exception:
                pass
        self._layer_tip = []

    def _draw_layer_tip(self, text: str, depth=None):
        """拖动层界时在层界高度处显示"顶界 6461.60 m（层厚 1.68 m）"。"""
        self._clear_layer_tip()
        zi = self.zone_axis_index()
        if zi is None or zi >= len(self.axes):
            return
        ax = self.axes[zi]
        try:
            pos = ax.get_position()
            if depth is not None:
                fy = ax.transData.transform((0.0, float(depth)))[1] / max(
                    float(self.figure.bbox.height), 1e-9)
            else:
                fy = (pos.y0 + pos.y1) / 2.0
            self._layer_tip.append(self.figure.text(
                pos.x0, float(fy), text,
                transform=self.figure.transFigure, ha='left', va='center',
                fontsize=6.6, color='white', zorder=40,
                bbox=dict(facecolor='#c0392b', edgecolor='none', pad=1.8)))
        except Exception:
            pass
        self.draw_idle()

    def _layer_limits(self, idx: int, side: str):
        """某层某边可拖到的范围（不越过相邻层、不越出全井）。"""
        step = 0.125
        df = getattr(self.well_data, 'df', None) if self.well_data is not None else None
        if df is not None:
            step = _layer_step_of(df)
        step = step if np.isfinite(step) and step > 0 else 0.125
        L = self.layers[idx]
        if side == 'top':
            lo = (float(self.layers[idx - 1]['base']) if idx > 0
                  else float(self.full_top))
            hi = float(L['base']) - step
            return (max(lo, float(self.full_top)) + step * 0.5, hi, step)
        hi = (float(self.layers[idx + 1]['top'])
              if idx + 1 < len(self.layers) else float(self.full_bottom))
        lo = float(L['top']) + step
        return (lo, min(hi, float(self.full_bottom)) - step * 0.5, step)

    def select_layer(self, idx: int, redraw: bool = True):
        """选中第 idx 层（-1 = 取消选中）。"""
        try:
            idx = int(idx)
        except (TypeError, ValueError):
            idx = -1
        if idx < 0 or idx >= len(self.layers):
            idx = -1
        if idx == self.layer_sel and not redraw:
            return
        self.layer_sel = idx
        if redraw:
            self.render()

    def set_layers(self, layers, redraw: bool = True):
        """替换层列表（窗口载入层表/重编号后同步用；保留同一个 list 对象）。"""
        self.layers = layers if isinstance(layers, list) else []
        if self.layer_sel >= len(self.layers):
            self.layer_sel = -1
        if redraw:
            self.render()

    def _renumber_layers(self):
        """按顶深重排并重编号（1..N 连续），保持选中项跟着走。"""
        if not self.layers:
            self.layer_sel = -1
            return
        cur = self.layers[self.layer_sel] if 0 <= self.layer_sel < len(self.layers) else None
        self.layers.sort(key=lambda L: (float(L['top']), float(L['base'])))
        for i, L in enumerate(self.layers, start=1):
            L['id'] = i
        if cur is not None and cur in self.layers:
            self.layer_sel = self.layers.index(cur)
        elif self.layer_sel >= len(self.layers):
            self.layer_sel = -1

    def _notify_layers(self, action: str = ''):
        if self.on_layers_changed:
            try:
                self.on_layers_changed(action)
            except Exception:
                pass

    def set_layer_label(self, idx: int, tag: str, redraw: bool = True):
        """改某层结论（右键菜单/数字面板共用同一入口）。"""
        if not (0 <= idx < len(self.layers)):
            return
        self.layers[idx]['label'] = normalize_layer_tag(tag)
        if redraw:
            self.render()
        self._notify_layers('label')

    def set_layer_bounds(self, idx: int, top=None, base=None, redraw: bool = True):
        """数值修改某层顶/底（与拖动同一入口、同一夹紧规则）。"""
        if not (0 <= idx < len(self.layers)):
            return
        L = self.layers[idx]
        if top is not None:
            lo, hi, _ = self._layer_limits(idx, 'top')
            L['top'] = round(min(max(float(top), lo), hi), 4)
        if base is not None:
            lo, hi, _ = self._layer_limits(idx, 'base')
            L['base'] = round(min(max(float(base), lo), hi), 4)
        if redraw:
            self.render()
        self._notify_layers('bounds')

    def delete_layer(self, idx: int, redraw: bool = True):
        """删除某层（其井段回到非储层；层号由窗口统一重编号）。"""
        if not (0 <= idx < len(self.layers)):
            return
        self.layers.pop(idx)
        if self.layer_sel == idx:
            self.layer_sel = -1
        elif self.layer_sel > idx:
            self.layer_sel -= 1
        if redraw:
            self.render()
        self._notify_layers('delete')

    # ------------------------------------------------------------------
    # 交互
    # ------------------------------------------------------------------
    def wheelEvent(self, event):
        """【R110】滚轮 = 上下滚动（Techlog 式），Ctrl+滚轮 = 以指针为中心缩放。

        Qt 后端默认不把滚轮转成"滚动"，用户反馈"滚轮不向下滚动、也没有
        滚动条"。这里直接接管：普通滚轮平移深度窗口，Ctrl 才缩放，
        并且把范围变化经 ``on_range`` 同步给窗口右侧滚动条。
        """
        try:
            dy = event.angleDelta().y()
        except Exception:
            dy = 0
        if not dy or not self.axes:
            super().wheelEvent(event)
            return
        ctrl = bool((event.modifiers() | QApplication.keyboardModifiers())
                    & Qt.ControlModifier)
        shift = bool((event.modifiers() | QApplication.keyboardModifiers())
                     & Qt.ShiftModifier)
        span = self.bottom - self.top
        if ctrl and shift:
            # 横向缩放（道太窄时把整幅拉宽）
            self.set_hzoom(self.hzoom * (1.15 if dy > 0 else 0.87))
            event.accept()
            return
        if shift:
            # 横向左右滚（配合横向滚动条）；整幅状态先自动拉宽一点，
            # 不用先点「拉宽」按钮，任何时候都能左右滚。
            if self.hzoom <= 1.0:
                self.set_hzoom(1.25)
            self.set_hshift(self.hshift - dy / 120.0 * 0.12)
            event.accept()
            return
        if ctrl:
            try:
                y_px = event.position().y()
            except Exception:
                y_px = event.pos().y()
            y = self.depth_at_px(y_px)
            factor = 0.8 if dy > 0 else 1.25
            full = self.full_bottom - self.full_top
            new_span = max(MIN_SPAN, min(span * factor, full))
            if y is None:
                mid = (self.top + self.bottom) / 2.0
                ratio = 0.5
            else:
                mid = y
                ratio = (y - self.top) / max(span, 1e-9)
            ratio = min(max(ratio, 0.0), 1.0)
            self.top = mid - ratio * new_span
            self.bottom = self.top + new_span
            self._clamp()
        else:
            # 【R114】当前已是"整井全显"时滚动条滑块占满、滚轮无位移：
            # 先自动收成 60% 井段（以视窗中心为锚），再按滚轮方向平移，
            # 让用户不必先 Ctrl+滚轮缩小就能上下拉。
            full = self.full_bottom - self.full_top
            if full > MIN_SPAN and span >= full - 1e-6:
                new_span = max(MIN_SPAN, full * 0.6)
                mid = (self.top + self.bottom) / 2.0
                self.top, self.bottom = mid - new_span / 2.0, mid + new_span / 2.0
                self._clamp()
                span = self.bottom - self.top
            self.pan(-dy / 120.0 * span * 0.35)   # 下滚 → 看更深
        self.render()
        event.accept()

    def depth_at_px(self, y_px: float):
        """画布控件像素 y（原点左上）→ 深度值；无坐标轴时返回 None。"""
        if not self.axes:
            return None
        try:
            h = float(self.figure.bbox.height)
            fy = 1.0 - float(y_px) / max(float(self.height()), 1.0)
            inv = self.axes[0].transData.inverted()
            return float(inv.transform((0.0, fy * h))[1])
        except Exception:
            return None

    def fx_at_px(self, x_px: float) -> float:
        """控件像素 x → 图幅横向比例（0=左边界，1=右边界）。"""
        try:
            return float(x_px) / max(float(self.width()), 1.0)
        except Exception:
            return 0.0

    def hstate(self):
        """横向状态：(放大倍数, 偏移, 可偏移上限)，供横向滚动条映射。"""
        span = RIGHT_MARGIN - LEFT_MARGIN
        return (self.hzoom, self.hshift, max(span * (self.hzoom - 1.0), 0.0))

    def set_hzoom(self, z: float):
        """横向放大/缩小（1=整幅铺满；>1 才可左右拖）。"""
        span = RIGHT_MARGIN - LEFT_MARGIN
        try:
            z = float(z)
        except Exception:
            return
        self.hzoom = min(max(z, 1.0), 32.0)
        self.hshift = min(max(self.hshift, 0.0), max(span * (self.hzoom - 1.0), 0.0))
        self.render()
        if self.on_hzoom:
            try:
                self.on_hzoom(self.hzoom)
            except Exception:
                pass

    def set_hshift(self, v: float):
        """横向偏移（0=最左；向右为正=看更靠右的道）。

        只挪 axes + 重画道头，不重算曲线 —— 左右拖动/滚横向时才跟手。
        """
        span = RIGHT_MARGIN - LEFT_MARGIN
        self.hshift = min(max(float(v), 0.0), max(span * (self.hzoom - 1.0), 0.0))
        self._reposition_axes()
        self._draw_header_band()
        self._layout_sig = self._layout_signature()
        self.draw_idle()
        if self.on_range:
            try:
                self.on_range(self.top, self.bottom)   # 同步横向滚动条位置
            except Exception:
                pass

    def pan(self, delta: float):
        """按深度平移窗口（正值=看更深）。"""
        self.top += float(delta)
        self.bottom += float(delta)
        self._clamp()

    # 【R171】纵向缩放：0.25×~32×，1×=整井，>1 放大，<1 按整井处理（无空白余量）
    def vzoom(self) -> float:
        full = float(self.full_bottom) - float(self.full_top)
        span = float(self.bottom) - float(self.top)
        return (full / span) if span > 1e-9 and full > 0 else 1.0

    def set_vzoom(self, z: float):
        z = min(max(float(z), 0.25), 32.0)
        full = float(self.full_bottom) - float(self.full_top)
        if full <= 0:
            return
        span = min(full, max(MIN_SPAN, full / z))
        mid = (self.top + self.bottom) / 2.0
        self.top = mid - span / 2.0
        self.bottom = self.top + span
        self._clamp()
        self.render()

    def view_state(self) -> tuple[float, float, float, float]:
        """(full_top, full_bottom, top, bottom)，供滚动条映射。"""
        return (self.full_top, self.full_bottom, self.top, self.bottom)

    def _depth_frac(self, depth: float) -> float:
        """深度 → 0..1（沿视窗自顶向下）。"""
        span = max(self.bottom - self.top, 1e-9)
        return (float(depth) - self.top) / span

    def _on_scroll(self, event):
        if event.ydata is None or not self.axes:
            return
        anchor = float(event.ydata)
        factor = 0.8 if event.button == 'up' else 1.25
        span = (self.bottom - self.top) * factor
        full = self.full_bottom - self.full_top
        span = max(MIN_SPAN, min(span, full))
        ratio = (anchor - self.top) / max(self.bottom - self.top, 1e-9)
        self.top = anchor - ratio * span
        self.bottom = self.top + span
        self._clamp()
        self.render()

    def contextMenuEvent(self, event):
        """【R117】道右键菜单：在道前/后插入道，或删除该道。

        【R187】右键落在解释层的层体/层界上时，先给"改结论 / 改顶底 / 删除
        此层 / 缩放到该层"，其余位置维持原来的道菜单。
        """
        try:
            gp = event.globalPos() if hasattr(event, 'globalPos') else event.globalPosition().toPoint()
            px = event.pos().x() if hasattr(event, 'pos') else event.position().x()
            py = event.pos().y() if hasattr(event, 'pos') else event.position().y()
            # 【R192】交会合并行：右键给刻度/填充快捷菜单
            _pi, _pc = self.header_pair_at(float(px), float(py))
            if _pi is not None and self.on_pair_row_menu:
                _pt = self.tracks[_pi]
                _pcol = str(getattr(_pt.curves[int(_pc)], 'column', '') or '')
                self.on_pair_row_menu(_pt.id, _pcol, gp)
                event.accept()
                return
            # 【R191】道头填充行：右键给填充快捷菜单（换方式/换色/清除）
            _fi, _fc = self.header_fill_at(float(px), float(py))
            if _fi is not None and self.on_fill_row_menu:
                _t = self.tracks[_fi]
                _col = str(getattr(_t.curves[int(_fc)], 'column', '') or '')
                self.on_fill_row_menu(_t.id, _col, gp)
                event.accept()
                return
            # 【R187】解释层优先
            if self.layers and self.on_layer_menu:
                _li, _lpart = self.layer_at_pixel(float(px), float(py), tol=6.0)
                if _li is not None:
                    self.select_layer(_li, redraw=(self.layer_sel != _li))
                    self.on_layer_menu(int(_li), gp, _lpart)
                    event.accept()
                    return
            fx = float(px) / max(float(self.width()), 1.0)
            hit = -1
            for i, ax in enumerate(self.axes):
                pos = ax.get_position()
                if pos.x0 <= fx <= pos.x1:
                    hit = i
                    break
            if hit < 0 and self.axes:
                # 落在道间缝里：取最近的一道，避免右键落空
                hit = min(range(len(self.axes)),
                          key=lambda i: abs((self.axes[i].get_position().x0
                                             + self.axes[i].get_position().x1) / 2 - fx))
                pos = self.axes[hit].get_position()
                if min(abs(fx - pos.x0), abs(fx - pos.x1)) > 0.012:
                    hit = -1
            if hit < 0:
                return
            t = self.tracks[hit]
            if self.on_track_menu:
                self.on_track_menu(t.id, hit, gp)
                event.accept()
                return
        except Exception:
            pass
        super().contextMenuEvent(event)

    # ------------------------------------------------------------------
    # 【R175】道宽拖拽：拖道边界即改 TrackSpec.width（与「道属性」里的道宽同源）
    # ------------------------------------------------------------------
    def track_edge_at_pixel(self, px: float, py: float, tol: float = 5.0):
        """控件像素坐标 → 是否落在某道的左右边界上，返回 (idx, side)。"""
        if not self.axes:
            return (None, '')
        try:
            h = float(self.height())
        except Exception:
            return (None, '')
        if h <= 1:
            return (None, '')
        fy = 1.0 - float(py) / max(h, 1.0)
        if fy >= 1.0 - self._figure_header_frac():   # 图头区不参与拖宽
            return (None, '')
        if fy <= 0.0:
            return (None, '')
        for i, ax in enumerate(self.axes):
            try:
                bb = ax.bbox
            except Exception:
                continue
            if abs(float(px) - float(bb.x1)) <= tol:
                return (i, 'right')                  # 右边界（含最后一道的外边界）
            if i == 0 and abs(float(px) - float(bb.x0)) <= tol:
                return (0, 'left')
        return (None, '')

    def _resize_unit(self) -> float:
        """1 个道宽单位 = 多少图幅横向比例（供像素位移换算成宽度增量）。"""
        widths = [max(float(t.width), 0.05) for t in self.tracks]
        total = max(sum(widths), 1e-9)
        span = RIGHT_MARGIN - LEFT_MARGIN
        return span * max(self.hzoom, 1e-9) / total

    # ------------------------------------------------------------------
    # 【R176】道内曲线换序：拖道头里的曲线名上下移动即调整 t.curves 顺序
    # ------------------------------------------------------------------
    def header_curve_at(self, px: float, py: float):
        """控件像素坐标 → (道序号, 曲线序号)；未落在曲线名行上返回 (None, None)。"""
        if not self.axes:
            return (None, None)
        try:
            wpx = max(float(self.width()), 1.0)
            hpx = max(float(self.height()), 1.0)
        except Exception:
            return (None, None)
        fy = 1.0 - float(py) / hpx
        hf = self._header_frac()
        dtop = 1.0 - self._figure_header_frac() - hf
        if not (dtop < fy <= dtop + hf):
            return (None, None)
        fx = float(px) / wpx
        for ti, (ax, t) in enumerate(zip(self.axes, self.tracks)):
            pos = ax.get_position()
            if not (pos.x0 - 0.003 <= fx <= pos.x1 + 0.003):
                continue
            rd = self._header_row_at(t, pos, fy)
            if rd is not None and rd['kind'] == 'curve':
                return (ti, int(rd['ci']))
            return (None, None)
        return (None, None)

    def _header_row_at(self, t, pos, fy: float):
        """【R192】图幅纵坐标 fy → 该道道头的第几行（与绘制同一份排布）。"""
        rows = self._header_rows(t, None)
        if not rows:
            return None
        row_base = pos.y1 + HEADER_BASE_GAP
        i = int(round((fy - row_base) / max(HEADER_ROW_STEP, 1e-6)))
        if 0 <= i < len(rows) and abs(fy - (row_base + i * HEADER_ROW_STEP)) <= HEADER_ROW_STEP * 0.55:
            return rows[i]
        return None

    def header_fill_at(self, px: float, py: float):
        """【R191】控件像素坐标 → (道序号, 曲线序号)；落在道头填充行上才算命中。"""
        if not self.axes:
            return (None, None)
        try:
            wpx = max(float(self.width()), 1.0)
            hpx = max(float(self.height()), 1.0)
        except Exception:
            return (None, None)
        fy = 1.0 - float(py) / hpx
        hf = self._header_frac()
        dtop = 1.0 - self._figure_header_frac() - hf
        if not (dtop < fy <= dtop + hf):
            return (None, None)
        fx = float(px) / wpx
        for ti, (ax, t) in enumerate(zip(self.axes, self.tracks)):
            pos = ax.get_position()
            if not (pos.x0 - 0.003 <= fx <= pos.x1 + 0.003):
                continue
            rd = self._header_row_at(t, pos, fy)
            if rd is not None and rd['kind'] == 'fill':
                return (ti, int(rd['ci']))
            return (None, None)
        return (None, None)

    def header_pair_at(self, px: float, py: float):
        """【R192】控件像素坐标 → (道序号, 曲线序号)；落在交会合并行上才算命中。"""
        if not self.axes:
            return (None, None)
        try:
            wpx = max(float(self.width()), 1.0)
            hpx = max(float(self.height()), 1.0)
        except Exception:
            return (None, None)
        fy = 1.0 - float(py) / hpx
        hf = self._header_frac()
        dtop = 1.0 - self._figure_header_frac() - hf
        if not (dtop < fy <= dtop + hf):
            return (None, None)
        fx = float(px) / wpx
        for ti, (ax, t) in enumerate(zip(self.axes, self.tracks)):
            pos = ax.get_position()
            if not (pos.x0 - 0.003 <= fx <= pos.x1 + 0.003):
                continue
            rd = self._header_row_at(t, pos, fy)
            if rd is not None and rd['kind'] == 'pair':
                return (ti, int(rd['ci']))
            return (None, None)
        return (None, None)

    def _clear_curve_ghost(self):
        for a in self._curve_ghost:
            try:
                a.remove()
            except Exception:
                pass
        self._curve_ghost = []

    def _draw_curve_ghost(self, ti: int, src: int, dst: int, label: str):
        """拖动提示：目标行画高亮横线 + 跟随说明文字。"""
        self._clear_curve_ghost()
        try:
            ax = self.axes[ti]
            pos = ax.get_position()
            row_base = pos.y1 + HEADER_BASE_GAP
            y = row_base + max(0, dst) * HEADER_ROW_STEP
            self._curve_ghost.append(self.figure.add_artist(matplotlib.lines.Line2D(
                [pos.x0, pos.x1], [y, y], color='#c0392b', linewidth=2.2,
                transform=self.figure.transFigure, zorder=30, alpha=0.9)))
            txt = f'第 {src + 1} 条 → 第 {dst + 1} 条'
            self._curve_ghost.append(self.figure.text(
                pos.x0 + pos.width / 2, y + HEADER_ROW_STEP * 0.55, txt,
                ha='center', va='bottom', fontsize=6.5, color='white', zorder=31,
                bbox=dict(facecolor='#c0392b', edgecolor='none', pad=1.6)))
        except Exception:
            pass
        self.draw_idle()

    def _curve_drag_target(self, ti: int, py: float) -> int:
        """按鼠标纵向位置算插入到第几行（0 起）。"""
        try:
            ax = self.axes[ti]
            pos = ax.get_position()
            fy = 1.0 - float(py) / max(float(self.height()), 1.0)
            row_base = pos.y1 + HEADER_BASE_GAP
            n = max(1, len(getattr(self.tracks[ti], 'curves', []) or []))
            i = int(round((fy - row_base) / max(HEADER_ROW_STEP, 1e-6)))
            return max(0, min(n - 1, i))
        except Exception:
            return 0

    # ------------------------------------------------------------------
    # 【R177】道内曲线横向占位：拖曲线左右边即分列/并排（x0/x1，占道宽比例）
    # ------------------------------------------------------------------
    def column_edge_at_pixel(self, px: float, py: float, tol: float = 4.0):
        """曲线区按在曲线占位边界上 → (道序号, 曲线序号, 'left'/'right')。"""
        if not self.axes:
            return (None, None, '')
        try:
            wpx = max(float(self.width()), 1.0)
            hpx = max(float(self.height()), 1.0)
        except Exception:
            return (None, None, '')
        fy = 1.0 - float(py) / hpx
        if fy >= 1.0 - self._figure_header_frac():      # 图头区归曲线名拖动
            return (None, None, '')
        fx = float(px) / wpx
        for ti, (ax, t) in enumerate(zip(self.axes, self.tracks)):
            pos = ax.get_position()
            if not (pos.x0 - tol / wpx <= fx <= pos.x1 + tol / wpx):
                continue
            try:
                bb = ax.bbox
                # 【R187】ax.bbox 原点在左下、鼠标 py 原点在左上，需翻转后再比
                fy_px = hpx - float(py)
                if not (float(bb.y0) - 10 <= fy_px <= float(bb.y1) + 10):
                    continue
            except Exception:
                pass
            for ci, c in enumerate(getattr(t, 'curves', []) or []):
                a, b = self._curve_span(c)
                xa = pos.x0 + pos.width * a
                xb = pos.x0 + pos.width * b
                if a > 0.002 and abs(fx - xa) * wpx <= tol:
                    return (ti, ci, 'left')
                if b < 0.998 and abs(fx - xb) * wpx <= tol:
                    return (ti, ci, 'right')
        return (None, None, '')

    def _col_edge_at(self, event):
        _ti, _ci, _side = self.column_edge_at_pixel(float(event.x), float(event.y))
        return _ti is not None and _ci is not None

    def _on_press(self, event):
        # 【R192】左键按在交会合并行上 → 直接改这一对的刻度与填充
        if event.button == 1 and not self.shape_mode and event.ydata is None:
            pi, pc = self.header_pair_at(float(event.x), float(event.y))
            if pi is not None and self.on_pair_row_click:
                t = self.tracks[pi]
                col = str(getattr(t.curves[int(pc)], 'column', '') or '')
                self.on_pair_row_click(t.id, col)
                return
        # 【R191】左键按在道头填充行上 → 直接打开这条填充的设置
        if event.button == 1 and not self.shape_mode and event.ydata is None:
            fi, fc = self.header_fill_at(float(event.x), float(event.y))
            if fi is not None and self.on_fill_row_click:
                t = self.tracks[fi]
                col = str(getattr(t.curves[int(fc)], 'column', '') or '')
                self.on_fill_row_click(t.id, col)
                return
        # 【R176】左键按在道头曲线名上 → 先记录，拖动即换序、不拖则照旧打开道属性
        if event.button == 1 and not self.shape_mode and event.ydata is None:
            ti, ci = self.header_curve_at(float(event.x), float(event.y))
            if ti is not None and ci is not None:
                t = self.tracks[ti]
                self._curve_drag = {'ti': int(ti), 'from': int(ci), 'to': int(ci),
                                    'x0': float(event.x), 'y0': float(event.y),
                                    'x': float(event.x), 'y': float(event.y),
                                    'active': False, 'track_id': t.id}
                self.setCursor(Qt.OpenHandCursor)
                return
        # 点道头带（刻度条所在区域）→ 直接打开该道的曲线/道属性编辑
        if event.button == 1 and event.ydata is None and self.on_header_click:
            try:
                fy = 1.0 - float(event.y) / max(float(self.height()), 1.0)
                fx = float(event.x) / max(float(self.width()), 1.0)
                dtop = 1.0 - self._figure_header_frac() - self._header_frac()
                if dtop < fy <= dtop + self._header_frac():
                    for ax, t in zip(self.axes, self.tracks):
                        pos = ax.get_position()
                        if pos.x0 <= fx <= pos.x1:
                            self.on_header_click(t.id)
                            return
            except Exception:
                pass
        if event.ydata is None:
            return
        # 【R187】左键落在解释层边界上 → 拖厚度；落在层体内 → 选中该层
        if event.button == 1 and not self.shape_mode and self.layers:
            _py_top = self.event_top_px(event)
            _li, _lpart = self.layer_at_pixel(float(event.x), _py_top)
            if _li is not None:
                self.select_layer(_li, redraw=(self.layer_sel != _li))
                if _lpart in ('top', 'base'):
                    self._drag = ('layer', int(_li), _lpart, float(event.ydata))
                    self.setCursor(Qt.SplitVCursor)
                    return
            elif self.zone_axis_index() is not None and self.layer_sel >= 0:
                zi = self.zone_axis_index()
                if zi < len(self.axes):
                    _bb = self.axes[zi].bbox
                    _fy = float(self.height()) - _py_top      # bbox 用显示坐标
                    if (_bb.x0 <= float(event.x) <= _bb.x1
                            and _bb.y0 <= _fy <= _bb.y1):
                        self.select_layer(-1)     # 点空白处取消选中
        # 【R175】左键按在道边界上 → 进入拖宽状态（不动深度窗口）
        if event.button == 1 and not self.shape_mode:
            idx, side = self.track_edge_at_pixel(float(event.x), float(event.y))
            if idx is not None:
                self._drag = ('resize', int(idx), side, float(event.x),
                              [max(float(t.width), 0.05) for t in self.tracks],
                              self._resize_unit(), 0.0)
                self.setCursor(Qt.SplitHCursor)
                return
        # 【R177】左键按在曲线占位边界上 → 拖分列（优先于深度平移）
        if event.button == 1 and not self.shape_mode and event.ydata is not None:
            _ti, _ci, _side = self.column_edge_at_pixel(float(event.x), float(event.y))
            if _ti is not None and _ci is not None:
                t = self.tracks[_ti]
                self._drag = ('col', int(_ti), int(_ci), _side, float(event.x),
                              [(float(c.x0), float(c.x1)) for c in t.curves])
                self.setCursor(Qt.SplitHCursor)
                return
        # 【R110】标注模式：左键画矩形/直线/多边形（双击闭合多边形）
        if self.shape_mode and event.button == 1:
            if event.dblclick and self.shape_mode == 'poly' and self._shape_pts:
                self._finish_poly()
                return
            pt = self._shape_point(event)
            if self.shape_mode == 'poly':
                self._shape_pts.append(pt)
            else:
                self._shape_start = pt
            return
        if event.button == 1:
            self._drag = ('pan', float(event.ydata), self.top, self.bottom,
                          float(event.x), self.hshift)
        elif event.button == 3:
            self._drag = ('zoom', float(event.ydata), None, None)
        elif event.button == 2:
            self.reset_view()

    def _on_motion(self, event):
        # 【R187】拖动解释层边界：按采样步长吸附、受相邻层与全井范围夹紧
        if self._drag and self._drag[0] == 'layer':
            _, idx, side, y0 = self._drag
            if not (0 <= idx < len(self.layers)):
                return
            if event.ydata is None:
                return
            lo, hi, step = self._layer_limits(idx, side)
            d = float(event.ydata)
            base0 = float(self.full_top)
            d = base0 + round((d - base0) / step) * step
            d = min(max(d, lo), hi)
            self.layers[idx][side] = round(float(d), 4)
            L = self.layers[idx]
            txt = '%s %.2f m　层厚 %.2f m' % (
                '顶界' if side == 'top' else '底界', float(d),
                float(L['base']) - float(L['top']))
            self.render()
            self._draw_layer_tip(txt, depth=float(d))
            return
        # 【R177】曲线占位边界拖动：按像素位移改 x0/x1，相邻共用边界一起走
        if self._drag and self._drag[0] == 'col':
            _, ti, ci, side, x0px, spans = self._drag
            t = self.tracks[ti]
            pos = self.axes[ti].get_position()
            if pos.width <= 1e-6:
                return
            dv = (float(event.x) - x0px) / max(float(self.width()), 1.0) / pos.width
            a0, b0 = spans[ci]
            MINW = 0.06
            if side == 'right':
                nb = spans[ci + 1][0] if ci + 1 < len(spans) else None
                newb = b0 + dv
                if nb is not None and abs(nb - b0) < 0.004:   # 与右侧曲线共用边界
                    nb_end = spans[ci + 1][1]
                    newb = max(min(newb, nb_end - MINW, 0.998), a0 + MINW)
                    t.curves[ci].x1 = round(newb, 4)
                    t.curves[ci + 1].x0 = round(newb, 4)
                else:
                    newb = max(min(newb, 1.0), a0 + MINW)
                    t.curves[ci].x1 = round(newb, 4)
            else:
                na = spans[ci - 1][1] if ci - 1 >= 0 else None
                newa = a0 + dv
                if na is not None and abs(na - a0) < 0.004:   # 与左侧曲线共用边界
                    na_start = spans[ci - 1][0]
                    newa = max(min(newa, b0 - MINW), na_start + MINW, 0.002)
                    t.curves[ci].x0 = round(newa, 4)
                    t.curves[ci - 1].x1 = round(newa, 4)
                else:
                    newa = max(min(newa, b0 - MINW), 0.0)
                    t.curves[ci].x0 = round(newa, 4)
            self.render()
            if self.on_curve_spans_changed:
                try:
                    self.on_curve_spans_changed(t.id)
                except Exception:
                    pass
            return
        # 【R176】道头曲线名拖动：超过 4 px 才算拖，实时提示目标行
        if self._curve_drag:
            d = self._curve_drag
            dx = float(event.x) - d['x0']
            dy = float(event.y) - d['y0']
            if not d['active'] and (dx * dx + dy * dy) ** 0.5 > 4.0:
                d['active'] = True
                self.setCursor(Qt.ClosedHandCursor)
            if d['active']:
                d['x'], d['y'] = float(event.x), float(event.y)
                dst = self._curve_drag_target(d['ti'], float(event.y))
                d['to'] = dst
                label = ''
                try:
                    label = str(self.tracks[d['ti']].curves[d['from']].column)
                except Exception:
                    pass
                self._draw_curve_ghost(d['ti'], d['from'], dst, label)
            return
        # 【R175】拖宽中：按像素位移换算道宽增量，实时重排并保留数字宽度
        if self._drag and self._drag[0] == 'resize':
            _, idx, side, x0, w0, unit, last = self._drag
            MINW = 0.15
            dfrac = (float(event.x) - x0) / max(float(self.width()), 1.0)
            dw = dfrac / max(unit, 1e-9)
            if side == 'left':                       # 首道左边界：向右拖=变窄
                dw, idx = -dw, 0
            ws = list(w0)
            if idx + 1 < len(ws):                    # 内部边界：与后一道对调宽度
                dw = max(min(dw, ws[idx + 1] - MINW), MINW - ws[idx])
                ws[idx] += dw
                ws[idx + 1] -= dw
                idx_next = idx + 1
            else:                                    # 最后一道外边界：只改本道
                dw = max(dw, MINW - ws[idx])
                ws[idx] += dw
                idx_next = None
            if abs(dw - last) < 0.008:
                return
            self._drag = ('resize', idx, side, x0, w0, unit, dw)
            for t, w in zip(self.tracks, ws):
                t.width = round(float(w), 3)
            self.render()
            if self.on_tracks_resized:
                try:
                    self.on_tracks_resized([t.id for t in self.tracks
                                            if t.id in (
                                                self.tracks[idx].id,
                                                self.tracks[idx_next].id
                                                if idx_next is not None else '')])
                except Exception:
                    pass
            return
        # 悬停在道边界 → 左右箭头光标，提示可拖宽
        if not self._drag and not self.shape_mode and event.ydata is not None:
            # 【R187】悬停在解释层边界 → 上下箭头（可拖厚度），优先于道宽拖动
            try:
                _py_top = self.event_top_px(event)
                _li, _lpart = (self.layer_at_pixel(float(event.x), _py_top)
                               if self.layers else (None, ''))
            except Exception:
                _li, _lpart = (None, '')
            if _li is not None and _lpart in ('top', 'base'):
                if self._layer_hover[0] != _li or self._layer_hover[1] != _lpart:
                    self.setCursor(Qt.SplitVCursor)
                    self._layer_hover = (_li, _lpart)
                return
            if self._layer_hover[0] is not None:
                self._layer_hover = (None, '')
                self.unsetCursor()
            try:
                e_idx, _e_side = self.track_edge_at_pixel(float(event.x), float(event.y))
                if e_idx is not None and self._resize_hover[0] != e_idx:
                    self.setCursor(Qt.SplitHCursor)
                    self._resize_hover = (e_idx, _e_side)
                elif e_idx is None and self._resize_hover[0] is not None:
                    self.unsetCursor()
                    self._resize_hover = (None, '')
            except Exception:
                pass
        # 悬停在道头带 → 手型光标，提示"点这里可改刻度"
        if event.ydata is None and not self.shape_mode and not self._drag:
            try:
                fy = 1.0 - float(event.y) / max(float(self.height()), 1.0)
                dtop = 1.0 - self._figure_header_frac() - self._header_frac()
                if dtop < fy <= dtop + self._header_frac():
                    self.setCursor(Qt.PointingHandCursor)
                    self._hover_header = True
                elif getattr(self, '_hover_header', False):
                    self.unsetCursor()
                    self._hover_header = False
            except Exception:
                pass
        if event.ydata is None:
            return
        y = float(event.ydata)
        if self._drag and self._drag[0] == 'pan':
            _, y0, t0, b0, x0, h0 = self._drag
            dy = y0 - y
            self.top, self.bottom = t0 + dy, b0 + dy
            self._clamp()
            dx = float(event.x) - float(x0)
            # 左右拖：内容跟手（向右拖=看更左边的道）。
            # 整幅状态（hzoom=1）没有可平移余量，检测到明显横向拖动时
            # 自动拉到 1.25 倍继续跟手，不必先点「拉宽」。
            if self.hzoom <= 1.0 and abs(dx) > 8 and abs(dx) > abs(dy) * 0.5:
                self.hzoom = 1.25
            if self.hzoom > 1.0:
                span = RIGHT_MARGIN - LEFT_MARGIN
                self.hshift = min(max(h0 - dx / max(float(self.width()), 1.0) * span, 0.0),
                                  max(span * (self.hzoom - 1.0), 0.0))
            self.render()
            return
        self._update_cursor(y)

    def _on_release(self, event):
        # 【R187】层边界拖动结束：重编号 + 通知窗口（窗口据此落盘 CSV/JSON/LAS）
        if self._drag and self._drag[0] == 'layer':
            self._drag = None
            self._layer_hover = (None, '')
            self._clear_layer_tip()
            self.unsetCursor()
            self._renumber_layers()
            self.render()
            self._notify_layers('bounds')
            return
        # 【R177】曲线占位拖动结束：恢复光标、落盘
        if self._drag and self._drag[0] == 'col':
            self._drag = None
            self.unsetCursor()
            self.render()
            if self.on_curve_spans_changed:
                try:
                    self.on_curve_spans_changed('')
                except Exception:
                    pass
            return
        # 【R176】道头曲线名：拖动则换序（写入曲线数组），未拖动则打开道属性
        if self._curve_drag:
            d = self._curve_drag
            self._curve_drag = None
            self._clear_curve_ghost()
            self.unsetCursor()
            t = self.tracks[d['ti']] if d['ti'] < len(self.tracks) else None
            if d['active'] and t is not None and d['to'] != d['from']:
                try:
                    cs = list(t.curves)
                    cur = cs.pop(d['from'])
                    cs.insert(max(0, min(len(cs), d['to'])), cur)
                    t.curves = cs
                    self.render()
                    if self.on_curves_reordered:
                        try:
                            self.on_curves_reordered(t.id)
                        except Exception:
                            pass
                    return
                except Exception:
                    pass
            if t is not None and self.on_header_click and not d['active']:
                try:
                    self.on_header_click(t.id)
                except Exception:
                    pass
            return
        # 【R175】拖宽结束：恢复光标、落盘提示
        if self._drag and self._drag[0] == 'resize':
            self._drag = None
            self._resize_hover = (None, '')
            self.unsetCursor()
            self.render()
            if self.on_tracks_resized:
                try:
                    self.on_tracks_resized([])
                except Exception:
                    pass
            return
        # 标注：拖出矩形/直线
        if self.shape_mode in ('rect', 'line') and self._shape_start \
                and event.button == 1 and event.ydata is not None:
            p0 = self._shape_start
            p1 = self._shape_point(event)
            self._shape_start = None
            if abs(p1[0] - p0[0]) > MIN_SPAN / 5 and abs(p1[1] - p0[1]) > 0.005:
                if self.shape_mode == 'rect':
                    self.add_shape({'kind': 'rect',
                                    'd1': min(p0[0], p1[0]), 'd2': max(p0[0], p1[0]),
                                    'x0': min(p0[1], p1[1]), 'x1': max(p0[1], p1[1])})
                else:
                    self.add_shape({'kind': 'line',
                                    'd1': p0[0], 'x0': p0[1],
                                    'd2': p1[0], 'x1': p1[1]})
            return
        if self._drag and self._drag[0] == 'zoom' and event.ydata is not None:
            y0 = self._drag[1]
            y1 = float(event.ydata)
            if abs(y1 - y0) > MIN_SPAN / 4:
                self.top, self.bottom = min(y0, y1), max(y0, y1)
                self._clamp()
                self.render()
        self._drag = None

    # ------------------------------------------------------------------
    # 【R110】标注形状：矩形 / 直线 / 多边形
    # ------------------------------------------------------------------
    def set_shape_mode(self, mode: str):
        """切换标注模式（''=浏览；rect / line / poly）。"""
        self.shape_mode = mode if mode in ('rect', 'line', 'poly') else ''
        self._shape_start = None
        self._shape_pts = []
        if self.shape_mode:
            self.setCursor(Qt.CrossCursor)
        else:
            self.setCursor(Qt.ArrowCursor)

    def _shape_point(self, event) -> tuple[float, float]:
        try:
            fx = float(event.x) / max(float(self.figure.bbox.width), 1.0)
        except Exception:
            fx = 0.5
        return (float(event.ydata), min(max(fx, 0.0), 1.0))

    def _finish_poly(self):
        pts = list(self._shape_pts)
        self._shape_pts = []
        if len(pts) >= 3:
            self.add_shape({'kind': 'poly', 'pts': [[d, x] for d, x in pts]})

    def add_shape(self, shape: dict, redraw: bool = True):
        self.shapes.append(dict(shape))
        if redraw:
            self.render()
        if self.on_shapes_changed:
            try:
                self.on_shapes_changed()
            except Exception:
                pass

    def undo_shape(self):
        if self.shapes:
            self.shapes.pop()
            self.render()
            if self.on_shapes_changed:
                try:
                    self.on_shapes_changed()
                except Exception:
                    pass

    def clear_shapes(self):
        if self.shapes:
            self.shapes = []
            self.render()
            if self.on_shapes_changed:
                try:
                    self.on_shapes_changed()
                except Exception:
                    pass

    def _draw_shapes(self):
        """把标注形状画到每一道（横向比例按各道局部换算、按道裁剪）。"""
        if not self.shapes or not self.axes:
            return
        span = max(self.bottom - self.top, 1e-9)
        for ax in self.axes:
            try:
                pos = ax.get_position()
            except Exception:
                continue
            for sh in self.shapes:
                kind = sh.get('kind')
                try:
                    if kind == 'rect':
                        d1, d2 = float(sh['d1']), float(sh['d2'])
                        x0, x1 = float(sh['x0']), float(sh['x1'])
                        if d2 < self.top or d1 > self.bottom:
                            continue
                        lx0 = (x0 - pos.x0) / max(pos.width, 1e-9)
                        lx1 = (x1 - pos.x0) / max(pos.width, 1e-9)
                        lx0, lx1 = max(lx0, 0.0), min(lx1, 1.0)
                        if lx1 <= lx0:
                            continue
                        ax.add_patch(matplotlib.patches.Rectangle(
                            (lx0, d1), lx1 - lx0, d2 - d1,
                            transform=ax.get_yaxis_transform(),
                            facecolor='#d62728', edgecolor='#b22222',
                            alpha=0.18, lw=1.0, zorder=30))
                    elif kind == 'line':
                        d1, d2 = float(sh['d1']), float(sh['d2'])
                        x0, x1 = float(sh['x0']), float(sh['x1'])
                        if max(d1, d2) < self.top or min(d1, d2) > self.bottom:
                            continue
                        ax.plot([(x0 - pos.x0) / max(pos.width, 1e-9),
                                 (x1 - pos.x0) / max(pos.width, 1e-9)], [d1, d2],
                                transform=ax.get_yaxis_transform(),
                                color='#1f77b4', lw=1.4, zorder=31,
                                solid_capstyle='round')
                    elif kind == 'poly':
                        pts = sh.get('pts') or []
                        if len(pts) < 3:
                            continue
                        ds = [float(p[0]) for p in pts]
                        if max(ds) < self.top or min(ds) > self.bottom:
                            continue
                        xs = [(float(p[1]) - pos.x0) / max(pos.width, 1e-9) for p in pts]
                        ax.add_patch(matplotlib.patches.Polygon(
                            list(zip(xs, ds)), closed=True,
                            transform=ax.get_yaxis_transform(),
                            facecolor='#2ca02c', edgecolor='#1a7f1a',
                            alpha=0.20, lw=1.0, zorder=30))
                except Exception:
                    continue
        # 未闭合的多边形草稿：画出已点点位
        if self.shape_mode == 'poly' and self._shape_pts and self.axes:
            ax = self.axes[0]
            pos = ax.get_position()
            try:
                ax.plot([(x - pos.x0) / max(pos.width, 1e-9) for _, x in self._shape_pts],
                        [d for d, _ in self._shape_pts],
                        transform=ax.get_yaxis_transform(),
                        color='#2ca02c', lw=1.2, marker='o', ms=3, zorder=32)
            except Exception:
                pass

    def keyPressEvent(self, event):
        """键盘：Esc 取消标注/删除最后一个形状，PageUp/Down 翻页，Home 复位。"""
        key = event.key()
        if key == Qt.Key_Escape:
            if self._shape_pts or self._shape_start:
                self._shape_pts = []
                self._shape_start = None
                self.render()
                return
            if self.shape_mode:
                self.set_shape_mode('')
                return
        if key in (Qt.Key_PageDown, Qt.Key_PageUp):
            frac = 0.15 if key == Qt.Key_PageDown else -0.15
            self.pan(frac * (self.bottom - self.top))
            self.render()
            return
        if key == Qt.Key_Home:
            self.reset_view()
            return
        if key == Qt.Key_Delete and self.shape_mode == '':
            self.undo_shape()
            return
        super().keyPressEvent(event)

    def _clamp(self):
        """把当前深度窗口夹到全井范围内（整段平移，不改变视窗跨度）。

        【R133】旧实现先夹 top 再把 bottom 推回 full_bottom、最后又改 top，
        当用户输入的上下界都略超全井时会把整段窗口平移出界（表现为"改完
        又跳回去"）。改为先定跨度、再夹窗口起点：跨度≥全井即整井全显。
        """
        ft, fb = float(self.full_top), float(self.full_bottom)
        if not (math.isfinite(ft) and math.isfinite(fb)) or fb <= ft:
            return
        full = fb - ft
        span = float(self.bottom) - float(self.top)
        if not math.isfinite(span):
            span = full
        span = min(max(span, MIN_SPAN), full)
        top = float(self.top)
        if not math.isfinite(top):
            top = ft
        if span >= full - 1e-9:
            self.top, self.bottom = ft, fb
            return
        top = min(max(top, ft), fb - span)
        self.top, self.bottom = top, top + span

    def reset_view(self):
        """复位到全井。"""
        self.top, self.bottom = self.full_top, self.full_bottom
        self.render()

    def set_depth_range(self, top: float, bottom: float):
        """设置深度窗口（外部控件用）；上下界超出全井时夹到全井。"""
        if bottom < top:
            top, bottom = bottom, top
        self.top, self.bottom = float(top), float(bottom)
        self._clamp()
        self.render()

    def _clear_cursor(self):
        for ln in self._cursor_lines:
            try:
                ln.remove()
            except Exception:
                pass
        self._cursor_lines = []
        self._cursor_depth = None
        self.draw_idle()

    def _update_cursor(self, y: float):
        for ln in self._cursor_lines:
            try:
                ln.remove()
            except Exception:
                pass
        self._cursor_lines = []
        for ax in self.axes:
            try:
                self._cursor_lines.append(
                    ax.axhline(y, color=CURSOR_COLOR, lw=0.9, ls='--', zorder=20))
            except Exception:
                pass
        self._cursor_depth = y
        self.draw_idle()
        if self.on_cursor:
            try:
                self.on_cursor(y, self._read_values(y))
            except Exception:
                pass

    def _read_values(self, y: float) -> dict:
        """游标处最近邻行的全部曲线值 + 二维道峰值/均值的 bin 位置。"""
        if self.well_data is None or not getattr(self.well_data, 'has_data', False):
            return {}
        wd = self.well_data
        d = wd.depth
        if d is None or len(d) == 0:
            return {}
        i = int(np.nanargmin(np.abs(d - y)))
        out: dict[str, float] = {'深度': float(d[i])}
        df = getattr(wd, 'df', None)
        if df is not None and i < len(df):
            for k, v in df.iloc[i].items():
                try:
                    fv = float(v)
                except (TypeError, ValueError):
                    continue
                if fv != fv:       # NaN
                    continue
                out[str(k)] = fv
        # 【R82】二维道：给出当前深度行的峰值 bin/采样位置与强度
        for t in self.tracks:
            if t.kind not in ('nmr', 'waveform', 'image') or not t.array_key:
                continue
            arr = (getattr(wd, 'arrays', {}) or {}).get(t.array_key)
            if arr is None or not getattr(arr, 'valid', False):
                continue
            ad = np.asarray(arr.depth, dtype=float)
            j = int(np.nanargmin(np.abs(ad - y)))
            if j >= np.asarray(arr.data).shape[0]:
                continue
            row = np.asarray(arr.data, dtype=float)[j]
            finite = np.where(np.isfinite(row), row, -np.inf)
            if not np.isfinite(finite).max():
                continue
            peak = int(np.nanargmax(finite))
            axis = np.asarray(arr.axis, dtype=float)
            out[f'{t.array_key}·峰值bin'] = float(axis[peak])
            out[f'{t.array_key}·峰值'] = float(row[peak])
        return out

    # ------------------------------------------------------------------
    # 导出
    # ------------------------------------------------------------------
    def track_at_pixel(self, px: float, py: float) -> str:
        """控件像素坐标 → 落在哪一道（拖放落点判定）。

        px,py 为画布控件内坐标（原点左上）。落空返回空串。
        【R122】按 **x 最近**判定，纵向覆盖“曲线区 + 该道道头带”：
        窄道（岩性道）里落点稍微偏一点也不会掉到邻近电阻率道；两道的
        接缝处取最近中心线，不再返回空串让上层回退到“第一条曲线道”。
        """
        if not self.axes:
            return ''
        try:
            w = float(self.width())
            h = float(self.height())
        except Exception:
            return ''
        if w <= 1 or h <= 1:
            return ''
        fx = px / w
        fy = 1.0 - py / h          # 控件 y 向下、图形 y 向上
        band_top = 1.0 - self._figure_header_frac()
        best_i, best_dx = -1, 1e9
        for i, ax in enumerate(self.axes):
            pos = ax.get_position()
            if fy < pos.y0 or fy > band_top:
                continue
            dx = abs(fx - (pos.x0 + pos.x1) / 2.0)
            if dx < best_dx:
                best_i, best_dx = i, dx
        if best_i < 0:
            return ''
        pos = self.axes[best_i].get_position()
        if best_dx > max((pos.x1 - pos.x0) * 0.72, 0.014):
            return ''
        return self.tracks[best_i].id

    def set_selected_track(self, track_id: str):
        """【R122】高亮当前选中道：拖入曲线/加入当前道都以它为准。"""
        self.selected_track_id = str(track_id or '')
        self.render()

    def set_drop_hover(self, track_id: str):
        """【R122】拖拽经过时高亮将接收曲线的道。"""
        tid = str(track_id or '')
        if getattr(self, '_drop_hover_id', '') == tid:
            return
        self._drop_hover_id = tid
        try:
            if getattr(self, '_drop_hover_artist', None) is not None:
                self._drop_hover_artist.remove()
                self._drop_hover_artist = None
            if tid:
                t = next((x for x in self.tracks if x.id == tid), None)
                if t is not None:
                    idx = self.tracks.index(t)
                    pos = self.axes[idx].get_position()
                    from matplotlib.patches import Rectangle
                    self._drop_hover_artist = Rectangle(
                        (pos.x0, pos.y0), pos.x1 - pos.x0,
                        (self._data_top() + self._header_frac() - pos.y0),
                        transform=self.figure.transFigure, fill=True,
                        facecolor='#1f77b4', alpha=0.10, edgecolor='#1f77b4',
                        linewidth=1.6, zorder=30)
                    self.figure.add_artist(self._drop_hover_artist)
            self.draw_idle()
        except Exception:
            pass

    def clear_drop_hover(self):
        self.set_drop_hover('')

    def _draw_track_selection(self):
        """【R134】选中态只在左侧道树高亮，不在图上叠蓝色外框。

        旧版选中框与道外框同位置、颜色不同，导出后第一道永远是蓝框，和其
        它道框线不一致（用户反馈"左边第一道是蓝色外框"）。这里清掉历史
        选中框并保持不画；当前目标道仍由 selected_track_id 负责拖放命中。
        """
        if getattr(self, '_selection_artist', None) is not None:
            try:
                self._selection_artist.remove()
            except Exception:
                pass
            self._selection_artist = None

    def export(self, path: str, dpi: int = 150) -> bool:
        """导出当前画布为 PNG / PDF（按扩展名）。"""
        if not path:
            return False
        try:
            self.figure.savefig(path, dpi=dpi, facecolor='white')
            return True
        except Exception:
            return False


# ============================================================================
# 【R81 合并自 logsys/logview/window.py】
# ============================================================================

"""交互式测井图窗口（logvis）。

【R80 交互绘图】
三栏布局：
    左：曲线目录（按族分组）—— **拖拽源**，曲线拖进绘图区即自动出图；
    中：交互画布（多道共享深度轴）；
    右：道与曲线 / 图头编辑 / 深度读值 三个页签。

交互清单：
    - 曲线拖入绘图区 → 落到哪道就画进哪道；双击曲线 → 加到当前选中道；
    - 道与曲线页签里可删曲线、删道、调整道序；
    - 图头页签改字段 → 立即写回 `<井名>info.json` → 画布图头条实时刷新，
      并且**后续的快速图 / 综合图出图也同步生效**（同一份井信息源）；
    - 版式可一键切到「快速图版式」或「综合图版式」，与静态出图同源解析。

拖放实现说明（R83 PyQt5）：使用 Qt 原生 DnD —— 目录树项携带
``application/x-logvis-curve`` mime（列名为载荷），画布的
dragEnterEvent/dropEvent 接收后按 Qt 像素坐标反查目标道并加入该道。
"""



LAYOUT_FILE_SUFFIX = 'logvis.json'

# 【R91】交互绘图**模板库**：可复用的道布局模板（templates/logvis/<名>.json）。
# 与井级保存布局（<井>logvis.json，跟随单井）不同——模板是跨井共享的版式，
# 换一口井打开同一模板，曲线名相同即自动成图。随仓库四同步。
LOGVIS_TEMPLATE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   'templates', 'logvis')

_CURVE_MIME = 'application/x-logvis-curve'


def logvis_template_path(name: str) -> str:
    """模板名 → 文件路径（过滤文件名非法字符；空名返回空串）。"""
    safe = ''.join(c for c in (name or '').strip() if c not in '\\/:*?"<>|').strip()
    return os.path.join(LOGVIS_TEMPLATE_DIR, f'{safe}.json') if safe else ''


def list_logvis_templates() -> list[str]:
    """列出模板库里的全部模板名（按名称排序；目录不存在返回空）。"""
    try:
        return sorted(f[:-5] for f in os.listdir(LOGVIS_TEMPLATE_DIR)
                      if f.endswith('.json'))
    except OSError:
        return []


def _load_template(kind: str):
    """读图版模板（合并后同文件，直接调用）。"""
    try:
        return load_plot_template(kind)
    except Exception:
        return None


class _CutoffDialog(QDialog):
    """【R195】截止线设置（对齐 TechLog cutoff）。

    一行一条：数值 / 颜色 / 填充侧 / 线型 / 说明。填充侧提供
    「不填充、填右侧（超上限）、填左侧（低于下限）、填曲线与线之间」——
    解释图里最常用的是把 VSH>0.5、Sw>0.6 的那一侧涂掉。
    """

    COLS = ('数值', '颜色', '填充', '线型', '说明')

    def __init__(self, parent=None, cutoffs=None, column: str = '', scale: str = 'lin'):
        super().__init__(parent)
        self.setWindowTitle(f'截止线：{column or "曲线"}')
        self.resize(560, 300)
        self._cuts = normalize_cutoffs(cutoffs or [])
        lay = QVBoxLayout(self)
        tip = QLabel('截止值按本条曲线自己的刻度换算（对数/反向刻度同样适用）；'
                     '超范围的值不画。')
        tip.setStyleSheet('color:#666;')
        tip.setWordWrap(True)
        lay.addWidget(tip)
        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(list(self.COLS))
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.itemChanged.connect(self._on_item_changed)
        lay.addWidget(self.table, 1)
        row = QHBoxLayout()
        for text, slot in (('添加一行', self._add_row),
                           ('删除所选', self._del_row),
                           ('清空', self._clear)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self._rebuild()

    # -- 表格 ↔ 数据 -----------------------------------------------------
    def _rebuild(self):
        tb = self.table
        tb.blockSignals(True)
        tb.setRowCount(0)
        for i, c in enumerate(self._cuts):
            tb.insertRow(i)
            tb.setItem(i, 0, QTableWidgetItem(f'{c["value"]:g}'))
            btn = QPushButton(c['color'])
            btn.setStyleSheet('background:%s; color:%s; font-weight:bold;' % (
                c['color'], '#ffffff' if _dark_color(c['color']) else '#000000'))
            btn.clicked.connect(lambda _c=False, r=i: self._pick_color(r))
            tb.setCellWidget(i, 1, btn)
            cb = QComboBox()
            for text, val in ((CUTOFF_FILL_CN['none'], 'none'),
                              (CUTOFF_FILL_CN['right'], 'right'),
                              (CUTOFF_FILL_CN['left'], 'left'),
                              (CUTOFF_FILL_CN['between'], 'between')):
                cb.addItem(text, val)
            cb.setCurrentIndex(max(cb.findData(c['fill']), 0))
            cb.currentIndexChanged.connect(
                lambda _i=0, r=i, w=cb: self._on_fill(r, w))
            tb.setCellWidget(i, 2, cb)
            cs = QComboBox()
            for text, val in (('虚线', '--'), ('实线', '-'), ('点划线', '-.'),
                              ('点线', ':')):
                cs.addItem(text, val)
            cs.setCurrentIndex(max(cs.findData(c['style']), 0))
            cs.currentIndexChanged.connect(
                lambda _i=0, r=i, w=cs: self._on_style(r, w))
            tb.setCellWidget(i, 3, cs)
            tb.setItem(i, 4, QTableWidgetItem(c.get('label', '')))
        tb.resizeColumnsToContents()
        tb.blockSignals(False)

    def _row_of(self, w):
        for r in range(self.table.rowCount()):
            if self.table.cellWidget(r, 2) is w or self.table.cellWidget(r, 3) is w:
                return r
        return -1

    def _on_fill(self, row, combo):
        if 0 <= row < len(self._cuts):
            self._cuts[row]['fill'] = combo.currentData() or 'none'

    def _on_style(self, row, combo):
        if 0 <= row < len(self._cuts):
            self._cuts[row]['style'] = combo.currentData() or '--'

    def _on_item_changed(self, item):
        r, col = item.row(), item.column()
        if not (0 <= r < len(self._cuts)):
            return
        if col == 0:
            e = cutoff_entry(item.text().strip(), self._cuts[r].get('color'),
                             self._cuts[r].get('fill'), self._cuts[r].get('style'),
                             self._cuts[r].get('alpha'), self._cuts[r].get('label'))
            if e is None:
                item.setText(f'{self._cuts[r]["value"]:g}')
            else:
                self._cuts[r]['value'] = e['value']
        elif col == 4:
            self._cuts[r]['label'] = item.text().strip()

    def _pick_color(self, row):
        if not (0 <= row < len(self._cuts)):
            return
        col = QColorDialog.getColor(QColor(self._cuts[row]['color']), self, '截止线颜色')
        if col.isValid():
            self._cuts[row]['color'] = col.name()
            self._rebuild()

    def _add_row(self):
        # 新行默认值必须避开已有值：归一化按值去重，直接沿用末值会"加了却消失"
        if self._cuts:
            vals = {round(c['value'], 9) for c in self._cuts}
            lo = min(c['value'] for c in self._cuts)
            hi = max(c['value'] for c in self._cuts)
            step = abs(hi - lo) / max(len(self._cuts), 1) or (abs(hi) * 0.1 or 1.0)
            v = hi + step
            for _ in range(100):
                if round(v, 9) not in vals:
                    break
                v += step
        else:
            v = 0.0
        e = cutoff_entry(v, '#d62728', 'none', '--')
        if e is not None:
            self._cuts.append(e)
            self._rebuild()

    def _del_row(self):
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        if not rows and self._cuts:
            rows = [len(self._cuts) - 1]
        for r in rows:
            if 0 <= r < len(self._cuts):
                self._cuts.pop(r)
        self._rebuild()

    def _clear(self):
        self._cuts = []
        self._rebuild()

    def cutoffs(self) -> list:
        return normalize_cutoffs(self._cuts)


class _CurveEditDialog(QDialog):
    """【R110】曲线属性：显示名 / 颜色 / 线型 / 刻度类型 / 左右刻度 / 填充。

    Techlog logview 里双击道头曲线即可改刻度；这里把同样的能力做成对话框，
    改完立即重绘并写回布局（保存模板时同样带着这些属性走）。
    """

    def __init__(self, parent=None, spec: CurveSpec | None = None):
        super().__init__(parent)
        spec = spec or CurveSpec(column='')
        self.setWindowTitle(f'曲线属性：{spec.label or spec.column}')
        self.resize(400, 430)
        form = QFormLayout(self)
        form.addRow('列名', QLabel(spec.column))
        self.ed_name = QLineEdit(spec.label or spec.column)
        form.addRow('道头显示名', self.ed_name)
        self._color = spec.color or curve_color(spec)
        self.btn_color = QPushButton(self._color)
        self.btn_color.setStyleSheet(
            'background:%s; color:%s; font-weight:bold;' %
            (self._color, '#ffffff' if _dark_color(self._color) else '#000000'))
        self.btn_color.clicked.connect(self._pick_color)
        form.addRow('颜色', self.btn_color)
        self.cmb_ls = QComboBox()
        for text, val in (('实线', '-'), ('虚线', '--'), ('点划线', '-.'), ('点线', ':')):
            self.cmb_ls.addItem(text, val)
        idx = max(self.cmb_ls.findData(spec.linestyle or '-'), 0)
        self.cmb_ls.setCurrentIndex(idx)
        form.addRow('线型', self.cmb_ls)
        self.cmb_scale = QComboBox()
        for text, val in (('线性', 'lin'), ('对数', 'log'), ('定性色块', 'qualitative')):
            self.cmb_scale.addItem(text, val)
        self.cmb_scale.setCurrentIndex(max(self.cmb_scale.findData(spec.scale or 'lin'), 0))
        form.addRow('刻度', self.cmb_scale)
        self.ed_xmin = QLineEdit('' if spec.xmin is None else f'{spec.xmin:g}')
        self.ed_xmax = QLineEdit('' if spec.xmax is None else f'{spec.xmax:g}')
        self.ed_xmin.setPlaceholderText('留空 = 自动（2–98 百分位）')
        self.ed_xmax.setPlaceholderText('留空 = 自动')
        form.addRow('左刻度', self.ed_xmin)
        form.addRow('右刻度', self.ed_xmax)
        self.ed_fill = QLineEdit('' if spec.fill_to is None else f'{spec.fill_to:g}')
        self.ed_fill.setPlaceholderText('留空 = 不填充；填数值 = 填到该值（两曲线之间填充用 道 → 曲线填充…）')
        form.addRow('填充到', self.ed_fill)
        # 【R177】道内横向占位（%）：多曲线分列时各自占一段，可手输与拖动互改
        self.ed_x0 = QLineEdit(f'{float(getattr(spec, "x0", 0.0) or 0.0) * 100:g}')
        self.ed_x0.setPlaceholderText('左边界 %，默认 0')
        self.ed_x1 = QLineEdit(f'{float(getattr(spec, "x1", 1.0) if getattr(spec, "x1", None) is not None else 1.0) * 100:g}')
        self.ed_x1.setPlaceholderText('右边界 %，默认 100')
        form.addRow('占位居左 %', self.ed_x0)
        form.addRow('占位居右 %', self.ed_x1)
        # 【R195】显示滤波：只改画法（TechLog curve filter），不动数据与成果
        self.cmb_smooth = QComboBox()
        for w in SMOOTH_WINDOWS:
            self.cmb_smooth.addItem('关' if int(w) <= 1 else f'{int(w)} 点', int(w))
        self.cmb_smooth.setCurrentIndex(
            max(self.cmb_smooth.findData(int(getattr(spec, 'smooth', 0) or 0)), 0))
        form.addRow('显示平滑', self.cmb_smooth)
        self.cmb_smode = QComboBox()
        for text, val in (('均值平滑', 'mean'), ('中值去尖峰', 'median')):
            self.cmb_smode.addItem(text, val)
        self.cmb_smode.setCurrentIndex(
            max(self.cmb_smode.findData(str(getattr(spec, 'smooth_mode', 'mean')
                                         or 'mean')), 0))
        form.addRow('平滑方式', self.cmb_smode)
        # 【R195】截止线：数值/颜色/填充侧/线型，单独对话框（可多条）
        self._cutoffs = normalize_cutoffs(getattr(spec, 'cutoffs', None) or [])
        self.btn_cut = QPushButton(self._cut_text())
        self.btn_cut.clicked.connect(self._edit_cutoffs)
        form.addRow('截止线', self.btn_cut)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)

    def _cut_text(self) -> str:
        if not self._cutoffs:
            return '截止线…（无）'
        vals = '/'.join(f'{c["value"]:g}' for c in self._cutoffs[:4])
        more = '' if len(self._cutoffs) <= 4 else f' 等 {len(self._cutoffs)} 条'
        return f'截止线…（{vals}{more}）'

    def _edit_cutoffs(self):
        dlg = _CutoffDialog(self, self._cutoffs,
                            column=self.ed_name.text().strip(),
                            scale=self.cmb_scale.currentData() or 'lin')
        if dlg.exec_() == QDialog.Accepted:
            self._cutoffs = dlg.cutoffs()
            self.btn_cut.setText(self._cut_text())

    def _pick_color(self):
        c = QColorDialog.getColor(QColor(self._color), self, '曲线颜色')
        if c.isValid():
            self._color = c.name()
            dark = _dark_color(self._color)
            self.btn_color.setText(self._color)
            self.btn_color.setStyleSheet(
                'background:%s; color:%s; font-weight:bold;' %
                (self._color, '#ffffff' if dark else '#000000'))

    def apply_to(self, spec: CurveSpec):
        """把对话框取值写回 CurveSpec（空刻度 = 自动）。"""
        spec.label = self.ed_name.text().strip()
        spec.color = self._color
        spec.linestyle = self.cmb_ls.currentData() or '-'
        spec.scale = self.cmb_scale.currentData() or 'lin'
        spec.xmin = _parse_float(self.ed_xmin.text())
        spec.xmax = _parse_float(self.ed_xmax.text())
        spec.fill_to = _parse_float(self.ed_fill.text())
        # 【R177】占位百分比：留空保留原值；非法/反向回退整道
        a = _parse_float(self.ed_x0.text())
        b = _parse_float(self.ed_x1.text())
        if a is not None:
            spec.x0 = max(0.0, min(99.0, float(a))) / 100.0
        if b is not None:
            spec.x1 = max(1.0, min(100.0, float(b))) / 100.0
        if not (float(spec.x1) - float(spec.x0) >= 0.02):
            spec.x0, spec.x1 = 0.0, 1.0
        # 【R195】显示滤波 + 截止线（写回后随布局落盘、模板复制）
        try:
            w = int(self.cmb_smooth.currentData() or 0)
        except (TypeError, ValueError):
            w = 0
        spec.smooth = 0 if w <= 1 else w
        spec.smooth_mode = self.cmb_smode.currentData() or 'mean'
        spec.cutoffs = normalize_cutoffs(self._cutoffs)


class _CurveFillDialog(QDialog):
    """【R189】两曲线之间填充设置（TechLog fill 口径）。

    TechLog 的 fill 有单色、交叉双色、渐变、按曲线着色、网纹几种；这里都做，
    并对端可选「同道的另一条曲线」或「道左/右边界」。填充记在**第一条曲线**
    （A）上，A 的刻度即该道的填充刻度，与 TechLog「一道一刻度」一致。
    """

    MODES = (('实色填充（两条曲线之间）', 'solid'),
             ('交叉双色（相交换色，如密度-中子）', 'cross'),
             ('渐变填充', 'gradient'),
             ('按曲线着色（色标带）', 'by_curve'),
             ('网纹填充', 'hatch'))
    CMAPS = ('jet', 'turbo', 'rainbow', 'viridis', 'plasma', 'coolwarm', 'gray')
    HATCHES = ('///', '\\\\\\', '...', 'xxx', '---', '+++', 'ooo')

    def __init__(self, parent=None, spec_a: CurveSpec | None = None,
                 others: list | None = None, curves_all: list | None = None):
        super().__init__(parent)
        self.spec_a = spec_a or CurveSpec(column='')
        self.setWindowTitle('曲线填充：%s' % (self.spec_a.label or self.spec_a.column))
        self.resize(430, 400)
        self._col1 = self.spec_a.fill_color or curve_color(self.spec_a)
        self._col2 = str(getattr(self.spec_a, 'fill_color2', '') or '') or '#ffffff'
        form = QFormLayout(self)
        form.addRow('填充曲线 A', QLabel(self.spec_a.label or self.spec_a.column))

        self.cmb_target = QComboBox()
        for name in (others or []):
            self.cmb_target.addItem('曲线 %s' % name, 'curve:%s' % name)
        self.cmb_target.addItem('道左边界', 'edge:left')
        self.cmb_target.addItem('道右边界', 'edge:right')
        cur = str(getattr(self.spec_a, 'fill_to_curve', '') or '')
        idx = self.cmb_target.findData('curve:%s' % cur)
        if idx < 0 and self.cmb_target.count():
            idx = 0
        self.cmb_target.setCurrentIndex(max(idx, 0))
        form.addRow('填充到', self.cmb_target)

        self.cmb_mode = QComboBox()
        for text, val in self.MODES:
            self.cmb_mode.addItem(text, val)
        self.cmb_mode.setCurrentIndex(
            max(self.cmb_mode.findData(str(getattr(self.spec_a, 'fill_mode', 'solid')
                                          or 'solid')), 0))
        form.addRow('填充方式', self.cmb_mode)

        self.btn_c1 = QPushButton(self._col1)
        self.btn_c1.clicked.connect(lambda: self._pick('c1'))
        self._paint(self.btn_c1, self._col1)
        form.addRow('主色', self.btn_c1)
        self.btn_c2 = QPushButton(self._col2)
        self.btn_c2.clicked.connect(lambda: self._pick('c2'))
        self._paint(self.btn_c2, self._col2)
        form.addRow('第二色（交叉/渐变）', self.btn_c2)

        self.sp_alpha = QDoubleSpinBox()
        self.sp_alpha.setRange(0.03, 1.0)
        self.sp_alpha.setSingleStep(0.05)
        self.sp_alpha.setDecimals(2)
        self.sp_alpha.setValue(min(1.0, max(0.03, float(
            getattr(self.spec_a, 'fill_alpha', 0.25) or 0.25))))
        form.addRow('透明度', self.sp_alpha)

        self.cmb_by = QComboBox()
        self.cmb_by.addItem('（不用）', '')
        for name in (curves_all or []):
            self.cmb_by.addItem('曲线 %s' % name, name)
        self.cmb_by.setCurrentIndex(max(self.cmb_by.findData(
            str(getattr(self.spec_a, 'fill_curve', '') or '')), 0))
        form.addRow('按曲线着色用', self.cmb_by)
        self.cmb_cmap = QComboBox()
        for nm in self.CMAPS:
            self.cmb_cmap.addItem(nm, nm)
        self.cmb_cmap.setCurrentIndex(max(self.cmb_cmap.findData(
            str(getattr(self.spec_a, 'fill_cmap', 'jet') or 'jet')), 0))
        form.addRow('色标', self.cmb_cmap)
        self.cmb_hatch = QComboBox()
        for h in self.HATCHES:
            self.cmb_hatch.addItem(h, h)
        self.cmb_hatch.setCurrentIndex(max(self.cmb_hatch.findData(
            str(getattr(self.spec_a, 'fill_hatch', '///') or '///')), 0))
        form.addRow('网纹图案', self.cmb_hatch)
        self.sp_bands = QSpinBox()
        self.sp_bands.setRange(2, 200)
        self.sp_bands.setValue(int(getattr(self.spec_a, 'fill_bands', 24) or 24))
        form.addRow('分段数（渐变/着色）', self.sp_bands)

        tip = QLabel('填充按曲线 A 的刻度换算；两条曲线同一刻度时（如 BS 与 CALI）'
                     '填充区正好是井径差。')
        tip.setWordWrap(True)
        tip.setStyleSheet('color:#666;')
        form.addRow(tip)

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)

    @staticmethod
    def _paint(btn, color: str):
        btn.setText(color)
        btn.setStyleSheet('background:%s; color:%s; font-weight:bold;' %
                          (color, '#ffffff' if _dark_color(color) else '#000000'))

    def _pick(self, which: str):
        cur = self._col1 if which == 'c1' else self._col2
        c = QColorDialog.getColor(QColor(cur), self, '填充颜色')
        if not c.isValid():
            return
        if which == 'c1':
            self._col1 = c.name()
            self._paint(self.btn_c1, self._col1)
        else:
            self._col2 = c.name()
            self._paint(self.btn_c2, self._col2)

    def apply_to(self, spec: CurveSpec):
        """写回 CurveSpec：对端曲线 / 方式 / 两色 / 透明度 / 色标 / 网纹 / 分段。"""
        kind, val = str(self.cmb_target.currentData() or 'curve:').split(':', 1)
        spec.fill_mode = self.cmb_mode.currentData() or 'solid'
        spec.fill_color = self._col1
        spec.fill_color2 = self._col2
        spec.fill_alpha = float(self.sp_alpha.value())
        spec.fill_curve = str(self.cmb_by.currentData() or '')
        spec.fill_cmap = str(self.cmb_cmap.currentData() or 'jet')
        spec.fill_hatch = str(self.cmb_hatch.currentData() or '///')
        spec.fill_bands = int(self.sp_bands.value())
        if kind == 'edge':
            spec.fill_to_curve = ''
            spec.fill_to = (spec.xmin if val == 'left' else spec.xmax)
            if spec.fill_to is None:
                # 未定刻度时用 0 / 1 只是占位：道边界一般显式给刻度
                spec.fill_to = 0.0 if val == 'left' else 1.0
        else:
            spec.fill_to_curve = str(val or '')
            spec.fill_to = None


class _DnOverlayDialog(QDialog):
    """【R192】密度-中子交会：道头那一行里同时管两套刻度 + 之间的填充。

    TechLog 的密度-中子交会道就是一排刻度、两端各挂两组数字（DEN g/cc 与
    CNL pu），曲线交点即岩性/流体信息。这里把"两道刻度 + 填充"合成一次设置。
    """

    def __init__(self, parent=None, spec_a: CurveSpec | None = None,
                 spec_b: CurveSpec | None = None):
        super().__init__(parent)
        self.spec_a = spec_a or CurveSpec(column='')
        self.spec_b = spec_b or CurveSpec(column='')
        la = self.spec_a.label or self.spec_a.column
        lb = self.spec_b.label or self.spec_b.column
        self.setWindowTitle(f'密度-中子交会：{la} / {lb}')
        self.resize(430, 400)
        self._col1 = self.spec_a.fill_color or '#1e88e5'
        self._col2 = str(getattr(self.spec_a, 'fill_color2', '') or '') or '#e53935'
        form = QFormLayout(self)

        def _num(v):
            return '' if v is None else f'{float(v):g}'

        form.addRow(QLabel(f'<b>A：{la}</b>'))
        self.ed_a_lo = QLineEdit(_num(self.spec_a.xmin))
        self.ed_a_hi = QLineEdit(_num(self.spec_a.xmax))
        self.ed_a_lo.setPlaceholderText('左端（如 1.95）')
        self.ed_a_hi.setPlaceholderText('右端（如 2.95）')
        form.addRow('A 左端', self.ed_a_lo)
        form.addRow('A 右端', self.ed_a_hi)
        form.addRow(QLabel(f'<b>B：{lb}</b>'))
        self.ed_b_lo = QLineEdit(_num(self.spec_b.xmin))
        self.ed_b_hi = QLineEdit(_num(self.spec_b.xmax))
        self.ed_b_lo.setPlaceholderText('左端（如 45）')
        self.ed_b_hi.setPlaceholderText('右端（如 -15，可反向）')
        form.addRow('B 左端', self.ed_b_lo)
        form.addRow('B 右端', self.ed_b_hi)

        self.cmb_mode = QComboBox()
        for text, val in _CurveFillDialog.MODES:
            self.cmb_mode.addItem(text, val)
        self.cmb_mode.setCurrentIndex(max(self.cmb_mode.findData(
            str(getattr(self.spec_a, 'fill_mode', 'cross') or 'cross')), 0))
        form.addRow('填充方式', self.cmb_mode)

        self.btn_c1 = QPushButton(self._col1)
        self.btn_c1.clicked.connect(lambda: self._pick('c1'))
        _CurveFillDialog._paint(self.btn_c1, self._col1)
        form.addRow('主色', self.btn_c1)
        self.btn_c2 = QPushButton(self._col2)
        self.btn_c2.clicked.connect(lambda: self._pick('c2'))
        _CurveFillDialog._paint(self.btn_c2, self._col2)
        form.addRow('第二色（交叉/渐变）', self.btn_c2)

        self.sp_alpha = QDoubleSpinBox()
        self.sp_alpha.setRange(0.03, 1.0)
        self.sp_alpha.setSingleStep(0.05)
        self.sp_alpha.setDecimals(2)
        self.sp_alpha.setValue(min(1.0, max(0.03, float(
            getattr(self.spec_a, 'fill_alpha', 0.35) or 0.35))))
        form.addRow('透明度', self.sp_alpha)

        tip = QLabel('标准写法：DEN 1.95→2.95 g/cc，CNL 45→-15 pu（反向）。'
                     '中子若是 0–1 小数刻度，填 0.45 与 -0.15。\n'
                     '行内 A 的数字在刻度线上、B 的数字在线上方。')
        tip.setWordWrap(True)
        tip.setStyleSheet('color:#666;')
        form.addRow(tip)

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)

    def _pick(self, which: str):
        cur = self._col1 if which == 'c1' else self._col2
        c = QColorDialog.getColor(QColor(cur), self, '填充颜色')
        if not c.isValid():
            return
        if which == 'c1':
            self._col1 = c.name()
            _CurveFillDialog._paint(self.btn_c1, self._col1)
        else:
            self._col2 = c.name()
            _CurveFillDialog._paint(self.btn_c2, self._col2)

    @staticmethod
    def _flo(ed, old):
        txt = str(ed.text() or '').strip()
        if not txt:
            return old
        try:
            return float(txt)
        except ValueError:
            return old

    def apply_to(self, spec_a: CurveSpec, spec_b: CurveSpec):
        """两套刻度写回各自曲线，填充记在 A 上（A → B）。"""
        spec_a.scale = 'lin'
        spec_b.scale = 'lin'
        spec_a.xmin = self._flo(self.ed_a_lo, spec_a.xmin)
        spec_a.xmax = self._flo(self.ed_a_hi, spec_a.xmax)
        spec_b.xmin = self._flo(self.ed_b_lo, spec_b.xmin)
        spec_b.xmax = self._flo(self.ed_b_hi, spec_b.xmax)
        if spec_a.xmin == spec_a.xmax:
            spec_a.xmax = spec_a.xmin + 1.0
        if spec_b.xmin == spec_b.xmax:
            spec_b.xmax = spec_b.xmin - 1.0
        spec_a.x0, spec_a.x1 = 0.0, 1.0
        spec_b.x0, spec_b.x1 = 0.0, 1.0
        spec_a.fill_to_curve = str(spec_b.column)
        spec_a.fill_to = None
        spec_a.fill_mode = self.cmb_mode.currentData() or 'cross'
        spec_a.fill_color = self._col1
        spec_a.fill_color2 = self._col2
        spec_a.fill_alpha = float(self.sp_alpha.value())


class _TrackEditDialog(QDialog):
    """【R110】道属性：道名 / 宽度 / 网格。"""

    def __init__(self, parent=None, track: TrackSpec | None = None):
        super().__init__(parent)
        track = track or TrackSpec(id='')
        self.setWindowTitle(f'道属性：{track.name or track.id}')
        self.resize(340, 220)
        form = QFormLayout(self)
        form.addRow('道 ID', QLabel(track.id))
        self.ed_name = QLineEdit(track.name)
        self.is_depth = getattr(track, 'kind', '') == 'depth'
        if self.is_depth:
            self._fallback_name = (track.name or TRACK_NAMES.get(track.id)
                                   or track.id).strip()
            self.ed_name.setPlaceholderText('深度道必须填写道名；留空自动恢复')
        else:
            self._fallback_name = ''
            self.ed_name.setPlaceholderText('留空则不显示道名')
        form.addRow('道名（道头显示）', self.ed_name)
        self.ed_width = QLineEdit(f'{float(track.width or 1.0):g}')
        self.ed_width.setPlaceholderText('相对宽度，例如 1.0 / 1.6 / 2.0')
        form.addRow('道宽', self.ed_width)
        self.cmb_grid = QComboBox()
        self.cmb_grid.addItem('显示网格', True)
        self.cmb_grid.addItem('不显示网格', False)
        self.cmb_grid.setCurrentIndex(0 if track.show_grid else 1)
        form.addRow('网格', self.cmb_grid)
        # 【R120】深度道专属：比例尺分母 / 深度刻度间距，均可手改
        self.ed_depth_scale = None
        self.ed_depth_step = None
        if self.is_depth:
            self.resize(360, 300)
            den = float(getattr(track, 'depth_scale_den', 0) or 0)
            self.ed_depth_scale = QLineEdit('' if den <= 0 else f'{den:g}')
            self.ed_depth_scale.setPlaceholderText('留空=自动（公制 200 / 英制 240）')
            form.addRow('比例尺 1:', self.ed_depth_scale)
            step = float(getattr(track, 'depth_step', 0) or 0)
            self.ed_depth_step = QLineEdit('' if step <= 0 else f'{step:g}')
            self.ed_depth_step.setPlaceholderText('留空=自动（按视窗跨度选 1/2/5/10…）')
            form.addRow('深度刻度间距', self.ed_depth_step)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)

    def apply_to(self, track: TrackSpec):
        track.name = self.ed_name.text().strip()
        if getattr(track, 'kind', '') == 'depth' and not track.name:
            # 深度道必须显示道名：留空自动恢复原名/默认“深度道”
            track.name = self._fallback_name or TRACK_NAMES.get(track.id, track.id)
        w = _parse_float(self.ed_width.text())
        if w and w > 0:
            track.width = float(w)
        track.show_grid = bool(self.cmb_grid.currentData())
        if self.is_depth:
            den = _parse_float(self.ed_depth_scale.text())
            track.depth_scale_den = max(0.0, float(den or 0))
            step = _parse_float(self.ed_depth_step.text())
            track.depth_step = max(0.0, float(step or 0))


def _parse_float(text: str):
    s = str(text or '').strip().replace('，', '.').replace('\u3000', ' ')
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _truncate(text, n: int) -> str:
    """按道宽预算截断文字（超长加省略号），避免道头互相压字。"""
    t = str(text or '')
    n = max(1, int(n))
    return t if len(t) <= n else t[:n - 1] + '…'


def _fmt_short(v, is_log: bool = False) -> str:
    """刻度值短格式：道头空间小，控制在 5–6 个字符内。"""
    try:
        fv = float(v)
    except (TypeError, ValueError):
        return ''
    if fv == 0:
        return '0'
    if abs(fv) >= 1e4 or abs(fv) < 1e-2:
        s = f'{fv:.2g}'
    else:
        s = f'{fv:.3g}'
    # 【R116】压缩指数写法：1.22e+03 → 1.22e3，窄道头少占字宽
    return s.replace('e+0', 'e').replace('e+', 'e').replace('e-0', 'e-')


def _mix_color(c1, c2, t: float):
    """【R189】两色线性混合：t=0 → c1，t=1 → c2（渐变填充与色标兜底用）。"""
    try:
        a, b = QColor(c1 or '#ffffff'), QColor(c2 or '#ffffff')
        if not a.isValid():
            a = QColor('#ffffff')
        if not b.isValid():
            b = QColor('#ffffff')
        f = max(0.0, min(1.0, float(t)))
        return (a.redF() * (1 - f) + b.redF() * f,
                a.greenF() * (1 - f) + b.greenF() * f,
                a.blueF() * (1 - f) + b.blueF() * f)
    except Exception:
        return (0.5, 0.5, 0.5)


def _dark_color(hex_color: str) -> bool:
    """判断颜色偏暗（决定按钮文字用白还是黑）。"""
    try:
        c = QColor(hex_color)
        return (c.red() * 299 + c.green() * 587 + c.blue() * 114) / 1000 < 140
    except Exception:
        return False


class _CurveTreeWidget(QTreeWidget):
    """曲线目录树：支持把曲线项以 Qt 原生拖放协议拖到画布。

    每个曲线项在 Qt.UserRole 里存列名；分组项不存列名，故不可拖。
    """

    def startDrag(self, supportedActions):
        item = self.currentItem()
        if item is None:
            return
        column = item.data(0, Qt.UserRole)
        if not column:
            return
        drag = QDrag(self)
        md = QMimeData()
        md.setData('application/x-logvis-curve', str(column).encode('utf-8'))
        drag.setMimeData(md)
        drag.exec_(supportedActions)


class _NavTreeWidget(QTreeWidget):
    """【R172】左树：项目/井/图 + 本井曲线，曲线项可直接拖到画布。

    曲线列名存在 ``Qt.UserRole + 1``，与数据集节点的 ``Qt.UserRole`` 载荷分开。
    """

    def startDrag(self, supportedActions):
        item = self.currentItem()
        if item is None:
            return
        column = item.data(0, Qt.UserRole + 1)
        if not column:
            return
        drag = QDrag(self)
        md = QMimeData()
        md.setData('application/x-logvis-curve', str(column).encode('utf-8'))
        drag.setMimeData(md)
        drag.exec_(supportedActions)


class LogViewWindow(QMainWindow):
    """交互式测井图窗口（PyQt5）。

    【R83】由 tk.Toplevel 迁移到 QMainWindow。三栏布局：
        左：曲线目录（按族分组）—— 拖拽源，曲线拖进绘图区即自动出图；
        中：交互画布（多道共享深度轴）；
        右：道与曲线 / 图头编辑 / 深度读值 三个页签。

    图头改动立即写回 ``<井名>info.json`` → 画布图头条实时刷新，
    并且后续的快速图 / 综合图出图也同步生效（同一份井信息源）。
    """

    def __init__(self, parent=None, well_name: str = '', out_dir: str = '',
                 source_dir: str = '', las_file: str = '', kind: str = 'qlpt',
                 embedded: bool = False):
        super().__init__(parent)
        # 【R178】embedded=True：作为系统主界面右侧的普通控件使用
        #   —— 不出独立窗口、不重复标题栏、菜单交给系统菜单栏托管
        self.embedded = bool(embedded)
        self.setWindowTitle(f'交互绘图（logvis） —— {well_name}')
        self.resize(1580, 920)
        self.setMinimumSize(720, 520)
        # 【R121】关窗即销毁 Qt 对象，避免主程序退出后仍留隐藏顶层窗口
        # （嵌入模式由系统主界面统一回收，不自行销毁）
        if not self.embedded:
            self.setAttribute(Qt.WA_DeleteOnClose, True)
        else:
            self.setWindowFlags(Qt.Widget)

        self.well_name = well_name
        self.out_dir = out_dir or ''
        self.source_dir = source_dir or ''
        self.kind = kind
        self.tracks: list[TrackSpec] = []
        self.catalog: list[CurveItem] = []
        self._selected_track = ''
        self._suspend_save = False
        self._saved_view: dict = {}          # 【R188】布局里的上次视图（进入不回放，菜单可恢复）
        self._curve_item_map: dict = {}     # id(QTreeWidgetItem) -> CurveItem

        self.data = load_well_data(well_name, out_dir=out_dir,
                                      source_dir=source_dir, las_file=las_file)
        # 【R180】井名以项目里的井名为准（info.json 里的旧井名只作兜底）
        self._apply_project_well_name()
        self.info_path = find_info_json(self.out_dir, well_name) if self.out_dir else ''
        # 【R122】图头独立于道布局：先按井信息生成默认块，载入布局时再覆盖
        self.header_block = default_header_block(
            self.data.info, kind, well_name, self.data.depth_unit or 'm')
        # 【R125】页脚默认关闭；布局里有 footer 时再覆盖
        self.footer_block = default_footer_block(self.data.info, well_name)
        # 【R135】网格按测井习惯默认：10m 深度线、线性道 10 等分、对数道 decade
        self.grid_spec = GridSpec()

        self._build_ui()
        self.canvas.footer_block = self.footer_block
        self.canvas.grid_spec = self.grid_spec
        self._refresh_catalog()          # 先建目录 → 族映射可用
        self.canvas.set_well_data(self.data)
        # 【R187】解释层：先建层（层表/留档/逐点还原），再画道，图面直接出层号
        self._init_layers()
        self._load_tracks(kind)
        # 【R85】自动载入已保存布局——"打开即继续修改上次做好的图"。
        # 用户定案：交互绘图是独立模块，既能拖任意曲线新作，也能重新打开
        # 已做好的图改界面/图头/曲线。保存的 <井>logvis.json 是图的完整状态；
        # 有则优先恢复，无则保持上面按版式生成的默认道（首次作图场景）。
        autoload_note = self._autoload_layout()
        # 【R188】进入绘图即整井整幅：上下左右两条滚动条满格（1×）。
        # 上次的放大窗口仍留在布局里，需要时用「视图 → 回到上次保存的视图」。
        self._show_full_well()

        self._sync_grid_editor()
        self._refresh_header_panel()
        self._update_status()
        if autoload_note:
            self.status.setText(self.status.text() + '｜' + autoload_note)

    def _apply_project_well_name(self):
        """【R180】把内存中的井信息对齐「项目井名」（不写回 info.json）。

        项目里改井名后，图头表1/表2 的 Well Name、默认图名、状态栏、导出文件名
        全部跟随项目井名；图头标题本身仍可在图头编辑里手工改。
        """
        name = str(self.well_name or '').strip()
        info = getattr(self.data, 'info', None)
        if not name or not isinstance(info, dict):
            return
        try:
            sec = info.get('井信息')
            if isinstance(sec, dict):
                sec['well_name'] = name
            if 'well_name' in info:
                info['well_name'] = name
        except Exception:
            pass

    def closeEvent(self, event):
        """【R121】关图窗必须真正释放画布，避免主程序退出后仍有 Qt 图窗残留。

        交互绘图是工作台里的独立顶层窗口；只隐藏不销毁会让主窗口关闭后
        QApplication 仍认为“还有可见窗口”，进程不退，再次启动就冲突。
        """
        try:
            self.canvas.release_resources()
            self.canvas.deleteLater()
        except Exception:
            pass
        try:
            self.setAttribute(Qt.WA_DeleteOnClose, True)
        except Exception:
            pass
        try:
            event.accept()
        except Exception:
            pass

    def _autoload_layout(self) -> str:
        """打开窗口时自动载入该井上次保存的交互图布局（静默，无弹窗）。

        返回给状态栏追加的提示文字（空串=无布局/未载入）。保存的布局含完整
        道/曲线/刻度状态，是"已经做好的图"的可编辑源；载入后可直接改图头、
        加减曲线、调界面。布局损坏或与当前数据不匹配时不阻断，回退默认道。
        """
        path = self._layout_path()
        if not path or not os.path.exists(path):
            return ''
        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            tracks = tracks_from_dicts(data.get('tracks'))
            if not tracks:
                return ''
            self.tracks = tracks
            ftr = data.get('footer')
            if isinstance(ftr, dict):
                self.footer_block = FooterBlockSpec.from_dict(ftr)
            self.canvas.footer_block = self.footer_block
            grd = data.get('grid')
            if isinstance(grd, dict):
                self.grid_spec = GridSpec.from_dict(grd)
            self.canvas.grid_spec = self.grid_spec
            self.canvas.set_tracks(tracks)
            hdr = data.get('header')
            if isinstance(hdr, dict):
                self.header_block = HeaderBlockSpec.from_dict(hdr)
                self.canvas.set_header_block(self.header_block)
                if hasattr(self, 'cmb_header_section'):
                    self._sync_header_editor()
                self._sync_footer_editor()
            self._sync_grid_editor()
            # 【R110】恢复上次的标注形状
            self.canvas.shapes = [dict(x) for x in (data.get('shapes') or [])
                                  if isinstance(x, dict)]
            # 【R188】视图只暂存不回放（进入即整井满格），菜单可一键恢复
            self._saved_view = data.get('view') if isinstance(data.get('view'), dict) else {}
            self._refresh_track_tree()
            return '已自动载入上次保存的图（%s），可继续修改' % os.path.basename(path)
        except Exception as e:
            return '保存的布局载入失败（已回退默认道）：%s' % e

    # ------------------------------------------------------------------
    # 界面骨架
    # ------------------------------------------------------------------
    def menus(self) -> list:
        """【R178】返回 5 个顶级菜单，供系统主界面把它们挂到自己的菜单栏。"""
        out = []
        try:
            for a in self.menuBar().actions():
                m = a.menu()
                if m is not None:
                    out.append(m)
        except Exception:
            pass
        return out

    def _build_menubar(self):
        """【R173】顶部 5 个菜单：文件 / 编辑 / 视图 / 道 / 图头。"""
        mb = self.menuBar()

        def _act(menu, text, slot, shortcut=''):
            a = menu.addAction(text)
            if shortcut:
                a.setShortcut(shortcut)
            a.triggered.connect(slot)
            return a

        m_file = mb.addMenu('文件')
        _act(m_file, '打开保存的布局…', self._load_saved_layout, 'Ctrl+O')
        _act(m_file, '保存当前布局', self._save_layout, 'Ctrl+S')
        m_file.addSeparator()
        _act(m_file, '导出图像…', self._export_image, 'Ctrl+E')
        _act(m_file, '导出 PDF', self._export_pdf)
        m_file.addSeparator()
        _act(m_file, '退出', self.close, 'Ctrl+Q')

        m_edit = mb.addMenu('编辑')
        _act(m_edit, '把所选曲线加入当前道', self._add_selected_to_track)
        _act(m_edit, '新建道并加入所选曲线', self._add_selected_new_track)
        _act(m_edit, '删除所选曲线', self._remove_selected_curve)
        m_edit.addSeparator()
        _act(m_edit, '删除最后一个标注', self._undo_shape)
        _act(m_edit, '清除全部标注', self._clear_shapes)

        m_view = mb.addMenu('视图')
        _act(m_view, '复位全井（1×）', self._reset_view)
        _act(m_view, '回到上次保存的视图', self._restore_saved_view, 'Ctrl+Shift+Z')
        zoom_menu = m_view.addMenu('缩放档位')
        for z in ('0.25', '0.5', '1', '2', '4', '8', '16', '32'):
            _act(zoom_menu, f'{z}×',
                 lambda _c=False, v=z: self._set_zoom_level(f'{v}×'))
        m_view.addSeparator()
        _act(m_view, '横向整幅', self._hzoom_fit)
        _act(m_view, '横向拉宽', lambda: self._hzoom_step(1.25))
        _act(m_view, '横向缩窄', lambda: self._hzoom_step(0.8))

        m_track = mb.addMenu('道')
        _act(m_track, '道与曲线设置…', lambda: self._show_panel_tab(0))
        _act(m_track, '把所选曲线加入当前道', self._add_selected_to_track)
        _act(m_track, '新建道并加入所选曲线', self._add_selected_new_track)
        m_track.addSeparator()
        _act(m_track, '道内曲线均分列', self._split_track_columns, 'Ctrl+Shift+L')
        _act(m_track, '恢复整道叠绘（默认模式）', self._stack_track_columns, 'Ctrl+Shift+M')
        m_track.addSeparator()
        # 【R189】两曲线之间填充（TechLog fill）：选两条曲线 → 五种填充样式
        _act(m_track, '曲线填充…（选两条曲线）', self._fill_between_selected, 'Ctrl+Shift+F')
        _act(m_track, '清除所选填充', self._clear_fill_selected)
        # 【R195】曲线显示：滤波 + 截止线（只改画法，不动数据与成果）
        _act(m_track, '曲线显示平滑…（所选曲线）', self._edit_selected_curve)
        _act(m_track, '曲线截止线…（所选曲线）', self._edit_cutoff_selected,
             'Ctrl+Shift+K')
        _act(m_track, '清除所选曲线截止线', self._clear_cutoff_selected)
        # 【R191】密度-中子交会：一键套 TechLog 标准叠加刻度（DEN 1.95–2.95 / CNL 45→-15）
        _act(m_track, '密度-中子交会（标准叠加刻度）', self._apply_dn_overlay_cmd)
        m_track.addSeparator()
        _act(m_track, '矩形标注', lambda: self._set_shape_mode('rect'))
        _act(m_track, '直线标注', lambda: self._set_shape_mode('line'))
        _act(m_track, '多边形标注', lambda: self._set_shape_mode('poly'))
        # 【R187】解释层编辑（层号自动重编号，结果存入 LAS）
        m_layer = m_track.addMenu('解释层')
        _act(m_layer, '解释层表…', lambda: self._show_panel_tab(3))
        _act(m_layer, '改所选层结论…', self._layer_menu_label_dialog)
        _act(m_layer, '改所选层顶底…', lambda: self._layer_bounds_dialog())
        _act(m_layer, '删除所选层', lambda: self._delete_selected_layer())
        m_layer.addSeparator()
        _act(m_layer, '全部重编号', self._renumber_layers_ui)
        _act(m_layer, '存回 LAS（含层号/层顶底）', self._save_layers_las, 'Ctrl+Shift+S')
        _act(m_layer, '重新从层表读取', self._reload_layers)

        m_hdr = mb.addMenu('图头')
        _act(m_hdr, '图头参数…', lambda: self._show_panel_tab(1))
        _act(m_hdr, '把当前图头存为模板…', self._save_header_as_template)
        m_hdr.addSeparator()
        _act(m_hdr, '显示/隐藏网格', lambda: self.chk_grid_show.toggle())

    def _show_panel_tab(self, idx: int):
        """按需弹出右侧属性面板并切到指定页签（0=道与曲线, 1=图头）。"""
        p = getattr(self, 'right_panel', None)
        if p is None:
            return
        try:
            self.nb.setCurrentIndex(int(idx))
        except Exception:
            pass
        try:
            p.setWindowFlags(Qt.Window)
            p.setWindowTitle('logvis 属性面板')
            p.show()
            p.raise_()
        except Exception:
            pass

    def _build_ui(self):
        central = QWidget(self)
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(6, 4, 6, 4)
        root.setSpacing(4)

        # 【R173】顶部：5 个菜单（文件/编辑/视图/道/图头），左侧树 + 右侧图
        self._build_menubar()
        if self.embedded:
            # 【R178】嵌入系统主界面：菜单栏隐藏（由主界面挂「绘图」菜单托管）
            try:
                self.menuBar().setVisible(False)
            except Exception:
                pass

        top = QWidget()
        root.addWidget(top)
        self._build_toolbar(top)
        top.setVisible(False)          # 工具栏控件保留（代码引用），界面只露菜单

        # 中部三栏
        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(True)
        splitter.setHandleWidth(8)
        root.addWidget(splitter, 1)

        left = QWidget()
        left.setMinimumWidth(150)
        self._build_catalog_panel(left)
        splitter.addWidget(left)
        # 【R179】嵌入系统主界面时，项目树已由主窗口左栏提供：
        #   画布内的这棵「项目/井/图」树默认收起（避免两棵树并存、白占宽度）
        self.nav_panel = left
        self.splitter = splitter
        if getattr(self, 'embedded', False):
            try:
                left.setVisible(False)
                splitter.setSizes([0, 1400])
            except Exception:
                pass

        mid = QWidget()
        ml = QVBoxLayout(mid)
        ml.setContentsMargins(0, 0, 0, 0)
        ml.setSpacing(2)
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(2)
        self.canvas = TrackCanvas(mid, width=320, height=360)
        self.canvas.on_cursor = self._on_cursor
        self.canvas.on_range = self._on_range
        self.canvas.on_drop = self._on_drop
        self.canvas.on_drop_dataset = self._on_drop_dataset
        self.canvas.on_shapes_changed = self._on_shapes_changed
        self.canvas.on_tracks_resized = self._on_tracks_resized
        self.canvas.on_curves_reordered = self._on_curves_reordered
        self.canvas.on_curve_spans_changed = self._on_curve_spans_changed
        self.canvas.on_header_click = self._on_header_click
        self.canvas.on_track_menu = self._on_track_menu
        # 【R191】道头填充行：点击改填充、右键快捷菜单
        self.canvas.on_fill_row_click = self._on_fill_row_click
        self.canvas.on_fill_row_menu = self._on_fill_row_menu
        # 【R192】密度-中子交会合并行
        self.canvas.on_pair_row_click = self._on_pair_row_click
        self.canvas.on_pair_row_menu = self._on_pair_row_menu
        self.canvas.on_hzoom = self._on_hzoom
        # 【R187】解释层：窗口负责出菜单/落盘/表格，画布负责命中与拖动
        self.canvas.on_layers_changed = self._on_layers_changed
        self.canvas.on_layer_menu = self._on_layer_menu
        body.addWidget(self.canvas, 1)
        # 【R110】深度滚动条（与滚轮同源）：全井 0..1000，值越大越深。
        self.vscroll = QScrollBar(Qt.Vertical)
        self.vscroll.setRange(0, 1000)
        self.vscroll.setSingleStep(10)
        self.vscroll.setPageStep(120)
        self.vscroll.setMinimumWidth(18)
        self.vscroll.setStyleSheet(
            'QScrollBar:vertical{background:#efefef;width:18px;margin:0;}'
            'QScrollBar::handle:vertical{background:#9aa7b4;min-height:28px;border-radius:3px;}'
            'QScrollBar::add-line:vertical{height:14px;subcontrol-position:bottom;'
            'subcontrol-origin:margin;background:#dfe3e8;}'
            'QScrollBar::sub-line:vertical{height:14px;subcontrol-position:top;'
            'subcontrol-origin:margin;background:#dfe3e8;}'
            'QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical{background:#f7f7f7;}')
        self.vscroll.valueChanged.connect(self._on_scrollbar)
        body.addWidget(self.vscroll)
        ml.addLayout(body, 1)
        # 【R112】横向滚动条：道太窄时先「拉宽」，再左右拖/滚查看
        self.hscroll = QScrollBar(Qt.Horizontal)
        self.hscroll.setRange(0, 0)
        self.hscroll.setSingleStep(10)
        self.hscroll.setMinimumHeight(16)
        self.hscroll.setStyleSheet(
            'QScrollBar:horizontal{background:#efefef;height:16px;margin:0;}'
            'QScrollBar::handle:horizontal{background:#9aa7b4;min-width:28px;border-radius:3px;}'
            'QScrollBar::add-line:horizontal{width:14px;subcontrol-position:right;'
            'subcontrol-origin:margin;background:#dfe3e8;}'
            'QScrollBar::sub-line:horizontal{width:14px;subcontrol-position:left;'
            'subcontrol-origin:margin;background:#dfe3e8;}'
            'QScrollBar::add-page:horizontal,QScrollBar::sub-page:horizontal{background:#f7f7f7;}')
        self.hscroll.valueChanged.connect(self._on_hscroll)
        ml.addWidget(self.hscroll)
        # 【R110】画布下方常驻读值条：鼠标移到哪就显示深度与曲线值，不必切页签
        self.readout = QLabel('深度 --   （鼠标移入绘图区即显示各曲线读值）')
        self.readout.setFrameShape(QFrame.StyledPanel)
        self.readout.setMinimumHeight(24)
        self.readout.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.readout.setStyleSheet(
            'background:#fafafa; border:1px solid #d0d0d0; padding:2px 6px;'
            'font-family:Consolas,"Microsoft YaHei"; font-size:9pt;')
        ml.addWidget(self.readout)
        splitter.addWidget(mid)

        right = QWidget()
        right.setMinimumWidth(180)
        self._build_right_panel(right)
        # 【R173】右侧属性面板改为按需弹出（菜单打开），主界面只留“左树 + 图”
        self.right_panel = right
        right.setWindowTitle('logvis 属性面板')
        right.resize(380, 820)
        right.hide()
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([300, 1200])

        # 底部状态栏
        self.status = QLabel('')
        self.status.setFrameShape(QFrame.StyledPanel)
        self.status.setMinimumHeight(22)
        root.addWidget(self.status)

    def _style(self):
        f = QFont('Microsoft YaHei', 9)
        QApplication.instance().setFont(f)

    def _build_toolbar(self, parent):
        rows = QVBoxLayout(parent)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(2)

        # 【R91】模板行：新建 / 打开 / 保存 / 另存为 —— 模板名全部走输入框（零弹窗）
        row0 = QHBoxLayout()
        rows.addLayout(row0)
        row0.addWidget(QLabel('模板：'))
        self.cmb_template = QComboBox()
        self.cmb_template.setEditable(True)
        self.cmb_template.setFixedWidth(160)
        self._refresh_template_combo()
        row0.addWidget(self.cmb_template)
        for text, slot in (('打开模板', self.open_template),
                           ('新建模板', self.new_template),
                           ('保存模板', self.save_template),
                           ('另存为模板', self.save_template_as)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row0.addWidget(b)
        tip_t = QLabel('（下拉=已有模板；改框内文字即新名）')
        tip_t.setStyleSheet('color: #666;')
        row0.addWidget(tip_t, 1)

        row1 = QHBoxLayout()
        rows.addLayout(row1)
        row1.addWidget(QLabel('版式：'))
        self.cmb_kind = QComboBox()
        self.cmb_kind.addItems(['快速图版式', '综合图版式'])
        self.cmb_kind.setCurrentIndex(0 if self.kind == 'qlpt' else 1)
        self.cmb_kind.setFixedWidth(150)
        self.cmb_kind.currentIndexChanged.connect(self._on_kind_changed)
        row1.addWidget(self.cmb_kind)
        for text, slot in (('读取保存的布局', self._load_saved_layout),
                           ('保存当前布局', self._save_layout)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row1.addWidget(b)
        row1.addStretch(1)
        row1.addWidget(QLabel('横向：'))
        for text, slot in (('拉宽', lambda: self._hzoom_step(1.25)),
                           ('缩窄', lambda: self._hzoom_step(0.8)),
                           ('整幅', self._hzoom_fit)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row1.addWidget(b)
        row1.addSpacing(8)
        row1.addWidget(QLabel('纵向：'))
        for text, slot in (('深度放大', lambda: self._vzoom_step(0.7)),
                           ('深度缩小', lambda: self._vzoom_step(1.4))):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row1.addWidget(b)
        # 【R171】缩放档位 0.25×~32×，可直接输入倍率
        self.cmb_zoom = QComboBox()
        self.cmb_zoom.setEditable(True)
        self.cmb_zoom.addItems(['0.25×', '0.5×', '1×', '2×', '4×', '8×', '16×', '32×'])
        self.cmb_zoom.setCurrentText('1×')
        self.cmb_zoom.setFixedWidth(78)
        self.cmb_zoom.activated.connect(
            lambda _i: self._set_zoom_level(self.cmb_zoom.currentText()))
        try:
            self.cmb_zoom.lineEdit().editingFinished.connect(
                lambda: self._set_zoom_level(self.cmb_zoom.currentText()))
        except Exception:
            pass
        row1.addWidget(self.cmb_zoom)
        for text, slot in (('复位全井', self._reset_view),
                           ('导出图像…', self._export_image),
                           ('导出 PDF', self._export_pdf)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row1.addWidget(b)

        row2 = QHBoxLayout()
        rows.addLayout(row2)
        row2.addWidget(QLabel('深度范围：'))
        self.var_top = QLineEdit()
        self.var_bottom = QLineEdit()
        self.var_top.setFixedWidth(90)
        self.var_bottom.setFixedWidth(90)
        self.var_top.returnPressed.connect(self._apply_depth_range)
        self.var_bottom.returnPressed.connect(self._apply_depth_range)
        row2.addWidget(self.var_top)
        row2.addWidget(QLabel('—'))
        row2.addWidget(self.var_bottom)
        b_apply = QPushButton('应用')
        b_apply.clicked.connect(self._apply_depth_range)
        row2.addWidget(b_apply)
        tip = QLabel('  滚轮上下滚动 / Ctrl+滚轮缩放 / 左键拖拽平移 / 右键框选放大 / 中键复位')
        tip.setStyleSheet('color: #666;')
        row2.addWidget(tip, 1)

        # 【R110】可视化基础功能行：加/删曲线、标注形状（矩形/直线/多边形）
        row3 = QHBoxLayout()
        rows.addLayout(row3)
        row3.addWidget(QLabel('曲线：'))
        for text, slot in (('加入当前道', self._add_selected_to_track),
                           ('新建道并加入', self._add_selected_new_track),
                           ('删除所选曲线', self._remove_selected_curve)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row3.addWidget(b)
        row3.addSpacing(14)
        row3.addWidget(QLabel('标注：'))
        self.btn_shape_rect = QPushButton('矩形')
        self.btn_shape_line = QPushButton('直线')
        self.btn_shape_poly = QPushButton('多边形')
        for b, mode in ((self.btn_shape_rect, 'rect'),
                        (self.btn_shape_line, 'line'),
                        (self.btn_shape_poly, 'poly')):
            b.setCheckable(True)
            b.clicked.connect(lambda _c=False, m=mode: self._set_shape_mode(m))
            row3.addWidget(b)
        for text, slot in (('删除最后一个', self._undo_shape),
                           ('清除标注', self._clear_shapes)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row3.addWidget(b)
        row3.addStretch(1)

        # 【R135】网格行：按测井习惯默认 10m 深度线 + 线性 10 等分 + 对数 decade
        row4 = QHBoxLayout()
        rows.addLayout(row4)
        row4.addWidget(QLabel('网格：'))
        self.chk_grid_show = QCheckBox('显示网格')
        self.chk_grid_show.setChecked(True)
        self.chk_grid_show.setToolTip('总开关；关闭后深度线/线性等分/对数网格全部不画')
        self.chk_grid_show.toggled.connect(self._apply_grid)
        row4.addWidget(self.chk_grid_show)
        self.chk_grid_depth = QCheckBox('深度线')
        self.chk_grid_depth.setChecked(True)
        self.chk_grid_depth.toggled.connect(self._apply_grid)
        row4.addWidget(self.chk_grid_depth)
        self.var_grid_interval = QLineEdit()
        self.var_grid_interval.setFixedWidth(55)
        self.var_grid_interval.setPlaceholderText('10')
        self.var_grid_interval.setToolTip('深度网格间隔；空/0=按当前窗口自动取整')
        self.var_grid_interval.editingFinished.connect(self._apply_grid)
        row4.addWidget(self.var_grid_interval)
        row4.addWidget(QLabel('m'))
        self.chk_grid_linear = QCheckBox('线性十分割')
        self.chk_grid_linear.setChecked(True)
        self.chk_grid_linear.toggled.connect(self._apply_grid)
        row4.addWidget(self.chk_grid_linear)
        self.var_grid_div = QLineEdit()
        self.var_grid_div.setFixedWidth(38)
        self.var_grid_div.setPlaceholderText('10')
        self.var_grid_div.setToolTip('线性道等分数（10=9 条内部分割线）')
        self.var_grid_div.editingFinished.connect(self._apply_grid)
        row4.addWidget(self.var_grid_div)
        row4.addWidget(QLabel('等分'))
        self.chk_grid_log = QCheckBox('对数 decade')
        self.chk_grid_log.setChecked(True)
        self.chk_grid_log.toggled.connect(self._apply_grid)
        row4.addWidget(self.chk_grid_log)
        self.chk_grid_log_minor = QCheckBox('对数小网格')
        self.chk_grid_log_minor.setChecked(True)
        self.chk_grid_log_minor.setToolTip('decade 内 2..9 细分线（0.3/0.4…0.9 等）')
        self.chk_grid_log_minor.toggled.connect(self._apply_grid)
        row4.addWidget(self.chk_grid_log_minor)
        tip_grid = QLabel('  岩性/剖面/解释道不画纵向分割线')
        tip_grid.setStyleSheet('color: #666;')
        row4.addWidget(tip_grid, 1)

    def _apply_grid(self, *_):
        """【R135】读取网格行 → GridSpec → 画布重绘。"""
        try:
            interval = float((self.var_grid_interval.text() or '').strip() or 0.0)
        except (TypeError, ValueError):
            interval = 0.0
        try:
            div = int(float((self.var_grid_div.text() or '').strip() or 10))
        except (TypeError, ValueError):
            div = 10
        old = getattr(self, 'grid_spec', None) or GridSpec()
        self.grid_spec = GridSpec(
            enabled=bool(self.chk_grid_show.isChecked()),
            depth_enabled=bool(self.chk_grid_depth.isChecked()),
            depth_interval=max(interval, 0.0),
            linear_enabled=bool(self.chk_grid_linear.isChecked()),
            linear_divisions=min(max(div, 2), 50),
            log_enabled=bool(self.chk_grid_log.isChecked()),
            log_minor=bool(self.chk_grid_log_minor.isChecked()),
            color=old.color, linewidth=old.linewidth,
        )
        self.canvas.set_grid_spec(self.grid_spec)

    def _sync_grid_editor(self):
        """把当前 GridSpec 回填到网格行（不触发重绘）。"""
        if not hasattr(self, 'chk_grid_depth'):
            return
        s = getattr(self, 'grid_spec', None) or GridSpec()
        for w in (self.chk_grid_show, self.chk_grid_depth, self.var_grid_interval,
                  self.chk_grid_linear, self.var_grid_div, self.chk_grid_log,
                  self.chk_grid_log_minor):
            w.blockSignals(True)
        self.chk_grid_show.setChecked(bool(s.enabled))
        self.chk_grid_depth.setChecked(bool(s.depth_enabled))
        self.var_grid_interval.setText(
            '' if float(s.depth_interval) <= 0 else f'{float(s.depth_interval):g}')
        self.chk_grid_linear.setChecked(bool(s.linear_enabled))
        self.var_grid_div.setText(str(int(s.linear_divisions or 10)))
        self.chk_grid_log.setChecked(bool(s.log_enabled))
        self.chk_grid_log_minor.setChecked(bool(getattr(s, 'log_minor', True)))
        for w in (self.chk_grid_show, self.chk_grid_depth, self.var_grid_interval,
                  self.chk_grid_linear, self.var_grid_div, self.chk_grid_log,
                  self.chk_grid_log_minor):
            w.blockSignals(False)

    def _build_nav_panel(self, parent):
        """【R169】左树：项目 → 井 → 图。左侧选哪个图，右侧就只显示哪个图。"""
        lay = QVBoxLayout(parent)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(3)
        lab = QLabel('项目 / 井 / 图')
        lab.setStyleSheet('font-weight: bold;')
        lay.addWidget(lab)
        # 【R174】曲线搜索：输入即过滤树里的曲线节点（名称/族/单位）
        self.nav_filter = QLineEdit()
        self.nav_filter.setPlaceholderText('搜索曲线（名称 / 族 / 单位）')
        self.nav_filter.setClearButtonEnabled(True)
        self.nav_filter.textChanged.connect(self._filter_nav_curves)
        lay.addWidget(self.nav_filter)
        self.nav_tree = _NavTreeWidget()
        self.nav_tree.setColumnCount(2)
        self.nav_tree.setHeaderLabels(['名称', '类型'])
        self.nav_tree.setColumnWidth(0, 150)
        self.nav_tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self.nav_tree.setDragEnabled(True)
        self.nav_tree.setDefaultDropAction(Qt.CopyAction)
        self.nav_tree.itemDoubleClicked.connect(self._on_nav_activate)
        self.nav_tree.itemClicked.connect(self._on_nav_click)
        lay.addWidget(self.nav_tree, 1)
        row = QHBoxLayout()
        b = QPushButton('刷新')
        b.setToolTip('重新扫描项目目录')
        b.clicked.connect(self._refresh_nav_tree)
        row.addWidget(b)
        b2 = QPushButton('存为模板')
        b2.setToolTip('把当前图头版式存进图头模板库（按地区）')
        b2.clicked.connect(self._save_header_as_template)
        row.addWidget(b2)
        row.addStretch(1)
        lay.addLayout(row)
        self._refresh_nav_tree()

    #: 图子节点的类型 → 行为：'curve' 载入绘图数据；'view' 载入布局；其余外部打开
    def _nav_rootdir(self):
        try:
            if getattr(self, 'data', None) is not None and getattr(self.data, 'out_dir', ''):
                return os.path.dirname(os.path.abspath(self.data.out_dir))
        except Exception:
            pass
        return os.path.abspath('output')

    def _refresh_nav_tree(self):
        """扫描输出目录：<项目>/<井>/<图>；项目名取 info.json 的 project/area，缺省用目录名。"""
        if not hasattr(self, 'nav_tree'):
            return
        self.nav_tree.clear()
        self._nav_well_items = {}
        try:
            self._curve_item_map.clear()
        except Exception:
            pass
        root = self._nav_rootdir()
        # 【R170】图头模板库：与项目/井并列，按地区分组
        _base = os.path.dirname(root)
        _ht = QTreeWidgetItem(['图头模板库', '模板'])
        _ht.setFlags(_ht.flags() & ~Qt.ItemIsSelectable)
        self.nav_tree.addTopLevelItem(_ht)
        try:
            _tpls = list_header_templates(_base)
        except Exception:
            _tpls = {}
        for _rg in sorted(_tpls):
            _rnode = QTreeWidgetItem([_rg, '地区'])
            _ht.addChild(_rnode)
            for _p in _tpls[_rg]:
                _it = QTreeWidgetItem([os.path.basename(_p)[:-5], '图头模板'])
                _it.setData(0, Qt.UserRole, ('hdr', _p, ''))
                _rnode.addChild(_it)
        if _ht.childCount() == 0:
            _rnode = QTreeWidgetItem(['（暂无模板，选中图头后点“存为模板”）', ''])
            _rnode.setFlags(_rnode.flags() & ~Qt.ItemIsSelectable)
            _ht.addChild(_rnode)
        _ht.setExpanded(True)
        groups: dict[str, list] = {}
        cur_well = str(getattr(getattr(self, 'data', None), 'well_name', '') or '')
        try:
            entries = sorted(os.listdir(root))
        except Exception:
            entries = []
        for name in entries:
            wdir = os.path.join(root, name)
            if not os.path.isdir(wdir):
                continue
            files = [f for f in os.listdir(wdir)] if os.path.isdir(wdir) else []
            has_data = any(f.endswith('_processed.csv') for f in files)
            if not has_data:
                continue
            info = {}
            for f in files:
                if f.endswith('info.json'):
                    try:
                        with open(os.path.join(wdir, f), 'r', encoding='utf-8') as fh:
                            info = json.load(fh) or {}
                    except Exception:
                        info = {}
                    break
            proj = str(info.get('project') or info.get('area') or info.get('region')
                       or info.get('field') or '').strip()
            if not proj:
                # info.json 的井信息块：field_name（区块/油田）优先，其次 area
                _ji = info.get('井信息') or {}
                for _k in ('field_name', 'area', 'country'):
                    _v = str(_ji.get(_k) or '').strip()
                    if _v:
                        proj = _v
                        break
            if not proj:
                proj = os.path.basename(os.path.dirname(root)) or '默认项目'
            # 同名区块大小写不同（ARAM / Aram）合并到一个项目节点
            _pkey = proj.strip().upper()
            _g = groups.setdefault(_pkey, {'name': proj.strip(), 'wells': []})
            _g['wells'].append((name, wdir, files))

        for _pkey in sorted(groups):
            proj = groups[_pkey]['name']
            pi = QTreeWidgetItem([proj, '项目'])
            pi.setFlags(pi.flags() & ~Qt.ItemIsSelectable)
            self.nav_tree.addTopLevelItem(pi)
            for wname, wdir, files in sorted(groups[_pkey]['wells']):
                wi = QTreeWidgetItem([wname, '井'])
                wi.setData(0, Qt.UserRole, ('well', wdir, wname))
                self._nav_well_items[wname] = wi
                if wname == cur_well:
                    f = wi.font(0)
                    f.setBold(True)
                    wi.setFont(0, f)
                pi.addChild(wi)

                def _add(label, typ, path, parent=wi):
                    it = QTreeWidgetItem([label, typ])
                    it.setData(0, Qt.UserRole, (typ, path, wname))
                    parent.addChild(it)
                    return it

                _add('处理后曲线集', 'curve',
                     os.path.join(wdir, f'{wname}_processed.csv'))
                lay_f = next((f for f in files if f.endswith('_interpretation_layers.csv')), '')
                if lay_f:
                    _add(f'解释层表（{os.path.getsize(os.path.join(wdir, lay_f)) // 1024} KB）',
                         'open', os.path.join(wdir, lay_f))
                reps = sorted(f for f in files if f.endswith('_report.html'))
                if reps:
                    _add('解释报告 HTML', 'open', os.path.join(wdir, reps[-1]))
                qls = sorted(f for f in files if 'quicklook' in f and f.endswith('.pdf'))
                if qls:
                    _add(f'Quicklook 图（{qls[-1][-19:-4]}）', 'open',
                         os.path.join(wdir, qls[-1]))
                cps = sorted(f for f in files if 'composite' in f and f.endswith('.pdf'))
                if cps:
                    _add(f'综合图（{cps[-1][-19:-4]}）', 'open',
                         os.path.join(wdir, cps[-1]))
                vjs = sorted(f for f in files if f.endswith('logvis.json'))
                for v in vjs[-3:]:
                    _add(f'视图：{v}', 'view', os.path.join(wdir, v))
            pi.setExpanded(True)
        if self.nav_tree.topLevelItemCount() == 0:
            it = QTreeWidgetItem(['（未找到解译成果，目录：%s）' % root, ''])
            self.nav_tree.addTopLevelItem(it)
        # 本井曲线挂到当前井节点下
        self._refresh_nav_curves()

    def _filter_nav_curves(self, text: str = ''):
        """【R174】按关键词过滤曲线节点：命中列名/族名/单位即显示，族按剩余条数显隐。"""
        kw = str(text or '').strip().lower()
        if not hasattr(self, 'nav_tree'):
            return

        def _walk(item):
            any_hit = False
            for i in range(item.childCount()):
                ch = item.child(i)
                col = ch.data(0, Qt.UserRole + 1)
                if col:                      # 曲线叶子
                    fam = ch.parent().text(0) if ch.parent() else ''
                    hay = f'{col} {ch.text(0)} {ch.text(1)} {fam}'.lower()
                    hit = (not kw) or (kw in hay)
                    ch.setHidden(not hit)
                    any_hit = any_hit or hit
                else:
                    hit_child = _walk(ch)
                    # 族/曲线组：有命中才显示，否则隐藏（无关键词时全显）
                    if ch.text(1) in ('族', '曲线组'):
                        ch.setHidden(bool(kw) and not hit_child)
                        if kw and hit_child:
                            ch.setExpanded(True)
                    any_hit = any_hit or hit_child
            return any_hit

        for i in range(self.nav_tree.topLevelItemCount()):
            _walk(self.nav_tree.topLevelItem(i))

    def _on_nav_click(self, item, column=0):
        payload = item.data(0, Qt.UserRole) if item is not None else None
        if not payload or payload[0] not in ('curve', 'view'):
            return
        self._on_nav_activate(item)

    def _on_nav_activate(self, item, column=0):
        """左树激活：曲线集 → 载入该井数据；视图 → 载入该布局；其余用系统程序打开。"""
        payload = item.data(0, Qt.UserRole) if item is not None else None
        # 【R172】曲线节点（数据在 UserRole+1）双击=加入当前道
        _col = item.data(0, Qt.UserRole + 1) if item is not None else None
        if _col:
            ci = self._curve_item_map.get(id(item))
            if ci is not None:
                self._add_curve_to_track(ci, self._current_track_id())
            return
        if not payload:
            return
        typ, path, wname = payload
        if typ == 'hdr':
            self._apply_header_template(path)
            return
        if typ in ('open',):
            try:
                os.startfile(path)          # noqa: S606  仅本机查看，不参与渲染
                self._update_status('已用系统程序打开：%s' % os.path.basename(path))
            except Exception as e:
                _qg.error('打开失败', str(e), self)
            return
        if typ == 'view':
            self._load_saved_layout(path)
            return
        # 载入井：曲线集所在目录即此行数据的 out_dir
        out_dir = os.path.dirname(path)
        try:
            wd = load_well_data(wname, out_dir=out_dir, source_dir='')
            if getattr(wd, 'df', None) is None:
                _qg.warning('无数据', '%s 没有可用的曲线集' % wname, self)
                return
            self.data = wd
            self.canvas.set_well_data(wd)
            self._refresh_catalog()
            self._load_tracks(getattr(self, 'kind', 'qlpt'))
            self.setWindowTitle(f'logvis — {wname}')
            self._update_status('已切换到井 %s（%d 条曲线）' % (wname, len(wd.df.columns)))
        except Exception as e:
            _qg.error('载入失败', str(e), self)

    def _apply_header_template(self, path: str):
        """【R170】套用模板：版式取模板，井名与表中数值取当前井。"""
        try:
            with open(path, 'r', encoding='utf-8') as f:
                d = json.load(f)
            tpl = HeaderBlockSpec.from_dict(d)
            cur = getattr(self, 'header_block', None) or HeaderBlockSpec()
            blk = merge_header_template(tpl, cur)
            self.header_block = blk
            self.canvas.set_header_block(blk)
            try:
                self._sync_header_editor()
            except Exception:
                pass
            self._save_layout(silent=True)
            self._update_status('已套用图头模板：%s（井参数保持本井）' % os.path.basename(path))
        except Exception as e:
            _qg.error('套用模板失败', str(e), self)

    def _save_header_as_template(self):
        """把当前图头版式存成模板（地区目录 + 名称），井名不会被存进去。"""
        blk = getattr(self, 'header_block', None)
        if blk is None:
            return
        region, ok = QInputDialog.getText(self, '存为图头模板', '地区（如 Brasil / 印尼 / 乍得）：')
        if not ok or not str(region).strip():
            return
        name, ok = QInputDialog.getText(self, '存为图头模板', '模板名称（如 quicklook-A4）：')
        if not ok or not str(name).strip():
            return
        try:
            root = header_template_root(os.path.dirname(self._nav_rootdir()))
            d = os.path.join(root, str(region).strip())
            os.makedirs(d, exist_ok=True)
            p = os.path.join(d, str(name).strip() + '.json')
            tpl = HeaderBlockSpec.from_dict(blk.to_dict())
            tpl.well_name = ''                 # 井名属于井参数，不入模板
            with open(p, 'w', encoding='utf-8') as f:
                json.dump(tpl.to_dict(), f, ensure_ascii=False, indent=1)
            self._refresh_nav_tree()
            self._update_status('已保存图头模板：%s' % p)
        except Exception as e:
            _qg.error('保存模板失败', str(e), self)

    def _build_catalog_panel(self, parent):
        """【R172】左侧只保留导航树：井/数据集下列出本井全部曲线，可直接拖到画布。"""
        outer = QVBoxLayout(parent)
        outer.setContentsMargins(2, 4, 2, 4)
        outer.setSpacing(2)
        self._build_nav_panel(parent)

    def _build_right_panel(self, parent):
        lay = QVBoxLayout(parent)
        lay.setContentsMargins(0, 0, 0, 0)
        self.nb = QTabWidget()
        lay.addWidget(self.nb)

        # 页签1：道与曲线
        tab_tracks = QWidget()
        tl = QVBoxLayout(tab_tracks)
        self.tree_tracks = QTreeWidget()
        self.tree_tracks.setColumnCount(2)
        self.tree_tracks.setHeaderLabels(['道 / 曲线', '类型'])
        self.tree_tracks.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree_tracks.itemDoubleClicked.connect(self._on_track_double)
        # 【R122】单击选中道/曲线就切换“当前目标道”，不再等到双击
        self.tree_tracks.currentItemChanged.connect(self._on_track_current)
        # 【R110】Delete 键直接删掉选中的曲线（道节点被选中时则删道）
        _del = QAction(self.tree_tracks)
        _del.setShortcut(QKeySequence.Delete)
        _del.triggered.connect(self._delete_selected_in_track_tree)
        self.tree_tracks.addAction(_del)
        tl.addWidget(self.tree_tracks, 1)
        # 【R110】两行按钮：编辑（曲线刻度/颜色、道名/宽度）与增删排序分开，窄面板也不挤
        row_edit = QHBoxLayout()
        for text, slot in (('编辑曲线…', self._edit_selected_curve),
                           ('编辑道…', self._edit_selected_track),
                           ('曲线填充…', self._fill_between_selected),
                           ('截止线…', self._edit_cutoff_selected)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row_edit.addWidget(b)
        row_edit.addStretch(1)
        tl.addLayout(row_edit)
        row = QHBoxLayout()
        for text, slot in (('删曲线', self._remove_selected_curve),
                           ('删道', self._remove_selected_track),
                           ('上移', lambda: self._move_track(-1)),
                           ('下移', lambda: self._move_track(1))):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        row.addStretch(1)
        tl.addLayout(row)
        self.nb.addTab(tab_tracks, '道与曲线')

        # 页签2：图头（版式设计 + 井信息字段）
        header_tabs = QTabWidget()
        self.header_design = QWidget()
        self.header_design.setLayout(QVBoxLayout())
        self.header_design.layout().setContentsMargins(2, 4, 2, 4)
        self._build_header_design(self.header_design)
        hs = QScrollArea()
        hs.setWidgetResizable(True)
        hs.setWidget(self.header_design)
        header_tabs.addTab(hs, '图头版式')

        self.header_area = QScrollArea()
        self.header_area.setWidgetResizable(True)
        self.header_frame = QWidget()
        self.header_frame.setLayout(QVBoxLayout())
        self.header_area.setWidget(self.header_frame)
        header_tabs.addTab(self.header_area, '井信息字段')
        # 【R125】页脚独立子页：只保留“显示/不显示”一个开关
        self.footer_design = QWidget()
        self.footer_design.setLayout(QVBoxLayout())
        self.footer_design.layout().setContentsMargins(2, 4, 2, 4)
        self._build_footer_design(self.footer_design)
        fs = QScrollArea()
        fs.setWidgetResizable(True)
        fs.setWidget(self.footer_design)
        header_tabs.addTab(fs, '页脚 footer')
        self.nb.addTab(header_tabs, '图头 / 页脚')

        # 页签3：读值
        tab_read = QWidget()
        rl = QVBoxLayout(tab_read)
        self.var_cursor = QLabel('深度游标：--')
        self.var_cursor.setStyleSheet('font-weight: bold;')
        rl.addWidget(self.var_cursor)
        self.tree_read = QTreeWidget()
        self.tree_read.setColumnCount(2)
        self.tree_read.setHeaderLabels(['曲线', '数值'])
        rl.addWidget(self.tree_read, 1)
        self.nb.addTab(tab_read, '深度读值')

        # 【R187】页签4：解释层（选中/改结论/改顶底/删除/存回 LAS）
        tab_layer = QWidget()
        ll = QVBoxLayout(tab_layer)
        tip = QLabel('双击行定位到该层；拖动图面层界改厚度，右键改结论。')
        tip.setWordWrap(True)
        tip.setStyleSheet('color:#666;')
        ll.addWidget(tip)
        self.table_layers = QTableWidget(0, 6)
        self.table_layers.setHorizontalHeaderLabels(
            ['层号', '顶深(m)', '底深(m)', '厚度(m)', '结论', '岩性'])
        try:
            self.table_layers.horizontalHeader().setSectionResizeMode(
                QHeaderView.ResizeToContents)
            self.table_layers.verticalHeader().setVisible(False)
        except Exception:
            pass
        self.table_layers.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table_layers.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table_layers.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table_layers.cellClicked.connect(self._on_layer_row_click)
        self.table_layers.cellDoubleClicked.connect(self._on_layer_row_double)
        ll.addWidget(self.table_layers, 1)
        row_l = QHBoxLayout()
        for text, slot in (('改结论…', self._layer_menu_label_dialog),
                           ('顶底…', self._layer_bounds_dialog),
                           ('删除', self._delete_selected_layer)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row_l.addWidget(b)
        row_l.addStretch(1)
        ll.addLayout(row_l)
        row_l2 = QHBoxLayout()
        for text, slot in (('全部重编号', self._renumber_layers_ui),
                           ('存回 LAS', self._save_layers_las),
                           ('重新读取', self._reload_layers)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row_l2.addWidget(b)
        row_l2.addStretch(1)
        ll.addLayout(row_l2)
        self.nb.addTab(tab_layer, '解释层')

        # 【R195】页签5：统计（当前深度窗口内的直方图 + 分位，定截止线用）
        tab_stat = QWidget()
        self._build_stats_panel(tab_stat)
        self.nb.addTab(tab_stat, '统计')

    # ------------------------------------------------------------------
    # 【R195】统计页签：当前窗口直方图 + P10/P50/P90（对齐 TechLog histogram）
    # ------------------------------------------------------------------
    def _build_stats_panel(self, parent):
        """右侧「统计」页签：不占道宽、不进版式，静态出图零影响。

        曲线分布随深度窗口实时重算；看到的分位可直接一键设为截止线，
        与「曲线截止线…」写同一份 CurveSpec.cutoffs。
        """
        lay = QVBoxLayout(parent)
        top = QHBoxLayout()
        self.cmb_stat_curve = QComboBox()
        self.cmb_stat_curve.setMinimumWidth(120)
        self.cmb_stat_curve.currentIndexChanged.connect(self.refresh_stats)
        top.addWidget(self.cmb_stat_curve, 1)
        self.chk_stat_log = QCheckBox('对数轴')
        self.chk_stat_log.toggled.connect(self.refresh_stats)
        top.addWidget(self.chk_stat_log)
        lay.addLayout(top)
        self.lbl_stat = QLabel('—')
        self.lbl_stat.setStyleSheet('color:#333;')
        self.lbl_stat.setWordWrap(True)
        lay.addWidget(self.lbl_stat)
        self.stat_fig = Figure(figsize=(3.4, 2.2), dpi=90)
        self.stat_canvas = FigureCanvasQTAgg(self.stat_fig)
        self.stat_canvas.setMinimumHeight(180)
        lay.addWidget(self.stat_canvas, 1)
        row = QHBoxLayout()
        for p in (10, 50, 90):
            b = QPushButton(f'P{p} 设截止')
            b.clicked.connect(lambda _c=False, q=p: self._apply_stat_cutoff(q))
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        hint = QLabel('统计范围 = 当前视图深度窗口；截止线只改作图，不改数据与成果。')
        hint.setStyleSheet('color:#777;')
        hint.setWordWrap(True)
        lay.addWidget(hint)

    def _stat_column(self) -> str:
        if not hasattr(self, 'cmb_stat_curve'):
            return ''
        return str(self.cmb_stat_curve.currentData() or '')

    def _refresh_stats_curve_list(self, keep: str = ''):
        """统计下拉：先按道序收集图上画着的数值曲线，再补变量目录（最多 400 条）。"""
        if not hasattr(self, 'cmb_stat_curve'):
            return
        keep = keep or self._stat_column()
        df = getattr(getattr(self, 'data', None), 'df', None)
        _cols = getattr(df, 'columns', None)
        cols = set(list(_cols)) if _cols is not None else set()
        items, seen = [], set()
        for t in (self.tracks or []):
            for c in (t.curves or []):
                if str(getattr(c, 'scale', '')) == 'qualitative':
                    continue
                col = str(getattr(c, 'column', '') or '')
                if not col or col in seen or (cols and col not in cols):
                    continue
                seen.add(col)
                items.append((f'{c.label or col}｜{t.name or t.id}', col))
        for it in (getattr(self, 'catalog', None) or []):
            col = str(getattr(it, 'column', '') or '')
            if not col or col in seen or getattr(it, 'is_array', False):
                continue
            if cols and col not in cols:
                continue
            seen.add(col)
            items.append((f'{col}｜{getattr(it, "family", "") or "目录"}', col))
            if len(items) >= 400:
                break
        self.cmb_stat_curve.blockSignals(True)
        self.cmb_stat_curve.clear()
        for text, col in items:
            self.cmb_stat_curve.addItem(text, col)
        idx = self.cmb_stat_curve.findData(keep) if keep else -1
        self.cmb_stat_curve.setCurrentIndex(idx if idx >= 0 else (0 if items else -1))
        self.cmb_stat_curve.blockSignals(False)
        self.refresh_stats()

    def refresh_stats(self, *_args):
        """按当前曲线 + 当前深度窗口重画直方图与分位（可在无 GUI 下直接调用）。"""
        if not hasattr(self, 'stat_canvas'):
            return None
        fig = self.stat_fig
        fig.clear()
        ax = fig.add_subplot(111)
        col = self._stat_column()
        df = getattr(getattr(self, 'data', None), 'df', None)
        self._stat_last = None
        if not col or df is None or col not in getattr(df, 'columns', ()):
            ax.set_axis_off()
            ax.text(0.5, 0.5, '（无曲线）', ha='center', va='center',
                    transform=ax.transAxes, fontsize=8, color='#999999')
            self.lbl_stat.setText('—')
            self.stat_canvas.draw_idle()
            return None
        depth = getattr(getattr(self, 'data', None), 'depth', None)
        vals = pd.to_numeric(df[col], errors='coerce').to_numpy(dtype=float)
        top = float(getattr(self.canvas, 'top', 0.0) or 0.0)
        bottom = float(getattr(self.canvas, 'bottom', 0.0) or 0.0)
        if depth is not None and len(depth) == vals.size and bottom != top:
            vals = vals[depth_window_slice(np.asarray(depth, dtype=float), top, bottom)]
        scale = 'log' if self.chk_stat_log.isChecked() else 'lin'
        st = curve_stats(vals, scale, bins=36)
        self._stat_last = {'column': col, 'stats': st, 'scale': scale}
        if st['n'] == 0:
            ax.set_axis_off()
            ax.text(0.5, 0.5, f'{col}\n（窗口内无有效值）', ha='center', va='center',
                    transform=ax.transAxes, fontsize=7.5, color='#999999')
            self.lbl_stat.setText(f'{col}：窗口内无有效值')
            self.stat_canvas.draw_idle()
            return st
        edges, counts = st['edges'], st['counts']
        try:
            if scale == 'log':
                ax.set_xscale('log')
            ax.bar(edges[:-1], counts, width=np.diff(edges), align='edge',
                   color='#4c98d6', edgecolor='white', linewidth=0.3)
        except Exception:
            pass
        for key, p, ccol in (('p10', 10, '#2ca02c'), ('p50', 50, '#1f77b4'),
                             ('p90', 90, '#d62728')):
            v = st.get(key)
            if v is None or not np.isfinite(v):
                continue
            try:
                ax.axvline(float(v), color=ccol, ls='--', lw=0.9)
                ax.text(float(v), 0.97, f'P{p}', transform=ax.get_xaxis_transform(),
                        ha='center', va='top', fontsize=5.5, color=ccol,
                        bbox=dict(fc='white', ec='none', pad=0.3, alpha=0.7))
            except Exception:
                pass
        try:
            ax.set_title(f'{col}｜{("对数" if scale == "log" else "线性")}分布', fontsize=7)
            ax.tick_params(labelsize=6, length=2)
            for s in ('top', 'right'):
                ax.spines[s].set_visible(False)
            fig.tight_layout(pad=0.4)
        except Exception:
            pass
        unit = ''
        try:
            cv = getattr(self, 'canvas', None)
            if cv is not None and hasattr(cv, '_curve_unit'):
                unit = cv._curve_unit(col)
        except Exception:
            unit = ''
        self.lbl_stat.setText(
            '%s n=%d｜均值 %.4g｜中位 %.4g｜P10 %.4g｜P90 %.4g｜范围 %.4g–%.4g%s'
            % (col, st['n'], st['mean'], st['median'], st['p10'], st['p90'],
               st['min'], st['max'], f'｜{unit}' if unit else ''))
        self.stat_canvas.draw_idle()
        return st

    def _schedule_stats(self):
        """视图变化后合并刷新：滚动一次只重算一次，不在每个像素上重画。"""
        if not hasattr(self, 'stat_canvas'):
            return
        t = getattr(self, '_stat_timer', None)
        if t is None:
            t = QTimer(self)
            t.setSingleShot(True)
            t.timeout.connect(self.refresh_stats)
            self._stat_timer = t
        t.start(150)

    def _apply_stat_cutoff(self, percentile):
        """把 P10/P50/P90 写成本轮曲线的截止线（值随当前窗口统计走）。"""
        st = getattr(self, '_stat_last', None)
        if not st:
            _qg.info('统计', '先在「统计」页签里选一条曲线（窗口内要有有效值）。', self)
            return
        key = {10: 'p10', 50: 'p50', 90: 'p90'}.get(int(percentile))
        val = (st.get('stats') or {}).get(key) if key else None
        if val is None or not np.isfinite(float(val)):
            _qg.info('统计', '当前窗口没有可用分位值。', self)
            return
        col = st['column']
        _t, spec = self._selected_curve_spec()
        if spec is None or str(spec.column) != str(col):
            spec = None
            for tt in (self.tracks or []):
                for c in (tt.curves or []):
                    if str(c.column) == str(col):
                        spec = c
                        break
                if spec is not None:
                    break
        if spec is None:
            _qg.info('统计', f'曲线 {col} 当前不在图上，先把它加到道里再设截止线。', self)
            return
        ccol = {10: '#2ca02c', 50: '#1f77b4', 90: '#d62728'}.get(int(percentile), '#d62728')
        cuts = list(getattr(spec, 'cutoffs', None) or [])
        cuts.append(cutoff_entry(float(val), ccol, 'none', '--',
                                 label=f'P{percentile}'))
        self._apply_cutoffs(spec, cuts)

    # ------------------------------------------------------------------
    # 【R122】图头版式编辑器（独立于道/曲线）
    # ------------------------------------------------------------------
    def _build_footer_design(self, parent):
        lay = parent.layout()
        lay.setSpacing(3)
        self.chk_footer = QCheckBox('显示页脚（把道头区复制到图底）')
        self.chk_footer.setChecked(False)
        self.chk_footer.toggled.connect(self._on_footer_enabled_toggled)
        lay.addWidget(self.chk_footer)
        note = QLabel('页脚不是文字：开启后把当前顶部道头区原样复制到图底；'
                      '刻度、曲线名、道名都跟着道头走。关闭时不占任何图面。')
        note.setWordWrap(True)
        note.setStyleSheet('color:#666;')
        lay.addWidget(note)
        self._sync_footer_editor()

    def _sync_footer_editor(self):
        b = getattr(self, 'footer_block', None)
        if b is None or not hasattr(self, 'chk_footer'):
            return
        self.chk_footer.blockSignals(True)
        self.chk_footer.setChecked(bool(b.enabled))
        self.chk_footer.blockSignals(False)

    def _on_footer_enabled_toggled(self, checked: bool):
        b = getattr(self, 'footer_block', None)
        if b is None:
            return
        b.enabled = bool(checked)
        self.canvas.set_footer_block(b)
        self._save_layout(silent=True)
        self._update_status('页脚已显示（道头区已复制到图底）' if checked
                            else '页脚已隐藏')

    def _build_header_design(self, parent):
        lay = parent.layout()
        lay.setSpacing(3)

        row = QHBoxLayout()
        self.chk_header = QCheckBox('显示图头')
        self.chk_header.setChecked(True)
        self.chk_header.toggled.connect(self._on_header_enabled_toggled)
        row.addWidget(self.chk_header)
        row.addWidget(QLabel('版式：'))
        self.cmb_header_style = QComboBox()
        self.cmb_header_style.addItem('快速图 表1–3', 'quicklook')
        self.cmb_header_style.addItem('综合图 LAS 信息区', 'composite')
        self.cmb_header_style.addItem('自定义', 'custom')
        self.cmb_header_style.setMinimumWidth(145)
        row.addWidget(self.cmb_header_style, 1)
        lay.addLayout(row)

        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(2)
        self.ed_header_title = QLineEdit()
        self.ed_header_subtitle = QLineEdit()
        self.ed_header_well = QLineEdit()
        self.ed_header_scale = QLineEdit()
        form.addRow('图名（可改）', self.ed_header_title)
        form.addRow('副标题（快速图居中，可空）', self.ed_header_subtitle)
        form.addRow('井名', self.ed_header_well)
        form.addRow('比例尺', self.ed_header_scale)
        lay.addLayout(form)

        row = QHBoxLayout()
        row.addWidget(QLabel('字号'))
        self.sp_header_font = QDoubleSpinBox()
        self.sp_header_font.setRange(4.0, 12.0)
        self.sp_header_font.setSingleStep(0.2)
        self.sp_header_font.setDecimals(1)
        self.sp_header_font.setFixedWidth(58)
        row.addWidget(self.sp_header_font)
        self.chk_header_border = QCheckBox('表格线')
        self.chk_header_border.setChecked(True)
        row.addWidget(self.chk_header_border)
        row.addStretch(1)
        lay.addLayout(row)

        row = QHBoxLayout()
        row.addWidget(QLabel('编辑表：'))
        self.cmb_header_section = QComboBox()
        self.cmb_header_section.setMinimumWidth(145)
        self.cmb_header_section.currentIndexChanged.connect(
            self._on_header_section_changed)
        row.addWidget(self.cmb_header_section, 1)
        for text, slot in (('加表', self._add_header_section),
                           ('删表', self._remove_header_section)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        lay.addLayout(row)

        self.header_table = QTableWidget(0, 2)
        self.header_table.setMinimumHeight(210)
        self.header_table.setAlternatingRowColors(False)
        lay.addWidget(self.header_table, 1)

        row = QHBoxLayout()
        for text, slot in (('+行', self._add_header_row),
                           ('-行', self._remove_header_row),
                           ('+列', self._add_header_col),
                           ('-列', self._remove_header_col)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)

        row = QHBoxLayout()
        b_rebuild = QPushButton('按版式从井信息重建')
        b_rebuild.clicked.connect(self._rebuild_header_from_info)
        b_apply = QPushButton('应用图头')
        b_apply.clicked.connect(self._apply_header_design)
        row.addWidget(b_rebuild, 1)
        row.addWidget(b_apply, 1)
        lay.addLayout(row)

        box = QLabel('图例（整块可换成图片）')
        box.setStyleSheet('font-weight:bold; color:#1f4e79;')
        lay.addWidget(box)
        self.chk_header_legend = QCheckBox('显示图例')
        self.chk_header_legend.setChecked(True)
        lay.addWidget(self.chk_header_legend)
        form2 = QFormLayout()
        form2.setContentsMargins(0, 0, 0, 0)
        form2.setSpacing(2)
        self.ed_legend_title = QLineEdit('LEGEND')
        self.ed_legend_items = QLineEdit()
        self.ed_legend_items.setPlaceholderText('逗号分隔，如 Sandstone,Shale,OIL,GAS')
        self.sp_legend_cols = QSpinBox()
        self.sp_legend_cols.setRange(1, 4)
        self.sp_legend_cols.setFixedWidth(52)
        form2.addRow('图例标题', self.ed_legend_title)
        form2.addRow('图例项', self.ed_legend_items)
        form2.addRow('分列', self.sp_legend_cols)
        lay.addLayout(form2)
        row = QHBoxLayout()
        self.ed_legend_image = QLineEdit()
        self.ed_legend_image.setPlaceholderText('留空=用色块图例；选择图片=整块替换')
        row.addWidget(self.ed_legend_image, 1)
        b_img = QPushButton('选择…')
        b_img.clicked.connect(self._pick_header_legend_image)
        row.addWidget(b_img)
        b_clr = QPushButton('清除')
        b_clr.clicked.connect(lambda: self.ed_legend_image.clear())
        row.addWidget(b_clr)
        lay.addLayout(row)
        note = QLabel('图头与道/曲线分离：换任何模板都不动图头；应用后随布局保存。')
        note.setWordWrap(True)
        note.setStyleSheet('color:#666;')
        lay.addWidget(note)
        self._sync_header_editor()

    def _on_header_enabled_toggled(self, checked: bool):
        b = getattr(self, 'header_block', None)
        if b is None:
            return
        b.enabled = bool(checked)
        self.canvas.set_header_block(b)
        self._save_layout(silent=True)
        self._update_status('图头已显示' if checked else '图头已隐藏（道头/曲线不受影响）')

    def _sync_header_editor(self):
        b = getattr(self, 'header_block', None)
        if b is None or not hasattr(self, 'chk_header'):
            return
        self.chk_header.blockSignals(True)
        self.chk_header.setChecked(bool(b.enabled))
        self.chk_header.blockSignals(False)
        i = self.cmb_header_style.findData(str(b.style))
        self.cmb_header_style.setCurrentIndex(max(i, 0))
        self.ed_header_title.setText(b.title)
        self.ed_header_subtitle.setText(b.subtitle)
        self.ed_header_well.setText(b.well_name)
        self.ed_header_scale.setText(b.scale)
        self.sp_header_font.setValue(float(b.font_size or 6.6))
        self.chk_header_border.setChecked(bool(b.show_border))
        self.chk_header_legend.setChecked(bool(b.legend_enabled))
        self.ed_legend_title.setText(b.legend_title)
        self.ed_legend_items.setText(','.join(b.legend_items or []))
        self.sp_legend_cols.setValue(max(int(b.legend_cols or 1), 1))
        self.ed_legend_image.setText(b.legend_image)
        self.cmb_header_section.blockSignals(True)
        self.cmb_header_section.clear()
        for k, s in enumerate(b.sections or []):
            self.cmb_header_section.addItem(s.title or f'表{k + 1}', k)
        self.cmb_header_section.blockSignals(False)
        self._header_prev_section = -1
        if b.sections:
            self.cmb_header_section.setCurrentIndex(0)
            self._load_header_section(0)
        else:
            self.header_table.setRowCount(0)
            self.header_table.setColumnCount(2)

    def _store_header_section(self, index=None):
        b = getattr(self, 'header_block', None)
        if b is None:
            return
        if index is None:
            index = self.cmb_header_section.currentIndex()
        if index < 0 or index >= len(b.sections):
            return
        rows = []
        for r in range(self.header_table.rowCount()):
            row = []
            for c in range(self.header_table.columnCount()):
                it = self.header_table.item(r, c)
                row.append(it.text() if it is not None else '')
            while row and row[-1] == '':
                row.pop()
            rows.append(row)
        b.sections[index].rows = rows
        # 【R165】表里增删行列后，越界的跨列合并直接丢弃，避免画出错位网格
        _ncol = max((len(r) for r in rows), default=0)
        _keep = []
        for m in (b.sections[index].merges or []):
            try:
                _er, _ec, _esp = int(m[0]), int(m[1]), int(m[2])
            except Exception:
                continue
            if 0 <= _er < len(rows) and 0 <= _ec < _ncol and _esp > 1 \
                    and _ec + _esp <= _ncol:
                _keep.append([_er, _ec, _esp])
        b.sections[index].merges = _keep

    def _load_header_section(self, index):
        b = getattr(self, 'header_block', None)
        if b is None or index < 0 or index >= len(b.sections):
            return
        sec = b.sections[index]
        ncol = max(sec.ncols(), 1)
        nrow = max(len(sec.rows), 1)
        self.header_table.blockSignals(True)
        self.header_table.clear()
        self.header_table.setColumnCount(ncol)
        self.header_table.setRowCount(nrow)
        self.header_table.setHorizontalHeaderLabels(
            [f'列{c + 1}' for c in range(ncol)])
        for r in range(nrow):
            row = sec.rows[r] if r < len(sec.rows) else []
            for c in range(ncol):
                self.header_table.setItem(
                    r, c, QTableWidgetItem(str(row[c]) if c < len(row) else ''))
        self.header_table.blockSignals(False)

    def _on_header_section_changed(self, idx):
        # 切换表前把上一张表的编辑内容存回
        prev = getattr(self, '_header_prev_section', -1)
        if prev >= 0 and prev != idx:
            self._store_header_section(prev)
        self._header_prev_section = int(idx)
        if idx >= 0:
            self._load_header_section(int(idx))

    def _add_header_section(self):
        b = getattr(self, 'header_block', None)
        if b is None:
            return
        self._store_header_section()
        b.sections.append(HeaderSectionSpec(
            title=f'表{len(b.sections) + 1}', rows=[['字段', '值']]))
        self._sync_header_editor()
        self.cmb_header_section.setCurrentIndex(len(b.sections) - 1)

    def _remove_header_section(self):
        b = getattr(self, 'header_block', None)
        if b is None:
            return
        idx = self.cmb_header_section.currentIndex()
        if idx < 0 or idx >= len(b.sections):
            return
        b.sections.pop(idx)
        self._sync_header_editor()

    def _add_header_row(self):
        ncol = max(self.header_table.columnCount(), 1)
        r = self.header_table.rowCount()
        self.header_table.insertRow(r)
        for c in range(ncol):
            self.header_table.setItem(r, c, QTableWidgetItem(''))

    def _remove_header_row(self):
        r = self.header_table.currentRow()
        if r < 0:
            r = self.header_table.rowCount() - 1
        if r >= 0:
            self.header_table.removeRow(r)

    def _add_header_col(self):
        c = self.header_table.columnCount()
        self.header_table.insertColumn(c)
        self.header_table.setHorizontalHeaderItem(c, QTableWidgetItem(f'列{c + 1}'))
        for r in range(self.header_table.rowCount()):
            if self.header_table.item(r, c) is None:
                self.header_table.setItem(r, c, QTableWidgetItem(''))

    def _remove_header_col(self):
        c = self.header_table.currentColumn()
        if c < 0:
            c = self.header_table.columnCount() - 1
        if c >= 0:
            self.header_table.removeColumn(c)

    def _pick_header_legend_image(self):
        p, _ = QFileDialog.getOpenFileName(
            self, '选择图例图片', '', '图片 (*.png *.jpg *.jpeg *.bmp *.tif *.tiff)')
        if p:
            self.ed_legend_image.setText(p)

    def _rebuild_header_from_info(self):
        style = self.cmb_header_style.currentData() or 'quicklook'
        kind = 'qlpt' if style == 'quicklook' else ('cmpt' if style == 'composite' else self.kind)
        self.header_block = default_header_block(
            self.data.info, kind, self.well_name,
            self.data.depth_unit or 'm',
            scale=self.ed_header_scale.text().strip() or '1:200')
        self.header_block.style = style
        self.canvas.set_header_block(self.header_block)
        self._sync_header_editor()
        self._save_layout(silent=True)
        self._update_status('已按井信息重建图头')

    def _apply_header_design(self):
        b = getattr(self, 'header_block', None)
        if b is None:
            b = HeaderBlockSpec()
            self.header_block = b
        self._store_header_section()
        b.enabled = self.chk_header.isChecked()
        b.style = self.cmb_header_style.currentData() or 'custom'
        b.title = self.ed_header_title.text().strip()
        if b.style == 'quicklook':
            b.title = b.title.upper()
            self.ed_header_title.setText(b.title)
        b.subtitle = self.ed_header_subtitle.text().strip()
        b.subtitle = self.ed_header_subtitle.text().strip()
        b.well_name = self.ed_header_well.text().strip()
        b.scale = self.ed_header_scale.text().strip()
        b.font_size = float(self.sp_header_font.value())
        b.show_border = self.chk_header_border.isChecked()
        b.legend_enabled = self.chk_header_legend.isChecked()
        b.legend_title = self.ed_legend_title.text().strip()
        b.legend_items = [s.strip() for s in self.ed_legend_items.text().split(',') if s.strip()]
        b.legend_cols = int(self.sp_legend_cols.value())
        b.legend_image = self.ed_legend_image.text().strip()
        b.auto_info = False                  # 手工版式优先，不再被 info 自动覆盖
        self.canvas.set_header_block(b)
        self._save_layout(silent=True)
        self._update_status('图头已应用并保存（独立于道/曲线，换模板不改）')

    # ------------------------------------------------------------------
    # 道配置
    # ------------------------------------------------------------------
    def _load_tracks(self, kind: str):
        """按模板解析道布局（与静态出图同源）。"""
        self.kind = kind
        tpl = _load_template(kind)
        df = self.data.df
        cols = list(df.columns) if df is not None else []
        flags = {
            'has_res_trad': bool(_any_col(cols, ['RT', 'LLD', 'MSFL', 'RTD', 'ILD'])),
            'has_res_array': bool(_any_col(cols, ['AT10', 'AT20', 'AT30', 'AT60', 'AT90',
                                                  'M2R1', 'AF10'])),
            'has_gas': bool(_any_col(cols, ['TG', 'C1TG', 'GAS', 'TOTAL_GAS'])),
            'has_nmr': bool(_any_col(cols, ['MBVM', 'MPHE', 'MPHS'])),
            'has_calib': bool(_any_col(cols, ['XRD_CAL', 'XRD_DOL', 'XRD_QTZ',
                                              'XRF_AL', 'CORE_LITH',
                                              'CALC_LIME_CO2', 'CALC_DOL_CO2'])),
        }
        fam_map = {it.column: it.family for it in self.catalog}
        if tpl:
            tracks = build_tracks(tpl, kind, flags, gas_track_width=1.0,
                                  available_columns=cols, column_family=fam_map)
        else:
            tracks = (default_quicklook_tracks(cols) if kind == 'qlpt'
                      else default_composite_tracks(cols))
        self.tracks = tracks
        self.canvas.set_tracks(self.tracks)
        self._refresh_track_tree()
        self._refresh_canvas_header()

    def _on_kind_changed(self, _idx=None):
        kind = 'qlpt' if self.cmb_kind.currentText() == '快速图版式' else 'cmpt'
        self._load_tracks(kind)
        self._update_status()

    def _refresh_track_tree(self):
        self.tree_tracks.blockSignals(True)
        self.tree_tracks.clear()
        target_item = None
        for t in self.tracks:
            # 道头可留空；深度道例外必须有名。左侧树用 ID 兜底保证可选中
            if t.name:
                label = t.name
            elif getattr(t, 'kind', '') == 'depth':
                label = TRACK_NAMES.get(t.id, t.id)
            else:
                label = f'（未命名）{t.id}'
            ti = QTreeWidgetItem([label, t.kind])
            ti.setData(0, Qt.UserRole, t.id)
            ti.setFlags(ti.flags() | Qt.ItemIsEnabled)
            for c in t.curves:
                # 【R189】有填充的曲线在树上标出对端，填充关系一眼可见
                _lab = c.label or c.column
                if getattr(c, 'fill_to_curve', ''):
                    _lab = f'{_lab} ⇄ {c.fill_to_curve}'
                elif getattr(c, 'fill_to', None) is not None:
                    _lab = f'{_lab} ⇄ {c.fill_to:g}'
                # 【R195】滤波与截止线在树上标出来，一眼看出"这条线被改过显示"
                if int(getattr(c, 'smooth', 0) or 0) > 1:
                    _m = 'm' if str(getattr(c, 'smooth_mode', 'mean')) == 'median' else ''
                    _lab = f'{_lab} ~{int(c.smooth)}{_m}'
                _cuts = normalize_cutoffs(getattr(c, 'cutoffs', None) or [])
                if _cuts:
                    _vals = '/'.join(f'{x["value"]:g}' for x in _cuts[:3])
                    _lab = f'{_lab} ✂{_vals}{"…" if len(_cuts) > 3 else ""}'
                ci = QTreeWidgetItem([_lab, c.scale])
                ci.setData(0, Qt.UserRole, c.column)
                ti.addChild(ci)
            ti.setExpanded(True)
            self.tree_tracks.addTopLevelItem(ti)
            if t.id == self._selected_track:
                target_item = ti
        # 没有有效选中道 → 默认第一条“曲线/气测”道，绝不默认岩性/深度道
        valid_ids = {t.id for t in self.tracks}
        if self._selected_track not in valid_ids:
            pick = next((t for t in self.tracks if t.kind in ('curve', 'gas')), None)
            self._selected_track = pick.id if pick is not None else (
                self.tracks[0].id if self.tracks else '')
        if target_item is None and self._selected_track:
            for i, t in enumerate(self.tracks):
                if t.id == self._selected_track:
                    target_item = self.tree_tracks.topLevelItem(i)
                    break
        if target_item is not None:
            self.tree_tracks.setCurrentItem(target_item)
        self.tree_tracks.blockSignals(False)
        if self.tracks:
            self.canvas.set_selected_track(self._selected_track)
        # 【R195】曲线增减/改道后，统计下拉跟着重建（保持当前选择）
        self._refresh_stats_curve_list()

    def _refresh_canvas_header(self):
        """图头 = 独立 HeaderBlockSpec（不跟道/曲线绑定）。"""
        unit = self.data.depth_unit or 'm'
        if getattr(self, 'header_block', None) is None:
            self.header_block = default_header_block(
                self.data.info, self.kind, self.well_name, unit)
        elif getattr(self.header_block, 'auto_info', True):
            # 井信息改过 → 重生成默认表；手工版式（auto_info=False）保持不动
            self.header_block = default_header_block(
                self.data.info, self.kind, self.well_name, unit,
                scale=getattr(self.header_block, 'scale', ''))
        self.canvas.footer_block = self.footer_block
        self.canvas.set_header_block(self.header_block)
        if hasattr(self, 'cmb_header_section'):
            self._sync_header_editor()
        self._sync_footer_editor()

    # ------------------------------------------------------------------
    # 曲线目录
    # ------------------------------------------------------------------
    def _refresh_catalog(self):
        """【R172】只重建目录数据与左树里的曲线列表（不再有独立曲线面板）。"""
        self.catalog = build_catalog(self.data)
        if getattr(self, 'canvas', None) is not None:
            self.canvas.catalog = self.catalog      # 道头取单位用
        self._refresh_nav_curves()
        # 【R195】目录变了统计下拉也要跟着变
        self._refresh_stats_curve_list()

    def _refresh_nav_curves(self):
        """把本井全部曲线挂到当前井节点下，按族分组，可直接拖到画布。"""
        if not hasattr(self, 'nav_tree'):
            return
        wi = getattr(self, '_nav_well_items', {}).get(
            str(getattr(getattr(self, 'data', None), 'well_name', '') or ''))
        if wi is None:
            return
        # 先摘掉旧的曲线组，避免重复
        for k in range(wi.childCount() - 1, -1, -1):
            ch = wi.child(k)
            if ch.text(1) in ('曲线', '曲线组'):
                wi.removeChild(ch)
        groups = catalog_groups(self.catalog)
        gi = QTreeWidgetItem([f'曲线（{len(self.catalog)}）', '曲线组'])
        gi.setFlags(gi.flags() & ~Qt.ItemIsSelectable)
        for gname, items in groups:
            gnode = QTreeWidgetItem([gname, '族'])
            gnode.setFlags(gnode.flags() & ~Qt.ItemIsSelectable)
            for it in items:
                ci = QTreeWidgetItem([it.column, it.unit])
                ci.setData(0, Qt.UserRole + 1, it.column)
                ci.setToolTip(0, f'{it.display}（{gname}）拖到图面即加曲线')
                self._curve_item_map[id(ci)] = it
                gnode.addChild(ci)
            gi.addChild(gnode)
        wi.insertChild(0, gi)

    def _current_curve_item(self):
        cur = self.nav_tree.currentItem() if hasattr(self, 'nav_tree') else None
        if cur is None:
            return None
        return self._curve_item_map.get(id(cur))

    def _curve_item_by_column(self, column: str):
        for it in self.catalog:
            if it.column == column:
                return it
        # 【R91】项目树拖入的折叠列（T2_DIST[3] 等宽表 bin 列）→ 命中对应二维条目
        m = re.match(r'^(.+)\[\d+\]$', column)
        if m:
            for it in self.catalog:
                if it.is_array and it.array_key == m.group(1):
                    return it
        return None

    def _current_track_id(self) -> str:
        if self._selected_track:
            return self._selected_track
        for t in self.tracks:
            if t.kind == 'curve':
                return t.id
        return self.tracks[0].id if self.tracks else ''

    # ------------------------------------------------------------------
    # 拖放（Qt 原生 DnD）：曲线目录 → 画布
    # ------------------------------------------------------------------
    def _on_drop(self, column: str, track_id: str):
        """画布 dropEvent 回调：把拖入的曲线加入落点所在道。"""
        item = self._curve_item_by_column(column)
        if item is None:
            # 【R91】目录未收录的列（如项目树拖入、库中被 muted 过滤）按变量库
            # 语义现场构造条目，保证"拖进来就能成图"，不静默丢弃。
            item = _ad_hoc_curve_item(column)
        if item is None:
            return
        tid = track_id or self._current_track_id()
        if not tid:
            return
        t = next((x for x in self.tracks if x.id == tid), None)
        if t is not None:
            kind = getattr(t, 'kind', 'curve')
            if not item.is_array and kind in ('lithology', 'interpretation', 'profile', 'depth'):
                self._update_status(
                    f'「{t.name}」是{({"lithology": "岩性", "interpretation": "解释结论", "profile": "剖面", "depth": "深度"}).get(kind, kind)}道，'
                    '不接收普通曲线；请选中曲线道，或右键在该道前后插入曲线道')
                return
            if item.is_array and kind in ('lithology', 'interpretation', 'profile', 'depth'):
                self._update_status(
                    f'「{t.name}」是{({"lithology": "岩性", "interpretation": "解释结论", "profile": "剖面", "depth": "深度"}).get(kind, kind)}道，'
                    '不接收二维数据；请右键插入二维数据道')
                return
            if item.is_array and kind == 'gas':
                self._update_status(f'「{t.name}」是气测道，不接收二维数据；请右键插入二维数据道')
                return
            if not item.is_array and kind in ('nmr', 'waveform', 'image'):
                self._update_status(f'「{t.name}」是二维数据道，一维曲线请选中曲线道')
                return
        self._add_curve_to_track(item, tid)

    def _on_drop_dataset(self, payload: str, track_id: str = ''):
        """【R94】把项目树里整份数据（测井 LAS / 气测 LAS…）拖进绘图区。

        缺的通道先按深度插值合并到当前井数据，再逐条加进道 —— 不用先跑解释
        就能把井数据拖成图。合并只针对**拖进来的这一份文件**，不改变该井
        测井/气测的唯一数据源，避免多源冲突。
        """
        import json as _json
        try:
            info = _json.loads(payload or '{}')
        except Exception:
            return
        path = str(info.get('path') or '')
        if not path or not os.path.exists(path):
            self.status.setText('拖入的数据文件不存在：%s' % path)
            return
        cols = [str(c) for c in (info.get('columns') or [])]
        if not cols:
            cols = self._source_las_columns(path)
        if not cols:
            return
        missing = [c for c in cols if c not in self.data.columns]
        if missing:
            if not self._merge_las_columns(path, missing):
                return
        tid = track_id or self._current_track_id()
        # 整份数据可能带几十上百条曲线，一股脑塞进一个道没法看：
        # 默认只放前 8 条，其余请从树里按族/单曲线拖。
        if len(cols) > 8:
            self.status.setText('该数据有 %d 条曲线，先放入前 8 条（其余可单独拖入）'
                                % len(cols))
            cols = cols[:8]
        for c in cols:
            if c not in self.data.columns:
                continue
            # 非数值列（'#DIV/0!'、'-' 之类）先转数字，否则画图会抛 ValueError
            try:
                import pandas as pd
                if str(self.data.df[c].dtype) == 'object':
                    self.data.df[c] = pd.to_numeric(self.data.df[c], errors='coerce')
            except Exception:
                pass
            self._on_drop(c, tid)

    _DEPTH_NAMES = ('DEPT', 'DEPTH', 'MD', 'INDEX', 'TVD', 'TVDSS')

    def _source_las_columns(self, path: str) -> list[str]:
        """读一份 LAS 的曲线名（去掉深度列）。"""
        if os.path.splitext(path)[1].lower() not in ('.las', '.las2'):
            self.status.setText('该文件不是 LAS：%s（表格请走气测解释页读取）'
                                % os.path.basename(path))
            return []
        try:
            las = read_las_sanitized(path)
        except Exception as e:
            self.status.setText('LAS 读取失败：%s（%s）' % (os.path.basename(path), e))
            return []
        return [str(c) for c in las.keys()
                if str(c).upper() not in self._DEPTH_NAMES]

    def _merge_las_columns(self, path: str, need: list[str]) -> bool:
        """把 LAS 里缺的曲线按深度插值并入当前数据（返回是否成功）。"""
        import numpy as np
        try:
            import pandas as pd
            las = read_las_sanitized(path)
            df = las.df().reset_index()
        except Exception as e:
            self.status.setText('LAS 读取失败：%s（%s）' % (os.path.basename(path), e))
            return False
        if df is None or len(df) == 0:
            return False
        dcol = next((c for c in df.columns
                     if str(c).upper() in self._DEPTH_NAMES), None)
        if dcol is None:
            self.status.setText('LAS 里找不到深度列，无法对齐：%s' % os.path.basename(path))
            return False
        # 气测 LAS 里常见 '#DIV/0!' / '-' 之类的非数值，先统一转数字（非法置 NaN），
        # 否则画图时 to_numpy(float) 会直接抛 ValueError。
        for c in df.columns:
            if c == dcol:
                continue
            df[c] = pd.to_numeric(df[c], errors='coerce')
        if self.data.df is None or len(getattr(self.data, 'depth', [])) == 0:
            # 当前窗口本来没有数据：直接用这份 LAS
            self.data.df = df
            self.data.depth = np.asarray(pd.to_numeric(df[dcol], errors='coerce'),
                                         dtype=float)
            self.data.note = '数据来自拖入的 %s' % os.path.basename(path)
            self._refresh_catalog()
            self.canvas.set_well_data(self.data)
            return True
        src_d = np.asarray(pd.to_numeric(df[dcol], errors='coerce'), dtype=float)
        order = np.argsort(src_d)
        src_d = src_d[order]
        tgt = np.asarray(self.data.depth, dtype=float)
        added = 0
        for c in need:
            if c not in df.columns:
                continue
            vals = np.asarray(pd.to_numeric(df[c], errors='coerce'), dtype=float)[order]
            good = np.isfinite(vals) & np.isfinite(src_d)
            if good.sum() < 2:
                continue
            self.data.df[c] = np.interp(tgt, src_d[good], vals[good])
            added += 1
        if not added:
            self.status.setText('拖入的 %s 没有可用的新通道' % os.path.basename(path))
            return False
        self._refresh_catalog()
        self.canvas.set_well_data(self.data)
        self.status.setText('已并入 %d 条通道：%s' % (added, os.path.basename(path)))
        return True

    def _on_tree_double(self, item=None, column=0):
        ci = self._curve_item_map.get(id(item)) if item is not None else self._current_curve_item()
        if ci is not None:
            self._add_curve_to_track(ci, self._current_track_id())

    def _add_selected_to_track(self):
        item = self._current_curve_item()
        if item is None:
            _qg.info('提示', '请先在左侧选中一条曲线', self)
            return
        self._add_curve_to_track(item, self._current_track_id())

    def _add_selected_new_track(self):
        item = self._current_curve_item()
        if item is None:
            _qg.info('提示', '请先在左侧选中一条曲线', self)
            return
        tid = f'CUSTOM_{len(self.tracks) + 1}'
        is2d = bool(item and getattr(item, 'is_array', False))
        self.canvas.add_track(tid, name=(item.label if item and is2d else
                                         f'自定义道 {len(self.tracks) + 1}'),
                              width=1.6 if is2d else 1.0,
                              kind=(item.kind if item and is2d else 'curve'))
        self.tracks = self.canvas.tracks
        self._add_curve_to_track(item, tid)
        self._refresh_track_tree()

    def _add_curve_to_track(self, item: CurveItem, track_id: str):
        if getattr(item, 'is_array', False):
            kind = item.kind if item.kind in ('nmr', 'waveform', 'image') else 'nmr'
            ok = self.canvas.set_array(track_id, item.array_key or item.column, kind=kind)
            self.tracks = self.canvas.tracks
            if ok:
                self._refresh_track_tree()
                self._update_status(f'已把二维数据「{item.column}」加入 {track_id}')
            else:
                self._update_status(f'二维数据「{item.column}」加入失败')
            return
        color = suggest_curve_color(self.catalog, item.column)
        scale = suggest_scale(self.catalog, item.column)
        # 【R96】变量库里登记的刻度范围 → 直接作为该曲线显示范围（未登记则自动）
        try:
            xmin, xmax = vc.variable_range(item.column)
        except Exception:
            xmin, xmax = None, None
        ok = self.canvas.add_curve(track_id, item.column, color=color, scale=scale,
                                   xmin=xmin, xmax=xmax)
        self.tracks = self.canvas.tracks
        if ok:
            self._refresh_track_tree()
            self._update_status(f'已把曲线「{item.column}」加入 {track_id}')
        else:
            self._update_status(f'曲线「{item.column}」已在 {track_id} 中')

    # ------------------------------------------------------------------
    # 道与曲线增删
    # ------------------------------------------------------------------
    def _remove_selected_curve(self):
        cur = self.tree_tracks.currentItem()
        if cur is None:
            return
        parent = cur.parent()
        if parent is None:
            return
        track_id = self._track_id_by_tree_item(parent)
        # 【R110】曲线节点第 0 列存的是**列名**（UserRole），显示名可能带标签，
        # 删曲线必须按列名删，否则"点了没反应"。
        column = str(cur.data(0, Qt.UserRole) or '') or cur.text(0)
        if track_id and self.canvas.remove_curve(track_id, column):
            self.tracks = self.canvas.tracks
            self._refresh_track_tree()
            self._update_status(f'已删除曲线「{column}」')

    def _delete_selected_in_track_tree(self):
        """Delete 键：选中曲线→删曲线，选中道→删道。"""
        cur = self.tree_tracks.currentItem()
        if cur is None:
            self._update_status('请先在「道与曲线」里选中要删除的曲线或道')
            return
        if cur.parent() is None:
            self._remove_selected_track()
        else:
            self._remove_selected_curve()

    def _remove_selected_track(self):
        cur = self.tree_tracks.currentItem()
        if cur is None:
            return
        if cur.parent() is not None:
            self._remove_selected_curve()
            return
        track_id = self._track_id_by_tree_item(cur)
        if track_id and self.canvas.remove_track(track_id):
            self.tracks = self.canvas.tracks
            self._refresh_track_tree()

    # ------------------------------------------------------------------
    # 【R189】两曲线之间填充：选两条曲线 → 五种样式（对齐 TechLog fill）
    # ------------------------------------------------------------------
    def _selected_curve_items(self) -> list:
        """按树顺序取选中的曲线节点 → [(track_id, column)]。"""
        out = []
        try:
            items = self.tree_tracks.selectedItems()
        except Exception:
            items = []
        for it in items:
            if it.parent() is None:
                continue
            tid = self._track_id_by_tree_item(it.parent())
            col = str(it.data(0, Qt.UserRole) or '') or it.text(0)
            if tid and col:
                out.append((tid, str(col)))
        return out

    def _fill_between_selected(self):
        """选中同一道两条曲线（如 BS 与 CALI）→ 打开填充设置对话框。"""
        pairs = self._selected_curve_items()
        cur = self.tree_tracks.currentItem()
        if cur is not None and cur.parent() is not None:
            tid0 = self._track_id_by_tree_item(cur.parent())
            col0 = str(cur.data(0, Qt.UserRole) or '') or cur.text(0)
            if all(p != (tid0, str(col0)) for p in pairs):
                pairs = [(tid0, str(col0))] + pairs
        if len(pairs) < 2:
            # 只选中一条时：以它为 A，取同道的下一条曲线作对端
            if pairs:
                t = next((x for x in self.tracks if x.id == pairs[0][0]), None)
                if t is not None:
                    a = pairs[0][1]
                    nxt = next((c.column for c in t.curves if c.column != a), '')
                    if nxt:
                        pairs = [(t.id, a), (t.id, nxt)]
            if len(pairs) < 2:
                _qg.info('曲线填充',
                         '请先在「道与曲线」里按住 Ctrl 选中同一道里的两条曲线'
                         '（例如井径道里的 BS 与 CALI），再点「曲线填充…」。', self)
                return
        if len({p[0] for p in pairs}) > 1:
            _qg.info('曲线填充', '两条曲线必须在同一条道里才能填充。', self)
            return
        tid = pairs[0][0]
        t = next((x for x in self.tracks if x.id == tid), None)
        if t is None:
            return
        order = {c.column: i for i, c in enumerate(t.curves)}
        pairs.sort(key=lambda p: order.get(p[1], 999))
        ca, cb = pairs[0][1], pairs[1][1]
        spec_a = next((c for c in t.curves if c.column == ca), None)
        if spec_a is None:
            return
        others = [cb] + [c.column for c in t.curves if c.column not in (ca, cb)]
        dlg = _CurveFillDialog(self, spec_a, others=others,
                               curves_all=[c.column for c in t.curves])
        if dlg.exec_() != QDialog.Accepted:
            return
        dlg.apply_to(spec_a)
        self.canvas.set_tracks(self.tracks)
        self._refresh_track_tree()
        self._refresh_canvas_header()
        self._save_layout(silent=True)
        self._update_status('填充已设置：%s ⇄ %s（%s）' % (
            spec_a.label or spec_a.column,
            spec_a.fill_to_curve or f'常量边 {spec_a.fill_to}',
            TrackCanvas._FILL_MODE_CN.get(spec_a.fill_mode, spec_a.fill_mode)))

    # ------------------------------------------------------------------
    # 【R195】截止线：所选曲线的 cutoff 列表（对话框 / 一键清除）
    # ------------------------------------------------------------------
    def _selected_curve_spec(self):
        """当前选中的曲线 CurveSpec：树里选中的曲线节点优先，其次当前道首条。"""
        pairs = self._selected_curve_items()
        cur = self.tree_tracks.currentItem()
        if cur is not None and cur.parent() is not None:
            tid = self._track_id_by_tree_item(cur.parent())
            col = str(cur.data(0, Qt.UserRole) or '') or cur.text(0)
            if tid and col:
                pairs = [(tid, str(col))] + [p for p in pairs if p != (tid, str(col))]
        for tid, col in pairs:
            t = next((x for x in self.tracks if x.id == tid), None)
            if t is not None:
                spec = next((c for c in t.curves if c.column == col), None)
                if spec is not None:
                    return t, spec
        t = next((x for x in self.tracks if x.id == self._current_track_id()), None)
        if t is not None and t.curves:
            return t, t.curves[0]
        return None, None

    def _edit_cutoff_selected(self):
        t, spec = self._selected_curve_spec()
        if spec is None:
            _qg.info('截止线', '请先在「道与曲线」里选中一条曲线，再设截止线。', self)
            return
        if str(getattr(spec, 'scale', '')) == 'qualitative':
            _qg.info('截止线', '定性色块曲线没有数值刻度，不能设截止线。', self)
            return
        dlg = _CutoffDialog(self, getattr(spec, 'cutoffs', None) or [],
                            column=spec.label or spec.column,
                            scale=str(getattr(spec, 'scale', 'lin') or 'lin'))
        if dlg.exec_() != QDialog.Accepted:
            return
        self._apply_cutoffs(spec, dlg.cutoffs())

    def _clear_cutoff_selected(self):
        t, spec = self._selected_curve_spec()
        if spec is None:
            return
        if not (getattr(spec, 'cutoffs', None) or []):
            self._update_status('所选曲线本来就没有截止线')
            return
        self._apply_cutoffs(spec, [])

    def _apply_cutoffs(self, spec, cutoffs):
        """写回截止线 → 重绘 → 落盘（布局/模板带着走）。"""
        spec.cutoffs = normalize_cutoffs(cutoffs)
        self.canvas.set_tracks(self.tracks)
        self._refresh_track_tree()
        self._save_layout(silent=True)
        if spec.cutoffs:
            self._update_status('截止线已设置：%s｜%s' % (
                spec.label or spec.column,
                '、'.join(f'{c["value"]:g}' for c in spec.cutoffs)))
        else:
            self._update_status('已清除截止线：%s' % (spec.label or spec.column))
        try:
            self.refresh_stats()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # 【R191】密度-中子交会：标准叠加刻度（DEN 1.95–2.95 / CNL 45→-15）
    # ------------------------------------------------------------------
    def _dn_kind(self, column: str) -> str:
        return dn_family(column)

    def _column_max(self, column: str):
        """该曲线全井最大值（用于判断中子是百分数还是小数刻度）。"""
        try:
            df = self.canvas.well_data.df
            if df is None or column not in df.columns:
                return None
            v = pd.to_numeric(df[column], errors='coerce').to_numpy(dtype=float)
            v = v[np.isfinite(v)]
            return float(np.nanmax(v)) if v.size else None
        except Exception:
            return None

    def _apply_dn_overlay(self, t, set_fill: bool = False) -> str:
        """把道里的密度、中子两条曲线套成 TechLog 标准叠加刻度；返回说明文本。"""
        den = next((c for c in t.curves if self._dn_kind(c.column) == 'den'), None)
        neu = next((c for c in t.curves if self._dn_kind(c.column) == 'neu'), None)
        if den is None or neu is None:
            return ''
        den.scale, den.xmin, den.xmax = 'lin', 1.95, 2.95
        mx = self._column_max(neu.column)
        pct = mx is not None and mx > 1.5          # 0–60% 刻度 vs 0–1 小数刻度
        neu.scale = 'lin'
        neu.xmin, neu.xmax = (45.0, -15.0) if pct else (0.45, -0.15)
        den.x0, den.x1 = 0.0, 1.0                  # 交会道必须整道叠绘
        neu.x0, neu.x1 = 0.0, 1.0
        if set_fill:
            den.fill_to_curve = str(neu.column)
            den.fill_mode = 'cross'                # 密度左于中子=气（红），右于=水（蓝）
            den.fill_color = '#1e88e5'
            den.fill_color2 = '#e53935'
            den.fill_alpha = 0.35
        return '%s %g→%g / %s %g→%g（%s刻度）' % (
            den.column, den.xmin, den.xmax, neu.column, neu.xmin, neu.xmax,
            '百分数' if pct else '小数')

    def _apply_dn_overlay_cmd(self):
        """道菜单：对目标道套标准叠加刻度并建立密度-中子交会填充。"""
        tid = str(getattr(self, '_selected_track', '') or '')
        t = next((x for x in self.tracks if x.id == tid), None)
        if t is None or not (self._dn_kind_of_track(t)):
            t = next((x for x in self.tracks if self._dn_kind_of_track(x)), None)
        if t is None:
            _qg.info('密度-中子交会',
                     '当前图里没有同时含密度（DEN/RHOB）与中子（CNL/NPHI）的道。'
                     '先把这两条曲线放进同一条道，再执行本命令。', self)
            return
        note = self._apply_dn_overlay(t, set_fill=True)
        self.canvas.set_tracks(self.tracks)
        self._refresh_track_tree()
        self._refresh_canvas_header()
        self._save_layout(silent=True)
        self._update_status('已套用密度-中子交会：%s' % note)

    def _dn_kind_of_track(self, t) -> bool:
        kinds = {self._dn_kind(c.column) for c in (getattr(t, 'curves', []) or [])}
        return 'den' in kinds and 'neu' in kinds

    def _edit_fill_for(self, track_id: str, column: str, partner: str = '') -> bool:
        """【R191】按"某条曲线"打开它的填充设置（道头填充行点击走这里）。"""
        t = next((x for x in self.tracks if x.id == track_id), None)
        if t is None:
            return False
        spec_a = next((c for c in t.curves if str(c.column) == str(column)), None)
        if spec_a is None:
            return False
        others = [str(c.column) for c in t.curves if str(c.column) != str(column)]
        if partner and partner not in others:
            others.insert(0, str(partner))
        if not others:
            _qg.info('曲线填充', '这条道里只有一条曲线，先加第二条曲线再填充。', self)
            return False
        dlg = _CurveFillDialog(self, spec_a, others=others,
                               curves_all=[str(c.column) for c in t.curves])
        if dlg.exec_() != QDialog.Accepted:
            return False
        dlg.apply_to(spec_a)
        # 密度填到中子（或反之）且两条都没设刻度 → 自动套标准叠加刻度，
        # 否则 g/cc 与 % 两个量纲各自铺满道宽，填出来必然是一片糊
        note = ''
        other = str(getattr(spec_a, 'fill_to_curve', '') or '')
        if other:
            b = next((c for c in t.curves if str(c.column) == other), None)
            ka, kb = self._dn_kind(spec_a.column), self._dn_kind(other)
            all_auto = all(c.xmin is None and c.xmax is None for c in (spec_a, b) if c is not None)
            if b is not None and ka and kb and ka != kb and all_auto:
                note = self._apply_dn_overlay(t)
        self.canvas.set_tracks(self.tracks)
        self._refresh_track_tree()
        self._refresh_canvas_header()
        self._save_layout(silent=True)
        msg = '填充已设置：%s ⇄ %s（%s）' % (
            spec_a.label or spec_a.column,
            spec_a.fill_to_curve or f'常量边 {spec_a.fill_to}',
            TrackCanvas._FILL_MODE_CN.get(spec_a.fill_mode, spec_a.fill_mode))
        if note:
            msg += '；已自动套用密度-中子标准叠加刻度 ' + note
        self._update_status(msg)
        return True

    def _on_fill_row_click(self, track_id: str, column: str):
        """道头填充行左键 → 直接改这条填充。"""
        self._edit_fill_for(track_id, column)

    def _on_fill_row_menu(self, track_id: str, column: str, global_pos):
        """道头填充行右键 → 换方式 / 编辑 / 清除。"""
        t = next((x for x in self.tracks if x.id == track_id), None)
        spec = next((c for c in (t.curves if t else []) if str(c.column) == str(column)), None)
        if spec is None:
            return
        m = QMenu(self)
        m.addAction('编辑填充…', lambda: self._edit_fill_for(track_id, column))
        m.addSeparator()
        cur = str(getattr(spec, 'fill_mode', 'solid') or 'solid').lower()
        for text, val in _CurveFillDialog.MODES:
            act = m.addAction(text)
            act.setCheckable(True)
            act.setChecked(val == cur)

            def _pick(_c=False, v=val):
                spec.fill_mode = v
                self.canvas.set_tracks(self.tracks)
                self._refresh_canvas_header()
                self._save_layout(silent=True)
                self._update_status('填充方式已改为：%s' %
                                    TrackCanvas._FILL_MODE_CN.get(v, v))
            act.triggered.connect(_pick)
        m.addSeparator()
        act_clr = m.addAction('清除该填充')

        def _clr():
            spec.fill_to = None
            spec.fill_to_curve = ''
            self.canvas.set_tracks(self.tracks)
            self._refresh_track_tree()
            self._refresh_canvas_header()
            self._save_layout(silent=True)
            self._update_status('已清除该填充')
        act_clr.triggered.connect(_clr)
        m.exec_(global_pos)

    def _on_pair_row_click(self, track_id: str, column: str):
        """【R192】道头交会合并行左键 → 改两套刻度 + 填充。"""
        self._edit_dn_pair(track_id, column)

    def _edit_dn_pair(self, track_id: str, column: str) -> bool:
        t = next((x for x in self.tracks if x.id == track_id), None)
        if t is None:
            return False
        a, b = self.canvas._header_pair(t)
        if a is None or str(a.column) != str(column):
            a = next((c for c in t.curves if str(c.column) == str(column)), None)
            b = self.canvas._fill_partner_spec(
                t, str(getattr(a, 'fill_to_curve', '') or '')) if a is not None else None
        if a is None or b is None:
            _qg.info('密度-中子交会',
                     '这条道里没有成对的密度（DEN/RHOB）与中子（CNL/NPHI）曲线。',
                     self)
            return False
        dlg = _DnOverlayDialog(self, a, b)
        if dlg.exec_() != QDialog.Accepted:
            return False
        dlg.apply_to(a, b)
        self.canvas.set_tracks(self.tracks)
        self._refresh_track_tree()
        self._refresh_canvas_header()
        self._save_layout(silent=True)
        self._update_status('交会刻度已更新：%s %g→%g / %s %g→%g' % (
            a.column, a.xmin, a.xmax, b.column, b.xmin, b.xmax))
        return True

    def _on_pair_row_menu(self, track_id: str, column: str, global_pos):
        """【R192】交会合并行右键 → 刻度设置 / 填充方式 / 清除 / 拆开。"""
        t = next((x for x in self.tracks if x.id == track_id), None)
        if t is None:
            return
        a, b = self.canvas._header_pair(t)
        if a is None:
            a = next((c for c in t.curves if str(c.column) == str(column)), None)
            b = self.canvas._fill_partner_spec(
                t, str(getattr(a, 'fill_to_curve', '') or '')) if a is not None else None
        if a is None or b is None:
            return
        m = QMenu(self)
        m.addAction('交会刻度与填充…', lambda: self._edit_dn_pair(track_id, str(column)))
        m.addSeparator()
        cur = str(getattr(a, 'fill_mode', 'cross') or 'cross').lower()
        for text, val in _CurveFillDialog.MODES:
            act = m.addAction(text)
            act.setCheckable(True)
            act.setChecked(val == cur)

            def _pick(_c=False, v=val):
                a.fill_mode = v
                self.canvas.set_tracks(self.tracks)
                self._refresh_canvas_header()
                self._save_layout(silent=True)
                self._update_status('填充方式已改为：%s' %
                                    TrackCanvas._FILL_MODE_CN.get(v, v))
            act.triggered.connect(_pick)
        m.addSeparator()

        def _clear():
            a.fill_to = None
            a.fill_to_curve = ''
            self.canvas.set_tracks(self.tracks)
            self._refresh_track_tree()
            self._refresh_canvas_header()
            self._save_layout(silent=True)
            self._update_status('已清除交会填充（两条曲线恢复各自刻度行）')
        m.addAction('拆开：清除交会填充', _clear)
        m.exec_(global_pos)

    def _clear_fill_selected(self):
        """清除选中曲线（当前曲线）上的填充。"""
        pairs = self._selected_curve_items()
        cur = self.tree_tracks.currentItem()
        if cur is not None and cur.parent() is not None:
            tid0 = self._track_id_by_tree_item(cur.parent())
            col0 = str(cur.data(0, Qt.UserRole) or '') or cur.text(0)
            if (tid0, str(col0)) not in pairs:
                pairs = [(tid0, str(col0))] + pairs
        n = 0
        for tid, col in pairs:
            t = next((x for x in self.tracks if x.id == tid), None)
            spec = next((c for c in (t.curves if t else []) if c.column == col), None)
            if spec is None:
                continue
            if spec.fill_to is None and not spec.fill_to_curve:
                continue
            spec.fill_to = None
            spec.fill_to_curve = ''
            n += 1
        if not n:
            self._update_status('所选曲线没有填充可清除')
            return
        self.canvas.set_tracks(self.tracks)
        self._refresh_track_tree()
        self._save_layout(silent=True)
        self._update_status(f'已清除 {n} 条曲线的填充')

    def _edit_selected_curve(self):
        """【R110】编辑选中曲线：显示名/颜色/线型/刻度类型/左右刻度/填充。"""
        cur = self.tree_tracks.currentItem()
        if cur is None or cur.parent() is None:
            _qg.info('提示', '请先在「道与曲线」里选中一条曲线', self)
            return
        track_id = self._track_id_by_tree_item(cur.parent())
        column = str(cur.data(0, Qt.UserRole) or '') or cur.text(0)
        self._edit_curve_dialog(track_id, column)

    def _on_header_click(self, track_id: str):
        """点道头带 → 直接打开该道属性编辑（有曲线先编辑第一条曲线的刻度）。"""
        t = next((x for x in self.tracks if x.id == track_id), None)
        if t is None:
            return
        # 【R122】点道头即选中该道：随后拖曲线进来不会落到邻近道
        self._selected_track = track_id
        self.canvas.set_selected_track(track_id)
        self._update_status(f'当前目标道：{t.name}')
        if t.curves:
            self._edit_curve_dialog(track_id, t.curves[0].column)
        else:
            self._edit_track_dialog(track_id)

    # ------------------------------------------------------------------
    # 【R117】道右键菜单：之前/之后插入道、删除道
    # ------------------------------------------------------------------
    _TRACK_MENU_TYPES = (
        ('常规曲线道', 'curve', 1.0),
        ('岩性道', 'lithology', 1.2),
        ('二维数据道（NMR/阵列）', 'nmr', 1.4),
        ('二维图像道（FMI/成像）', 'image', 1.4),
        ('气测道', 'gas', 1.0),
        ('剖面道', 'profile', 1.0),
        ('解释结论道', 'interpretation', 0.8),
    )

    def _next_track_id(self) -> str:
        ids = {t.id for t in self.canvas.tracks}
        i = 1
        while f'NEW{i}' in ids:
            i += 1
        return f'NEW{i}'

    def _insert_track_at(self, index: int, mode: str, kind: str, label: str,
                         width: float = 1.0):
        """在右键道之前/之后插入一条空道（随后可把曲线拖进去）。"""
        idx = int(index) + (1 if mode == 'after' else 0)
        tid = self._next_track_id()
        self.canvas.insert_track(idx, tid, name=label, width=width, kind=kind)
        # 画布里的 tracks 是插入后的真源；窗口侧同步同一列表
        self.tracks = self.canvas.tracks
        self._refresh_track_tree()
        self._save_layout(silent=True)
        self._update_status(f'已在第 {idx + 1} 道位置插入「{label}」，可拖曲线进去')

    # ------------------------------------------------------------------
    # 【R187】解释层：初始化 / 右键菜单 / 表格 / 落盘
    # ------------------------------------------------------------------
    def _init_layers(self):
        """从井数据还原可编辑层（层表/图面留档/逐点）并交给画布。

        层列表只建一次、画布与窗口共用同一对象：拖动改的是这一份，
        表格/右键菜单读的也是这一份，不存在"图改了表没改"的两套状态。
        """
        try:
            layers = layers_from_well_data(self.data)
        except Exception as e:
            layers = []
            self._update_status(f'解释层载入失败：{e}')
        self.canvas.set_layers(layers, redraw=False)
        self._refresh_layer_table()

    def _active_layer_idx(self):
        """当前操作对象：表格选中行优先，其次画布选中层。"""
        rows = []
        try:
            rows = self.table_layers.selectionModel().selectedRows()
        except Exception:
            rows = []
        if rows:
            r = int(rows[0].row())
            if 0 <= r < len(self.canvas.layers):
                return r
        i = int(getattr(self.canvas, 'layer_sel', -1))
        return i if 0 <= i < len(self.canvas.layers) else -1

    def _refresh_layer_table(self):
        """把层列表刷到「解释层」页签（层号随重编号自动更新）。"""
        tbl = getattr(self, 'table_layers', None)
        if tbl is None:
            return
        layers = self.canvas.layers
        sel = self.canvas.layer_sel
        tbl.blockSignals(True)
        tbl.setRowCount(len(layers))
        for i, L in enumerate(layers):
            try:
                top, base = float(L['top']), float(L['base'])
            except (KeyError, TypeError, ValueError):
                top = base = float('nan')
            vals = [str(L.get('id', i + 1)), '%.2f' % top, '%.2f' % base,
                    '%.2f' % (base - top), layer_tag_cn(L.get('label')),
                    str(L.get('lith') or '')]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c in (0, 1, 2, 3):
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if i == sel:
                    it.setBackground(QColor('#fde2e2'))
                tbl.setItem(i, c, it)
        tbl.blockSignals(False)
        if 0 <= sel < len(layers):
            tbl.selectRow(sel)

    def _on_layer_row_click(self, row: int, _col: int = 0):
        self.canvas.select_layer(int(row))

    def _on_layer_row_double(self, row: int, _col: int = 0):
        """双击行 = 把深度窗口缩到该层。"""
        layers = self.canvas.layers
        if not (0 <= row < len(layers)):
            return
        L = layers[row]
        self.canvas.select_layer(int(row), redraw=False)
        self.canvas.set_depth_range(float(L['top']), float(L['base']))
        self._update_status('已定位到第 %s 层：%.2f–%.2f m' % (
            L.get('id', row + 1), float(L['top']), float(L['base'])))

    def _on_layer_menu(self, idx: int, global_pos, part: str = 'body'):
        """画布右键落在解释层上：改结论 / 改顶底 / 删除 / 缩放到该层。"""
        layers = self.canvas.layers
        if not (0 <= idx < len(layers)):
            return
        L = layers[idx]
        menu = QMenu(self)
        menu.addAction('第 %s 层　%.2f–%.2f m（厚 %.2f m）' % (
            L.get('id', idx + 1), float(L['top']), float(L['base']),
            float(L['base']) - float(L['top']))).setEnabled(False)
        menu.addSeparator()
        sub = menu.addMenu('改结论')
        cur = normalize_layer_tag(L.get('label'))
        for tag in LAYER_EDIT_TAGS:
            txt = ('✓ ' if tag == cur else '　 ') + f'{LAYER_TAG_CN[tag]}（{tag}）'
            a = sub.addAction(txt)
            a.triggered.connect(lambda checked=False, t=tag: self._set_layer_label(idx, t))
        menu.addSeparator()
        a_top = menu.addAction('层顶数值…（%.2f m）' % float(L['top']))
        a_top.triggered.connect(lambda checked=False: self._layer_bounds_dialog(idx, 'top'))
        a_base = menu.addAction('层底数值…（%.2f m）' % float(L['base']))
        a_base.triggered.connect(lambda checked=False: self._layer_bounds_dialog(idx, 'base'))
        menu.addSeparator()
        a_zoom = menu.addAction('缩放到该层')
        a_zoom.triggered.connect(lambda checked=False: self._on_layer_row_double(idx))
        a_up = menu.addAction('上界取上一层底（贴紧）')
        a_up.setEnabled(idx > 0)
        a_up.triggered.connect(lambda checked=False: self._snap_layer_edge(idx, 'top'))
        a_dn = menu.addAction('下界取下一层顶（贴紧）')
        a_dn.setEnabled(idx + 1 < len(layers))
        a_dn.triggered.connect(lambda checked=False: self._snap_layer_edge(idx, 'base'))
        menu.addSeparator()
        a_del = menu.addAction('删除此层（井段回到非储层）')
        a_del.triggered.connect(lambda checked=False: self._delete_selected_layer(idx))
        menu.exec_(global_pos)

    def _snap_layer_edge(self, idx: int, side: str):
        """把层界贴到相邻层的另一侧（并层/拆层时省手工拖）。"""
        layers = self.canvas.layers
        if side == 'top' and idx > 0:
            self.canvas.set_layer_bounds(idx, top=float(layers[idx - 1]['base']))
        elif side == 'base' and idx + 1 < len(layers):
            self.canvas.set_layer_bounds(idx, base=float(layers[idx + 1]['top']))

    def _set_layer_label(self, idx: int, tag: str):
        self.canvas.set_layer_label(idx, tag)
        self._refresh_layer_table()
        self._update_status('第 %s 层结论改为「%s」' % (
            self.canvas.layers[idx].get('id', idx + 1), layer_tag_cn(tag)))

    def _layer_menu_label_dialog(self):
        idx = self._active_layer_idx()
        if idx < 0:
            _qg.info('提示', '请先在图上或表里选中一个解释层。', self)
            return
        L = self.canvas.layers[idx]
        tags = list(LAYER_EDIT_TAGS)
        cur = normalize_layer_tag(L.get('label'))
        labels = [f'{LAYER_TAG_CN[t]}（{t}）' for t in tags]
        cur_i = tags.index(cur) if cur in tags else 0
        choice, ok = QInputDialog.getItem(
            self, '改结论',
            '第 %s 层 %.2f–%.2f m 的结论：' % (
                L.get('id', idx + 1), float(L['top']), float(L['base'])),
            labels, cur_i, False)
        if not ok:
            return
        i = labels.index(choice) if choice in labels else cur_i
        self._set_layer_label(idx, tags[i])

    def _layer_bounds_dialog(self, idx: int = -1, side: str = 'both'):
        """层顶/层底按数值改（与拖动同一夹紧规则，数字与拖动同源）。"""
        if idx is None or idx < 0:
            idx = self._active_layer_idx()
        if idx < 0:
            _qg.info('提示', '请先选中一个解释层。', self)
            return
        L = self.canvas.layers[idx]
        dlg = QDialog(self)
        dlg.setWindowTitle('第 %s 层顶底' % L.get('id', idx + 1))
        form = QFormLayout(dlg)
        sp_top = QDoubleSpinBox(dlg)
        sp_base = QDoubleSpinBox(dlg)
        for sp in (sp_top, sp_base):
            sp.setDecimals(3)
            sp.setRange(float(self.canvas.full_top), float(self.canvas.full_bottom))
            sp.setSingleStep(0.125)
        sp_top.setValue(float(L['top']))
        sp_base.setValue(float(L['base']))
        form.addRow('层顶(m)：', sp_top)
        form.addRow('层底(m)：', sp_base)
        hh = QLabel('层厚：%.2f m' % (float(L['base']) - float(L['top'])))
        form.addRow('', hh)

        def _upd():
            hh.setText('层厚：%.2f m' % (sp_base.value() - sp_top.value()))
        sp_top.valueChanged.connect(_upd)
        sp_base.valueChanged.connect(_upd)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel, parent=dlg)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        if dlg.exec_() != QDialog.Accepted:
            return
        self.canvas.set_layer_bounds(idx, top=sp_top.value(), base=sp_base.value())
        self._refresh_layer_table()
        self._update_status('第 %s 层改为 %.2f–%.2f m' % (
            L.get('id', idx + 1), float(L['top']), float(L['base'])))

    def _delete_selected_layer(self, idx: int = -1):
        if idx is None or idx < 0:
            idx = self._active_layer_idx()
        if idx < 0 or idx >= len(self.canvas.layers):
            _qg.info('提示', '请先选中一个解释层。', self)
            return
        L = self.canvas.layers[idx]
        if not _qg.yes_no('删除解释层',
                          '删除第 %s 层（%.2f–%.2f m）？\n该井段将回到「非储层」，'
                          '层号自动重排。' % (L.get('id', idx + 1), float(L['top']),
                                          float(L['base'])), self):
            return
        self.canvas.delete_layer(idx)
        self._refresh_layer_table()
        self._update_status('已删除第 %s 层，层号已重排' % L.get('id', idx + 1))

    def _renumber_layers_ui(self):
        self.canvas._renumber_layers()
        self.canvas.render()
        self._refresh_layer_table()
        self._on_layers_changed('renumber')

    def _on_layers_changed(self, action: str = ''):
        """画布层变动 → 表格同步 + 立即落盘（层表 CSV / 留档 JSON / LAS）。

        编辑是"所见即所得"的：拖动/改结论/删除后立刻写盘，不设"保存"按钮，
        避免用户改完忘存导致 LAS 与图面不一致。
        """
        try:
            self.canvas._renumber_layers()     # 增删层后编号必须连续
        except Exception:
            pass
        self._refresh_layer_table()
        self._refresh_canvas_header()
        try:
            self.canvas.render()
        except Exception:
            pass
        self._save_layers(auto=True)

    def _save_layers(self, auto: bool = False):
        """把当前层写回层表 CSV + `*_layers_edit.json` + 成果 LAS。"""
        if not self.out_dir:
            return {}
        try:
            res = save_layer_edits(self.out_dir, self.well_name, self.canvas.layers,
                                   df=getattr(self.data, 'df', None),
                                   info=getattr(self.data, 'info', None))
        except Exception as e:
            self._update_status(f'解释层落盘失败：{e}')
            return {}
        msg = '层表 %d 层' % len(self.canvas.layers)
        if res.get('las'):
            msg += '，已存回 LAS：%s' % os.path.basename(res['las'])
        if not auto:
            _qg.info('解释层已保存', msg + ('\n%s' % res['error']
                                          if res.get('error') else ''), self)
        self._update_status(msg)
        return res

    def _save_layers_las(self):
        """菜单/按钮：显式存回 LAS（与自动落盘同一入口）。"""
        self.canvas._renumber_layers()
        self.canvas.render()
        self._refresh_layer_table()
        self._save_layers(auto=False)

    def _reload_layers(self):
        """丢弃本次图面改动，重新从层表/留档读取。"""
        if not _qg.yes_no('重新读取解释层',
                          '将放弃本窗口里对层的改动（已自动落盘的除外），'
                          '按结果目录里的层表重新载入？', self):
            return
        self._init_layers()
        self.canvas.render()
        self._update_status('已按层表重新载入 %d 层' % len(self.canvas.layers))

    def _on_track_menu(self, track_id: str, index: int, global_pos):
        t = next((x for x in self.canvas.tracks if x.id == track_id), None)
        if t is None:
            return
        menu = QMenu(self)
        for mode, title in (('before', '在此道之前插入道'),
                            ('after', '在此道之后插入道')):
            sub = menu.addMenu(title)
            for label, kind, width in self._TRACK_MENU_TYPES:
                act = sub.addAction(label)
                act.triggered.connect(
                    lambda checked=False, m=mode, k=kind, lb=label, w=width, ix=index:
                    self._insert_track_at(ix, m, k, lb, w))
        menu.addSeparator()
        act_edit = menu.addAction('道属性…（含深度比例尺）' if t.kind == 'depth' else '道属性…')
        act_edit.triggered.connect(lambda checked=False: self._edit_track_dialog(track_id))
        menu.addSeparator()
        act_del = menu.addAction(f'删除此道：{t.name or t.id}')
        act_del.setEnabled(len(self.canvas.tracks) > 1 and t.kind != 'depth')
        if t.kind == 'depth':
            act_del.setText('删除此道（深度道不可删除）')
        act_del.triggered.connect(lambda checked=False: self._delete_track_by_id(track_id))
        menu.exec_(global_pos)

    def _delete_track_by_id(self, track_id: str) -> bool:
        t = next((x for x in self.canvas.tracks if x.id == track_id), None)
        if t is None:
            return False
        if t.kind == 'depth':
            _qg.info('提示', '深度道用于显示深度刻度，不能删除。', self)
            return False
        if len(self.canvas.tracks) <= 1:
            _qg.info('提示', '至少要保留一道。', self)
            return False
        if t.curves and not _qg.yes_no('删除道',
                                       f'「{t.name or t.id}」里有 {len(t.curves)} 条曲线，'
                                       '确定整道删除？', self):
            return False
        self.canvas.remove_track(track_id)
        self.tracks = self.canvas.tracks
        self._refresh_track_tree()
        self._save_layout(silent=True)
        self._update_status(f'已删除道「{t.name or t.id}」')
        return True

    def _edit_curve_dialog(self, track_id: str, column: str) -> bool:
        t = next((x for x in self.tracks if x.id == track_id), None)
        if t is None:
            return False
        spec = next((c for c in t.curves if c.column == column), None)
        if spec is None:
            return False
        dlg = _CurveEditDialog(self, spec)
        if dlg.exec_() != QDialog.Accepted:
            return False
        dlg.apply_to(spec)
        self.canvas.set_tracks(self.tracks)
        self._refresh_track_tree()
        self._refresh_canvas_header()
        self._save_layout(silent=True)
        self._update_status('已更新曲线属性：%s（刻度 %s–%s）'
                            % (spec.label or spec.column,
                               '自动' if spec.xmin is None else f'{spec.xmin:g}',
                               '自动' if spec.xmax is None else f'{spec.xmax:g}'))
        return True

    def _edit_selected_track(self):
        """【R110】编辑选中道：道名/宽度/网格。"""
        cur = self.tree_tracks.currentItem()
        if cur is None:
            _qg.info('提示', '请先在「道与曲线」里选中一条道', self)
            return
        self._edit_track_dialog(self._track_id_by_tree_item(cur.parent() or cur))

    def _edit_track_dialog(self, track_id: str):
        """按 track_id 打开道属性（道头单击/树双击/深度道标题都走这里）。"""
        t = next((x for x in self.tracks if x.id == track_id), None)
        if t is None:
            return
        dlg = _TrackEditDialog(self, t)
        if dlg.exec_() != QDialog.Accepted:
            return
        dlg.apply_to(t)
        self.canvas.set_tracks(self.tracks)
        self._refresh_track_tree()
        self._save_layout(silent=True)
        if t.kind == 'depth':
            du = (getattr(self.data, 'depth_unit', 'm') or 'm').lower()
            den = float(getattr(t, 'depth_scale_den', 0) or 0) or (240 if du in ('ft', '英尺') else 200)
            step = float(getattr(t, 'depth_step', 0) or 0)
            self._update_status('已更新深度道属性：%s｜1:%g｜刻度间距 %s'
                                % (t.name, den, f'{step:g}' if step > 0 else '自动'))
        else:
            self._update_status('已更新道属性：%s（宽度 %g）' % (t.name, t.width))

    def _move_track(self, delta: int):
        cur = self.tree_tracks.currentItem()
        if cur is None or cur.parent() is not None:
            return
        track_id = self._track_id_by_tree_item(cur)
        idx = next((i for i, t in enumerate(self.tracks) if t.id == track_id), -1)
        j = idx + delta
        if idx < 0 or j < 0 or j >= len(self.tracks):
            return
        self.tracks[idx], self.tracks[j] = self.tracks[j], self.tracks[idx]
        self.canvas.set_tracks(self.tracks)
        self._refresh_track_tree()

    def _on_track_current(self, cur, _prev=None):
        """【R122】单击道/曲线 → 立即把它所在道设为当前目标道。"""
        if cur is None:
            return
        track_id = self._track_id_by_tree_item(cur)
        if not track_id:
            return
        if track_id == self._selected_track:
            self.canvas.set_selected_track(track_id)
            return
        self._selected_track = track_id
        t = next((x for x in self.tracks if x.id == track_id), None)
        self.canvas.set_selected_track(track_id)
        if t is not None:
            self._update_status(f'当前目标道：{t.name}（拖入曲线/加入当前道都进这一道）')

    def _on_track_double(self, item=None, column=0):
        """双击道名 → 选为当前目标道；双击曲线 → 【R110】直接编辑其刻度/颜色。"""
        cur = item if item is not None else self.tree_tracks.currentItem()
        if cur is None:
            return
        if cur.parent() is not None:
            track_id = self._track_id_by_tree_item(cur.parent())
            col = str(cur.data(0, Qt.UserRole) or '') or cur.text(0)
            self._edit_curve_dialog(track_id, col)
            return
        self._selected_track = self._track_id_by_tree_item(cur)
        self.canvas.set_selected_track(self._selected_track)
        self._on_track_current(cur)

    def _track_id_by_tree_item(self, item) -> str:
        if item is None:
            return ''
        tid = item.data(0, Qt.UserRole)
        if tid:
            return str(tid)
        parent = item.parent()
        if parent is not None:
            return str(parent.data(0, Qt.UserRole) or '')
        return ''

    # ------------------------------------------------------------------
    # 图头编辑
    # ------------------------------------------------------------------
    def _clear_header_panel(self):
        lay = self.header_frame.layout()
        while lay.count():
            it = lay.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()

    def _refresh_header_panel(self):
        self._clear_header_panel()
        lay = self.header_frame.layout()
        fields = load_header_fields(self.data.info)
        if not fields:
            lay.addWidget(QLabel('（未找到井信息文件）'))
            return
        last_section = None
        for f in fields:
            if f.section != last_section:
                last_section = f.section
                sec = QLabel(f.section)
                sec.setStyleSheet('font-weight: bold; color: #1f4e79;')
                lay.addWidget(sec)
            row = QHBoxLayout()
            lab = QLabel(f.label)
            lab.setFixedWidth(110)
            ed = QLineEdit(str(f.value))
            ed.editingFinished.connect(
                lambda ed=ed, fld=f: self._on_header_edit(fld, ed))
            row.addWidget(lab)
            row.addWidget(ed, 1)
            lay.addLayout(row)
        lay.addStretch(1)

    def _on_header_edit(self, field: HeaderField, edit: QLineEdit):
        if self._suspend_save:
            return
        value = edit.text()
        if value == field.value:
            return
        field.value = value
        if self.info_path and save_header_field(self.info_path, field.section,
                                                     field.key, value):
            self.data.info = flatten_info(self.data.info)
            self.data.info = _reload_info(self.info_path) or self.data.info
            self._refresh_canvas_header()
            self._update_status(f'图头已更新：{field.label}')

    # ------------------------------------------------------------------
    # 读值 / 状态
    # ------------------------------------------------------------------
    def _on_cursor(self, depth: float, values: dict):
        unit = self.data.depth_unit or 'm'
        self.var_cursor.setText(f'深度游标：{depth:.2f} {unit}')
        self.tree_read.clear()
        for k, v in sorted(values.items()):
            if k == '深度':
                continue
            it = QTreeWidgetItem([k, f'{v:.4g}' if isinstance(v, float) else str(v)])
            self.tree_read.addTopLevelItem(it)
        # 【R110】画布下方常驻读值条：只显示当前道/目录里实际画着的曲线，紧凑一行
        shown_cols = []
        for t in self.tracks:
            shown_cols.extend(c.column for c in t.curves)
        parts = [f'深度 {depth:.2f} {unit}']
        for k in sorted(values):
            if k == '深度' or k not in shown_cols:
                continue
            v = values[k]
            parts.append(f'{k}={v:.4g}' if isinstance(v, float) else f'{k}={v}')
        if len(parts) == 1:
            parts.append('（无曲线）')
        self.readout.setText('   '.join(parts))

    def _on_range(self, top: float, bottom: float):
        self.var_top.setText(f'{top:.1f}')
        self.var_bottom.setText(f'{bottom:.1f}')
        self._sync_hscroll()
        # 【R110】同步右侧滚动条（值 0=井顶、1000=井底；滑块长度=视窗占比）
        try:
            ft, fb, _t, _b = self.canvas.view_state()
            full = max(fb - ft, 1e-9)
            span = max(bottom - top, 1e-9)
            self.vscroll.blockSignals(True)
            page = max(int(1000 * min(span / full, 1.0)), 1)
            self.vscroll.setPageStep(page)
            maxv = max(1000 - page, 0)
            self.vscroll.setRange(0, maxv)
            slid = max(full - span, 1e-9)
            pos = int(maxv * min(max((top - ft) / slid, 0.0), 1.0))
            self.vscroll.setValue(min(pos, maxv))
            self.vscroll.blockSignals(False)
        except Exception:
            pass
        # 【R195】深度窗口变了 → 统计直方图跟着重算（合并刷新，不逐像素重画）
        self._schedule_stats()

    def _sync_hscroll(self):
        """横向滚动条 ↔ 画布横向偏移（放大倍数=1 时禁用）。"""
        try:
            z, hs, maxs = self.canvas.hstate()
            self.hscroll.blockSignals(True)
            page = max(int(1000.0 / max(z, 1e-9)), 1)
            maxv = max(1000 - page, 0)
            self.hscroll.setPageStep(page)
            self.hscroll.setRange(0, maxv)
            if maxs > 1e-9 and maxv > 0:
                self.hscroll.setValue(int(maxv * min(max(hs / maxs, 0.0), 1.0)))
            else:
                self.hscroll.setValue(0)
            self.hscroll.blockSignals(False)
        except Exception:
            pass

    def _on_hscroll(self, value: int):
        """横向滚动条 → 画布横向偏移（与 Shift+滚轮、左右拖同源）。"""
        try:
            z, hs, maxs = self.canvas.hstate()
            maxv = max(self.hscroll.maximum(), 1)
            self.canvas.set_hshift(maxs * (value / float(maxv)) if maxv else 0.0)
        except Exception:
            pass

    def _on_hzoom(self, z: float):
        self._sync_hscroll()
        self._update_status(f'横向显示：{z:g} 倍（>1 可左右拖/Shift+滚轮）')

    def _hzoom_step(self, factor: float):
        self.canvas.set_hzoom(self.canvas.hzoom * float(factor))

    def _vzoom_step(self, factor: float):
        """【R114】纵向缩放（以当前视窗中心为锚）：<1 放大、>1 缩小。"""
        c = self.canvas
        ft, fb, top, bottom = c.view_state()
        full = max(fb - ft, 1e-9)
        span = max(bottom - top, 1e-9)
        new_span = max(MIN_SPAN, min(span * float(factor), full))
        mid = (top + bottom) / 2.0
        c.set_depth_range(mid - new_span / 2.0, mid + new_span / 2.0)
        self._refresh_canvas_header()

    def _hzoom_fit(self):
        self.canvas.hshift = 0.0
        self.canvas.set_hzoom(1.0)

    # 【R171】缩放档位：0.25×~32×；<1 按整井显示（无空白余量）
    def _set_zoom_level(self, text):
        try:
            z = float(str(text).replace('×', '').replace('x', '').strip())
        except (TypeError, ValueError):
            return
        self.canvas.set_vzoom(z)
        self._sync_zoom_combo()
        self._refresh_canvas_header()
        self._update_status(f'纵向缩放：{self.canvas.vzoom():.2f}×')

    # ------------------------------------------------------------------
    # 【R188】进入视图：整井整幅（滚动条满格）/ 回放上次视图
    # ------------------------------------------------------------------
    def _show_full_well(self):
        """进入绘图即为整井整幅：纵向 1×、横向整幅，两条滚动条手柄满格。"""
        try:
            c = self.canvas
            c.set_hzoom(1.0)
            c.hshift = 0.0
            c.top = float(c.full_top)
            c.bottom = float(c.full_bottom)
            c.render()
        except Exception:
            pass
        try:
            c = self.canvas
            self._on_range(c.top, c.bottom)   # 纵向手柄比例由 view_state 驱动
            self._sync_hscroll()              # 横向同理
            self._sync_zoom_combo()
        except Exception:
            pass
        try:
            self._refresh_canvas_header()
        except Exception:
            pass

    def _restore_saved_view(self):
        """回放布局里保存的上次视图（缩放 + 滚动位置）。"""
        v = getattr(self, '_saved_view', None) or {}
        if not isinstance(v, dict) or not v:
            _qg.info(self, '上次视图', '这份布局里没有保存视图（或已是整井显示）。')
            return
        c = self.canvas
        try:
            c.set_hzoom(float(v.get('hzoom', 1.0) or 1.0))
            c.set_hshift(float(v.get('hshift', 0.0) or 0.0))
            if v.get('top') is not None and v.get('bottom') is not None:
                c.top = float(v['top'])
                c.bottom = float(v['bottom'])
                c._clamp()
            c.render()
            self._on_range(c.top, c.bottom)
            self._sync_hscroll()
            self._sync_zoom_combo()
            self._refresh_canvas_header()
            self._update_status('已回到上次保存的视图')
        except Exception as e:
            _qg.warn(self, '上次视图', '恢复失败：%s' % e)

    def _sync_zoom_combo(self):
        if not hasattr(self, 'cmb_zoom'):
            return
        try:
            z = float(self.canvas.vzoom())
        except Exception:
            return
        self.cmb_zoom.blockSignals(True)
        self.cmb_zoom.setEditText('%g×' % round(z, 2))
        self.cmb_zoom.blockSignals(False)

    def _on_scrollbar(self, value: int):
        """滚动条位置 → 深度窗口（与滚轮完全同源，拖动即滚动）。"""
        try:
            ft, fb, top, bottom = self.canvas.view_state()
            span = max(bottom - top, 1e-9)
            full = max(fb - ft, 1e-9)
            maxv = max(self.vscroll.maximum(), 1)
            top_new = ft + max(full - span, 0.0) * (value / float(maxv))
            top_new = min(max(top_new, ft), max(fb - span, ft))
            self.canvas.set_depth_range(top_new, top_new + span)
            self._refresh_canvas_header()
        except Exception:
            pass

    def _set_shape_mode(self, mode: str):
        """标注模式互斥切换（再点一次同一按钮=退出标注）。"""
        cur = self.canvas.shape_mode
        new_mode = '' if cur == mode else mode
        self.canvas.set_shape_mode(new_mode)
        for b, m in ((self.btn_shape_rect, 'rect'),
                     (self.btn_shape_line, 'line'),
                     (self.btn_shape_poly, 'poly')):
            b.setChecked(bool(new_mode == m))
        tips = {'rect': '矩形：在图上按住左键拖出矩形',
                'line': '直线：在图上按住左键拖出一条线',
                'poly': '多边形：逐点单击，双击闭合'}
        self._update_status(tips.get(new_mode, '标注已退出（浏览模式）'))

    def _undo_shape(self):
        self.canvas.undo_shape()
        self._update_status('已删除最后一个标注')

    def _clear_shapes(self):
        self.canvas.clear_shapes()
        self._update_status('已清除全部标注')

    def _on_shapes_changed(self):
        """形状变化后自动保存布局（有产物目录时），避免下次打开丢标注。"""
        try:
            if self._suspend_save:
                return
            self._save_layout(silent=True)
        except Exception:
            pass

    def _on_tracks_resized(self, ids=None):
        """【R175】拖道边界后：实时提示新宽度，松手时静默存布局。"""
        try:
            if ids:
                names = [t for t in self.tracks if t.id in ids]
                txt = '，'.join(f'{t.name or t.id} {float(t.width):.2f}' for t in names)
                self._update_status(f'道宽：{txt}　（“道属性”里的道宽同步为该值）')
                return
            if not self._suspend_save:
                self._save_layout(silent=True)
            self._update_status('道宽已写入当前布局')
        except Exception:
            pass

    def _selected_track_spec(self):
        t = next((x for x in self.tracks if x.id == self._selected_track), None)
        return t if t is not None else (self.tracks[0] if self.tracks else None)

    def _split_track_columns(self):
        """【R177】把当前道内曲线按条数均分成横排列（之后可拖边界微调）。"""
        t = self._selected_track_spec()
        if t is None or not t.curves:
            self._update_status('没有可分的曲线道')
            return
        n = len(t.curves)
        for i, c in enumerate(t.curves):
            c.x0 = round(i / n, 4)
            c.x1 = round((i + 1) / n, 4)
        self.canvas.render()
        self._update_status(f'{t.name or t.id} 已均分 {n} 列（拖曲线边界可微调）')
        if not self._suspend_save:
            self._save_layout(silent=True)

    def _stack_track_columns(self):
        """【R177】恢复整道叠绘（x0=0, x1=1），曲线按各自刻度归一叠画。"""
        t = self._selected_track_spec()
        if t is None or not t.curves:
            return
        for c in t.curves:
            c.x0, c.x1 = 0.0, 1.0
        self.canvas.render()
        self._update_status(f'{t.name or t.id} 已恢复整道叠绘')
        if not self._suspend_save:
            self._save_layout(silent=True)

    def _on_curve_spans_changed(self, track_id: str = ''):
        """【R177】曲线占位变化：状态栏提示 + 静默存布局。"""
        try:
            t = next((x for x in self.tracks if x.id == track_id), None) if track_id else None
            if t is not None:
                seg = '，'.join(
                    f'{c.label or c.column} {float(c.x0):.0%}–{float(c.x1):.0%}'
                    for c in t.curves)
                self._update_status(f'{t.name or t.id} 占位：{seg}')
            else:
                if not self._suspend_save:
                    self._save_layout(silent=True)
                self._update_status('曲线占位已写入当前布局')
            try:
                self._refresh_track_tree()
            except Exception:
                pass
        except Exception:
            pass

    def _on_curves_reordered(self, track_id: str = ''):
        """【R176】道内曲线换序后：刷新属性面板、静默存布局。"""
        try:
            t = next((x for x in self.tracks if x.id == track_id), None)
            if t is not None:
                order = '，'.join(str(c.label or c.column) for c in t.curves)
                self._update_status(f'{t.name or t.id} 曲线顺序：{order}')
            if not self._suspend_save:
                self._save_layout(silent=True)
            # 属性面板里的曲线列表同步（面板存在即刷新）
            try:
                self._refresh_track_tree()
            except Exception:
                pass
        except Exception:
            pass

    def _update_status(self, msg: str = ''):
        if msg:
            self.status.setText(msg)
            return
        n_curve = sum(len(t.curves) for t in self.tracks)
        rows = len(self.data.depth) if self.data.depth is not None else 0
        self.status.setText(
            f'井：{self.well_name}｜道 {len(self.tracks)} 条 / 曲线 {n_curve} 条｜'
            f'数据 {rows} 行｜曲线目录 {len(self.catalog)} 条｜'
            f'数据源 {self.data.origin or "无"}'
            + (f'｜{self.data.note}' if self.data.note else ''))

    # ------------------------------------------------------------------
    # 视图控制 / 导出 / 布局持久化
    # ------------------------------------------------------------------
    def _apply_depth_range(self):
        try:
            top = float(self.var_top.text())
            bottom = float(self.var_bottom.text())
        except (TypeError, ValueError):
            return
        self.canvas.set_depth_range(top, bottom)
        self._refresh_canvas_header()

    def _reset_view(self):
        self.canvas.reset_view()
        self._refresh_canvas_header()

    def _export_image(self):
        """【R110】按扩展名导出多种格式：PNG / PDF / SVG / JPEG / TIFF / EPS。

        SVG 是矢量可再编辑；PDF 适合归档打印；TIFF 供排版；PNG/JPEG 供汇报。
        保存目录默认井产物目录（与快速图/综合图同一处）。
        """
        filters = ('图像 (*.png *.pdf *.svg *.jpg *.jpeg *.tif *.tiff *.eps);;'
                   'PNG (*.png);;PDF (*.pdf);;SVG 矢量 (*.svg);;'
                   'JPEG (*.jpg *.jpeg);;TIFF (*.tif *.tiff);;EPS (*.eps)')
        init = os.path.join(self.out_dir or '',
                            f'{self.well_name}_logvis.png') if self.out_dir else ''
        path, chosen = QFileDialog.getSaveFileName(
            self, '导出图像（按扩展名决定格式）', init, filters)
        if not path:
            return
        ext = os.path.splitext(path)[1].lower()
        if not ext:
            # 用户没写扩展名 → 按所选过滤器补一个
            guess = {'PDF': '.pdf', 'SVG': '.svg', 'JPEG': '.jpg',
                     'TIFF': '.tif', 'EPS': '.eps'}.get(
                         (chosen or '').split(' ')[0].upper(), '.png')
            path += guess
        if self.canvas.export(path, dpi=220):
            self._update_status(f'已导出：{path}')
        else:
            self._update_status(f'导出失败（格式可能不支持）：{path}')

    def _export_png(self):
        path = _qg.save_file(title='导出 PNG', defaultextension='.png',
                             initialfile=f'{self.well_name}_logvis.png', parent=self)
        if path and self.canvas.export(path):
            self._update_status(f'已导出：{path}')

    def _export_pdf(self):
        path = _qg.save_file(title='导出 PDF', defaultextension='.pdf',
                             initialfile=f'{self.well_name}_logvis.pdf', parent=self)
        if path and self.canvas.export(path):
            self._update_status(f'已导出：{path}')

    def _layout_path(self) -> str:
        if not self.out_dir:
            return ''
        return os.path.join(self.out_dir, f'{self.well_name}{LAYOUT_FILE_SUFFIX}')

    # ------------------------------------------------------------------
    # 【R91】模板库：新建 / 打开 / 保存 / 另存为（跨井可复用的道布局）
    # ------------------------------------------------------------------
    def _refresh_template_combo(self, keep: str = ''):
        """模板下拉刷新为库里现有模板；keep 优先选中。"""
        self.cmb_template.blockSignals(True)
        self.cmb_template.clear()
        self.cmb_template.addItems(list_logvis_templates())
        if keep:
            self.cmb_template.setCurrentText(keep)
        self.cmb_template.blockSignals(False)

    def _template_name(self) -> str:
        return (self.cmb_template.currentText() or '').strip()

    def new_template(self):
        """新建空白模板：清成单条空道，拖入曲线开始布局。"""
        self.canvas.set_tracks([])
        tid = 'CUSTOM_1'
        self.canvas.add_track(tid, name='道 1', width=1.0, kind='curve')
        self.tracks = self.canvas.tracks
        self._refresh_track_tree()
        self.cmb_template.setCurrentText('')
        self._update_status('已新建空白模板：拖入曲线 / 双击目录曲线开始布局，'
                            '在「模板」框输入名字后保存')

    def open_template(self):
        """载入「模板」框选中的模板（无弹窗，名字取输入框）。"""
        name = self._template_name()
        if not name:
            self._update_status('请先在「模板」下拉选择或输入模板名')
            return False
        path = logvis_template_path(name)
        if not path or not os.path.exists(path):
            self._update_status(f'模板不存在：{name}（下拉里是已有模板）')
            return False
        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            tracks = tracks_from_dicts(data.get('tracks'))
        except Exception as e:
            self._update_status(f'模板载入失败：{e}')
            return False
        if not tracks:
            self._update_status(f'模板「{name}」没有道定义')
            return False
        self.tracks = tracks
        self.canvas.set_tracks(tracks)
        self._refresh_track_tree()
        self._update_status(f'已载入模板「{name}」（{len(tracks)} 道）——'
                            '曲线名与当前井数据匹配的道会自动成图')
        return True

    def _save_template_to(self, name: str) -> bool:
        """把当前道布局写入模板库（覆盖式）。"""
        name = (name or '').strip()
        if not name:
            self._update_status('请先在「模板」框输入模板名再保存')
            return False
        if not self.tracks or not any(t.curves for t in self.tracks):
            self._update_status('当前图没有任何曲线，先拖入曲线再保存模板')
            return False
        path = logvis_template_path(name)
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'name': name, 'kind': self.kind,
                           'tracks': [t.to_dict() for t in self.tracks]},
                          f, ensure_ascii=False, indent=2)
        except Exception as e:
            self._update_status(f'模板保存失败：{e}')
            return False
        self._refresh_template_combo(keep=name)
        self._update_status(f'模板已保存：{name}（{len(self.tracks)} 道，'
                            '任意井打开交互绘图后可从下拉载入）')
        return True

    def save_template(self, name: str = '') -> bool:
        """保存模板：写入指定名字（空 = 「模板」框当前名字，已有则覆盖）。"""
        return self._save_template_to(name or self._template_name())

    def save_template_as(self):
        """另存为模板：必须是一个**新**名字（已存在则提示用保存覆盖）。"""
        name = self._template_name()
        if not name:
            self._update_status('请在「模板」框输入新模板名再另存')
            return
        if os.path.exists(logvis_template_path(name)):
            self._update_status(f'模板「{name}」已存在——直接点「保存模板」覆盖，'
                                '另存请换一个名字')
            return
        self._save_template_to(name)

    def export_to(self, path: str) -> bool:
        """保存图形到指定路径（供主界面功能页「保存图形」直接落盘，无对话框）。"""
        try:
            ok = self.canvas.export(path)
        except Exception as e:
            self._update_status(f'导出失败：{e}')
            return False
        if ok:
            self._update_status(f'已保存图形：{path}')
        return ok

    def add_column(self, column: str, track_id: str = '') -> bool:
        """外部拖入 / 双击入口：把列加入指定道（空 = 当前道），按族自动选绘图方式。"""
        self._on_drop(column, track_id)
        return True

    def _save_layout(self, silent: bool = False):
        path = self._layout_path()
        if not path:
            if not silent:
                _qg.info('提示', '该井没有产物目录，无法保存布局', self)
            return
        data = {
            'well_name': self.well_name,
            'kind': self.kind,
            'tracks': [t.to_dict() for t in self.tracks],
            # 【R122】独立图头随布局保存；换模板/道布局不覆盖它
            'header': (self.header_block.to_dict()
                       if getattr(self, 'header_block', None) is not None else {}),
            # 【R125】页脚=道头区复制，只存开关
            'footer': (self.footer_block.to_dict()
                       if getattr(self, 'footer_block', None) is not None else {}),
            # 【R135】网格设置随布局保存（深度间隔/等分数/开关）
            'grid': (self.grid_spec.to_dict()
                     if getattr(self, 'grid_spec', None) is not None else {}),
            # 【R110】标注形状随布局保存：重新打开仍是同一张"做过标记的图"
            # 【R171】视图状态：深度窗口与横向缩放/偏移，重开即回到上次位置
            'view': {
                'top': float(getattr(self.canvas, 'top', 0.0)),
                'bottom': float(getattr(self.canvas, 'bottom', 0.0)),
                'hzoom': float(getattr(self.canvas, 'hzoom', 1.0)),
                'hshift': float(getattr(self.canvas, 'hshift', 0.0)),
                'vzoom': (round(float(self.canvas.vzoom()), 4)
                          if hasattr(self, 'canvas') else 1.0),
            },
            'shapes': [dict(s) for s in (self.canvas.shapes or [])],
        }
        try:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            if not silent:
                self._update_status(f'布局已保存：{path}')
        except Exception as e:
            if not silent:
                _qg.error('保存失败', str(e), self)

    def _load_saved_layout(self, path: str = ''):
        path = path or self._layout_path()
        # 【R169】从左树点“视图”时，若该视图属于另一口井，先把井数据切过去
        try:
            _wdir = os.path.dirname(os.path.abspath(path))
            _cur = os.path.abspath(getattr(self.data, 'out_dir', '') or '')
            if _cur and _wdir and _wdir != _cur:
                _wname = os.path.basename(_wdir)
                _wd = load_well_data(_wname, out_dir=_wdir)
                if getattr(_wd, 'df', None) is not None:
                    self.data = _wd
                    self.canvas.set_well_data(_wd)
                    self._refresh_catalog()
        except Exception:
            pass
        if not path or not os.path.exists(path):
            _qg.info('提示', '没有找到保存的布局', self)
            return
        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except Exception as e:
            _qg.error('读取失败', str(e), self)
            return
        tracks = tracks_from_dicts(data.get('tracks'))
        if tracks:
            self.tracks = tracks
            ftr = data.get('footer')
            if isinstance(ftr, dict):
                self.footer_block = FooterBlockSpec.from_dict(ftr)
            self.canvas.footer_block = self.footer_block
            grd = data.get('grid')
            if isinstance(grd, dict):
                self.grid_spec = GridSpec.from_dict(grd)
            self.canvas.grid_spec = self.grid_spec
            self.canvas.set_tracks(tracks)
            hdr = data.get('header')
            if isinstance(hdr, dict):
                self.header_block = HeaderBlockSpec.from_dict(hdr)
                self.canvas.set_header_block(self.header_block)
                self._sync_header_editor()
            self._sync_footer_editor()
            self._sync_grid_editor()
            # 【R188】视图只暂存不回放：载入布局后仍是整井整幅（滚动条满格），
            # 想要的放大窗口用「视图 → 回到上次保存的视图」一键回放。
            _v = data.get('view') or {}
            self._saved_view = dict(_v) if isinstance(_v, dict) else {}
            self.canvas.shapes = [dict(x) for x in (data.get('shapes') or [])
                                  if isinstance(x, dict)]
            self._refresh_track_tree()
            self._show_full_well()
            self._update_status('已载入保存的布局')


# --------------------------------------------------------------------------
# 辅助
# --------------------------------------------------------------------------

# 【R165】_any_col 已提前定义在 _ql_rotated_header 之前（见文件上部），此处不再重复。


def _ad_hoc_curve_item(column: str) -> CurveItem | None:
    """【R91】目录未收录的列 → 按变量库语义现场构造目录条目。

    项目树 / 外部拖入的列名不保证已进目录（如被 muted 过滤的辅助列），
    这里按 classify 结果兜底构造，保证拖入即按族自动成图；内部列返回 None。
    """
    if not column:
        return None
    info = pm.classify_variable(str(column))
    if info.get('kind') == 'internal' or info.get('color') == 'muted':
        return None
    # 深度轴不是曲线（与 build_catalog 跳过 MD 同口径）
    if info.get('group_id') == 'DEPTH' or str(column).upper() in ('MD', 'DEPTH'):
        return None
    scale = info.get('scale') or 'linear'
    return CurveItem(
        column=str(column), label=str(column),
        family=info.get('group') or '未分类',
        branch=info.get('family') or str(column),
        unit=info.get('unit') or '',
        scale=scale,
        kind='qualitative' if scale in ('qualitative', 'flag') else 'curve',
        draw_mode=info.get('draw_mode') or 'linear',
        legend_id=info.get('legend_id') or '',
        status='ok', source='项目树')


def _reload_info(path: str):
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, 'r', encoding='utf-8-sig') as f:
            return json.load(f)
    except Exception:
        return None


def open_logview(master, well_name: str, out_dir: str = '', source_dir: str = '',
                 las_file: str = '', kind: str = 'qlpt',
                 embedded: bool = False) -> LogViewWindow:
    """从项目工作台调起交互绘图窗口。

    【R83】Qt 窗口需显式 show()（tkinter 的 Toplevel 创建即可见）。
    【R178】embedded=True 时不 show()：返回的控件交给系统主界面塞进右侧栏。
    """
    win = LogViewWindow(master, well_name, out_dir=out_dir, source_dir=source_dir,
                        las_file=las_file, kind=kind, embedded=embedded)
    if embedded:
        return win
    win.show()
    win.raise_()
    win.activateWindow()
    return win



# =============================================================================
# 【R166 2026-12-03】处理成果统一可视化入口
#   目标：电成像 / 核磁 / 声成像的处理模块只产数据（CSV/JSON/NPY），
#         所有图形统一由 logvis 生成，避免各模块自带 plt.* 造成版式分叉。
#   提供：
#     visualize_nmr_spectrum        T2 谱随深度伪彩 + 单深度柱状图（谱图显示）
#     visualize_nmr_1d_chart        一维核磁解释图版（多道深度剖面）
#     visualize_nmr_2d_chart        二维核磁解释图版（交会/矩阵谱）
#     visualize_nmr_results         核磁全套出图（兼容旧 PNG 文件名）
#     visualize_fmi_results         电成像图/孔隙度/孔缝计数/样本对照
#     visualize_acoustic_image      声成像幅度+传播时间双通道图
#   说明：本块只做展示，不做任何反演/计算；所有科普性标注沿用处理模块报告口径
#   （T1/D 为经验模拟、二维矩阵需实测 T1-T2 或 D-T2 数据）。
# =============================================================================


_NMPT_DEFAULTS = {
    'figure': {'dpi': 200, 'spectrum_figsize': [16, 8], 'depth_figsize': [12, 10],
               'chart_track_width': 2.6, 'depth_major': 50.0, 'depth_minor': 10.0},
    'colors': {'spectrum': 'viridis', 't2lm': '#1f77b4', 'porosity': '#2ca02c',
               'cbw': '#1f77b4', 'bvi': '#2ca02c', 'ffi': '#d62728',
               'perm_sdr': '#d62728', 'perm_coates': '#ff7f0e',
               'pore_throat': '#9467bd', 'crossplot': 'jet', 'matrix': 'jet'},
    'fluid_refs': {'water_t1_t2': 1.0, 'oil_t1_t2': 1.8, 'gas_t1_t2': 2.5},
    'intervals': [
        {'label': '0.3-1 ms', 'color': 'black'},
        {'label': '1-10 ms', 'color': 'red'},
        {'label': '10-33 ms', 'color': 'darkgreen'},
        {'label': '33-100 ms', 'color': 'blue'},
        {'label': '100-300 ms', 'color': 'lightblue'},
        {'label': '300-1000 ms', 'color': 'purple'},
        {'label': '1000-3000 ms', 'color': 'yellow'},
    ],
}


def _nmpt():
    """核磁图版（templates/nmpt.json），缺失/损坏时用内置默认；mtime 自动重载。"""
    tpl = load_plot_template('nmpt') or {}
    out = dict(_NMPT_DEFAULTS)
    for k, v in tpl.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = dict(out[k], **v)
        else:
            out[k] = v
    return out


def _proc_dpi(dpi=200):
    try:
        return max(72, int(dpi))
    except Exception:
        return 200


def _proc_dir(output_dir):
    d = str(output_dir or 'output')
    os.makedirs(d, exist_ok=True)
    return d


def _proc_save(fig, path, dpi=200):
    """统一保存并关闭 figure，返回绝对路径字符串。"""
    fig.savefig(str(path), dpi=_proc_dpi(dpi), bbox_inches='tight')
    plt.close(fig)
    return os.path.abspath(str(path))


def _proc_setup():
    try:
        setup_chinese_font()
    except Exception:
        pass


def _proc_depth_axis(ax, depth, ylabel='深度 (m)', major=None, minor=None):
    """测井深度轴：向下增大 + 主/次刻度，供所有解释图版共用。"""
    d = np.asarray(depth, dtype=float)
    d = d[np.isfinite(d)]
    if d.size == 0:
        return
    if major is None or minor is None:
        _nf = _nmpt()['figure']
        major = float(_nf.get('depth_major', 50.0))
        minor = float(_nf.get('depth_minor', 10.0))
    ax.set_ylabel(ylabel)
    ax.set_ylim(float(d.min()), float(d.max()))
    ax.invert_yaxis()
    try:
        lo = float(np.floor(d.min()))
        hi = float(np.ceil(d.max()))
        if major > 0:
            step_major = major if hi - lo > major else max((hi - lo) / 5.0, 1.0)
            step_minor = minor if hi - lo > minor else step_major / 5.0
            ax.set_yticks(np.arange(lo, hi + step_major, step_major))
            ax.set_yticks(np.arange(lo, hi + step_minor, step_minor), minor=True)
    except Exception:
        pass
    ax.grid(True, alpha=0.3)


def _proc_valid(*arrays):
    """按元素同步剔除 NaN/Inf/非正（对二维矩阵只取一维掩码）。"""
    arrs = [np.asarray(a, dtype=float) for a in arrays]
    n = min(len(a) for a in arrs)
    mask = np.ones(n, dtype=bool)
    for a in arrs:
        v = a[:n]
        if v.ndim > 1:
            v = np.nanmean(v, axis=tuple(range(1, v.ndim)))
        mask &= np.isfinite(v)
    return mask, arrs


def _techlog_depth_canvas(depth, track_widths, depth_scale=200.0, dpi=160,
                          left=0.55, right=0.22, top=0.65, bottom=0.45,
                          gap=0.06):
    """R180: 单张长图物理深度坐标；1:200 时 1 m 井深=5 mm 图面。"""
    d = np.asarray(depth, dtype=float)
    d = d[np.isfinite(d)]
    if d.size < 2:
        raise ValueError('有效深度点不足')
    span = float(d.max() - d.min())
    axis_h = span * 1000.0 / float(depth_scale) / 25.4
    widths = list(track_widths)
    fig_w = left + sum(widths) + gap * max(0, len(widths) - 1) + right
    fig_h = axis_h + top + bottom
    fig = plt.figure(figsize=(fig_w, fig_h), dpi=_proc_dpi(dpi))
    axes = []
    x0 = left
    for width in widths:
        axes.append(fig.add_axes([x0 / fig_w, bottom / fig_h,
                                  width / fig_w, axis_h / fig_h]))
        x0 += width + gap
    for ax in axes:
        ax.set_ylim(float(d.max()), float(d.min()))
        lo, hi = float(np.floor(d.min())), float(np.ceil(d.max()))
        major, minor = 5.0, 1.0
        ax.set_yticks(np.arange(lo, hi + major, major))
        ax.set_yticks(np.arange(lo, hi + minor, minor), minor=True)
        ax.grid(True, which='major', color='0.55', lw=0.45)
        ax.grid(True, which='minor', color='0.82', lw=0.25)
        ax.tick_params(axis='both', labelsize=6, length=2, width=0.4)
        for side in ('top', 'right'):
            ax.spines[side].set_visible(False)
    for ax in axes[1:]:
        ax.tick_params(axis='y', labelleft=False)
    axes[0].set_ylabel('深度 (m)', fontsize=7)
    axes[0].yaxis.set_label_coords(-0.10, 0.5)
    return fig, axes, fig_h


def _techlog_save(fig, path, dpi=160):
    """物理比例图禁止 tight 裁边，否则 1:200 失真。"""
    fig.savefig(str(path), dpi=_proc_dpi(dpi), facecolor='white')
    plt.close(fig)
    return os.path.abspath(str(path))


def visualize_nmr_techlog(depth, t2_centers, t2_spectra, well_name='NMR',
                          output_dir='output', porosity=None, t2_values=None,
                          permeability_sdr=None, t2_cutoff=None,
                          reference_curves=None, auxiliary_curves=None,
                          depth_scale=200.0, dpi=160):
    """R180: Techlog 风格核磁单张长图，1:200，不分页。"""
    d = np.asarray(depth, dtype=float)
    refs = reference_curves or {}
    aux = auxiliary_curves or {}
    tcmr = refs.get('tcmr', porosity)
    cmff = refs.get('ffi')
    t2lm = refs.get('t2lm', t2_values)
    cutoff = refs.get('t2_cutoff', t2_cutoff)
    ksdr = refs.get('ksdr', permeability_sdr)
    _proc_setup()
    widths = [1.05, 1.02, 1.02, 0.88, 3.10]
    fig, axes, fig_h = _techlog_depth_canvas(d, widths, depth_scale, dpi)
    try:
        for ax, name, vals, color, log in (
                (axes[0], 'GR', aux.get('gr_edtc', aux.get('ecgr_edtc')), 'green', False),
                (axes[1], 'TCMR', tcmr, 'black', False),
                (axes[2], 'T2LM', t2lm, 'red', True),
                (axes[3], 'KSDR', ksdr, 'blue', True)):
            if vals is None:
                ax.set_axis_off()
                continue
            v = np.asarray(vals, dtype=float)
            if v.ndim > 1:
                v = v.ravel()
            if v.size == 1:
                v = np.full(d.size, float(v[0]))
            m = np.isfinite(v[:d.size]) & (v[:d.size] > 0 if log else True)
            if m.any():
                ax.plot(v[:d.size][m], d[:d.size][m], color=color, lw=0.55)
            ax.set_title(name, fontsize=7, loc='left', pad=2)
            if log:
                ax.set_xscale('log')
            if name == 'GR':
                ax.set_xlim(0, 150)
                tens = aux.get('tens')
                if tens is not None:
                    a2 = ax.twinx()
                    a2.plot(np.asarray(tens), d, color='black', lw=0.45)
                    a2.set_ylim(ax.get_ylim())
                    a2.tick_params(labelsize=5, length=2)
                    a2.set_title('TENS', fontsize=6, loc='right', pad=2)
            elif name == 'TCMR':
                ax.set_xlim(0, 0.25)
                if cmff is not None:
                    ax.plot(np.asarray(cmff), d, color='blue', lw=0.5, ls='--')
                    ax.set_title('TCMR / CMFF', fontsize=6, loc='left', pad=2)
            elif name == 'T2LM':
                ax.set_xlim(10, 3000)
                if cutoff is not None:
                    cv = np.asarray(cutoff, dtype=float)
                    if cv.ndim == 0 or cv.size == 1:
                        ax.axvline(float(cv.ravel()[0]), color='red', lw=0.55)
                    else:
                        ax.plot(cv[:d.size], d, color='red', lw=0.55)
                    ax.set_title('T2LM / T2CUTOFF', fontsize=5.5, loc='left', pad=2)
            elif name == 'KSDR':
                ax.set_xlim(0.01, 1000)
        ax = axes[-1]
        spec = np.clip(np.asarray(t2_spectra, dtype=float), 0, None)
        centers = np.asarray(t2_centers, dtype=float)
        edges = np.sqrt(centers[:-1] * centers[1:]) if centers.size > 1 else centers
        edges = np.r_[centers[0] * np.sqrt(centers[0] / centers[1]),
                      edges, centers[-1] * np.sqrt(centers[-1] / centers[-2])]
        vmax = float(np.percentile(spec[spec > 0], 99.5)) if np.any(spec > 0) else 1.0
        yedges = np.r_[d[0] - (d[1] - d[0]) / 2.0,
                       (d[:-1] + d[1:]) / 2.0,
                       d[-1] + (d[-1] - d[-2]) / 2.0]
        pc = ax.pcolormesh(edges, yedges, spec, cmap='jet',
                           norm=matplotlib.colors.Normalize(0, max(vmax, 1e-12)),
                           shading='flat', rasterized=True)
        ax.set_xscale('log')
        ax.set_xlim(float(centers[0]), float(centers[-1]))
        ax.set_xticks([1, 10, 100, 1000])
        ax.set_xticklabels(['1', '10', '100', '1000'])
        ax.set_xlabel('T2 (ms)', fontsize=6, labelpad=1)
        ax.set_title('T2 DISTRIBUTION', fontsize=7, loc='left', pad=2)
        fig_w = float(fig.get_size_inches()[0])
        cax = fig.add_axes([(fig_w - 0.17) / fig_w, 0.45 / fig_h,
                            0.035 / fig_w, (fig_h - 1.1) / fig_h])
        cb = fig.colorbar(pc, cax=cax)
        cb.ax.tick_params(labelsize=5, length=2)
        cb.set_label('V/V', fontsize=5)
        fig.suptitle('%s  |  CMR NMR  |  1:%d' % (well_name, int(depth_scale)),
                     fontsize=9, y=1.0 - 0.18 / fig_h)
        out = os.path.join(_proc_dir(output_dir), '%s_nmr_techlog.png' % well_name)
        return _techlog_save(fig, out, dpi)
    except Exception:
        plt.close(fig)
        raise



def visualize_nmr_t2_spectrum_log(depth, t2_centers, t2_spectra, well_name='NMR',
                                  output_dir='output', t2_distribution=None,
                                  t2_values=None, t2_cutoff=None,
                                  clay_cutoff_ms=3.0, depth_scale=200.0,
                                  dpi=160, auxiliary_curves=None,
                                  reference_curves=None):
    """R187: 按 Techlog CMRT-B 1:200 原图重绘核磁组合道与 T2 Distribution。

    道序：深度 / TENS / GR_EDTC / 孔隙度(CMRP_3MS,TCMR,CMFF) / KSDR /
    T2 Distribution（绿色向上填充谱带 + 黄色 T2LM + 红色 T2CUTOFF）。
    谱道横轴 0.3-3000 ms 对数；逐深度灰线为基线；单张长图不分页。
    """
    d = np.asarray(depth, dtype=float)
    c = np.asarray(t2_centers, dtype=float)
    s = np.asarray(t2_spectra, dtype=float)
    if d.size < 2 or c.size < 2 or s.size == 0 or s.shape[0] != d.size:
        logger.warning('T2 谱测井道输入不匹配，跳过：%s', well_name)
        return None
    _proc_setup()
    aux = auxiliary_curves or {}
    refs = reference_curves or {}
    blue = '#0060a8'
    green = '#00a000'
    yellow = '#ffd700'
    x = np.asarray(c, dtype=float)
    mx = np.isfinite(x) & (x > 0)
    x = x[mx]
    spec = np.clip(np.nan_to_num(s, nan=0.0, posinf=0.0, neginf=0.0)[:, mx], 0, None)
    cut = None
    cut_arr = None
    if t2_cutoff is not None:
        cv = np.asarray(t2_cutoff, dtype=float).ravel()
        if cv.size == 1:
            cut = float(cv[0])
        else:
            cut_arr = cv[:d.size]
            good = cv[np.isfinite(cv) & (cv > 0)]
            cut = float(np.nanmedian(good)) if good.size else None
    widths = [0.85, 0.95, 1.00, 1.35, 1.10, 3.60]
    fig, axes, fig_h = _techlog_depth_canvas(d, widths, depth_scale, dpi)
    try:
        lo, hi = float(np.floor(d.min())), float(np.ceil(d.max()))
        major_ticks = np.arange(np.ceil(lo / 10.0) * 10.0, hi + 10.0, 10.0)
        minor_ticks = np.arange(np.ceil(lo / 1.0) * 1.0, hi + 1.0, 1.0)
        for ax in axes:
            ax.set_yticks(major_ticks)
            ax.set_yticks(minor_ticks, minor=True)
            ax.tick_params(axis='y', labelsize=6)
        ax_dep, ax_tens, ax_gr, ax_por, ax_perm, ax = axes
        for ax2 in axes[1:]:
            ax2.tick_params(axis='y', labelleft=False)
        ax_dep.set_ylabel('深度 (m)', fontsize=7)
        ax_dep.yaxis.set_label_coords(-0.10, 0.5)
        ax_dep.set_xlim(0, 1)
        ax_dep.set_xticks([])
        ax_dep.set_title('DEPTH', fontsize=7, loc='left', pad=2)

        def _curve(source, key):
            v = source.get(key)
            if v is None:
                return None
            v = np.asarray(v, dtype=float)
            if v.size == d.size:
                return v
            return None

        tens = _curve(aux, 'tens')
        ax_tens.set_xlim(3000, 13000)
        ax_tens.set_xticks([3000, 8000, 13000])
        ax_tens.set_xticklabels(['3000', '8000', '13000'], fontsize=6)
        if tens is not None:
            ax_tens.plot(tens, d, color='black', lw=0.55)
        ax_tens.set_title('Cable Tension (TENS)\n3000-13000 lbf',
                          fontsize=6.5, loc='left', pad=2, color=blue)

        gr = _curve(aux, 'gr_edtc')
        if gr is None:
            gr = _curve(aux, 'ecgr_edtc')
        ax_gr.set_xlim(0, 150)
        ax_gr.set_xticks([0, 75, 150])
        ax_gr.set_xticklabels(['0', '75', '150'], fontsize=6)
        if gr is not None:
            ax_gr.plot(gr, d, color=green, lw=0.55)
        ax_gr.set_title('Calibrated Gamma Ray\n(GR_EDTC) 0-150 gAPI',
                        fontsize=6.5, loc='left', pad=2, color=blue)

        tcmr = _curve(refs, 'tcmr')
        if tcmr is None:
            tcmr = np.asarray(t2_distribution, dtype=float) if t2_distribution is not None else None
        cmrp = _curve(refs, 'cmrp_3ms')
        cmff = _curve(refs, 'cmff')
        if cmff is None:
            cmff = _curve(refs, 'ffi')
        ax_por.set_xlim(0, 40)
        ax_por.set_xticks([0, 20, 40])
        ax_por.set_xticklabels(['0', '20', '40'], fontsize=6)
        if cmrp is not None:
            ax_por.fill_betweenx(d, 0, np.clip(np.nan_to_num(cmrp) * 100, 0, 40),
                                 color='#4a90d9', alpha=0.55, lw=0)
        if cmff is not None:
            ax_por.plot(np.clip(np.nan_to_num(cmff) * 100, 0, 40), d,
                        color='red', lw=0.5, ls='--')
        if tcmr is not None:
            ax_por.plot(np.clip(np.nan_to_num(tcmr) * 100, 0, 40), d,
                        color='black', lw=0.6)
        ax_por.set_title('CMRP_3MS / TCMR / CMFF\n0-40 pu',
                         fontsize=6.5, loc='left', pad=2, color=blue)

        ksdr = _curve(refs, 'ksdr')
        ax_perm.set_xscale('log')
        ax_perm.set_xlim(0.1, 1000)
        ax_perm.set_xticks([0.1, 1, 10, 100, 1000])
        ax_perm.set_xticklabels(['0.1', '1', '10', '100', '1000'], fontsize=6)
        if ksdr is not None:
            kv = np.clip(np.nan_to_num(ksdr, nan=0.1), 0.1, 1000)
            ax_perm.fill_betweenx(d, 0.1, kv, color='#4a90d9', alpha=0.55, lw=0)
            ax_perm.plot(kv, d, color='black', lw=0.45)
        ax_perm.set_title('SDR Permeability (KSDR)\n0.1-1000 mD',
                          fontsize=6.5, loc='left', pad=2, color=blue)

        step = float(np.median(np.diff(np.sort(d)))) if d.size > 1 else 1.0
        amp_ref = max(0.02, float(np.percentile(spec[spec > 0], 99.5)) if np.any(spec > 0) else 0.02)
        for i in np.flatnonzero(spec.max(axis=1) > 0):
            amp = np.clip(spec[i] / amp_ref, 0, 1.2) * step * 2.6
            ax.fill_between(x, d[i], d[i] - amp,
                            color=green, lw=0, alpha=0.9, rasterized=True, zorder=1)
        stride = 1 if d.size <= 3000 else 2
        for y in d[::stride]:
            ax.axhline(float(y), color='0.55', lw=0.18, zorder=2)
        tlm = np.asarray(t2_values, dtype=float) if t2_values is not None else None
        if tlm is None or tlm.size != d.size:
            tlm = _curve(refs, 't2lm')
        if tlm is None or tlm.size != d.size:
            with np.errstate(divide='ignore', invalid='ignore'):
                w = np.sum(spec, axis=1)
                tlm = np.exp(np.sum(spec * np.log(x)[None, :], axis=1) / np.where(w > 0, w, np.nan))
        ax.plot(tlm, d, color=yellow, lw=0.75, zorder=4)
        ax.set_xscale('log')
        ax.set_xlim(0.3, 3000.0)
        ax.set_xticks([0.3, 1, 10, 100, 1000, 3000])
        ax.set_xticklabels(['0.3', '1', '10', '100', '1000', '3000'], fontsize=6)
        ax.set_xlabel('T2 (ms)', fontsize=7, labelpad=1)
        ax.set_title('T2 Distribution (Diffusion Included)\n'
                     '-0.02  0  0.02 ft3/ft3  |  63 bins  |  T2LM / T2CUTOFF 0.3-3000 ms',
                     fontsize=6.5, loc='left', pad=2, color=blue)
        if cut_arr is not None:
            ax.plot(np.clip(cut_arr, 0.3, 3000), d, color='red', lw=0.9, zorder=5)
        elif cut is not None and np.isfinite(cut) and cut > 0:
            ax.axvline(cut, color='red', lw=0.9, zorder=5)
            ax.text(0.98, 0.02, 'T2CUTOFF %.1f ms' % cut,
                    transform=ax.transAxes, ha='right', va='bottom', fontsize=7,
                    color='red', bbox=dict(fc='white', ec='none', alpha=0.75))
        clay = float(clay_cutoff_ms)
        if clay > 0:
            ax.axvline(clay, color='red', lw=0.5, ls='--', zorder=5)
        fig.suptitle('%s  |  CMRT-B Depth Log Main Format  |  1:%d' % (
                         well_name, int(depth_scale)),
                     fontsize=9, y=1.0 - 0.18 / fig_h)
        out = os.path.join(_proc_dir(output_dir), '%s_t2_spectrum_log.png' % well_name)
        return _techlog_save(fig, out, dpi)
    except Exception:
        plt.close(fig)
        raise


def visualize_nmr_spectrum(depth, t2_centers, t2_spectra, well_name='NMR',
                           output_dir='output', target_depth=None, dpi=200):
    """【R166】核磁 T2 谱图：左侧深度-弛豫时间伪彩，右侧指定深度的 bin 谱。

    输入 t2_spectra 形状 (n_depth, n_bin)，与 t2_centers(ms)、depth 对应。
    输出 <well_name>_t2_spectra_depth.png，文件名与 R150 前兼容。
    """
    d = np.asarray(depth, dtype=float)
    c = np.asarray(t2_centers, dtype=float)
    s = np.asarray(t2_spectra, dtype=float)
    if d.size == 0 or c.size == 0 or s.size == 0:
        logger.warning('核磁谱图输入为空，跳过：%s', well_name)
        return None
    _proc_setup()
    s = np.clip(s, 0, None)
    vmax = float(np.max(s)) if np.max(s) > 0 else 1.0
    fig, (ax1, ax2) = plt.subplots(
        1, 2, figsize=tuple(_nmpt()['figure']['spectrum_figsize']),
        gridspec_kw={'width_ratios': [1.25, 1]})
    try:
        pc = ax1.pcolormesh(c, d, s, cmap=plt.get_cmap(_nmpt()['colors']['spectrum']),
                            norm=matplotlib.colors.LogNorm(
                                vmin=max(vmax * 1e-5, 1e-10), vmax=vmax),
                            shading='auto')
        ax1.set_xscale('log')
        ax1.set_xlim(float(np.min(c)), float(np.max(c)))
        ax1.set_xlabel('T2 弛豫时间 (ms)')
        ax1.set_title('%s - T2 谱随深度分布' % well_name)
        ax1.text(0.02, 0.96, 'T2 bin: 工具原始 T2_DIST（非反演）',
                 transform=ax1.transAxes, va='top', ha='left', fontsize=7,
                 color='0.25', bbox=dict(fc='white', ec='none', alpha=0.7))
        _proc_depth_axis(ax1, d, major=10.0, minor=2.0)  # R184: 10 m 主刻度
        fig.colorbar(pc, ax=ax1, label='信号幅度 (a.u.)')

        if target_depth is None:
            target_depth = d[len(d) // 2]
        idx = int(np.argmin(np.abs(d - float(target_depth))))
        idx = int(np.clip(idx, 0, s.shape[0] - 1))
        widths = np.diff(np.log10(c))
        width = (widths[0] * np.log(10) * c * 0.8) if widths.size else (0.1 * c)
        ax2.bar(c, s[idx], width=width, color='#2b7bba', edgecolor='none')
        ax2.set_xscale('log')
        ax2.set_xlabel('T2 弛豫时间 (ms)')
        ax2.set_ylabel('信号幅度 (a.u.)')
        ax2.set_title('T2 谱 (深度 %.2f m)' % float(d[idx]))
        ax2.grid(True, which='both', ls='--', c='0.7')
    except Exception as exc:
        plt.close(fig)
        logger.warning('核磁谱图绘制失败：%s', exc)
        return None
    fig.tight_layout()
    out = os.path.join(_proc_dir(output_dir), '%s_t2_spectra_depth.png' % well_name)
    return _proc_save(fig, out, dpi)


def visualize_nmr_1d_chart(depth, t2_values=None, porosity=None,
                           clay_bound=None, bvi=None, ffi=None,
                           permeability_sdr=None, permeability_coates=None,
                           pore_throat=None, t2_cutoff=None,
                           well_name='NMR', output_dir='output', dpi=180):
    """【R166】一维核磁解释图版：T2LM / TCMR / CBW-BVI-FFI / 渗透率 / 孔喉。

    输出 <well_name>_nmr_1d_chart.png；缺失的量自动跳过对应道。
    """
    d = np.asarray(depth, dtype=float)
    if d.size == 0:
        return None
    _proc_setup()
    series = [
        ('T2LM (ms)', t2_values, _nmpt()['colors']['t2lm'], True),
        ('TCMR', porosity, _nmpt()['colors']['porosity'], False),
        ('CBW/BVI/FFI', None, '#7f7f7f', False),
        ('渗透率 (mD)', permeability_sdr, _nmpt()['colors']['perm_sdr'], True),
        ('孔喉 (um)', pore_throat, _nmpt()['colors']['pore_throat'], True),
    ]
    avail = [0, 1, 3, 4] if bvi is not None and ffi is not None else [0, 1, 3, 4]
    avail = [i for i in avail if series[i][1] is not None]
    if bvi is not None and ffi is not None:
        avail.insert(2, 2)
    if not avail:
        return None
    fig, axes = plt.subplots(1, len(avail), figsize=(2.6 * len(avail) + 2, 10),
                             sharey=True)
    if len(avail) == 1:
        axes = [axes]
    for ax, si in zip(np.atleast_1d(axes), avail):
        title, vals, color, is_log = series[si]
        if si == 2:
            cb = np.nan_to_num(np.asarray(clay_bound, dtype=float))
            bv = np.nan_to_num(np.asarray(bvi, dtype=float))
            ff = np.nan_to_num(np.asarray(ffi, dtype=float))
            left = np.zeros_like(d, dtype=float)
            for part, col, lab in ((cb, _nmpt()['colors']['cbw'], 'CBW'),
                                   (bv, _nmpt()['colors']['bvi'], 'BVI'),
                                   (ff, _nmpt()['colors']['ffi'], 'FFI')):
                ax.fill_betweenx(d, left, left + part, color=col, alpha=0.55, label=lab)
                left = left + part
            ax.plot(left, d, 'k', lw=1.2, label='总孔隙度')
            if t2_cutoff is not None:
                ax.text(0.02, 0.01, 'T2 cutoff = %s ms' % t2_cutoff,
                        transform=ax.transAxes, fontsize=8, color='#444444')
            ax.legend(loc='upper right', fontsize=7)
            ax.set_xlim(left=0)
        else:
            v = np.asarray(vals, dtype=float)
            ax.plot(v, d, color=color, lw=1.2)
            if is_log:
                ax.set_xscale('log')
            if title.startswith('渗透率') and permeability_coates is not None:
                ax.plot(np.asarray(permeability_coates, dtype=float), d,
                        color=_nmpt()['colors']['perm_coates'], lw=1.0, ls='--', label='Coates')
                ax.legend(loc='upper right', fontsize=7)
        if title.startswith('T2LM') and t2_cutoff:
            ax.axvline(float(t2_cutoff), color='k', ls=':', lw=1)
        ax.set_title(title, fontsize=10)
        ax.set_xlabel(title, fontsize=8)
        _proc_depth_axis(ax, d, major=0, minor=0)
    fig.suptitle('%s - 一维核磁解释图版' % well_name, fontsize=13)
    fig.tight_layout()
    out = os.path.join(_proc_dir(output_dir), '%s_nmr_1d_chart.png' % well_name)
    return _proc_save(fig, out, dpi)


def visualize_nmr_2d_chart(depth, t2_values=None, t1_values=None, d_values=None,
                           bvi=None, ffi=None, porosity=None,
                           permeability_sdr=None, permeability_coates=None,
                           pore_throat=None, t1_t2_matrix=None, t1_axis=None,
                           d_t2_matrix=None, d_axis=None,
                           well_name='NMR', output_dir='output', dpi=180):
    """【R166】二维核磁解释图版：T1/T2、D-T2、BVI-FFI、phi-k、T2-孔喉。

    若传入实测 T1-T2 或 D-T2 二维矩阵（形状 (n_axis, n_t2)），追加真二维
    弛豫时间分布面板；否则用逐深度标量交会并标明 T1/D 为经验模拟。
    输出 <well_name>_nmr_2d_chart.png。
    """
    _proc_setup()
    panels = []
    if t2_values is not None and t1_values is not None:
        panels.append(('T1/T2 vs T2', np.asarray(t2_values, dtype=float),
                       np.asarray(t1_values, dtype=float) /
                       np.where(np.asarray(t2_values, dtype=float) > 0,
                                np.asarray(t2_values, dtype=float), np.nan),
                       'T2 (ms)', 'T1/T2',
                       _nmpt()['colors']['crossplot'], True))
    if t2_values is not None and d_values is not None:
        panels.append(('D vs T2', np.asarray(t2_values, dtype=float),
                       np.asarray(d_values, dtype=float),
                       'T2 (ms)', 'D (m2/s)', 'viridis', True))
    if bvi is not None and ffi is not None:
        panels.append(('FFI vs BVI', np.asarray(bvi, dtype=float),
                       np.asarray(ffi, dtype=float),
                       'BVI', 'FFI', 'viridis', False))
    if porosity is not None and permeability_sdr is not None:
        panels.append(('K vs phi', np.asarray(porosity, dtype=float),
                       np.asarray(permeability_sdr, dtype=float),
                       '孔隙度', 'K_SDR (mD)', 'plasma', True))
    if porosity is not None and permeability_coates is not None:
        panels.append(('K_Coates vs phi', np.asarray(porosity, dtype=float),
                       np.asarray(permeability_coates, dtype=float),
                       '孔隙度', 'K_Coates (mD)', 'plasma', True))
    if t2_values is not None and pore_throat is not None:
        panels.append(('孔喉 vs T2LM', np.asarray(t2_values, dtype=float),
                       np.asarray(pore_throat, dtype=float),
                       'T2LM (ms)', '孔喉半径 (um)', 'cividis', True))
    matrix = None
    if t1_t2_matrix is not None and t1_axis is not None:
        matrix = (np.asarray(t1_t2_matrix, dtype=float), np.asarray(t1_axis, dtype=float),
                  'T1-T2 二维谱', 'T1 (ms)')
    elif d_t2_matrix is not None and d_axis is not None:
        matrix = (np.asarray(d_t2_matrix, dtype=float), np.asarray(d_axis, dtype=float),
                  'D-T2 二维谱', 'D (m2/s)')
    n = len(panels) + (1 if matrix is not None else 0)
    if n == 0:
        return None
    cols = 3 if n >= 4 else 2
    rows = int(np.ceil(n / float(cols)))
    fig, axes = plt.subplots(rows, cols, figsize=(5.0 * cols, 4.4 * rows))
    axes = np.atleast_1d(axes).ravel()
    for ax in axes:
        ax.axis('off')
    for ax, (title, x, y, xlab, ylab, cmap, ylog) in zip(axes, panels):
        m, _ = _proc_valid(x, y)
        if not m.any():
            continue
        sc = ax.scatter(x[:len(m)][m], y[:len(m)][m],
                        c=np.arange(int(m.sum())), cmap=cmap, s=12, alpha=0.65)
        ax.set_xscale('log')
        if ylog:
            ax.set_yscale('log')
        ax.set_xlabel(xlab)
        ax.set_ylabel(ylab)
        ax.set_title(title, fontsize=10)
        ax.grid(True, alpha=0.25)
        fig.colorbar(sc, ax=ax, label='深度序号')
    if matrix is not None:
        ax = axes[len(panels)]
        mat, axis_vals, title, ylab = matrix
        mat = np.clip(mat, 0, None)
        vmax = float(np.max(mat)) if np.max(mat) > 0 else 1.0
        with np.errstate(divide='ignore', invalid='ignore'):
            norm = matplotlib.colors.LogNorm(vmin=max(vmax * 1e-5, 1e-10), vmax=vmax)
        pc = ax.pcolormesh(t2_values if t2_values is not None else
                           np.arange(mat.shape[1]), axis_vals, mat,
                           cmap=_nmpt()['colors']['matrix'], norm=norm, shading='auto')
        ax.set_xscale('log')
        ax.set_xlabel('T2 (ms)')
        ax.set_ylabel(ylab)
        ax.set_title(title + '（实测矩阵）', fontsize=10)
        fig.colorbar(pc, ax=ax, label='幅度')
    fig.suptitle('%s - 二维核磁解释图版（T1/D 未实测时为经验模拟）' % well_name,
                 fontsize=13)
    fig.tight_layout()
    out = os.path.join(_proc_dir(output_dir), '%s_nmr_2d_chart.png' % well_name)
    return _proc_save(fig, out, dpi)


def visualize_nmr_results(depth, t2_centers, t2_spectra, well_name='NMR',
                          output_dir='output', t1_values=None, d_values=None,
                          t2_values=None, interval_porosities=None, porosity=None,
                          clay_bound=None, bvi=None, ffi=None,
                          permeability_sdr=None, permeability_coates=None,
                          pore_throat=None, t2_cutoff=None,
                          t1_t2_matrix=None, t1_axis=None,
                          d_t2_matrix=None, d_axis=None, dpi=200,
                          reference_curves=None, auxiliary_curves=None,
                          make_pdf=True, t2_spectrum_log=True,
                          t2_spectrum_depth_scale=200.0):
    """【R166】核磁全套可视化总入口（处理模块唯一需要调用的绘图函数）。

    产出：兼容旧文件名的 7 张 PNG + 一维/二维解释图版 + 合并 PDF。
    返回生成的 PNG/PDF 绝对路径列表；单项失败只记 warning，不影响其它图。
    """
    d = np.asarray(depth, dtype=float)
    out_dir = _proc_dir(output_dir)
    made = []

    def _add(fn, *args, **kwargs):
        try:
            p = fn(*args, **kwargs)
            if p:
                made.append(p)
        except Exception as exc:
            logger.warning('核磁图版 %s 生成失败：%s', getattr(fn, '__name__', fn), exc)

    if t2_spectrum_log:
        _add(visualize_nmr_t2_spectrum_log, d, t2_centers, t2_spectra, well_name, out_dir,
             t2_distribution=porosity, t2_values=t2_values, t2_cutoff=t2_cutoff,
             auxiliary_curves=auxiliary_curves, reference_curves=reference_curves,
             depth_scale=t2_spectrum_depth_scale, dpi=160)
    _add(visualize_nmr_techlog, d, t2_centers, t2_spectra, well_name, out_dir,
         porosity=porosity, t2_values=t2_values,
         permeability_sdr=permeability_sdr, t2_cutoff=t2_cutoff,
         reference_curves=reference_curves, auxiliary_curves=auxiliary_curves,
         dpi=160)
    _add(visualize_nmr_spectrum, d, t2_centers, t2_spectra, well_name, out_dir,
         dpi=dpi)
    _add(visualize_nmr_t1t2_section, t1_values, t2_values, d, well_name, out_dir, dpi=dpi)
    _add(visualize_nmr_t2d_section, t2_values, d_values, d, well_name, out_dir, dpi=dpi)
    _add(visualize_nmr_porosity_stack, d, interval_porosities, well_name, out_dir, dpi=dpi)
    _add(visualize_nmr_fluid_volumes, d, clay_bound, bvi, ffi, well_name, out_dir, dpi=dpi)
    _add(visualize_nmr_permeability, d, permeability_sdr, permeability_coates,
         well_name, out_dir, dpi=dpi)
    _add(visualize_nmr_interval_porosity, d, interval_porosities, well_name, out_dir, dpi=dpi)
    _add(visualize_nmr_1d_chart, d, t2_values=t2_values, porosity=porosity,
         clay_bound=clay_bound, bvi=bvi, ffi=ffi,
         permeability_sdr=permeability_sdr, permeability_coates=permeability_coates,
         pore_throat=pore_throat, t2_cutoff=t2_cutoff,
         well_name=well_name, output_dir=out_dir, dpi=dpi)
    _add(visualize_nmr_2d_chart, d, t2_values=t2_values, t1_values=t1_values,
         d_values=d_values, bvi=bvi, ffi=ffi, porosity=porosity,
         permeability_sdr=permeability_sdr, permeability_coates=permeability_coates,
         pore_throat=pore_throat, t1_t2_matrix=t1_t2_matrix, t1_axis=t1_axis,
         d_t2_matrix=d_t2_matrix, d_axis=d_axis,
         well_name=well_name, output_dir=out_dir, dpi=dpi)

    if make_pdf and made:
        try:
            from PIL import Image as _PILImage
            imgs = [_PILImage.open(p).convert('RGB') for p in made
                    if str(p).lower().endswith('.png')]
            if imgs:
                pdf = os.path.join(out_dir, '%s_nmr_charts.pdf' % well_name)
                imgs[0].save(pdf, 'PDF', resolution=float(dpi),
                             save_all=True, append_images=imgs[1:])
                made.append(os.path.abspath(pdf))
        except Exception as exc:
            logger.warning('核磁图版 PDF 合并失败：%s', exc)
    return made


def visualize_nmr_t1t2_section(t1_values, t2_values, depth, well_name='NMR',
                               output_dir='output', dpi=200):
    """T1/T2 比值的 T2-深度剖面（兼容 <well>_t1_t2_crossplot.png）。"""
    t1 = np.asarray(t1_values, dtype=float)
    t2 = np.asarray(t2_values, dtype=float)
    d = np.asarray(depth, dtype=float)
    mask, _ = _proc_valid(t1, t2, d)
    mask &= (t2[:len(mask)] > 0)
    if not mask.any():
        return None
    _proc_setup()
    fig, ax = plt.subplots(figsize=(12, 10))
    ratio = (t1 / np.where(t2 > 0, t2, np.nan))[:len(mask)][mask]
    sc = ax.scatter(t2[:len(mask)][mask], d[:len(mask)][mask], c=ratio,
                    cmap='jet', alpha=0.5, s=20)
    fig.colorbar(sc, ax=ax, label='T1/T2 比值')
    xlo = max(0.1, float(np.min(t2[:len(mask)][mask])) * 0.9)
    xhi = float(np.max(t2[:len(mask)][mask])) * 1.1
    ylo = float(np.min(d[:len(mask)][mask]))
    yhi = float(np.max(d[:len(mask)][mask]))
    ax.plot([xlo, xhi], [ylo, ylo], 'b--',
            label='水线 T1/T2≈%s' % _nmpt()['fluid_refs'].get('water_t1_t2', 1.0))
    ax.plot([xlo, xhi], [ylo + (yhi - ylo) * 0.3, ylo + (yhi - ylo) * 0.3],
            'g--', label='油线 T1/T2≈%s' % _nmpt()['fluid_refs'].get('oil_t1_t2', 1.8))
    ax.plot([xlo, xhi], [ylo + (yhi - ylo) * 0.6, ylo + (yhi - ylo) * 0.6],
            'r--', label='气线 T1/T2≈%s' % _nmpt()['fluid_refs'].get('gas_t1_t2', 2.5))
    ax.set_xscale('log')
    ax.set_xlim(xlo, xhi)
    ax.set_xlabel('T2 (ms)')
    ax.set_title('%s - T1/T2 交汇剖面（深度）' % well_name)
    _proc_depth_axis(ax, d[:len(mask)][mask])
    ax.legend(loc='upper right', fontsize=8)
    fig.tight_layout()
    out = os.path.join(_proc_dir(output_dir), '%s_t1_t2_crossplot.png' % well_name)
    return _proc_save(fig, out, dpi)


def visualize_nmr_t2d_section(t2_values, d_values, depth, well_name='NMR',
                              output_dir='output', dpi=200):
    """D 着色的 T2-深度剖面（兼容 <well>_t2_d_crossplot.png）。"""
    t2 = np.asarray(t2_values, dtype=float)
    dv = np.asarray(d_values, dtype=float)
    dd = np.asarray(depth, dtype=float)
    mask, _ = _proc_valid(t2, dv, dd)
    mask &= (t2[:len(mask)] > 0)
    if not mask.any():
        return None
    _proc_setup()
    fig, ax = plt.subplots(figsize=(12, 10))
    sc = ax.scatter(t2[:len(mask)][mask], dd[:len(mask)][mask],
                    c=dv[:len(mask)][mask], cmap='jet', alpha=0.5, s=20)
    fig.colorbar(sc, ax=ax, label='D (m2/s)')
    xlo = max(0.1, float(np.min(t2[:len(mask)][mask])) * 0.9)
    xhi = float(np.max(t2[:len(mask)][mask])) * 1.1
    ax.set_xscale('log')
    ax.set_xlim(xlo, xhi)
    ax.set_xlabel('T2 (ms)')
    ax.set_title('%s - T2/D 交汇剖面（D 为经验模拟）' % well_name)
    _proc_depth_axis(ax, dd[:len(mask)][mask])
    fig.tight_layout()
    out = os.path.join(_proc_dir(output_dir), '%s_t2_d_crossplot.png' % well_name)
    return _proc_save(fig, out, dpi)


def visualize_nmr_porosity_stack(depth, interval_porosities, well_name='NMR',
                                 output_dir='output', dpi=200):
    """7 个 T2 区间孔隙度随深度堆叠图（兼容 <well>_porosity_stack.png）。"""
    d = np.asarray(depth, dtype=float)
    if d.size == 0 or interval_porosities is None or len(interval_porosities) == 0:
        return None
    _proc_setup()
    _iv = _nmpt()['intervals']
    colors = [v.get('color', 'gray') for v in _iv]
    labels = [v.get('label', '') for v in _iv]
    fig, ax = plt.subplots(figsize=(12, 10))
    left = np.zeros_like(d, dtype=float)
    for i in range(min(len(interval_porosities), len(colors))):
        part = np.nan_to_num(np.asarray(interval_porosities[i], dtype=float))
        ax.fill_betweenx(d, left, left + part, color=colors[i], alpha=0.5,
                         label=labels[i])
        left = left + part
    ax.plot(left, d, 'k', lw=2, label='总孔隙度')
    ax.set_xlim(0, max(float(np.max(left)) * 1.1, 1e-6))
    ax.set_xlabel('孔隙度')
    ax.set_title('%s - T2 区间孔隙度堆叠图' % well_name)
    _proc_depth_axis(ax, d)
    ax.legend(loc='upper right', fontsize=8)
    fig.tight_layout()
    out = os.path.join(_proc_dir(output_dir), '%s_porosity_stack.png' % well_name)
    return _proc_save(fig, out, dpi)


def visualize_nmr_fluid_volumes(depth, clay_bound, bvi, ffi, well_name='NMR',
                                output_dir='output', dpi=200):
    """CBW/BVI/FFI 三类流体体积堆叠图（兼容 <well>_fluid_volumes.png）。"""
    d = np.asarray(depth, dtype=float)
    parts = [np.asarray(a, dtype=float) if a is not None else np.zeros_like(d)
             for a in (clay_bound, bvi, ffi)]
    if d.size == 0:
        return None
    _proc_setup()
    fig, ax = plt.subplots(figsize=(12, 10))
    left = np.zeros_like(d, dtype=float)
    for part, col, lab in zip(parts, [_nmpt()['colors']['cbw'],
                                  _nmpt()['colors']['bvi'],
                                  _nmpt()['colors']['ffi']],
                              ['CBW 黏土束缚水', 'BVI 毛管束缚水', 'FFI 可动流体']):
        ax.fill_betweenx(d, left, left + np.nan_to_num(part),
                         color=col, alpha=0.5, label=lab)
        left = left + np.nan_to_num(part)
    ax.plot(left, d, 'k', lw=2, label='总流体')
    ax.set_xlim(0, max(float(np.max(left)) * 1.1, 1e-6))
    ax.set_xlabel('流体体积')
    ax.set_title('%s - 核磁流体体积随深度变化' % well_name)
    _proc_depth_axis(ax, d)
    ax.legend(loc='upper right', fontsize=8)
    fig.tight_layout()
    out = os.path.join(_proc_dir(output_dir), '%s_fluid_volumes.png' % well_name)
    return _proc_save(fig, out, dpi)


def visualize_nmr_permeability(depth, permeability_sdr, permeability_coates,
                               well_name='NMR', output_dir='output', dpi=200):
    """SDR/Coates 渗透率深度曲线（兼容 <well>_permeability_depth.png）。"""
    d = np.asarray(depth, dtype=float)
    if d.size == 0:
        return None
    _proc_setup()
    fig, ax = plt.subplots(figsize=(12, 10))
    if permeability_sdr is not None:
        ax.plot(np.asarray(permeability_sdr, dtype=float), d, 'b', lw=1.5,
                label='K_SDR')
    if permeability_coates is not None:
        ax.plot(np.asarray(permeability_coates, dtype=float), d, 'r', lw=1.5,
                label='K_Coates')
    ax.set_xscale('log')
    ax.set_xlabel('渗透率 (mD)')
    ax.set_title('%s - 核磁渗透率随深度变化' % well_name)
    _proc_depth_axis(ax, d)
    ax.legend(loc='upper right', fontsize=8)
    fig.tight_layout()
    out = os.path.join(_proc_dir(output_dir), '%s_permeability_depth.png' % well_name)
    return _proc_save(fig, out, dpi)


def visualize_nmr_interval_porosity(depth, interval_porosities, well_name='NMR',
                                    output_dir='output', dpi=200):
    """100-300 ms 自由流体区间孔隙度深度曲线（兼容旧文件名）。

    R166 修正：旧版标题写 100-1000ms 却取索引 4（实际 100-300 ms），
    这里按区间定义取索引 4 并如实标注；若需 300-1000 ms 请用索引 5。
    """
    d = np.asarray(depth, dtype=float)
    if d.size == 0 or interval_porosities is None or len(interval_porosities) < 5:
        return None
    _proc_setup()
    v = np.nan_to_num(np.asarray(interval_porosities[4], dtype=float))
    fig, ax = plt.subplots(figsize=(12, 10))
    ax.plot(v, d, 'green', lw=1.5, label='100-300ms 孔隙度')
    ax.set_xlim(0, max(float(np.max(v)) * 1.1, 1e-6))
    ax.set_xlabel('孔隙度')
    ax.set_title('%s - 100-300ms 区间孔隙度随深度变化' % well_name)
    _proc_depth_axis(ax, d)
    ax.legend(loc='upper right', fontsize=8)
    fig.tight_layout()
    out = os.path.join(_proc_dir(output_dir), '%s_porosity_100_1000.png' % well_name)
    return _proc_save(fig, out, dpi)


def visualize_fmi_results(results, output_dir='output', samples=None,
                          color_img=None, dpi=180):
    """【R166】电成像成果图：孔隙度、孔缝计数、代表深度原图/二值对照。

    samples: 可选 [(深度, 原图 ndarray, 二值图 ndarray, 孔隙度), ...]
    output_dir/visualization 下文件名与 R150 保持一致。
    """
    r = results or {}
    d = np.asarray(r.get('depth', []), dtype=float)
    viz = os.path.join(_proc_dir(output_dir), 'visualization')
    os.makedirs(viz, exist_ok=True)
    made = []
    _proc_setup()
    if d.size:
        if r.get('porosity') is not None:
            fig, ax = plt.subplots(figsize=(10, 12))
            ax.plot(np.asarray(r['porosity'], dtype=float), d, color='#1f77b4')
            ax.set_xlabel('Porosity')
            ax.set_title('孔隙度随深度变化（电成像）')
            _proc_depth_axis(ax, d)
            fig.tight_layout()
            made.append(_proc_save(fig, os.path.join(viz, 'porosity_depth.png'), dpi))
        if r.get('pore_count') is not None or r.get('fracture_count') is not None:
            fig, ax = plt.subplots(figsize=(10, 12))
            if r.get('pore_count') is not None:
                ax.plot(np.asarray(r['pore_count'], dtype=float), d, label='溶孔')
            if r.get('fracture_count') is not None:
                ax.plot(np.asarray(r['fracture_count'], dtype=float), d, label='裂缝')
            ax.set_xlabel('Count')
            ax.set_title('溶孔/裂缝计数随深度变化')
            _proc_depth_axis(ax, d)
            ax.legend(loc='upper right', fontsize=8)
            fig.tight_layout()
            made.append(_proc_save(fig, os.path.join(viz, 'pore_fracture_count.png'), dpi))
        for i, (dep, img, binary, poro) in enumerate(samples or []):
            fig, axes = plt.subplots(1, 2, figsize=(15, 5))
            axes[0].imshow(np.asarray(img), cmap='gray', vmin=0, vmax=1)
            axes[0].set_title('原始电阻率成像 (深度 %.2f m)' % float(dep))
            axes[1].imshow(np.asarray(binary), cmap='binary')
            axes[1].set_title('孔缝识别 (孔隙度 %.4f)' % float(poro))
            for ax in axes:
                ax.set_xticks([])
                ax.set_yticks([])
            fig.tight_layout()
            made.append(_proc_save(
                fig, os.path.join(viz, 'sample_%d_depth_%.2f.png' % (i, float(dep))), dpi))
    if color_img is not None:
        out_img = os.path.join(viz, 'processed_image.png')
        try:
            import cv2
            cv2.imwrite(out_img, np.asarray(color_img))
            made.append(os.path.abspath(out_img))
        except Exception as exc:
            logger.warning('电成像标注图导出失败：%s', exc)
    return made


def visualize_electrical_image(image, depth, dip=None, dip_az=None,
                               breakout_flag=None, well_name='FMI',
                               output_dir='output', dpi=160):
    """【R166】电成像归一化图 + 倾角方位拾取 + 崩落标记（统一走 logvis）。"""
    img = np.asarray(image)
    if img.ndim != 2 or img.size == 0:
        return None
    _proc_setup()
    fig, ax = plt.subplots(figsize=(14, 9))
    dd = np.asarray(depth, dtype=float)
    # R174: 图像与散点必须同一坐标系统；有真实深度时用 extent 统一到米，
    # 否则 imshow 的 0..121291 行像素坐标会把 6410..6718m 散点压到顶部。
    if dd.size == img.shape[0] and np.isfinite(dd).all():
        ax.imshow(img, aspect='auto', cmap='gray', vmin=0, vmax=1,
                  extent=(0.0, float(img.shape[1]), float(dd[-1]), float(dd[0])))
        ax.set_ylim(float(dd[-1]), float(dd[0]))
    else:
        ax.imshow(img, aspect='auto', cmap='gray', vmin=0, vmax=1)
    ok = np.isfinite(np.asarray(dip, dtype=float)) if dip is not None else np.zeros(img.shape[0], bool)
    if ok.any():
        rows = np.where(ok)[0]
        # R174: x=倾角方位换算到方位像素，y=真实深度（原实现把行号/倾角值当坐标）
        xaz = np.mod(np.asarray(dip_az, dtype=float)[ok], 360.0) / 360.0 * img.shape[1]
        ax.scatter(xaz, dd[rows], c=np.asarray(dip_az)[ok],
                   cmap='hsv', s=8, label='倾角/方位')
    bo = np.asarray(breakout_flag, dtype=bool) if breakout_flag is not None else np.zeros(img.shape[0], bool)
    if bo.any():
        rows_b = np.where(bo)[0]
        ax.scatter(np.full(int(bo.sum()), img.shape[1] - 2), dd[rows_b],
                   c='red', marker='s', s=6, label='崩落')
    ax.set_xlabel('井眼方位（像素）')
    ax.set_ylabel('深度 (m)' if dd.size == img.shape[0] else '深度索引')
    ax.set_title('%s 归一化成像 / 倾角 / 崩落' % well_name)
    if ok.any() or bo.any():
        ax.legend(loc='upper right', fontsize=8)
    fig.tight_layout()
    viz = os.path.join(_proc_dir(output_dir), 'visualization')
    os.makedirs(viz, exist_ok=True)
    out = os.path.join(viz, 'fmi_advanced_image.png')
    return _proc_save(fig, out, dpi)


def visualize_imaging_static_dynamic(image_static, image_dynamic, depth=None,
                                     prefix='fmi', title='电成像',
                                     output_dir='output', dpi=160,
                                     depth_scale=40.0, output_style='standard',
                                     aux_curves=None, well_name=None):
    """【R171d/R177】成像静态/动态归一化成对图（先静态后动态）。

    static=全井统一百分位均衡（岩相/岩性对比用）；dynamic=滑窗均衡（缝洞增强）。
    depth 存在时 y 轴用真实深度，图像纵轴按 depth_scale（默认 1:40）物理比例
    输出：1 m 井深对应 25 mm 图面。图幅高度由井段长度计算，保存时不得使用
    bbox_inches='tight' 裁切，否则会破坏比例。DPI 写入 PNG，按 100% 打印/显示
     即可与 Techlog 同比例对比；横向为展开显示宽度，不参与深度比例定义。
    静/动态均用 turbo 彩色图显示归一化响应，色条仅表示相对高低。
    """
    made = []
    _proc_setup()
    viz = os.path.join(_proc_dir(output_dir), 'visualization')
    os.makedirs(viz, exist_ok=True)
    d = np.asarray(depth, dtype=float) if depth is not None else None
    if output_style == 'techlog':
        # R178: 用户指定不分页。单张长图保持 1:40，版式参照 SPS-108 Techlog：
        # 动态等化井眼图 + N-E-S-W 真北方位 + 深度网格 + 辅助曲线道。
        from matplotlib.colors import LinearSegmentedColormap
        arr = np.asarray(image_dynamic, dtype=float)
        if arr is None or arr.ndim != 2 or d is None or d.size != arr.shape[0]:
            return []
        span = float(d[-1] - d[0])
        plot_h = span * 1000.0 / float(depth_scale) / 25.4
        margin = 1.5
        fig_h = plot_h + margin
        fig_w = 8.27  # A4 宽度；用户要求不分页，仅复用 Techlog 横向图版比例
        fig = plt.figure(figsize=(fig_w, fig_h))
        bottom = 0.75 / fig_h
        height = plot_h / fig_h
        ax = fig.add_axes((0.075, bottom, 0.40, height))
        cmap = LinearSegmentedColormap.from_list(
            'techlog_fmi', ['#24120a', '#6b3d20', '#b9824e', '#ead2aa'])
        ax.imshow(arr, aspect='auto', cmap=cmap, vmin=0, vmax=1,
                  extent=(0.0, 360.0, float(d[-1]), float(d[0])),
                  interpolation='antialiased')
        ax.set_xlim(0, 360)
        ax.set_xticks([0, 90, 180, 270, 360], ['N', 'E', 'S', 'W', 'N'])
        ax.xaxis.tick_top()
        ax.set_xlabel('Orientation: North Azimuth', labelpad=5)
        ax.set_ylabel('Measured Depth (m)')
        step = 5.0 if span > 25 else 1.0
        ticks = np.arange(np.floor(d[0] / step) * step, d[-1] + step * 0.5, step)
        ax.set_yticks(ticks)
        ax.set_yticks(np.arange(np.floor(d[0]) , np.ceil(d[-1]) + 1, 1.0), minor=True)
        ax.grid(which='major', color='#777777', linewidth=0.35, alpha=0.65)
        ax.grid(which='minor', color='#bbbbbb', linewidth=0.18, alpha=0.45)
        ax.tick_params(axis='both', labelsize=7)
        # 辅助道顺序参照 Techlog：C1/C2、井斜、井眼方位、极板1方位、相关电阻率。
        specs = [('C1', 'C1 (in)'), ('C2', 'C2 (in)'), ('DEVIM', 'DEVIM (deg)'),
                 ('HAZI', 'HAZI (deg)'), ('P1NO', 'P1NO (deg)'),
                 ('FBCR', 'FBCR (kohm)')]
        aux = aux_curves or {}
        tracks = [(k, lab, np.asarray(aux.get(k), dtype=float)) for k, lab in specs
                  if k in aux and np.asarray(aux.get(k)).size == d.size
                  and np.isfinite(aux[k]).any()]
        start, width, gap = 0.545, 0.057, 0.010
        for i, (key, label, vals) in enumerate(tracks):
            a = fig.add_axes((start + i * (width + gap), bottom, width, height),
                             sharey=ax)
            x = vals / 1000.0 if key == 'FBCR' else vals
            if key == 'FBCR':
                good = np.isfinite(x) & (x > 0)
                a.plot(x[good], d[good], color='#7a2f1c', linewidth=0.45)
                a.set_xscale('log')
            else:
                a.plot(x, d, color='#7a2f1c', linewidth=0.45)
            a.set_title(label, fontsize=7, pad=6)
            a.tick_params(axis='both', labelsize=6)
            a.grid(True, color='#dddddd', linewidth=0.2)
            a.tick_params(axis='y', left=False, labelleft=False)
        fig.text(0.5, 1.0 - 0.22 / fig_h,
                 '%s  |  FMI P1NO-Oriented Image Log  |  Index Scale: 1:%g' %
                 (well_name or title, float(depth_scale)),
                 ha='center', va='center', fontsize=10, fontweight='bold')
        fig.text(0.5, 1.0 - 0.48 / fig_h,
                 'Dynamic Histogram Normalization - FMI Equalized Borehole Image',
                 ha='center', va='center', fontsize=8)
        fig.text(0.5, 0.012,
                 '纵向比例 1:%g（100%% 打印/显示）｜井段 %.2f–%.2f m｜图面井深 %.1f mm｜不分页' %
                 (float(depth_scale), float(d[0]), float(d[-1]), plot_h * 25.4),
                 ha='center', va='bottom', fontsize=8)
        out = os.path.join(viz, prefix + '_techlog_image.png')
        fig.savefig(out, dpi=_proc_dpi(dpi), facecolor='white')
        plt.close(fig)
        return [os.path.abspath(out)]
    for name, img, sub in (
            (prefix + '_static_image.png', image_static,
             '静态归一化（全井统一，岩相对比）'),
            (prefix + '_dynamic_image.png', image_dynamic,
             '动态增强（滑窗均衡，缝洞识别）')):
        arr = np.asarray(img, dtype=float) if img is not None else None
        if arr is None or arr.ndim != 2 or arr.size == 0:
            continue
        extent = None
        if d is not None and d.size == arr.shape[0] and np.isfinite(d).all():
            extent = (0.0, float(arr.shape[1]), float(d[-1]), float(d[0]))
        # R177: 不再将显示高度截断到 2400 行；由最终物理图幅决定分辨率，
        # 避免 1:40 输出时每行数据被放大成粗大色块。图像数据本身不变。
        display = arr
        valid_scale = (extent is not None and np.isfinite(depth_scale)
                       and depth_scale > 0 and d[-1] > d[0])
        if valid_scale:
            scale = float(depth_scale)
            # 1:scale -> 1 m 深度 = 1000/scale mm 图面。
            plot_height_in = (float(d[-1] - d[0]) * 1000.0 / scale) / 25.4
            margin_in = 1.5  # 上下各 0.75 in，留给标题、轴标和比例说明
            fig_h = plot_height_in + margin_in
            fig_w = 7.5
            fig = plt.figure(figsize=(fig_w, fig_h))
            # add_axes 使用物理坐标，确保图像轴高度严格满足深度比例。
            bottom = 0.75 / fig_h
            height = plot_height_in / fig_h
            ax = fig.add_axes((0.13, bottom, 0.66, height))
        else:
            fig, ax = plt.subplots(figsize=(9, 12))
        im = ax.imshow(display, aspect='auto', cmap='turbo', vmin=0, vmax=1,
                       extent=extent)
        cb = fig.colorbar(im, ax=ax, pad=0.03, fraction=0.045)
        cb.set_label('归一化响应（相对高低）')
        ax.set_title('%s %s' % (title, sub), pad=8)
        if extent:
            ax.set_ylabel('深度 (m)')
            ax.set_xlabel('方位（像素，0° 起）')
        else:
            ax.set_xlabel('方位（像素）')
            ax.set_ylabel('深度索引')
        if valid_scale:
            fig.text(0.5, 0.012,
                     '纵向比例 1:%g（100%% 打印/显示）｜井段 %.2f–%.2f m｜'
                     '图面井深 %.1f mm' %
                     (scale, float(d[0]), float(d[-1]), plot_height_in * 25.4),
                     ha='center', va='bottom', fontsize=9)
            # 禁用 tight 裁边：任何裁切都会改变已标定的物理比例。
            out = os.path.join(viz, name)
            fig.savefig(out, dpi=_proc_dpi(dpi), facecolor='white')
            plt.close(fig)
            made.append(os.path.abspath(out))
        else:
            made.append(_proc_save(fig, os.path.join(viz, name), dpi))
    return made


def visualize_qc_polar(acc_xy=None, mag_xy=None, well_name='QC',
                       output_dir='output', dpi=140):
    """【R171d】加速度/磁通圆形 QC 图（水平分量矢量极坐标分布）。

    工具旋转时水平矢量应绕参考圆（r=中位归一 1）分布；散点偏离参考圆、
    聚束或半径突变指示磁干扰/粘滑。acc_xy / mag_xy: (x, y) 数组对。
    """
    if acc_xy is None and mag_xy is None:
        return None
    _proc_setup()
    viz = os.path.join(_proc_dir(output_dir), 'visualization')
    os.makedirs(viz, exist_ok=True)
    panels = []
    if mag_xy is not None:
        panels.append(('磁通水平矢量圆形分布', mag_xy))
    if acc_xy is not None:
        panels.append(('加速度水平矢量圆形分布', acc_xy))
    fig, axes = plt.subplots(1, len(panels), figsize=(7.0 * len(panels), 7.0),
                             subplot_kw={'projection': 'polar'})
    axes = np.atleast_1d(axes)
    for ax, (ttl, xy) in zip(axes, panels):
        x = np.asarray(xy[0], dtype=float).ravel()
        y = np.asarray(xy[1], dtype=float).ravel()
        ok = np.isfinite(x) & np.isfinite(y)
        x, y = x[ok], y[ok]
        if x.size < 10:
            ax.set_title(ttl + '（有效数据不足）', fontsize=10)
            continue
        r = np.hypot(x, y)
        med = float(np.median(r))
        th = np.arctan2(y, x)
        rn = r / max(med, 1e-9)
        ax.scatter(th, rn, s=4, alpha=0.30, color='#1f77b4')
        th_ref = np.linspace(0.0, 2.0 * np.pi, 361)
        ax.plot(th_ref, np.ones_like(th_ref), 'r--', lw=1.2,
                label='r=1 参考（中位）')
        dev = float(np.percentile(np.abs(rn - 1.0), 95))
        unit = 'm/s²' if '加速度' in ttl else 'nT'
        ttl = '%s\n中位水平幅值=%.4g %s' % (ttl, med, unit)
        if '加速度' in ttl:
            # R174: 水平加速度天然离散，不能用绕圆偏离直接判粘滑；
            # 粘滑以 QC 报告“合加速度抖动 P95”为准，本图只展示离散度。
            verdict = '离散度展示（粘滑以合加速度抖动P95为准）'
        else:
            verdict = ('矢量偏离参考圆：磁干扰风险' if dev > 0.20
                       else '绕圆分布正常')
        ax.set_title('%s\n|r-1| P95=%.2f，%s' % (ttl, dev, verdict),
                     fontsize=10)
        ax.legend(loc='upper right', bbox_to_anchor=(1.28, 1.10), fontsize=8)
        ax.set_rlabel_position(0)
    fig.tight_layout()
    out = os.path.join(viz, 'qc_polar_acc_mag.png')
    _proc_save(fig, out, dpi)
    return os.path.abspath(out)


def visualize_acoustic_image(amplitude_image, traveltime_image, dip=None,
                             dip_az=None, breakout_flag=None, well_name='UBI',
                             output_dir='output', dpi=160):
    """【R166】声成像幅度 + 传播时间双通道图（统一走 logvis）。"""
    a = np.asarray(amplitude_image)
    t = np.asarray(traveltime_image)
    if a.ndim != 2 or t.ndim != 2:
        return None
    _proc_setup()
    fig, axes = plt.subplots(1, 2, figsize=(14, 10), sharey=True)
    axes[0].imshow(a, aspect='auto', cmap='gray')
    axes[0].set_title('UBI 幅度（归一化）')
    axes[1].imshow(t, aspect='auto', cmap='viridis')
    axes[1].set_title('UBI 传播时间（归一化）')
    ok = np.isfinite(np.asarray(dip, dtype=float)) if dip is not None else np.zeros(a.shape[0], bool)
    if ok.any():
        axes[0].scatter(np.zeros(int(ok.sum())), np.where(ok)[0],
                        c=np.asarray(dip_az)[ok], cmap='hsv', s=8)
    bo = np.asarray(breakout_flag, dtype=bool) if breakout_flag is not None else np.zeros(a.shape[0], bool)
    if bo.any():
        axes[0].scatter(np.full(int(bo.sum()), a.shape[1] - 1), np.where(bo)[0],
                        c='red', marker='s', s=6)
    axes[0].set_xlabel('方位（像素）')
    axes[1].set_xlabel('方位（像素）')
    axes[0].set_ylabel('深度索引（自上而下）')
    fig.tight_layout()
    viz = os.path.join(_proc_dir(output_dir), 'visualization')
    os.makedirs(viz, exist_ok=True)
    out = os.path.join(viz, 'ubi_amplitude_traveltime.png')
    return _proc_save(fig, out, dpi)


def visualize_nmr_project(well_name, out_dir='', source_dir='',
                          processed_csv='', nmr_csv='', output_dir='',
                          dpi=180):
    """【R166】从项目产物直接生成核磁谱图与一/二维解释图版（供 logInt/GUI 调用）。

    读取 <井名>_nmr_results_latest.csv（Depth + 7 个区间列）作 T2 谱近似，
    读取 <井名>_processed.csv 的 T2LM/TCMR/BVI/FFI 等标量作解释图版。
    """
    _proc_setup()
    base = str(out_dir or '')
    target = str(output_dir or base or 'output')
    p_csv = str(processed_csv or os.path.join(base, '%s_processed.csv' % well_name))
    n_csv = str(nmr_csv or os.path.join(base, '%s_nmr_results_latest.csv' % well_name))
    # 【R190】无 processed.csv 时回退按井名读成果 LAS 的核磁标量
    if not os.path.exists(p_csv) and not os.path.exists(n_csv):
        p_las = find_well_las(base, well_name)
        if not p_las:
            logger.warning('核磁项目出图：找不到 %s / %s / <井名>.las', p_csv, n_csv)
            return []
        p_csv = p_las
    scalars = {}
    if os.path.exists(p_csv):
        try:
            if p_csv.lower().endswith(('.las', '.las2')):
                pdf = read_las_sanitized(p_csv).df().reset_index()
            else:
                pdf = pd.read_csv(p_csv, encoding='utf-8-sig')
            dep_col = next((c for c in ('MD', 'DEPTH', 'Depth') if c in pdf.columns), None)
            if dep_col:
                scalars['depth'] = pd.to_numeric(pdf[dep_col], errors='coerce').values
                for key, src in (('t2_values', 'T2LM'), ('porosity', 'TCMR'),
                                 ('bvi', 'BVI'), ('ffi', 'FFI'),
                                 ('permeability_sdr', 'NMR_PERM_SDR'),
                                 ('permeability_coates', 'NMR_PERM_COATES'),
                                 ('pore_throat', 'NMR_PORE_THROAT')):
                    if src in pdf.columns:
                        scalars[key] = pd.to_numeric(pdf[src], errors='coerce').values
        except Exception as exc:
            logger.warning('读取处理曲线失败：%s', exc)
    if os.path.exists(n_csv):
        try:
            ndf = pd.read_csv(n_csv, encoding='utf-8-sig')
            dep_col = next((c for c in ('Depth', 'DEPTH', 'MD') if c in ndf.columns), None)
            if dep_col:
                dep = pd.to_numeric(ndf[dep_col], errors='coerce').values
                scalars['depth'] = dep
                for key, src in (('t1_values', 'T1'), ('d_values', 'D')):
                    if src in ndf.columns:
                        scalars[key] = pd.to_numeric(ndf[src], errors='coerce').values
                cols = [c for c in ndf.columns if re.match(r'^[\d.]+-[\d.]+ms$', str(c).strip())]
                if cols:
                    cols.sort(key=lambda c: float(str(c).split('-')[0]))
                    centers = np.array([float(str(c).split('-')[0]) for c in cols])
                    spec = np.column_stack([
                        pd.to_numeric(ndf[c], errors='coerce').values for c in cols])
                    scalars['t2_centers'] = centers
                    scalars['t2_spectra'] = spec
                    scalars['interval_porosities'] = [spec[:, i] for i in range(spec.shape[1])]
        except Exception as exc:
            logger.warning('读取核磁区间谱失败：%s', exc)
    if 'depth' not in scalars:
        return []
    made = []
    if 't2_spectra' in scalars:
        p = visualize_nmr_spectrum(scalars['depth'], scalars['t2_centers'],
                                   scalars['t2_spectra'], well_name, target, dpi=dpi)
        if p:
            made.append(p)
    p = visualize_nmr_1d_chart(scalars['depth'],
                               t2_values=scalars.get('t2_values'),
                               porosity=scalars.get('porosity'),
                               bvi=scalars.get('bvi'), ffi=scalars.get('ffi'),
                               permeability_sdr=scalars.get('permeability_sdr'),
                               permeability_coates=scalars.get('permeability_coates'),
                               pore_throat=scalars.get('pore_throat'),
                               well_name=well_name, output_dir=target, dpi=dpi)
    if p:
        made.append(p)
    p = visualize_nmr_2d_chart(scalars['depth'],
                               t2_values=scalars.get('t2_values'),
                               t1_values=scalars.get('t1_values'),
                               d_values=scalars.get('d_values'),
                               bvi=scalars.get('bvi'), ffi=scalars.get('ffi'),
                               porosity=scalars.get('porosity'),
                               permeability_sdr=scalars.get('permeability_sdr'),
                               permeability_coates=scalars.get('permeability_coates'),
                               pore_throat=scalars.get('pore_throat'),
                               well_name=well_name, output_dir=target, dpi=dpi)
    if p:
        made.append(p)
    return made


PLOT_FORMATS.update({
    'nmr_spectrum': '核磁 T2 谱图（深度伪彩 + 单深度谱）',
    'nmr_1d': '一维核磁解释图版（多道深度剖面）',
    'nmr_2d': '二维核磁解释图版（交会/矩阵谱）',
})

if __name__ == "__main__":
    # 【R165】入口统一放在文件末尾：所有函数/类定义就绪后再跑自检，避免 NameError
    _run_selftest_main()









def visualize_sonic_techlog(depth, tracks, well_name='SONIC', output_dir='',
                            depth_scale=200.0, dpi=160):
    """R180: Techlog 风格声波单张长图，固定图道/刻度/线宽，1:200。"""
    d = np.asarray(depth, dtype=float)
    tracks = [t for t in (tracks or []) if t.get('curves')]
    if d.size < 2 or not tracks:
        return None
    _proc_setup()
    track_w = (8.27 - 0.55 - 0.16 - 0.075 * (len(tracks) - 1)) / len(tracks)
    widths = [track_w] * len(tracks)
    fig, axes, fig_h = _techlog_depth_canvas(d, widths, depth_scale, dpi,
                                            left=0.55, right=0.16, gap=0.075)
    try:
        for ax, tr in zip(axes, tracks):
            for j, (name, vals) in enumerate(tr['curves'].items()):
                v = np.asarray(vals, dtype=float)
                m = np.isfinite(v[:d.size])
                if m.any():
                    ax.plot(v[:d.size][m], d[:d.size][m], lw=0.55,
                            color=tr.get('color', plt.cm.tab10(j % 10)))
            if tr.get('xlim'):
                ax.set_xlim(*tr['xlim'])
            ax.set_title(tr.get('title', ''), fontsize=7, loc='left', pad=2)
            ax.set_xlabel(tr.get('xlabel', ''), fontsize=5, labelpad=1)
            ax.xaxis.set_major_locator(matplotlib.ticker.MaxNLocator(3))
        fig.suptitle('%s  |  MAST-B  |  1:%d' % (well_name, int(depth_scale)),
                     fontsize=9, y=1.0 - 0.18 / fig_h)
        out = os.path.join(_proc_dir(output_dir), '%s_sonic_techlog.png' % well_name)
        return _techlog_save(fig, out, dpi)
    except Exception:
        plt.close(fig)
        raise


def visualize_sonic_slowness(depth, curves, well_name='SONIC', output_dir='',
                             dpi=180, azimuth=None, azimuth_label='PSAZ'):
    """【R170】声波 QC 出图：深度-时差曲线道（多曲线对齐）+ 可选各向异性方位道。

    curves: {通道名: 一维 us/ft 数组}；azimuth: 各向异性快方位（度），
    提供时在右侧加一个方位散点道。输出 <well_name>_sonic_slowness.png。
    """
    d = np.asarray(depth, dtype=float)
    plot_items = [(n, np.asarray(v, dtype=float)) for n, v in (curves or {}).items()]
    # R172: 允许仅有方位道的出图（curves 为空但 azimuth 有效）
    if d.size == 0 or (not plot_items and azimuth is None):
        logger.warning('声波出图输入为空：%s', well_name)
        return None
    _proc_setup()
    ncol = 2 if azimuth is not None else 1
    fig, axes = plt.subplots(
        1, ncol, figsize=(4.2 * ncol, max(8, min(30, d.size * 0.008))),
        squeeze=False)
    try:
        ax = axes[0][0]
        for i, (n, v) in enumerate(plot_items):
            m = np.isfinite(v)
            if not np.any(m):
                continue
            ax.plot(v[m], d[m], lw=0.8, label=n,
                    color=plt.cm.tab10(i % 10))
        ax.invert_yaxis()
        ax.set_xlabel('声波时差 (us/ft)')
        ax.set_ylabel('深度 (m)')
        ax.set_title('%s - 声波时差 QC' % well_name)
        ax.legend(fontsize=7, loc='best')
        ax.grid(True, ls='--', c='0.75', alpha=0.6)
        if azimuth is not None:
            az = np.asarray(azimuth, dtype=float)
            m = np.isfinite(az)
            if np.any(m):
                ax2 = axes[0][1]
                ax2.scatter(az[m], d[m], s=3, c='#c0392b', alpha=0.5)
                ax2.set_xlim(0, 360)
                ax2.set_xticks(np.arange(0, 361, 90))
                ax2.invert_yaxis()
                ax2.set_xlabel('方位角 (deg)')
                ax2.set_title('%s - 各向异性方位' % azimuth_label)
                ax2.grid(True, ls='--', c='0.75', alpha=0.6)
    except Exception as exc:
        plt.close(fig)
        logger.warning('声波时差图绘制失败：%s', exc)
        return None
    fig.tight_layout()
    out = os.path.join(_proc_dir(output_dir), '%s_sonic_slowness.png' % well_name)
    return _proc_save(fig, out, dpi)


def visualize_sonic_results(depth, tracks, well_name='SONIC', output_dir='',
                            dpi=180, title=None):
    """【R172】声波成果图：多道深度对齐（提交级布局）。

    tracks: [{'curves': {通道名: 一维数组}, 'xlabel': str, 'title': str}, ...]
    每个元素渲染为一列；深度轴统一、倒置。输出 <well_name>_sonic_results.png。
    """
    d = np.asarray(depth, dtype=float)
    tracks = [t for t in (tracks or []) if t.get('curves')]
    if d.size == 0 or not tracks:
        logger.warning('声波成果图输入为空：%s', well_name)
        return None
    _proc_setup()
    ncol = len(tracks)
    fig, axes = plt.subplots(
        1, ncol, figsize=(3.6 * ncol + 1.2, max(8, min(30, d.size * 0.008))),
        squeeze=False, sharey=True)
    ax0 = axes[0][0]
    try:
        for i, tr in enumerate(tracks):
            ax = axes[0][i]
            for j, (n, v) in enumerate(tr['curves'].items()):
                v = np.asarray(v, dtype=float)
                m = np.isfinite(v)
                if not np.any(m):
                    continue
                ax.plot(v[m], d[m], lw=0.9, label=n,
                        color=plt.cm.tab10(j % 10))
            ax.set_xlabel(tr.get('xlabel', ''))
            ax.set_title(tr.get('title', ''), fontsize=10)
            ax.grid(True, ls='--', c='0.75', alpha=0.6)
            if len(tr['curves']) > 1:
                ax.legend(fontsize=7, loc='best')
        ax0.invert_yaxis()
        ax0.set_ylabel('深度 (m)')
        fig.suptitle(title or ('%s - 声波处理成果图' % well_name), fontsize=13)
    except Exception as exc:
        plt.close(fig)
        logger.warning('声波成果图绘制失败：%s', exc)
        return None
    fig.tight_layout(rect=(0, 0, 1, 0.97))
    out = os.path.join(_proc_dir(output_dir), '%s_sonic_results.png' % well_name)
    return _proc_save(fig, out, dpi)


def visualize_sonic_crossplot(dt_c, dt_s, depth=None, well_name='SONIC',
                              output_dir='', dpi=180):
    """【R172】DTC-DTS 交会图：Pickett 岩性参考线（砂 1.60/灰岩 1.80/云岩 1.90）
    + Castagna 泥岩线；颜色按深度，气层点向高 DTS 偏离。输出
    <well_name>_sonic_crossplot.png。
    """
    x = np.asarray(dt_c, dtype=float)
    y = np.asarray(dt_s, dtype=float)
    m = np.isfinite(x) & np.isfinite(y) & (x > 20) & (x < 300) & (y > 20) & (y < 300)
    if m.sum() < 10:
        logger.warning('声波交会图有效点不足：%d', int(m.sum()))
        return None
    _proc_setup()
    fig, ax = plt.subplots(figsize=(7.2, 7.2))
    try:
        if depth is not None:
            dz = np.asarray(depth, dtype=float)[m]
            sc = ax.scatter(x[m], y[m], c=dz, s=6, cmap='viridis', alpha=0.6)
            cb = fig.colorbar(sc, ax=ax, shrink=0.85)
            cb.set_label('深度 (m)')
        else:
            ax.scatter(x[m], y[m], s=6, c='#2c3e50', alpha=0.5)
        xs = np.linspace(40, 200, 50)
        for r, lab, cc in ((1.60, '砂岩 Vp/Vs=1.60', '#b9770e'),
                           (1.80, '石灰岩 1.80', '#7d3c98'),
                           (1.90, '白云岩 1.90', '#1e8449')):
            ax.plot(xs, xs * r, ls='--', lw=1.2, c=cc, label=lab)
        # Castagna 泥岩线: Vp=1.16Vs+1363 (m/s) -> us/ft 域
        vp = 304800.0 / xs
        vs = (vp - 1363.0) / 1.16
        ax.plot(xs, np.where(vs > 0, 304800.0 / np.maximum(vs, 1), np.nan),
                ls=':', lw=1.2, c='#5d6d7e', label='Castagna 泥岩线')
        ax.set_xlim(40, 200)
        ax.set_ylim(40, 300)
        ax.set_xlabel('纵波时差 DTC (us/ft)')
        ax.set_ylabel('横波时差 DTS (us/ft)')
        ax.set_title('%s - DTC-DTS 交会（Pickett）' % well_name)
        ax.legend(fontsize=8, loc='best')
        ax.grid(True, ls='--', c='0.8', alpha=0.6)
    except Exception as exc:
        plt.close(fig)
        logger.warning('声波交会图绘制失败：%s', exc)
        return None
    fig.tight_layout()
    out = os.path.join(_proc_dir(output_dir), '%s_sonic_crossplot.png' % well_name)
    return _proc_save(fig, out, dpi)


def visualize_tadpole(depth, dip, dip_az, quality=None, breakout_az=None,
                      well_name='IMAGING', output_dir='', dpi=180):
    """【R172】倾角矢量图（tadpole）：蝌蚪头=方位，尾长=倾角大小；
    提供崩落方位时右侧叠加散点道。输出 <well_name>_tadpole.png。"""
    d = np.asarray(depth, dtype=float)
    dp = np.asarray(dip, dtype=float)
    da = np.asarray(dip_az, dtype=float)
    m = np.isfinite(dp) & np.isfinite(da) & (dp > 0) & (dp <= 90)
    if d.size == 0 or m.sum() == 0:
        logger.warning('倾角矢量图输入为空：%s', well_name)
        return None
    _proc_setup()
    ncol = 2 if breakout_az is not None else 1
    fig, axes = plt.subplots(1, ncol, figsize=(4.6 * ncol + 1.0,
                                              max(8, min(30, d.size * 0.01))),
                             squeeze=False)
    try:
        ax = axes[0][0]
        az = da[m]
        dd = dp[m]
        dz = d[m]
        # 尾长正比倾角（0.15in/度）
        ax.scatter(az, dz, s=14, c='#1f4e79', marker='o', alpha=0.65)
        for a, dg, z in zip(az, dd, dz):
            ax.plot([a, a], [z, z + dg * 0.15], lw=0.7, c='#1f4e79', alpha=0.5)
        ax.set_xlim(0, 360)
        ax.set_xticks(np.arange(0, 361, 90))
        ax.set_xlabel('倾角方位 (deg)')
        ax.set_ylabel('深度 (m)')
        ax.set_title('%s - 倾角矢量（尾长=倾角）' % well_name, fontsize=11)
        ax.grid(True, ls='--', c='0.8', alpha=0.6)
        ax.invert_yaxis()
        if breakout_az is not None:
            b = np.asarray(breakout_az, dtype=float)
            mb = np.isfinite(b)
            if np.any(mb):
                ax2 = axes[0][1]
                ax2.scatter(b[mb], d[mb], s=5, c='#c0392b', alpha=0.5)
                ax2.set_xlim(0, 360)
                ax2.set_xticks(np.arange(0, 361, 90))
                ax2.set_xlabel('崩落方位 (deg)')
                ax2.set_title('崩落方位', fontsize=11)
                ax2.grid(True, ls='--', c='0.8', alpha=0.6)
                ax2.invert_yaxis()
    except Exception as exc:
        plt.close(fig)
        logger.warning('倾角矢量图绘制失败：%s', exc)
        return None
    fig.tight_layout()
    out = os.path.join(_proc_dir(output_dir), '%s_tadpole.png' % well_name)
    return _proc_save(fig, out, dpi)


def visualize_borehole_sections(radius_2d, depth, bit_diameter_mm=None,
                               well_name='IMAGING', output_dir='', dpi=180,
                               n_sections=4):
    """【R172】井眼横截面图：均匀取 n_sections 个深度做极坐标剖面。

    radius_2d: (深度×方位) 半径 mm 二维阵（None 时不出图）；
    bit_diameter_mm: 钻头直径参考圆。输出 <well_name>_borehole_sections.png。
    """
    if radius_2d is None or np.ndim(radius_2d) != 2:
        logger.info('无方位向半径数据，井眼横截面图跳过')
        return None
    r = np.asarray(radius_2d, dtype=float)
    d = np.asarray(depth, dtype=float)
    if r.shape[0] != d.size:
        logger.info('半径阵列与深度长度不一致，横截面图跳过')
        return None
    valid = np.isfinite(r).sum(axis=1) >= max(4, r.shape[1] // 4)
    if valid.sum() < 4:
        logger.info('有效横截面不足，跳过')
        return None
    _proc_setup()
    idx = np.linspace(0, d.size - 1, n_sections).astype(int)
    idx = [i for i in idx if valid[i]]
    if not idx:
        return None
    theta = np.linspace(0, 2 * np.pi, r.shape[1], endpoint=False)
    theta = np.concatenate([theta, theta[:1]])
    fig, axes = plt.subplots(1, len(idx), figsize=(3.2 * len(idx), 3.6),
                             subplot_kw={'projection': 'polar'})
    try:
        axes = np.atleast_1d(axes)
        for ax, i in zip(axes, idx):
            rr = r[i]
            rr = np.concatenate([rr, rr[:1]])
            ax.plot(theta, rr, lw=1.2, c='#1f4e79')
            if bit_diameter_mm:
                ax.axhline(bit_diameter_mm / 2.0, ls='--', c='#c0392b', lw=1.0)
            ax.set_title('%.1f m' % d[i], fontsize=9, pad=8)
            ax.set_theta_zero_location('N')
            ax.set_theta_direction(-1)
            ax.tick_params(labelsize=6)
            ax.grid(True, alpha=0.5)
        fig.suptitle('%s - 井眼横截面（虚线=钻头直径/2）' % well_name, fontsize=11)
    except Exception as exc:
        plt.close(fig)
        logger.warning('井眼横截面图绘制失败：%s', exc)
        return None
    fig.tight_layout(rect=(0, 0, 1, 0.94))
    out = os.path.join(_proc_dir(output_dir), '%s_borehole_sections.png' % well_name)
    return _proc_save(fig, out, dpi)



def visualize_acoustic_techlog(amplitude_image, traveltime_image, depth,
                               auxiliary_curves=None, well_name='UBI',
                               output_dir='output', depth_scale=40.0, dpi=160):
    """R181: Techlog 风格声成像单张长图（1:40、A4 宽、不分页）。

    幅度与传播时间动态彩色井眼展开图（0–360 真北方位、N-E-S-W）、真实深度
    网格、辅助曲线道（井径/倾角/倾角方位/崩落方位/裂缝密度/自然伽马）。
    图幅纵向按 depth_scale 物理比例输出：1 m 井深=25 mm 图面（1:40）；保存
    时不得用 bbox_inches='tight' 裁切，否则比例失真。静/动态对照仍由
    visualize_imaging_static_dynamic 单独产出，本图是与 Techlog 对比的主成果图。
    """
    a = np.asarray(amplitude_image, dtype=float)
    t = np.asarray(traveltime_image, dtype=float)
    d = np.asarray(depth, dtype=float)
    if a.ndim != 2 or t.ndim != 2 or a.shape[0] != t.shape[0] \
            or d.size != a.shape[0] or d.size < 3:
        return None
    if not np.all(np.diff(d) > 0):
        order = np.argsort(d)
        d, a, t = d[order], a[order], t[order]
    _proc_setup()
    aux = auxiliary_curves or {}
    span = float(d[-1] - d[0])
    plot_h = span * 1000.0 / float(depth_scale) / 25.4
    margin = 1.5
    fig_h = plot_h + margin
    fig_w = 8.27  # A4 宽度；不分页，横向仅作展开显示
    fig = plt.figure(figsize=(fig_w, fig_h))
    bottom = 0.75 / fig_h
    height = plot_h / fig_h
    step = 5.0 if span > 25 else 1.0
    ticks = np.arange(np.floor(d[0] / step) * step, d[-1] + step * 0.5, step)

    ax_a = fig.add_axes((0.075, bottom, 0.25, height))
    ax_t = fig.add_axes((0.355, bottom, 0.25, height))
    for ax, arr, title in ((ax_a, a, 'Amplitude (dynamic)'),
                           (ax_t, t, 'Travel Time (dynamic)')):
        ax.imshow(arr, aspect='auto', cmap='turbo', vmin=0, vmax=1,
                  extent=(0.0, 360.0, float(d[-1]), float(d[0])),
                  interpolation='antialiased')
        ax.set_xlim(0, 360)
        ax.set_xticks([0, 90, 180, 270, 360], ['N', 'E', 'S', 'W', 'N'])
        ax.xaxis.tick_top()
        ax.set_title(title, fontsize=7, pad=24)
        ax.set_yticks(ticks)
        ax.grid(which='major', color='#777777', linewidth=0.35, alpha=0.65)
        ax.tick_params(axis='both', labelsize=6)
        for side in ('top', 'right'):
            ax.spines[side].set_visible(False)
    ax_a.set_ylabel('Measured Depth (m)')
    ax_t.tick_params(axis='y', left=False, labelleft=False)

    specs = [('CALIPER', 'CALI (mm)'), ('DIP', 'DIP (deg)'),
             ('DIP_AZ', 'DIP AZ (deg)'), ('BREAKOUT_AZ', 'BO AZ (deg)'),
             ('FRAC_DENSITY', 'FRAC (1/m)'), ('GR', 'GR (API)')]
    start, width, gap = 0.645, 0.050, 0.008
    drawn = 0
    for key, label in specs:
        vals = np.asarray(aux.get(key), dtype=float)
        if vals.size != d.size or not np.isfinite(vals).any():
            continue
        ax = fig.add_axes((start + drawn * (width + gap), bottom, width, height),
                          sharey=ax_a)
        good = np.isfinite(vals)
        ax.plot(vals[good], d[good], color='#7a2f1c', linewidth=0.45)
        ax.set_title(label, fontsize=6.5, pad=4)
        ax.tick_params(axis='both', labelsize=5)
        ax.grid(True, color='#dddddd', linewidth=0.2)
        ax.tick_params(axis='y', left=False, labelleft=False)
        drawn += 1

    fig.text(0.5, 1.0 - 0.22 / fig_h,
             '%s  |  Acoustic Borehole Image  |  Index Scale: 1:%g' %
             (well_name, float(depth_scale)),
             ha='center', va='center', fontsize=10, fontweight='bold')
    fig.text(0.5, 0.012,
             '纵向比例 1:%g（100%% 打印/显示）｜井段 %.2f–%.2f m｜'
             '图面井深 %.1f mm｜不分页' %
             (float(depth_scale), float(d[0]), float(d[-1]), plot_h * 25.4),
             ha='center', va='bottom', fontsize=8)
    viz = os.path.join(_proc_dir(output_dir), 'visualization')
    os.makedirs(viz, exist_ok=True)
    out = os.path.join(viz, '%s_acoustic_techlog.png' % well_name)
    fig.savefig(out, dpi=_proc_dpi(dpi), facecolor='white')
    plt.close(fig)
    return os.path.abspath(out)


# -*- coding: utf-8 -*-
"""R183 独立函数源码：电成像裂缝自动标注图（供精确 blob 暂存 logvis.py）。"""


# -*- coding: utf-8 -*-
"""R183 独立函数源码：电成像裂缝自动标注图（供精确 blob 暂存 logvis.py）。"""


# -*- coding: utf-8 -*-
"""R183 独立函数源码：电成像裂缝自动标注图（供精确 blob 暂存 logvis.py）。"""


def visualize_fmi_fracture_marked(image_static, feature_depth, fracture_boxes,
                                  fracture_count, depth=None, well_name='FMI',
                                  output_dir='output', depth_scale=40.0, dpi=160):
    """R183: 静态归一化成像图上自动标注识别到的裂缝（红色轮廓/色块）。

    image_static: (n_depth, n_az) 静态归一化图。
    feature_depth: 抽稀深度轴（与 fracture_boxes 逐行对应）。
    fracture_boxes: 每个抽稀深度的裂缝 bbox 列表 [(minr,minc,maxr,maxc), ...]；
                    minc/maxc 为井周方位列，直接映射成像图列。
    fracture_count: 每个抽稀深度的裂缝数。
    """
    import numpy as np
    import matplotlib
    import matplotlib.pyplot as plt
    img = np.asarray(image_static, dtype=float) if image_static is not None else None
    if img is None or img.ndim != 2 or img.size == 0:
        return None
    # R183: 静态图用 turbo 彩色显示（静/动态均彩色），死值中灰
    finite = np.isfinite(img)
    vmin = float(np.nanmin(img[finite])) if finite.any() else 0.0
    vmax = float(np.nanmax(img[finite])) if finite.any() else 1.0
    rgba = plt.get_cmap('turbo')(np.clip((img - vmin) / max(vmax - vmin, 1e-12), 0, 1))
    rgba[~finite] = [0.5, 0.5, 0.5, 1.0]
    marked = (rgba[:, :, :3] * 255).astype(np.uint8)
    fd = np.asarray(feature_depth, dtype=float)
    boxes = fracture_boxes or []
    cnt = np.asarray(fracture_count, dtype=float) if fracture_count is not None else np.zeros(len(fd))
    if fd.size == 0 or len(boxes) != fd.size:
        return None
    _proc_setup()
    n_dep, n_az = img.shape

    # 深度轴：优先用完整 depth（成像图行），否则用抽稀深度
    d = np.asarray(depth, dtype=float) if depth is not None and len(depth) == n_dep else fd
    if d.size < 2:
        return None

    # 在静态图上叠加裂缝：R183 的 bbox 直接是 2D 图坐标
    # (深度行 minr/maxr, 井周列 minc/maxc)，按连通域逐段描红。
    red = np.array([255, 0, 0], dtype=np.uint8)
    drawn = 0
    seen = set()
    for row_boxes in boxes:
        for b in row_boxes:
            key = tuple(int(x) for x in b)
            if key in seen:
                continue  # 同一裂缝域在多行重复出现，只画一次
            seen.add(key)
            minr, minc, maxr, maxc = key
            r0, r1 = max(0, minr), min(n_dep, maxr)
            c0, c1 = max(0, minc), min(n_az, maxc)
            if r1 <= r0 or c1 <= c0:
                continue
            # 填充整个裂缝域为红色（低阻细长带）
            marked[r0:r1, c0:c1] = red
            drawn += 1

    # 1:40 物理图幅，不分页
    fig_w = 7.5
    span = float(d[-1] - d[0]) if d[-1] > d[0] else 1.0
    plot_h = (span * 1000.0 / depth_scale) / 25.4
    fig_h = plot_h + 1.5
    fig = plt.figure(figsize=(fig_w, fig_h))
    bottom = 0.75 / fig_h
    height = plot_h / fig_h
    ax = fig.add_axes((0.13, bottom, 0.66, height))
    ax.imshow(marked, aspect='auto', extent=(0.0, float(n_az), float(d[-1]), float(d[0])))
    ax.set_ylabel('深度 (m)')
    ax.set_xlabel('井周方位（展开）')
    ax.set_title('%s - 裂缝自动识别标注（静态图 + 红色裂缝）' % well_name)
    # R184: 10 m 间距显式深度刻度 + 网格（此前依赖自动刻度，长图仅剩 1 个数字）
    step = 10.0
    ticks = np.arange(np.floor(d[0] / step) * step, d[-1] + step * 0.5, step)
    ax.set_yticks(ticks)
    ax.set_yticks(np.arange(np.floor(d[0]), np.ceil(d[-1]) + 1, 1.0), minor=True)
    ax.grid(which='major', color='#777777', linewidth=0.35, alpha=0.65)
    ax.grid(which='minor', color='#bbbbbb', linewidth=0.18, alpha=0.45)
    ax.tick_params(axis='both', labelsize=7)

    # 右侧裂缝计数道
    ax2 = fig.add_axes((0.80, bottom, 0.11, height), sharey=ax)
    ax2.plot(cnt, fd, color='#c00000', lw=0.7)
    ax2.set_title('裂缝数', fontsize=8)
    ax2.set_xlabel('计数', fontsize=7)
    ax2.grid(True, color='#dddddd', lw=0.2)
    ax2.tick_params(labelsize=6)
    ax2.set_ylim(ax.get_ylim())

    fig.text(0.5, 1.0 - 0.22 / fig_h,
             'FMI 自动裂缝识别标注  |  1:%d  |  裂缝点 %d' % (int(depth_scale), int(np.sum(cnt > 0))),
             ha='center', va='center', fontsize=9, fontweight='bold')
    fig.text(0.5, 0.012,
             '红色=自动识别裂缝（静态归一化底图）｜井段 %.2f–%.2f m｜不分页' % (d[0], d[-1]),
             ha='center', va='bottom', fontsize=8)
    viz = os.path.join(_proc_dir(output_dir), 'visualization')
    os.makedirs(viz, exist_ok=True)
    out = os.path.join(viz, 'fmi_fracture_marked.png')
    try:
        fig.savefig(out, dpi=_proc_dpi(dpi), facecolor='white')
        return os.path.abspath(out)
    finally:
        plt.close(fig)
