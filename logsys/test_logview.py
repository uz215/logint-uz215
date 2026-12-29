# -*- coding: utf-8 -*-
"""交互绘图（logvis）自检（无需 pytest、不依赖 GUI、不跑真实解释）。

覆盖：
  - 道布局解析（模板 track.layout 优先、内置兜底、enabled/width 规则）
  - **兜底布局与 logvis 现状逐一对齐**（改了布局解析器不能改坏静态出图）
  - 模板 track.layout 与代码兜底等价（模板与代码不分叉）
  - 道/曲线数据类序列化往返
  - 包络降采样（保留尖峰）与深度窗口切片
  - 井数据装配（产物定位、曲线表/层段表/井信息）
  - 曲线目录（三色分类、族分组、按族取默认曲线）
  - 图头字段展平与分组写回（临时目录）
  - 【R82】二维数据：宽表折叠 / 有效掩码 / 深度对齐 / 保峰值降采样 / 目录折叠

运行：
    python -m logsys.test_logview
"""
import json
import os
import shutil
import sys
import tempfile
import types

import numpy as np

from . import project_model as pm
# 【R81】交互绘图已合并进根目录 logvis.py，统一从 logvis 导入
import logvis as lv
ct = ds = hd = ts = lv
from logvis import (decimate_for_pixels, depth_window_slice, envelope_decimate)

PASS, FAIL = [], []


def check(n, c, d=''):
    (PASS if c else FAIL).append(n)
    print(('  PASS  ' if c else '  FAIL  ') + n + ('' if c else '  ' + str(d)))


def _bare_canvas(**attrs):
    """绕过 __init__ 构造真实 TrackCanvas，只注入测试所需的数据属性。

    所有行为方法（_header_frac / _figure_footer_frac / _header_rows /
    _draw_track_headers / _draw_interp_track / _draw_track_frames 等）均继承
    TrackCanvas 本身，不再手写代理桩，避免 logvis 新增方法或改变方法签名时
    测试逐个补桩、掩盖真实回归。
    """
    from matplotlib.figure import Figure
    c = lv.TrackCanvas.__new__(lv.TrackCanvas)
    defaults = dict(
        figure=Figure(), axes=[], tracks=[], well_data=None,
        top=0.0, bottom=0.0, layers=None,
        header_block=lv.HeaderBlockSpec(), footer_block=None,
        _track_frame_artists=[], _selection_artist=None,
    )
    defaults.update(attrs)
    for k, v in defaults.items():
        setattr(c, k, v)
    return c


# ---------------------------------------------------------------- 布局解析

#: logvis.py 两处布局构造的**实测值**（改动 logvis 时须同步更新本表）
#: 快速图自 R144 起不再含 POR2（PHI_DISP 已在 POR 道重复绘制）与 CALIB
#: （无 XRD/XRF/CORE 曲线时空道应舍去）；FLAGS_ALL 亦不含 has_calib，
#: 故模板 qlpt.json 中的 CALIB（enabled=auto）在解析时被条件剔除。
LOGVIS_QLPT = [('LITHO', 1.2), ('RES_TRAD', 1.4), ('RES_ARRAY', 1.4), ('POR', 1.0),
               ('DEPTH', 0.30), ('SW', 0.6), ('GAS', 'gas'),
               ('PROFILE', 1.0), ('INTERP', 0.42)]
LOGVIS_CMPT = [('LITHO', 1.0), ('RES_TRAD', 1.4), ('RES_ARRAY', 1.4), ('POR', 1.25),
               ('DEPTH', 0.5), ('SWPOR', 1.0), ('GAS', 'gas'), ('LITHO_FILL', 1.0),
               ('FACIES', 1.0), ('PROFILE', 1.0), ('INTERP', 1.0)]

FLAGS_ALL = {'has_res_trad': True, 'has_res_array': True, 'has_gas': True}
FLAGS_MIN = {'has_res_trad': False, 'has_res_array': False, 'has_gas': False}


def test_layout_fallback_matches_logvis():
    print('\n== 兜底布局与 logvis 实测值对齐 ==')
    for kind, expect in (('qlpt', LOGVIS_QLPT), ('cmpt', LOGVIS_CMPT)):
        got, from_tpl = ts.resolve_track_layout(None, kind, FLAGS_ALL, 1.6)
        want = [(t, (1.6 if w == 'gas' else w)) for t, w in expect]
        check(f'{kind} 兜底布局 == logvis 实测值', got == want,
              f'\n    got :{got}\n    want:{want}')
        check(f'{kind} 兜底时 from_template=False', from_tpl is False)


def test_layout_conditions():
    print('\n== enabled / 条件道 ==')
    got, _ = ts.resolve_track_layout(None, 'qlpt', FLAGS_MIN, 1.0)
    ids = [t for t, _ in got]
    check('无电阻率/无气测时不含 RES_TRAD/RES_ARRAY/GAS',
          'RES_TRAD' not in ids and 'RES_ARRAY' not in ids and 'GAS' not in ids, ids)
    check('无气测时气测道被剔除且不占宽度', 'GAS' not in ids, ids)
    got2, _ = ts.resolve_track_layout(None, 'qlpt', FLAGS_ALL, 1.0)
    check('有气测时气测道出现且宽度取实算值',
          ('GAS', 1.0) in got2, got2)


def test_layout_from_template():
    print('\n== 模板 track.layout 解析 ==')
    tpl = {'track': {'layout': [
        {'id': 'LITHO', 'name': '岩性道', 'width': 1.2, 'enabled': True},
        {'id': 'GAS', 'name': '气测道', 'width': 'gas', 'enabled': 'auto'},
        {'id': 'POR2', 'name': '孔隙度2', 'width': 0.6, 'enabled': False},
        {'id': 'INTERP', 'name': '解释', 'width': 0.42, 'enabled': 'auto'},
    ]}}
    got, from_tpl = ts.resolve_track_layout(tpl, 'qlpt', FLAGS_ALL, 1.25)
    check('来源标记为模板', from_tpl is True)
    check('enabled=false 的道被剔除', 'POR2' not in [t for t, _ in got], got)
    check('width="gas" 被替换为实算宽度', ('GAS', 1.25) in got, got)
    check('模板道序保持', [t for t, _ in got] == ['LITHO', 'GAS', 'INTERP'], got)
    # 模板全禁用 → 回落兜底
    tpl2 = {'track': {'layout': [{'id': 'LITHO', 'width': 1.0, 'enabled': False}]}}
    got2, from_tpl2 = ts.resolve_track_layout(tpl2, 'qlpt', FLAGS_ALL, 1.0)
    check('模板全禁用时回落兜底且 from_template=False',
          from_tpl2 is False and len(got2) > 1, got2)


def test_template_layout_equivalence():
    print('\n== 模板 track.layout 与代码兜底等价 ==')
    """模板与代码必须给出同一套道序与道宽，否则静态出图与交互画布会分叉。"""
    for kind, expect in (('qlpt', LOGVIS_QLPT), ('cmpt', LOGVIS_CMPT)):
        path = os.path.join('templates', f'{kind}.json')
        if not os.path.exists(path):
            check(f'{kind} 模板存在', False, path)
            continue
        try:
            with open(path, 'r', encoding='utf-8') as f:
                tpl = json.load(f)
        except Exception as e:
            check(f'{kind} 模板可解析', False, e)
            continue
        got, from_tpl = ts.resolve_track_layout(tpl, kind, FLAGS_ALL, 1.6)
        want = [(t, (1.6 if w == 'gas' else w)) for t, w in expect]
        check(f'{kind} 模板 layout 存在且来源为模板', from_tpl is True)
        check(f'{kind} 模板 layout == 代码兜底', got == want,
              f'\n    模板:{got}\n    兜底:{want}')


# ---------------------------------------------------------------- 数据类

def test_dataclass_roundtrip():
    print('\n== 道/曲线数据类往返 ==')
    t = ts.TrackSpec(id='X', name='测试道', kind='curve', width=1.5,
                     curves=[ts.CurveSpec(column='GR', label='伽马', scale='log')])
    d = t.to_dict()
    t2 = ts.TrackSpec.from_dict(d)
    check('TrackSpec 往返一致', t2.id == t.id and t2.name == t.name
          and t2.width == t.width and len(t2.curves) == 1
          and t2.curves[0].column == 'GR' and t2.curves[0].scale == 'log')
    check('tracks_to_dicts/from_dicts 往返一致',
          ts.tracks_from_dicts(ts.tracks_to_dicts([t]))[0].id == 'X')


def test_build_tracks_family_default():
    print('\n== 按族挑默认曲线 ==')
    cols = ['MD', 'RT', 'AT10', 'AT20', 'POR', 'PHI', 'Sw', 'LITHOLOGY', 'C1TG']
    fam = {c: pm.classify_variable(c)['family'] or '' for c in cols}
    tracks = ts.build_tracks(None, 'qlpt', FLAGS_ALL, 1.0,
                             available_columns=cols, column_family=fam)
    by_id = {t.id: t for t in tracks}
    check('电阻率道取到 RT', [c.column for c in by_id['RES_TRAD'].curves] == ['RT'],
          by_id['RES_TRAD'].curves)
    check('电阻率道曲线为对数刻度',
          by_id['RES_TRAD'].curves[0].scale == 'log')
    check('孔隙度道按族取到 POR/PHI',
          [c.column for c in by_id['POR'].curves] == ['POR', 'PHI'],
          by_id['POR'].curves)
    check('含水饱和度道取到 Sw',
          [c.column for c in by_id['SW'].curves] == ['Sw'], by_id['SW'].curves)
    check('气测道按列名子串取到 C1TG',
          [c.column for c in by_id['GAS'].curves] == ['C1TG'], by_id['GAS'].curves)


# ---------------------------------------------------------------- 降采样

def test_decimate():
    print('\n== 包络降采样 ==')
    v = np.sin(np.linspace(0, 20, 1000))
    v[500] = 999.0                      # 尖峰
    out, idx = envelope_decimate(v, 50)
    check('抽稀后点数显著减少', out.size < 200, out.size)
    check('尖峰被保留', np.isclose(out.max(), 999.0), out.max())
    check('索引单调递增', bool(np.all(np.diff(idx) >= 0)))
    out2, idx2 = envelope_decimate(v, 0)
    check('n_bins<=0 时原样返回', out2.size == v.size and idx2.size == v.size)
    d = np.array([0., 1., 2., 3., 4.])
    m = depth_window_slice(d, 1, 3)
    check('深度窗口切片正确', list(m) == [False, True, True, True, False], list(m))
    vals, dvals, _ = decimate_for_pixels(v, d, 0, 4, 100)
    check('decimate_for_pixels 返回深度单调', bool(np.all(np.diff(dvals) >= 0)))


# ---------------------------------------------------------------- 数据装配

def test_datasource():
    print('\n== 井数据装配 ==')
    tmp = tempfile.mkdtemp(prefix='logview_')
    try:
        with open(os.path.join(tmp, 'X_processed.csv'), 'w', encoding='utf-8') as f:
            f.write('MD,GR,RT\n100,10,0.5\n101,12,0.6\n102,11,0.7\n')
        with open(os.path.join(tmp, 'X_interpretation_layers.csv'), 'w', encoding='utf-8') as f:
            f.write('LAYER_ID,TOP_MD,BASE_MD\n1,100,102\n')
        with open(os.path.join(tmp, 'Xinfo.json'), 'w', encoding='utf-8') as f:
            json.dump({'井信息': {'well_name': 'X', 'company': 'ACME'},
                       '图表标题': {'ql_title': '快速图'}}, f, ensure_ascii=False)
        wd = ds.load_well_data('X', out_dir=tmp)
        check('曲线表已装配', wd.has_data and len(wd.depth) == 3, wd.note)
        check('深度列正确', list(wd.depth) == [100.0, 101.0, 102.0])
        check('层段表已装配', wd.layers is not None and len(wd.layers) == 1)
        check('井信息已装配', wd.info.get('井信息', {}).get('company') == 'ACME')
        check('产物定位正确',
              os.path.basename(ds.find_processed_csv(tmp, 'X')) == 'X_processed.csv')
        check('井信息定位正确',
              os.path.basename(ds.find_info_json(tmp, 'X')) == 'Xinfo.json')
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_catalog():
    print('\n== 曲线目录 ==')
    tmp = tempfile.mkdtemp(prefix='logview_cat_')
    try:
        with open(os.path.join(tmp, 'X_processed.csv'), 'w', encoding='utf-8') as f:
            f.write('MD,GR,RT,LITHOLOGY,_POROSITY_VALID,FOO\n'
                    '100,10,0.5,shale,1,3\n101,12,0.6,sand,1,4\n')
        wd = ds.load_well_data('X', out_dir=tmp)
        items = ct.build_catalog(wd)
        names = [i.column for i in items]
        check('深度列不入目录', 'MD' not in names, names)
        check('内部列不入目录', '_POROSITY_VALID' not in names, names)
        # 【R87】曲线目录按「族」分组：family=族名，branch=分支变量显示名
        check('GR 在目录中且族正确',
              any(i.column == 'GR' and i.family == '放射性族'
                  and i.branch == '自然伽马' for i in items), names)
        check('RT 在目录中且单位为 ohm.m',
              any(i.column == 'RT' and i.unit == 'ohm.m' for i in items), names)
        check('定性列（岩性）标记为定性',
              any(i.column == 'LITHOLOGY' and i.kind == 'qualitative' for i in items))
        groups = ct.catalog_groups(items)
        check('按族分组且有未分类组',
              any(g == '未分类' for g, _ in groups), [g for g, _ in groups])
        check('按族取色稳定', ct.suggest_curve_color(items, 'RT') ==
              ct.suggest_curve_color(items, 'RT'))
        check('电阻率族建议对数刻度', ct.suggest_scale(items, 'RT') == 'log')
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_header():
    print('\n== 图头字段 ==')
    tmp = tempfile.mkdtemp(prefix='logview_hdr_')
    try:
        path = os.path.join(tmp, 'Xinfo.json')
        with open(path, 'w', encoding='utf-8') as f:
            json.dump({'井信息': {'well_name': 'X', '_说明': '不参与编辑'},
                       '日期': {'log_date': '2026-01-01'}}, f, ensure_ascii=False)
        info = ds._read_json(path)
        fields = hd.load_header_fields(info)
        keys = {(f.section, f.key) for f in fields}
        check('说明键被排除', ('井信息', '_说明') not in keys, keys)
        check('字段带中文标签',
              any(f.key == 'well_name' and f.label == '井名' for f in fields))
        flat = hd.flatten_info(info)
        check('扁平取值正确', flat.get('well_name') == 'X' and flat.get('log_date') == '2026-01-01')
        check('写回保持分组结构',
              hd.save_header_field(path, '井信息', 'company', 'NEWCO') is True)
        data = ds._read_json(path)
        check('写回后分组结构不变',
              '日期' in data and data['井信息']['company'] == 'NEWCO'
              and data['井信息']['well_name'] == 'X', data)
        check('写回不影响其他字段',
              data['日期']['log_date'] == '2026-01-01')
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- R82 二维数据

def test_2d_array_container():
    print('\n--- 二维数据容器 ---')
    depth = np.linspace(1000., 1010., 11)
    axis = np.logspace(-1, 3, 64)
    mat = np.ones((11, 64)) * 0.01
    a = lv.ArrayData(key='T2', data=mat, depth=depth, axis=axis, kind='nmr')
    check('ArrayData valid', a.valid)
    check('ArrayData shape', a.shape == (11, 64), a.shape)
    m2, d2, ax2 = a.window(1002., 1006.)
    check('深度窗口切片', m2.shape == (5, 64) and d2[0] == 1002., m2.shape)
    check('窗口无交集时取最近行', a.window(2000., 2001.)[0].shape == (1, 64))
    bad = lv.ArrayData(key='BAD', data=np.ones((3, 4)), depth=np.arange(5))
    check('深度长度不符判为无效', not bad.valid)


def test_2d_wide_fold():
    print('\n--- 宽表 64 bin 折叠 ---')
    import pandas as pd
    n = 20
    df = pd.DataFrame({'MD': np.arange(1000., 1000. + n)})
    for k in range(64):
        df[f'T2_DIST[{k}]'] = np.arange(n) * 0.01 + k * 1e-4
    arrs = lv.arrays_from_wide_csv(df, df['MD'].to_numpy())
    check('折叠为单个二维数组', len(arrs) == 1 and 'T2_DIST' in arrs)
    a = arrs['T2_DIST']
    check('折叠形状正确', a.shape == (n, 64), a.shape)
    check('T2 轴对数分布', abs(a.axis[0] - 0.3) < 1e-9 and abs(a.axis[-1] - 3000.) < 1e-6,
          (a.axis[0], a.axis[-1]))
    check('折叠来源标注', a.source == '解释曲线集')
    # 非连续 bin 名被忽略
    df['T2_DIST[x]'] = 1.0
    check('非法 bin 序号忽略', lv.arrays_from_wide_csv(df, df['MD'].to_numpy())['T2_DIST'].shape == (n, 64))


def test_2d_align_depths():
    print('\n--- 跨测次深度对齐 ---')
    a = lv.ArrayData(key='LWD', data=np.ones((5, 3)),
                     depth=np.linspace(2478360., 2505840., 5))
    arrs = {'LWD': a}
    main_depth = np.linspace(6285., 7134., 100)
    out = lv._align_arrays_to_depth(arrs, main_depth)
    d = out['LWD'].depth
    check('对齐到主井深度范围', abs(d[0] - 6285.) < 1e-6 and abs(d[-1] - 7134.) < 1e-6,
          (d[0], d[-1]))
    check('对齐后落入主井窗口', not (d[-1] < main_depth[0] or d[0] > main_depth[-1]))
    check('note 标注对齐', '对齐' in out['LWD'].note)
    # 已有交集的不动
    b = lv.ArrayData(key='MINE', data=np.ones((3, 2)), depth=np.array([6290., 6300., 6310.]))
    lv._align_arrays_to_depth({'MINE': b}, main_depth)
    check('已有交集不改动', b.depth[0] == 6290.)


def test_2d_decimate():
    print('\n--- 二维保峰值降采样 ---')
    depth = np.arange(1000.)
    axis = np.arange(4000.)
    mat = np.zeros((1000, 4000))
    for i in range(0, 1000, 50):
        mat[i, 100] = 100.0            # 稀疏尖峰
    m2, d2, a2 = lv._decimate_array_2d(mat, depth, axis)
    check('元素数降到上限内', m2.size <= lv.MAX_ARRAY_ELEMENTS * 1.2, m2.size)
    check('深度尖峰保留', np.any(m2 == 100.0))
    check('轴尖峰列保留', 100.0 in a2)
    check('深度数组等长', len(d2) == m2.shape[0])


def test_2d_catalog_fold():
    print('\n--- 二维条目进目录 / 64 个 bin 不单独出现 ---')
    import pandas as pd
    depth = np.arange(1000., 1020.)
    df = pd.DataFrame({'MD': depth, 'GR': np.arange(20.)})
    for k in range(64):
        df[f'T2_DIST[{k}]'] = np.arange(20.) * 0.01
    wd = lv.WellData(well_name='X', df=df, depth=depth, origin='processed')
    wd.arrays = lv.collect_well_arrays(out_dir='', source_dir='', depth=depth, df=df)
    items = lv.build_catalog(wd)
    check('64 个 bin 已从目录消失', not any(i.column == 'T2_DIST[0]' for i in items))
    arr_items = [i for i in items if i.is_array]
    by_col = {i.column: i for i in arr_items}
    # 【R167】方括号宽表既折叠为 T2 谱（T2_DIST），也折叠为波形道（T2_DIST_WF）
    check('二维条目存在（T2 谱 + R167 波形）',
          len(arr_items) == 2 and set(by_col) == {'T2_DIST', 'T2_DIST_WF'},
          list(by_col))
    check('二维条目标 kind=nmr / waveform',
          by_col['T2_DIST'].kind == 'nmr' and by_col['T2_DIST_WF'].kind == 'waveform')
    check('二维条目 source=解释曲线集',
          all(i.source == '解释曲线集' for i in arr_items))
    check('一维曲线仍在', any(i.column == 'GR' for i in items))
    groups = dict(lv.catalog_groups(items))
    # 【R87】二维数组条目也归入变量库的族（核磁族），绘图方式 = spectrum
    check('二维条目归入核磁族', '核磁族' in groups, list(groups))
    check('T2 谱条目绘图方式=spectrum', by_col['T2_DIST'].draw_mode == 'spectrum',
          by_col['T2_DIST'].draw_mode)


def test_2d_trackspec_roundtrip():
    print('\n--- 二维道配置序列化 ---')
    t = lv.TrackSpec(id='NMR', name='核磁', kind='nmr', array_key='T2_DIST', width=1.6)
    d = t.to_dict()
    t2 = lv.TrackSpec.from_dict(d)
    check('array_key 往返', t2.array_key == 'T2_DIST' and t2.kind == 'nmr')
    check('一维道 array_key 默认空', lv.TrackSpec(id='X').array_key == '')
    # 【R120】深度道比例尺/刻度间距随布局持久化
    dt = lv.TrackSpec(id='DEPTH', name='深度', kind='depth',
                      depth_scale_den=500.0, depth_step=25.0)
    dt2 = lv.TrackSpec.from_dict(dt.to_dict())
    check('深度比例尺往返', dt2.depth_scale_den == 500.0)
    check('深度刻度间距往返', dt2.depth_step == 25.0)



def test_static_layout_and_colors():
    print('\n--- 解释图落 logvis 布局 / 同道曲线异色 ---')
    import pandas as pd
    cols = ['MD', 'GR', 'RT', 'AT10', 'AT20', 'AT30', 'AT60', 'AT90',
            'TG', 'C1', 'C2', 'C3', 'POR', 'SW']
    df = pd.DataFrame({c: [1.0, 2.0, 3.0] for c in cols})
    tracks = lv.build_tracks(None, 'qlpt', FLAGS_ALL, available_columns=cols)
    multi = [t for t in tracks if len(t.curves) > 1]
    check('多曲线道存在', bool(multi))
    ok_color = all(len({c.color for c in t.curves}) == len(t.curves) for t in multi)
    check('同道曲线颜色互不相同', ok_color,
          [(t.id, [c.color for c in t.curves]) for t in multi])
    td = tempfile.mkdtemp()
    try:
        p = lv.save_static_logvis_layout('TESTWELL', td, df, True)
        check('首次出图生成 <井>logvis.json', bool(p) and os.path.isfile(p), p)
        with open(p, encoding='utf-8') as f:
            d = json.load(f)
        check('布局 kind=qlpt 且有道', d.get('kind') == 'qlpt' and len(d.get('tracks') or []) > 0,
              d.get('kind'))
        # 【R118/R144】已有用户可编辑布局时不覆盖，另存带时间戳的本次出图布局
        p2 = lv.save_static_logvis_layout('TESTWELL', td, df, False)
        base_kind = json.load(open(p, encoding='utf-8'))['kind']
        check('已存在时不覆盖基础布局（仍是 qlpt）',
              base_kind == 'qlpt' and os.path.basename(p) == 'TESTWELLlogvis.json',
              (p, base_kind))
        check('本次出图另存时间戳副本（cmpt）',
              p2 != p and os.path.basename(p2).startswith('TESTWELLlogvis_')
              and json.load(open(p2, encoding='utf-8'))['kind'] == 'cmpt', p2)
        p3 = lv.save_static_logvis_layout('TESTWELL', td, df, False, overwrite=True)
        check('overwrite=True 时直接覆盖基础布局',
              p3 == p and json.load(open(p, encoding='utf-8'))['kind'] == 'cmpt',
              (p3, json.load(open(p, encoding='utf-8'))['kind']))
    finally:
        shutil.rmtree(td, ignore_errors=True)
    td2 = tempfile.mkdtemp()
    try:
        p3 = lv.save_static_logvis_layout('TESTWELL', td2, df, False)
        with open(p3, encoding='utf-8') as f:
            d3 = json.load(f)
        check('综合图也生成 logvis 布局', bool(p3) and d3.get('kind') == 'cmpt', p3)
    finally:
        shutil.rmtree(td2, ignore_errors=True)


def test_r121_shutdown_contract():
    """R121：无 df 井不崩 + 退出时无 Qt/子进程残留。"""
    print('\n--- R121 无数据井 / 退出清理 ---')
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    vis = open(os.path.join(root, 'logvis.py'), encoding='utf-8').read()
    br = open(os.path.join(root, 'logsys', 'project_browser.py'), encoding='utf-8').read()
    job = open(os.path.join(root, 'logsys', 'project_job.py'), encoding='utf-8').read()
    check('无 df 的空曲线道有保护（不再 None.columns）',
          "df = getattr(self.well_data, 'df', None)" in vis
          and 'if df is None:' in vis
          and vis.count('if col is None or df is None') >= 2)
    # 只有二维数组、df=None 的真实目录构建（本次报错的路径）
    arr = lv.ArrayData(key='T2_DIST', label='T2 谱', data=np.ones((3, 4)),
                       depth=np.array([100.0, 101.0, 102.0]),
                       axis=np.arange(4.0), axis_label='T2(ms)', kind='nmr',
                       source='DLIS')
    wd = lv.WellData(well_name='ARRAY-ONLY', df=None, arrays={'T2_DIST': arr})
    cat = lv.build_catalog(wd)
    check('仅二维资料的井 build_catalog 不崩且保留二维条目',
          len(cat) == 1 and cat[0].is_array and cat[0].column == 'T2_DIST', cat)
    check('图窗关闭释放画布并销毁',
          'def release_resources' in vis and 'def closeEvent(self, event)' in vis
          and 'self.canvas.release_resources()' in vis)
    check('主窗关闭收尾：图窗/作业/事件循环',
          'def _shutdown_all' in br and 'def _on_window_close' in br
          and 'runner.shutdown' in br and '_app.quit' in br
          and 'def shutdown(self, timeout' in job and "'/T', '/F'" in job)


def test_r122_header_block():
    """R122：图头块独立于道/曲线，表1-3 / LAS 信息区 + 图例可替换。"""
    print('\n--- R122 独立图头块 ---')
    info = {'井信息': {'well_name': 'T-1', 'field_name': 'F'},
            '井深': {'start_depth': '100', 'stop_depth': '200'},
            '测量记录': {'borehole_record': '20in 0-118ft',
                         'casing_record': '9.625in 0-100ft'}}
    q = lv.default_header_block(info, 'qlpt', 'T-1', 'm')
    check('快速图默认 3 张表（表1/表2/表3）',
          len(q.sections) == 3 and all(s.rows for s in q.sections))
    check('表1 为标签/值成对的多列表', q.sections[0].ncols() == 4
          and q.sections[0].rows[0][0] == 'Company')
    c = lv.default_header_block(info, 'cmpt', 'T-1', 'm')
    check('综合图默认 LAS 信息区 8 列', len(c.sections) == 1
          and c.sections[0].ncols() == 8 and len(c.sections[0].rows) == 5)
    check('图头块序列化往返 + 图例项保留',
          lv.HeaderBlockSpec.from_dict(q.to_dict()).to_dict() == q.to_dict()
          and len(q.legend_items) >= 3)
    src = open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), 'logvis.py'), encoding='utf-8').read()
    check('图头编辑器/画布渲染/布局保存均已接线',
          'def _draw_header_block' in src and 'def _build_header_design' in src
          and 'legend_image' in src and "'header':" in src
          and 'def _apply_header_design' in src)


def test_r123_per_curve_scale():
    """R123：同道多曲线各按自己的刻度映射到 0–1，不再共用并集轴。"""
    print('\n--- R123 同道曲线各自刻度 ---')
    lin = lv.TrackCanvas._curve_x_to_unit(np.array([2.35]), 'lin', 1.85, 2.85)
    check('线性刻度中点 → 0.5', lin is not None and abs(float(lin[0]) - 0.5) < 1e-9)
    logv = lv.TrackCanvas._curve_x_to_unit(np.array([10.0]), 'log', 1.0, 100.0)
    check('对数刻度中点数 → 0.5', logv is not None and abs(float(logv[0]) - 0.5) < 1e-9)
    cali = lv.TrackCanvas._curve_x_to_unit(np.array([6.0, 11.0, 16.0]), 'lin', 6.0, 16.0)
    gr = lv.TrackCanvas._curve_x_to_unit(np.array([0.0, 75.0, 150.0]), 'lin', 0.0, 150.0)
    check('井径 6–16 与伽玛 0–150 各自铺满道宽',
          np.allclose(cali, [0.0, 0.5, 1.0]) and np.allclose(gr, [0.0, 0.5, 1.0]))
    src = open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), 'logvis.py'), encoding='utf-8').read()
    check('绘图路径已改为逐曲线归一化 + 统一 0–1 轴',
          'xnorm = self._curve_x_to_unit(vals, c.scale, lo, hi)' in src
          and 'ax.set_xlim(0, 1)' in src)


def test_r125_header_footer_toggle():
    """R125：页脚=道头复制；图头/页脚只有开关，关闭时高度归零。"""
    print('\n--- R125 图头/页脚开关 ---')
    b = lv.FooterBlockSpec()
    check('页脚默认关闭', b.enabled is False)
    check('页脚只有 enabled 字段', set(b.to_dict()) == {'enabled'}, b.to_dict())
    b.enabled = True
    tr = [lv.TrackSpec(id='A', name='A', kind='curve', width=1.0)]
    d = _bare_canvas(tracks=tr, footer_block=b)
    check('测试桩继承真实 TrackCanvas 方法（不再手写代理桩）',
          isinstance(d, lv.TrackCanvas)
          and d._header_rows.__func__ is lv.TrackCanvas._header_rows)
    hf, fh = d._header_frac(), d._figure_footer_frac()
    check('页脚高度=道头区高度', abs(fh - hf) < 1e-9, (fh, hf))
    check('页脚关闭时高度为 0',
          _bare_canvas(tracks=tr, footer_block=lv.FooterBlockSpec())
          ._figure_footer_frac() == 0.0)
    rt = lv.FooterBlockSpec.from_dict(b.to_dict())
    check('页脚序列化往返', rt.enabled and rt.to_dict() == {'enabled': True}, rt.to_dict())
    src = open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), 'logvis.py'), encoding='utf-8').read()
    for name in ('def _build_footer_design', 'def _on_footer_enabled_toggled',
                 'def _on_header_enabled_toggled', 'def set_footer_block'):
        check('接线：%s' % name, name in src)
    check('页脚=复制道头区', 'self._draw_track_headers(base_y=y0)' in src
          and 'def _draw_track_headers(self, base_y: float = None)' in src)
    check('道头行基准不覆盖 base_y 参数（防道名阶梯上移）',
          'row_base = yb + HEADER_BASE_GAP' in src
          and 'base_y = yb + HEADER_BASE_GAP' not in src)
    check('页脚不再有文字编辑器',
          'ed_footer_text' not in src and 'cmb_footer_align' not in src
          and 'sp_footer_font' not in src and 'chk_footer_border' not in src)
    check('页脚随布局保存', "'footer':" in src and "data.get('footer')" in src)
    check('关闭页脚不占图面', "if b is None or not getattr(b, 'enabled', False):\n            return 0.0" in src)
    check('表1-2 字段靠左/值居中', "ha = 'left' if cc % 2 == 0 else 'center'" in src)
    check('快速图图头带公司/服务商图标',
          'def _draw_header_logo' in src and 'company_logo' in src
          and "getattr(b, 'style', '') == 'quicklook'" in src)


def test_r127_empty_track_name():
    """R127：道名允许为空；空道名不在道头画任何占位文字。"""
    print('\n--- R127 空道名 ---')
    from matplotlib.figure import Figure

    def _mk(track):
        fig = Figure()
        ax = fig.add_axes([0.1, 0.1, 0.2, 0.5])
        c = _bare_canvas(figure=fig, axes=[ax], tracks=[track],
                         well_data=types.SimpleNamespace(depth_unit='m'))
        c._header_curve_rows = lambda _t, _ax: [
            ('GR', '#ff0000', '0', '150', 'API', 'solid', 0.0, 1.0)]
        return c

    curve = lv.TrackSpec(id='EMPTY', name='', kind='curve', width=1.0)
    c = _mk(curve)
    c._draw_track_headers()
    texts = [t.get_text() for t in c.figure.texts]
    check('空道名曲线道不画道名', 'EMPTY' not in texts and '' not in texts, texts)
    check('空道名仍画曲线刻度行', 'GR' in texts and 'API' in texts, texts)

    depth = lv.TrackSpec(id='DEPTH', name='', kind='depth', width=0.3)
    c = _mk(depth)
    c._draw_track_headers()
    texts = [t.get_text() for t in c.figure.texts]
    check('深度道空名自动补默认道名（R128）', '深度道(m)' in texts, texts)
    check('空道名深度道仍画比例尺', any(t.startswith('1:') for t in texts), texts)
    rt = lv.tracks_from_dicts([{'id': 'EMPTY', 'name': '', 'curves': []}])[0]
    check('空道名保存后载入仍为空', rt.name == '', repr(rt.name))
    dt = lv.tracks_from_dicts([{'id': 'DEPTH', 'name': '', 'kind': 'depth'}])[0]
    check('深度道空名载入时补默认名（R128）', dt.name == '深度道', repr(dt.name))

    src = open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), 'logvis.py'), encoding='utf-8').read()
    check('道属性允许空名', 'track.name = self.ed_name.text().strip()' in src
          and 'track.name = self.ed_name.text().strip() or track.id' not in src)
    check('道头不再用 ID 顶替空道名', "title = (t.name or '').strip()" in src
          and 'title = t.name or t.id' not in src)
    check('新建/插入道支持显式空名',
          'name = track_id if name is None else name' in src
          and 'name=name or track_id' not in src)
    check('深度道强制有名', 'if kind == \'depth\' and not (name or \'\').strip():' in src
          and 'if getattr(t, \'kind\', \'\') == \'depth\' and not title:' in src
          and 'if getattr(track, \'kind\', \'\') == \'depth\' and not track.name:' in src)


def test_r129_quicklook_title():
    """R129：快速图图名=井名+QUICKLOOK PLOT，居中加粗，比例尺居中在下方。"""
    print('\n--- R129 快速图居中图名 ---')
    from matplotlib.figure import Figure
    info = {'井信息': {'well_name': 't-1', 'field_name': 'F'}}
    q = lv.default_header_block(info, 'qlpt', 't-1', 'm')
    check('默认图名=井名+QUICKLOOK PLOT',
          q.title == 'T-1 QUICKLOOK PLOT', repr(q.title))
    check('快速图副标题默认=比例尺', q.subtitle == q.scale == '1:200', (q.subtitle, q.scale))
    legacy = lv.HeaderBlockSpec.from_dict({
        'style': 'quicklook', 'title': 'QUICK LOOK LOG',
        'well_name': 'T-9', 'scale': '1:240', 'subtitle': ''})
    check('旧默认标题自动迁移', legacy.title == 'T-9 QUICKLOOK PLOT', legacy.title)
    check('空副标题自动用比例尺', legacy.subtitle == '1:240', legacy.subtitle)

    class _HdrCanvas:
        def __init__(self, block):
            self.header_block = block
            self.figure = Figure()

        def _header_title_h(self):
            return lv.TrackCanvas._header_title_h(self)

        def _header_row_h(self):
            return 0.022

        def _figure_header_frac(self):
            return lv.TrackCanvas._figure_header_frac(self)

        def _draw_header_logo(self, *a, **k):
            return 0.0

        def _draw_header_section(self, *a, **k):
            pass

        def _draw_header_legend(self, *a, **k):
            pass

    c = _HdrCanvas(q)
    lv.TrackCanvas._draw_header_block(c)
    title = next(t for t in c.figure.texts if 'QUICKLOOK' in t.get_text())
    sub = next(t for t in c.figure.texts if t.get_text() == '1:200')
    check('图名居中且字号更大',
          abs(title.get_position()[0] - 0.5) < 0.01
          and title.get_fontsize() >= 15.0
          and title.get_text() == 'T-1 QUICKLOOK PLOT',
          (title.get_position(), title.get_fontsize()))
    check('比例尺居中在标题下方',
          abs(sub.get_position()[0] - 0.5) < 0.01
          and sub.get_position()[1] < title.get_position()[1],
          (sub.get_position(), title.get_position()))
    check('快速图标题行更高',
          lv.TrackCanvas._header_title_h(_HdrCanvas(q)) > 0.07,
          lv.TrackCanvas._header_title_h(_HdrCanvas(q)))
    c2 = _HdrCanvas(lv.default_header_block(info, 'cmpt', 't-1', 'm'))
    check('综合图标题行保持旧高',
          abs(lv.TrackCanvas._header_title_h(c2) - 0.040) < 1e-9)
    q.subtitle = ''
    c3 = _HdrCanvas(q)
    lv.TrackCanvas._draw_header_block(c3)
    check('副标题为空时比例尺仍居中显示',
          any(t.get_text() == '1:200' and abs(t.get_position()[0] - 0.5) < 0.01
              for t in c3.figure.texts))
    q.scale = ''
    c4 = _HdrCanvas(q)
    lv.TrackCanvas._draw_header_block(c4)
    check('副标题和比例尺都为空时只留主标题',
          not any(t.get_text() == '1:200' for t in c4.figure.texts)
          and any('QUICKLOOK' in t.get_text() for t in c4.figure.texts))
    src = open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), 'logvis.py'), encoding='utf-8').read()
    check('图名可编辑并保存为大写',
          'b.title = self.ed_header_title.text().strip()' in src
          and 'b.title = b.title.upper()' in src
          and 'b.auto_info = False' in src)


def test_r130_reverse_scale():
    """R130：反向刻度（左大右小）按 lo→0、hi→1 正常绘制。"""
    print('\n--- R130 反向刻度 ---')
    desc = lv.TrackCanvas._curve_x_to_unit(np.array([60.0, 30.0, 0.0]), 'lin', 60.0, 0.0)
    check('反向线性刻度 60→0 映射 0/0.5/1',
          desc is not None and np.allclose(desc, [0.0, 0.5, 1.0]), desc)
    dlog = lv.TrackCanvas._curve_x_to_unit(np.array([100.0, 10.0, 1.0]), 'log', 100.0, 1.0)
    check('反向对数刻度 100→1 映射 0/0.5/1',
          dlog is not None and np.allclose(dlog, [0.0, 0.5, 1.0]), dlog)
    check('左右端点相等时不映射',
          lv.TrackCanvas._curve_x_to_unit(np.array([1.0]), 'lin', 1.0, 1.0) is None)
    fake = types.SimpleNamespace(well_data=types.SimpleNamespace(df=None))
    c = lv.CurveSpec(column='CNL', xmin=60.0, xmax=0.0)
    check('曲线刻度允许 xmin > xmax',
          lv.TrackCanvas._curve_header_bounds(fake, c, None) == (60.0, 0.0))
    src = open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), 'logvis.py'), encoding='utf-8').read()
    check('反向刻度已接入曲线与道头',
          'float(xmax) != float(xmin)' in src
          and 'hi == lo' in src)


def test_r131_curve_label_above():
    """R131：曲线名在刻度线上方，避免被刻度线穿过。"""
    print('\n--- R131 曲线名在刻度线上方 ---')
    from matplotlib.figure import Figure

    fig = Figure()
    tr = [lv.TrackSpec(id='A', name='A', kind='curve', width=1.0)]
    c = _bare_canvas(figure=fig, tracks=tr,
                     axes=[fig.add_axes([0.1, 0.1, 0.2, 0.5])],
                     well_data=types.SimpleNamespace(depth_unit='m'))
    c._header_curve_rows = lambda _t, _ax: [
        ('GR', '#ff0000', '0', '150', 'API', 'solid', 0.0, 1.0)]
    c._draw_track_headers()
    label = next(t for t in c.figure.texts if t.get_text() == 'GR')
    line_y = c.axes[0].get_position().y1 + lv.HEADER_BASE_GAP
    check('曲线名位于刻度线上方（不压线）',
          label.get_va() == 'bottom'
          and label.get_position()[1] > line_y,
          (label.get_va(), label.get_position()[1], line_y))


def test_r132_nonreservoir_blank():
    """R132：泥岩/非储层段不铺灰色，只在有油气水/干层结论处着色。"""
    print('\n--- R132 非储层解释道留白 ---')
    import pandas as pd
    from matplotlib.figure import Figure

    depth = np.array([100.0, 101.0, 102.0, 103.0, 104.0, 105.0, 106.0, 107.0])
    vals = ['Water', 'Water', 'NonReservoir', 'NonReservoir',
            'DRY', 'DRY', 'Oil', 'Oil']
    df = pd.DataFrame({'INTERPRETATION': vals})

    fig = Figure()
    c = _bare_canvas(figure=fig, axes=[fig.add_axes([0.1, 0.1, 0.2, 0.5])],
                     well_data=types.SimpleNamespace(df=df, depth=depth),
                     top=99.0, bottom=108.0,
                     layers=None)         # 无编辑层时走逐点 INTERPRETATION 回退路径
    ax = c.axes[0]
    c._draw_interp_track(ax)
    check('非储层段不画灰色块（3 个结论段而非 4 段）', len(ax.patches) == 3,
          len(ax.patches))
    # R136：色块只占左半幅，右半幅留白写统一层号
    widths = [p.get_width() for p in ax.patches]
    check('解释色块只占道宽 50%（40%–60% 区间）',
          all(abs(w - 0.5) < 1e-9 for w in widths), widths)
    texts = [t.get_text() for t in ax.texts]
    check('解释层统一编号 1/2/3（非储层不占号）',
          texts == ['1', '2', '3'], texts)
    src = open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), 'logvis.py'), encoding='utf-8').read()
    check('解释道已按 classify_fluid 跳过 OTHER',
          'key = classify_fluid(name)' in src
          and "if key == 'OTHER':" in src)


def test_r133_full_depth_and_texture():
    """全井默认 + 深度窗口不跳回 + 砂/泥纹理尺寸收敛。"""
    class _Well:
        depth = [4830.0, 5269.0]

    def _canvas():
        o = types.SimpleNamespace(full_top=0.0, full_bottom=1.0,
                                  top=0.0, bottom=1.0, well_data=None,
                                  render=lambda: None)
        o._clamp = lambda: lv.TrackCanvas._clamp(o)
        return o

    c = _canvas()
    lv.TrackCanvas.set_well_data(c, _Well())
    check('R133 首次装载=整井全显', c.top == 4830.0 and c.bottom == 5269.0,
          (c.top, c.bottom))
    lv.TrackCanvas.set_depth_range(c, 4800.0, 5300.0)
    check('R133 上下界越界=夹到整井', c.top == 4830.0 and c.bottom == 5269.0,
          (c.top, c.bottom))
    lv.TrackCanvas.set_depth_range(c, 4900.0, 5000.0)
    check('R133 窄窗口正常', c.top == 4900.0 and c.bottom == 5000.0,
          (c.top, c.bottom))
    lv.TrackCanvas.set_well_data(c, _Well())
    check('R133 重新装载数据不跳回', c.top == 4900.0 and c.bottom == 5000.0,
          (c.top, c.bottom))
    lv.TrackCanvas.set_depth_range(c, 4000.0, 6000.0)
    check('R133 再次全井', c.top == 4830.0 and c.bottom == 5269.0,
          (c.top, c.bottom))

    # 纹理：格距不变，只把墨迹腐蚀——泥岩横条 ≤3px 厚，砂岩点 ≤4px
    def _max_run(line):
        best = cur = 0
        for v in line:
            cur = cur + 1 if v else 0
            best = max(best, cur)
        return best

    for ref, max_h, max_w in (('Shale.png', 5, 12),
                              ('Sandstone.png', 5, 5)):
        t = lv._lith_ink_tile(ref)[:, :, :3] * 255
        m = t.max(axis=2) < 60
        hmax = max((_max_run(m[:, x]) for x in range(m.shape[1])), default=0)
        wmax = max((_max_run(m[y]) for y in range(m.shape[0])), default=0)
        check('R133 %s 墨迹收窄' % ref, bool(m.any()) and wmax <= max_w
              and hmax <= max_h, (wmax, hmax))


def test_r134_track_frames_and_no_interp_text():
    """R134：道框统一黑线、右侧闭合、无蓝色选中外框、解释层无文字。"""
    print('\n--- R134 道框统一/解释层无文字 ---')
    from matplotlib.figure import Figure
    fig = Figure()
    global LEFT
    LEFT = lv.LEFT_MARGIN
    c = _bare_canvas(figure=fig, axes=[
        fig.add_axes([LEFT + i * 0.2, 0.1, 0.2, 0.5]) for i in range(3)])
    before = len(fig.artists)
    c._draw_track_frames()
    arts = [a for a in fig.artists[before:] if hasattr(a, 'get_xdata')]
    check('R134 外框四边 + 道间两道竖线', len(arts) == 4 + 2, len(arts))
    check('R134 框线颜色统一为黑', all(
        str(a.get_color()) == 'black' for a in arts),
        [a.get_color() for a in arts])
    right_lines = [a for a in arts if len(a.get_xdata()) == 2
                   and abs(a.get_xdata()[0] - lv.RIGHT_MARGIN) < 1e-9
                   and abs(a.get_xdata()[1] - lv.RIGHT_MARGIN) < 1e-9]
    check('R134 最右解释道有右边框', len(right_lines) == 1, len(right_lines))
    c._draw_track_selection()
    check('R134 不再画蓝色选中外框', c._selection_artist is None)
    src = open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), 'logvis.py'), encoding='utf-8').read()
    check('R136 解释层色块只占 50% 道宽且带层号',
          'ax.axhspan(z0, z1, xmin=0.0, xmax=0.5' in src
          and 'str(no)' in src
          and "cn = labels.get(key)" not in src
          and "if cn and (z1 - z0) > 0" not in src)


def test_r136_profile_proportional():
    """R136：PROFILE 道按矿物体积比例堆叠，孔隙度右侧留白，不再等同岩性道。"""
    print('\n--- R136 PROFILE 矿物比例道 ---')
    import pandas as pd
    from matplotlib.figure import Figure
    depth = np.arange(100.0, 111.0)
    df = pd.DataFrame({
        'VClay': 0.60, 'VQuartz': 0.30, 'VCalcite': 0.10, 'VDolomite': 0.0,
        'PHI_DISP': 0.20, 'LITHOLOGY': 'sandstone',
    }, index=range(len(depth)))
    fig = Figure()
    ax = fig.add_axes([0.1, 0.1, 0.2, 0.5])
    c = types.SimpleNamespace(
        well_data=types.SimpleNamespace(df=df, depth=depth),
        top=99.0, bottom=112.0, figure=fig)
    lv.TrackCanvas._draw_profile_track(c, ax)
    check('PROFILE 道画矿物比例带（不是整道岩性符号）',
          len(ax.collections) == 3, len(ax.collections))
    max_x = max(float(np.max(path.vertices[:, 0]))
                for coll in ax.collections for path in coll.get_paths())
    check('PROFILE 孔隙度区留白：矿物+余量止于 0.8（φ=0.2）',
          abs(max_x - 0.8) < 0.02, max_x)
    src = open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), 'logvis.py'), encoding='utf-8').read()
    body = src.split('def _draw_profile_track(self, ax):')[1].split(
        'def _draw_interp_track')[0]
    check('PROFILE 不再直接复用岩性道绘制',
          'self._draw_lithology_track(ax)' not in body
          and 'fill_betweenx' in body and 'PROFILE_MINERALS' in body)


def test_r135_grid():
    """R135/R136：深度线、线性 10 等分、对数 decade+小网格、总开关。"""
    print('\n--- R135/R136 测井习惯网格 ---')
    from matplotlib.figure import Figure
    spec = lv.GridSpec(log_minor=False)
    check('R135 默认深度间隔 10m', abs(spec.depth_interval - 10.0) < 1e-9,
          spec.depth_interval)
    check('R135 自动整格取整', lv._nice_depth_interval(439.0, 10) == 50.0,
          lv._nice_depth_interval(439.0, 10))
    check('R136 默认打开对数小网格', lv.GridSpec().log_minor is True)

    fig = Figure()
    ax_lin = fig.add_axes([0.05, 0.1, 0.2, 0.7])
    ax_log = fig.add_axes([0.30, 0.1, 0.2, 0.7])
    ax_lith = fig.add_axes([0.55, 0.1, 0.2, 0.7])
    ax_depth = fig.add_axes([0.80, 0.1, 0.1, 0.7])
    tracks = [
        types.SimpleNamespace(kind='curve', curves=[
            types.SimpleNamespace(column='GR', scale='lin',
                                  xmin=None, xmax=None)]),
        types.SimpleNamespace(kind='curve', curves=[
            types.SimpleNamespace(column='AT', scale='log',
                                  xmin=1.0, xmax=1000.0)]),
        types.SimpleNamespace(kind='lithology', curves=[]),
        types.SimpleNamespace(kind='depth', curves=[]),
    ]
    c = types.SimpleNamespace(
        figure=fig, axes=[ax_lin, ax_log, ax_lith, ax_depth], tracks=tracks,
        top=100.0, bottom=121.0, grid_spec=spec)
    c._curve_header_bounds = lambda curve, ax: lv.TrackCanvas._curve_header_bounds(
        c, curve, ax)
    lv.TrackCanvas._draw_grid(c)
    check('R135 线性道 2 条深度线 + 9 条十分割线',
          len(ax_lin.lines) == 2 + 9, len(ax_lin.lines))
    check('R135 对数道 2 条深度线 + 2 条 decade 竖线',
          len(ax_log.lines) == 2 + 2, len(ax_log.lines))
    check('R135 岩性道不画任何网格线', len(ax_lith.lines) == 0,
          len(ax_lith.lines))
    check('R136 深度道不画任何网格线', len(ax_depth.lines) == 0,
          len(ax_depth.lines))
    check('R135 网格线灰色且位于曲线之下',
          all(str(ln.get_color()) == spec.color and ln.get_zorder() < 10
              for ln in ax_lin.lines))

    # R136 对数小网格：1..1000 每个 decade 内 2..9，共 24 条
    for ax in (ax_lin, ax_log, ax_lith, ax_depth):
        ax.clear()
    lv.TrackCanvas._draw_grid(types.SimpleNamespace(
        figure=fig, axes=[ax_log], tracks=[tracks[1]], top=100.0,
        bottom=121.0, grid_spec=lv.GridSpec(log_minor=True),
        _curve_header_bounds=lambda curve, ax: (
            lv.TrackCanvas._curve_header_bounds(c, curve, ax))))
    check('R136 对数道 2 深度线 + 2 主格 + 24 小格',
          len(ax_log.lines) == 2 + 2 + 24, len(ax_log.lines))

    # R136 总开关：关闭后一个网格线都不画
    for ax in (ax_lin, ax_log, ax_lith, ax_depth):
        ax.clear()
    lv.TrackCanvas._draw_grid(types.SimpleNamespace(
        figure=fig, axes=[ax_lin, ax_log, ax_lith, ax_depth], tracks=tracks,
        top=100.0, bottom=121.0, grid_spec=lv.GridSpec(enabled=False),
        _curve_header_bounds=lambda curve, ax: (
            lv.TrackCanvas._curve_header_bounds(c, curve, ax))))
    check('R136 总开关关闭全部网格不画',
          sum(len(ax.lines) for ax in (ax_lin, ax_log, ax_lith, ax_depth)) == 0)

    src = open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), 'logvis.py'), encoding='utf-8').read()
    check('R135 网格设置随布局保存', "'grid':" in src and 'GridSpec' in src)
    check('R136 网格总开关/对数小网格已接线',
          'chk_grid_show' in src and 'chk_grid_log_minor' in src
          and 'enabled=bool(self.chk_grid_show.isChecked())' in src
          and "if not getattr(spec, 'enabled', True)" in src)


def test_r195_curve_filter_cutoff_stats():
    """【R195】显示滤波 / 截止线 / 统计：纯函数 + 真画布渲染 + 布局往返 + 接线。"""
    import pandas as pd
    from matplotlib.figure import Figure

    base = np.array([1.0, 1.0, 1.0, 9.0, 1.0, 1.0, 1.0, 1.0])
    check('R195 均值平滑按窗取邻域',
          np.allclose(lv.smooth_values(base, 3, 'mean')[2:5], 11.0 / 3))
    check('R195 中值滤掉单点尖峰',
          np.allclose(lv.smooth_values(base, 3, 'median'), np.ones_like(base)))
    check('R195 平滑关闭/单点窗原样返回',
          np.array_equal(lv.smooth_values(base, 0), base)
          and np.array_equal(lv.smooth_values(base, 1), base))
    gap = np.array([1.0, np.nan, np.nan, np.nan, np.nan, 2.0])
    gs = lv.smooth_values(gap, 3, 'mean')
    check('R195 平滑不把空井段补出假值', bool(np.isnan(gs[2]) and np.isnan(gs[3])))

    st = lv.curve_stats(np.arange(1, 101, dtype=float), 'lin', bins=10)
    check('R195 统计分位与直方图分箱',
          st['n'] == 100 and abs(st['p50'] - 50.5) < 0.51
          and int(st['counts'].sum()) == 100 and len(st['counts']) == 10)
    stl = lv.curve_stats(np.array([-5.0, 0.0, 1.0, 10.0]), 'log', bins=4)
    check('R195 对数统计只取正值', stl['n'] == 2 and stl['min'] == 1.0)
    check('R195 常量曲线统计不炸',
          lv.curve_stats(np.full(10, 3.0), 'lin')['n'] == 10)

    cuts = lv.normalize_cutoffs([0.5, {'value': 0.2, 'fill': 'right'},
                                 {'value': 'x'}, 0.5, None])
    check('R195 截止线规范化（去脏/去重/升序/缺省色）',
          [c['value'] for c in cuts] == [0.2, 0.5]
          and cuts[0]['fill'] == 'right' and cuts[0]['color'].startswith('#'))

    md = np.arange(100.0, 121.0, 1.0)
    df = pd.DataFrame({'MD': md,
                       'VSH': np.linspace(0.1, 0.9, md.size),
                       'CNL': np.linspace(45.0, 0.0, md.size)})
    wd = types.SimpleNamespace(df=df, depth=md, columns=list(df.columns),
                               has_data=True, depth_unit='m')
    spec = lv.CurveSpec(column='VSH', scale='lin', xmin=0.0, xmax=1.0,
                        cutoffs=[lv.cutoff_entry(0.5, '#d62728', 'right'),
                                 lv.cutoff_entry(2.0, '#000000', 'none')])
    fig = Figure()
    ax = fig.add_subplot(111)
    cvs = _bare_canvas(well_data=wd, top=100.0, bottom=120.0, depth_col='MD')
    cvs._draw_curve_track(ax, lv.TrackSpec(id='T', name='泥质', kind='curve',
                                           curves=[spec]), 400)
    vlines = [ln for ln in ax.lines
              if len(ln.get_xdata()) == 2 and ln.get_xdata()[0] == ln.get_xdata()[-1]]
    check('R195 截止线只画刻度范围内的值', len(vlines) == 1)
    check('R195 截止线坐标按本条曲线刻度换算',
          bool(np.allclose(vlines[0].get_xdata()[0], 0.5)))
    check('R195 超限充填只填指定一侧', len(ax.collections) == 1)

    spec_rev = lv.CurveSpec(column='CNL', scale='lin', xmin=45.0, xmax=0.0)
    u = lv.TrackCanvas._curve_x_to_unit(np.array([30.0]), 'lin', 45.0, 0.0)
    check('R195 反向刻度下截止位置仍按同一把尺换算',
          u is not None and abs(float(u[0]) - 1.0 / 3.0) < 1e-9)
    ax2 = Figure().add_subplot(111)
    spec_rev.cutoffs = [lv.cutoff_entry(30.0, '#1f77b4', 'left')]
    n_draw = cvs._draw_curve_cutoffs(ax2, spec_rev, 45.0, 0.0, 0.0, 1.0)
    check('R195 截止线渲染返回条数', n_draw == 1 and len(ax2.collections) == 1)

    # 显示滤波必须真的作用在曲线数据上：包络抽稀保留极值，不先滤就滤不掉尖峰
    df2 = pd.DataFrame({'MD': md, 'GR': np.full(md.size, 90.0)})
    df2.loc[5, 'GR'] = 900.0
    wd2 = types.SimpleNamespace(df=df2, depth=md, columns=list(df2.columns),
                                has_data=True, depth_unit='m')
    cvs2 = _bare_canvas(well_data=wd2, top=100.0, bottom=120.0, depth_col='MD')
    raw_spec = lv.CurveSpec(column='GR', xmin=0.0, xmax=1000.0)
    filt_spec = lv.CurveSpec(column='GR', xmin=0.0, xmax=1000.0,
                             smooth=5, smooth_mode='median')
    peaks = []
    for sp in (raw_spec, filt_spec):
        axx = Figure().add_subplot(111)
        cvs2._draw_curve_track(axx, lv.TrackSpec(id='G', name='GR', kind='curve',
                                                curves=[sp]), 400)
        peaks.append(float(np.nanmax(axx.lines[0].get_xdata())))
    check('R195 显示滤波压低尖峰（未滤波时应保留）',
          peaks[0] > 0.85 and peaks[1] < 0.5)

    tr = lv.TrackSpec(id='T', name='泥质', kind='curve', curves=[filt_spec])
    back = lv.TrackSpec.from_dict(json.loads(json.dumps(tr.to_dict())))
    check('R195 滤波/截止线随布局往返',
          back.curves[0].smooth == 5 and back.curves[0].smooth_mode == 'median'
          and len(back.curves[0].cutoffs) == 0)
    old = lv.TrackSpec.from_dict({'id': 'X', 'curves': [{'column': 'GR'}]})
    check('R195 旧布局（无新字段）照常载入',
          old.curves[0].smooth == 0 and old.curves[0].cutoffs == []
          and old.curves[0].smooth_mode == 'mean')

    src = open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), 'logvis.py'), encoding='utf-8').read()
    check('R195 树上标出滤波/截止线', '✂' in src and '~{int(c.smooth)}' in src)
    check('R195 统计页签与截止快捷键已接线',
          "addTab(tab_stat, '统计')" in src and '设截止' in src
          and '_edit_cutoff_selected' in src and 'Ctrl+Shift+K' in src)
    from . import golden as _gd
    check('R195 黄金图基线路径按项目位置解析（不再写死盘符）',
          os.path.exists(_gd.PROC) and os.path.exists(_gd.INFO)
          and not getattr(_gd, 'BASE', '').startswith('D:') )


def main():
    test_layout_fallback_matches_logvis()
    test_layout_conditions()
    test_layout_from_template()
    test_template_layout_equivalence()
    test_dataclass_roundtrip()
    test_build_tracks_family_default()
    test_decimate()
    test_datasource()
    test_catalog()
    test_header()
    test_2d_array_container()
    test_2d_wide_fold()
    test_2d_align_depths()
    test_2d_decimate()
    test_2d_catalog_fold()
    test_2d_trackspec_roundtrip()
    test_static_layout_and_colors()
    test_r121_shutdown_contract()
    test_r122_header_block()
    test_r123_per_curve_scale()
    test_r125_header_footer_toggle()
    test_r127_empty_track_name()
    test_r129_quicklook_title()
    test_r130_reverse_scale()
    test_r131_curve_label_above()
    test_r132_nonreservoir_blank()
    test_r133_full_depth_and_texture()
    test_r134_track_frames_and_no_interp_text()
    test_r136_profile_proportional()
    test_r135_grid()
    test_r195_curve_filter_cutoff_stats()
    print('\n结果: %d 通过, %d 失败' % (len(PASS), len(FAIL)))
    if FAIL:
        print('失败项:')
        for f in FAIL:
            print('  -', f)
    return 0 if not FAIL else 1


if __name__ == '__main__':
    sys.exit(main())
