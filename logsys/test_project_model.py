# -*- coding: utf-8 -*-
"""项目-井模型自检（无需 pytest、不依赖 GUI、不写项目目录）。

覆盖：
  - Techlog 变量三色规则（黑/灰/红）
  - 曲线族与单位推断
  - 数据集识别与变量提取
  - 井状态判定（已解释/部分完成/仅建目录/缺原始资料）
  - 过滤 / 分组 / 条件选择
  - 汇总统计

运行：
    python -m logsys.test_project_model
"""
import json
import os
import shutil
import sys
import tempfile

from . import project_model as pm

PASS, FAIL = [], []


def check(n, c, d=''):
    (PASS if c else FAIL).append(n)
    print(('  PASS  ' if c else '  FAIL  ') + n + ('' if c else '  ' + str(d)))


# ---------------------------------------------------------------- 三色规则

def test_variable_colors():
    print('\n== Techlog 变量三色规则 ==')
    # 黑 = 族 + 单位 齐备
    v = pm.classify_variable('GR')
    check('GR → 黑色（族+单位齐备）', v['color'] == 'ok' and v['family'] and v['unit'], v)
    check('GR 族名=自然伽马', v['family'] == '自然伽马', v['family'])
    check('GR 单位=API', v['unit'] == 'API', v['unit'])

    # 灰 = 有族无单位（如解释类 LITHOLOGY）
    v = pm.classify_variable('LITHOLOGY')
    check('LITHOLOGY → 灰色（有族无单位）', v['color'] == 'warn' and v['family'] and not v['unit'], v)

    # 红 = 族与单位皆缺（未知列）
    v = pm.classify_variable('ZZZ_UNKNOWN_CURVE')
    check('未知列 → 红色（族单位皆缺）', v['color'] == 'error' and not v['family'] and not v['unit'], v)

    # 内部列 = 灰点（不作为用户变量）
    v = pm.classify_variable('_POROSITY_VALID')
    check('内部列标记为 internal', v['kind'] == 'internal', v)

    # 深度有族有单位
    v = pm.classify_variable('MD')
    check('MD → 测量深度族 + m', v['family'] == '测量深度' and v['unit'] == 'm', v)

    # 大小写不敏感
    check('小写 gr 与 GR 同族', pm.classify_variable('gr')['family'] == '自然伽马')

    # 电阻率对数刻度
    check('RT 为对数刻度', pm.classify_variable('RT')['scale'] == 'log')

    # 【R85】解释产物 = 曲线变量：矿物含量(逐点数值) / 岩性定名(定性代码)
    for col, fam, scale in (
            ('VOL_CALCITE', '方解石含量', 'linear'),
            ('VOL_DOLOM', '白云石含量', 'linear'),
            ('VOL_ANHY', '硬石膏含量', 'linear'),
            ('VOL_QUARTZ', '石英含量', 'linear'),
            ('VOL_CLAY', '粘土含量', 'linear'),
            ('LITHOLOGY_MC', '岩性定名(蒙特卡洛)', 'qualitative'),
            ('CORE_LITH', '岩心录井岩性', 'qualitative'),
            ('NPOR', '中子孔隙度(解释)', 'linear')):
        v = pm.classify_variable(col)
        check('%s → 族「%s」/%s' % (col, fam, scale),
              v['family'] == fam and v['scale'] == scale, v)
    # 前缀兜底：未精确登记的矿物/岩性列也归入解释族
    v = pm.classify_variable('VOL_SOMETHING')
    check('VOL_* 前缀 → 矿物含量族', v['family'] == '矿物含量' and v['unit'] == 'v/v', v)
    v = pm.classify_variable('LITHOLOGY_EXTRA')
    check('LITHOLOGY* 前缀 → 岩性解释族', v['family'] == '岩性解释'
          and v['scale'] == 'qualitative', v)


# ---------------------------------------------------------------- 扫描

def _make_fixture(root):
    """构造一个最小项目：2 口井（1 完整 / 1 空目录）。"""
    w1 = os.path.join(root, 'WELL-A')
    os.makedirs(w1)
    with open(os.path.join(w1, 'WELL-A_processed.csv'), 'w', encoding='utf-8') as f:
        f.write('MD,GR,RT,POR,LITHOLOGY,INTERPRETATION,ZZZ_WEIRD\n')
        f.write('100.0,50.0,20.0,0.15,sandstone,OIL,1.0\n')
        f.write('100.5,55.0,25.0,0.18,sandstone,OIL,1.0\n')
        f.write('101.0,60.0,30.0,0.20,shale,WATER,1.0\n')
    with open(os.path.join(w1, 'WELL-A_interpretation_layers.csv'), 'w', encoding='utf-8') as f:
        f.write('LAYER_ID,TOP_MD,BASE_MD,LITHOLOGY,INTERPRETATION\n')
        f.write('1,100.0,101.0,sandstone,OIL\n')
        f.write('2,101.0,101.5,shale,WATER\n')
    with open(os.path.join(w1, 'WELL-Ainfo.json'), 'w', encoding='utf-8') as f:
        json.dump({'井信息': {'well_name': 'WELL-A', 'country': 'Chad', 'field_name': 'Bongor'}},
                  f, ensure_ascii=False)
    w2 = os.path.join(root, 'WELL-B')
    os.makedirs(w2)
    return root


def test_scan():
    print('\n== 项目扫描 ==')
    tmp = tempfile.mkdtemp(prefix='projmodel_')
    try:
        root = _make_fixture(tmp)
        p = pm.scan_project(root)
        check('识别 2 口井', len(p.wells) == 2, [w.name for w in p.wells])
        names = sorted(w.name for w in p.wells)
        check('井名正确', names == ['WELL-A', 'WELL-B'], names)

        wa = next(w for w in p.wells if w.name == 'WELL-A')
        check('WELL-A 状态=complete', wa.status == 'complete', wa.status)
        check('WELL-A 识别到曲线数据集', any(d.dtype == 'curve' for d in wa.datasets),
              [d.dtype for d in wa.datasets])
        check('WELL-A 识别到层段表', any(d.dtype == 'table' for d in wa.datasets),
              [d.dtype for d in wa.datasets])
        check('WELL-A 层数=2', wa.layer_count == 2, wa.layer_count)
        check('WELL-A 流体分布 OIL/WATER', wa.fluid_dist.get('OIL') == 1 and
              wa.fluid_dist.get('WATER') == 1, wa.fluid_dist)
        check('WELL-A 深度范围 100-101', wa.depth_min == 100.0 and wa.depth_max == 101.0,
              (wa.depth_min, wa.depth_max))

        cur = next(d for d in wa.datasets if d.dtype == 'curve')
        check('曲线集含 7 个变量', len(cur.variables) == 7, len(cur.variables))
        names_v = [v.name for v in cur.variables]
        check('变量含 MD/GR/LITHOLOGY', 'MD' in names_v and 'GR' in names_v
              and 'LITHOLOGY' in names_v, names_v)
        gr = next(v for v in cur.variables if v.name == 'GR')
        check('GR 变量黑色', gr.color == 'ok', gr)
        weird = next(v for v in cur.variables if v.name == 'ZZZ_WEIRD')
        check('未知变量红色', weird.color == 'error', weird)

        wb = next(w for w in p.wells if w.name == 'WELL-B')
        check('WELL-B 状态=empty', wb.status == 'empty', wb.status)
        check('WELL-B 无数据集', len(wb.datasets) == 0, len(wb.datasets))

        # 井信息读取
        check('读取井信息 country=Chad', wa.info.get('井信息/country') == 'Chad', wa.info)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_status_with_source():
    print('\n== 井状态：产物完成度 × 源关联（两个正交维度） ==')
    tmp = tempfile.mkdtemp(prefix='projmodel_')
    try:
        root = os.path.join(tmp, 'proj')
        os.makedirs(os.path.join(root, 'WELL-C'))
        src = os.path.join(tmp, 'src')
        os.makedirs(os.path.join(src, 'WELL-C'))
        p = pm.scan_project(root, src)
        wc = p.wells[0]
        # 【2026-11-11 修正】有源无产物 = "待解释"（可在项目里跑 QuickLook），
        # 原判据与标签相反（曾标为"缺原始资料"）
        check('有源无产物 → pending（待解释）', wc.status == 'pending', wc.status)
        check('pending 标签正确', wc.status_label == '待解释', wc.status_label)
        check('有源 → 源状态=已关联', wc.source_label == '已关联', wc.source_label)
        check('有源 → has_source=True', wc.has_source)

        # 有产物但无源：产物维度独立判定，源维度单独标记为"缺源"
        w2 = os.path.join(root, 'WELL-D')
        os.makedirs(w2)
        with open(os.path.join(w2, 'WELL-D_processed.csv'), 'w', encoding='utf-8') as f:
            f.write('MD,GR\n100.0,50.0\n')
        p2 = pm.scan_project(root, src)
        wd = next(w for w in p2.wells if w.name == 'WELL-D')
        check('有产物无源 → 产物维度=部分完成', wd.status == 'partial', wd.status)
        check('有产物无源 → 源维度=缺源', wd.source_label == '缺源', wd.source_label)
        check('有产物无源 → has_source=False', not wd.has_source)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_source_datasets():
    print('\n== 源数据集（原始资料） ==')
    tmp = tempfile.mkdtemp(prefix='projmodel_')
    try:
        root = os.path.join(tmp, 'proj')
        os.makedirs(os.path.join(root, 'WELL-E'))
        src = os.path.join(tmp, 'src', 'WELL-E')
        os.makedirs(src)
        with open(os.path.join(src, 'WELL-E.las'), 'w', encoding='utf-8') as f:
            f.write('~Version Information\n'
                    'VERS.   2.0 : CWLS LOG ASCII STANDARD -VERSION 2.0\n'
                    '~Well Information\n'
                    'STRT.MS : 1000.0\n'
                    'STOP.MS : 1200.0\n'
                    'WELL.   WELL-E : Well\n'
                    '~Curve Information\n'
                    'DEPT.M : Depth\n'
                    'GR.API : Gamma Ray\n'
                    '~ASCII\n'
                    '1000.0 50.0\n'
                    '1000.5 52.0\n')
        with open(os.path.join(src, 'WELL-E_qlpt.json'), 'w', encoding='utf-8') as f:
            json.dump({'legend_items': [{'label': 'OIL', 'color': '#ffd400'}]},
                      f, ensure_ascii=False)
        p = pm.scan_project(root, source_map={'WELL-E': src})
        w = p.wells[0]
        check('源数据集已识别', len(w.source_datasets) >= 2,
              [d.name for d in w.source_datasets])
        src_ds = [d for d in w.source_datasets if d.dtype == 'source']
        check('识别到原始 LAS 数据集', len(src_ds) == 1, [d.name for d in src_ds])
        if src_ds:
            vnames = [v.name for v in src_ds[0].variables]
            check('原始 LAS 变量含 GR', 'GR' in vnames, vnames)
            check('原始 LAS 深度范围 1000-1200',
                  src_ds[0].depth_min == 1000.0 and src_ds[0].depth_max == 1200.0,
                  (src_ds[0].depth_min, src_ds[0].depth_max))
        check('甲方格式识别为 meta 数据集',
              any(d.dtype == 'meta' for d in w.source_datasets),
              [(d.name, d.dtype) for d in w.source_datasets])
        check('井标记 has_source=True', w.has_source)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- R87 变量归属

def test_variable_attribution():
    """【R87】解释产物曲线变量归并到「输入的那个 LAS / DLIS」数据集节点下。"""
    print('\n== R87 变量归属（输入 LAS / DLIS） ==')
    tmp = tempfile.mkdtemp(prefix='projm_attr_')
    try:
        root = os.path.join(tmp, 'output')
        os.makedirs(os.path.join(root, 'W1'))
        src = os.path.join(tmp, 'src', 'W1')
        os.makedirs(src)
        with open(os.path.join(src, 'W1.las'), 'w', encoding='utf-8') as f:
            f.write('~Version Information\nVERS. 2.0 : x\n'
                    '~Well Information\nSTRT.M : 1000.0\nSTOP.M : 1010.0\n'
                    'WELL. W1 : Well\n~Curve Information\n'
                    'DEPT.M : Depth\nGR.API : Gamma Ray\n~ASCII\n1000.0 50.0\n')
        with open(os.path.join(root, 'W1', 'W1_processed.csv'), 'w', encoding='utf-8') as f:
            f.write('MD,GR,RT,LITHOLOGY,INTERPRETATION,VOL_CALCITE\n'
                    '1000.0,50.0,20.0,sandstone,OIL,0.3\n')
        w = pm.scan_well(os.path.join(root, 'W1'), src)
        src_ds = [d for d in w.source_datasets if d.dtype == 'source']
        check('识别到输入 LAS 数据集', len(src_ds) == 1, [d.name for d in src_ds])
        if src_ds:
            ds = src_ds[0]
            names = [v.name for v in ds.variables]
            check('解释产物变量挂在输入 LAS 下',
                  all(x in names for x in ('LITHOLOGY', 'INTERPRETATION',
                                           'VOL_CALCITE', 'RT')), names)
            check('输入曲线仍在该数据集下', 'GR' in names, names)
            curve = next((d for d in w.datasets if d.dtype == 'curve'), None)
            check('产物曲线集不再重复列变量',
                  curve is not None and not curve.variables,
                  len(curve.variables) if curve else None)
            check('产物曲线集写明归并去向',
                  curve is not None and '归并' in (curve.note or ''), curve.note if curve else '')
            lith = next((v for v in ds.variables if v.name == 'LITHOLOGY'), None)
            check('岩性变量是解释产物且带族/图例',
                  lith is not None and lith.origin == 'interpretation'
                  and lith.group == '岩性族' and lith.legend_id == 'LITHOLOGY'
                  and lith.draw_mode == 'qualitative', lith)
            check('解释变量 source_file 指向输入 LAS',
                  lith is not None and lith.source_file == ds.path)
            gr = next((v for v in ds.variables if v.name == 'GR'), None)
            check('输入变量 origin=measured', gr is not None and gr.origin == 'measured')
            sel = pm.conditional_select(pm.Project('p', root, [w]), group='岩性族')
            check('按族条件选择命中', bool(sel.get('W1')), sel)

        # DLIS 场景：二进制输入也作为变量归属容器
        os.makedirs(os.path.join(root, 'W2'))
        src2 = os.path.join(tmp, 'src', 'W2')
        os.makedirs(src2)
        with open(os.path.join(src2, 'W2.dlis'), 'wb') as f:
            f.write(b'\x00\x01DLIS-BINARY\x00\xff')
        with open(os.path.join(root, 'W2', 'W2_processed.csv'), 'w', encoding='utf-8') as f:
            f.write('MD,GR,INTERPRETATION\n1000.0,50.0,GAS\n')
        w2 = pm.scan_well(os.path.join(root, 'W2'), src2)
        dlis = [d for d in w2.source_datasets if d.dtype == 'source']
        check('识别到输入 DLIS 数据集', len(dlis) == 1, [d.name for d in dlis])
        if dlis:
            check('DLIS 数据集名为原始测井 DLIS', dlis[0].name == '原始测井 DLIS')
            check('解释产物变量挂在 DLIS 下',
                  'INTERPRETATION' in [v.name for v in dlis[0].variables],
                  [v.name for v in dlis[0].variables])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- 过滤/分组/选择

def test_filter_group_select():
    print('\n== 过滤 / 分组 / 条件选择 ==')
    tmp = tempfile.mkdtemp(prefix='projmodel_')
    try:
        root = _make_fixture(tmp)
        p = pm.scan_project(root)

        # 过滤：关键字
        f = pm.filter_wells(p, 'WELL-A')
        check('按井名过滤命中 1 口', len(f) == 1 and f[0].name == 'WELL-A', [w.name for w in f])
        f = pm.filter_wells(p, 'zzz-no-match')
        check('无匹配过滤 → 0 口', len(f) == 0, len(f))
        # 按变量名过滤
        f = pm.filter_wells(p, '', variable='LITHOLOGY')
        check('按变量名过滤命中 1 口', len(f) == 1, [w.name for w in f])
        # 按状态过滤
        f = pm.filter_wells(p, '', status='complete')
        check('按状态过滤命中 1 口', len(f) == 1, [w.name for w in f])
        # 按数据集类型过滤
        f = pm.filter_wells(p, '', dataset_type='curve')
        check('按数据集类型过滤命中 1 口', len(f) == 1, [w.name for w in f])

        # 分组
        g = pm.group_wells(p.wells, 'status')
        check('按状态分组出 2 组', len(g) == 2, list(g.keys()))
        g = pm.group_wells(p.wells, 'country')
        check('按国别分组：Chad 1 口 / 未标注 1 口',
              len(g.get('Chad', [])) == 1 and len(g.get('未标注国别', [])) == 1,
              {k: len(v) for k, v in g.items()})

        # 条件选择
        sel = pm.conditional_select(p, family='自然伽马')
        check('条件选择：自然伽马族命中', bool(sel.get('WELL-A')), sel)
        sel = pm.conditional_select(p, unit='ohm.m')
        check('条件选择：单位 ohm.m 命中 RT', bool(sel.get('WELL-A')), sel)
        sel = pm.conditional_select(p, family='不存在族')
        check('条件选择：无匹配 → 空', not sel, sel)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_summary():
    print('\n== 汇总统计 ==')
    tmp = tempfile.mkdtemp(prefix='projmodel_')
    try:
        root = _make_fixture(tmp)
        p = pm.scan_project(root)
        s = pm.summarize(p)
        check('井数=2', s['wells'] == 2, s['wells'])
        # 7 个曲线变量 + 层段表派生的 2 个流体结论变量 = 9
        check('变量数=9（曲线7 + 层段结论2）', s['variables'] == 9, s['variables'])
        check('层数=2', s['layers'] == 2, s['layers'])
        check('状态分布含 2 项', len(s['by_status']) == 2, s['by_status'])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_robustness():
    print('\n== 健壮性 ==')
    p = pm.scan_project('D:\\__不存在的路径__\\xyz')
    check('不存在路径 → 空项目不抛错', len(p.wells) == 0)
    tmp = tempfile.mkdtemp(prefix='projmodel_')
    try:
        # 井目录里有垃圾文件
        w = os.path.join(tmp, 'JUNK')
        os.makedirs(w)
        with open(os.path.join(w, 'random.txt'), 'w') as f:
            f.write('hello')
        p = pm.scan_project(tmp)
        check('垃圾井目录 → empty 状态', p.wells[0].status == 'empty', p.wells[0].status)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_registered_wells():
    """已登记但**尚无产物**的井也要进入项目树（先有鸡还是先有蛋）。"""
    print('\n== 已登记井进入项目树 ==')
    tmp = tempfile.mkdtemp(prefix='projmodel_')
    src = tempfile.mkdtemp(prefix='srcmodel_')
    try:
        # 一口有产物的井
        wdir = os.path.join(tmp, 'HAS-PRODUCT')
        os.makedirs(wdir)
        with open(os.path.join(wdir, 'HAS-PRODUCT_processed.csv'), 'w') as f:
            f.write('DEPT,GR,RT\n1,50,10\n')
        # 一口刚登记、尚无产物的井
        sdir = os.path.join(src, 'FRESH')
        os.makedirs(sdir)
        with open(os.path.join(sdir, 'FRESH.las'), 'w') as f:
            f.write('~W\nWELL.  FRESH  :WELL NAME\n')

        reg = {'FRESH': sdir}
        smap = {'FRESH': sdir}
        p = pm.scan_project(tmp, source_map=smap, registered=reg)
        names = [w.name for w in p.wells]
        check('已登记井进入项目树', 'FRESH' in names, names)
        check('有产物的井仍在树里', 'HAS-PRODUCT' in names, names)
        by = {w.name: w for w in p.wells}
        fresh = by.get('FRESH')
        check('新井状态为待解释', fresh is not None and fresh.status == 'pending',
              fresh.status if fresh else None)
        check('新井已关联源', fresh is not None and fresh.has_source)
        check('新井无产物数据集', fresh is not None and len(fresh.datasets) == 0)
        check('新井有源数据集', fresh is not None and len(fresh.source_datasets) >= 1)
        check('新井不产生空目录', not os.path.isdir(os.path.join(tmp, 'FRESH')))

        # 汇总应把它计入
        s = pm.summarize(p)
        check('汇总含新井', s['wells'] == 2, s['wells'])
        check('汇总 ready 计数正确', s['ready'] == 1, s['ready'])

        # 过滤：按状态能筛出 pending
        f = pm.filter_wells(p, '', status='pending')
        check('按状态过滤出待解释井', [w.name for w in f] == ['FRESH'],
              [w.name for w in f])

        # 不传 registered 时，新井不在树里（回归：旧行为）
        p2 = pm.scan_project(tmp)
        check('未登记则不进树', 'FRESH' not in [w.name for w in p2.wells],
              [w.name for w in p2.wells])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(src, ignore_errors=True)


def test_multi_datasets():
    """【R110】同井多数据集：不同名并列成节点；数据集产物子目录各成一节点。"""
    print('\n== R110 同井多数据集 ==')
    tmp = tempfile.mkdtemp(prefix='projmd_')
    src = tempfile.mkdtemp(prefix='srcmd_')
    try:
        sdir = os.path.join(src, 'MULTI')
        os.makedirs(sdir)
        for tag in ('8.5IN', '12.25IN'):
            with open(os.path.join(sdir, 'MULTI_%s.las' % tag), 'w') as f:
                f.write('~Version Information\nVERS. 2.0\n'
                        '~Well Information\nSTRT.MS : 1000.0\nSTOP.MS : 1200.0\n'
                        'WELL. MULTI\n~Curve Information\nDEPT.M : Depth\nGR.API : GR\n'
                        '~ASCII\n1000.0 50.0\n1000.5 52.0\n')
        wdir = os.path.join(tmp, 'MULTI')
        os.makedirs(wdir)
        # 默认数据集产物（顶层）
        with open(os.path.join(wdir, 'MULTI_processed.csv'), 'w') as f:
            f.write('DEPT,GR\n1,50\n')
        # 非默认数据集的产物子目录
        ddir = os.path.join(wdir, '12.25IN')
        os.makedirs(ddir)
        with open(os.path.join(ddir, 'MULTI_processed.csv'), 'w') as f:
            f.write('DEPT,GR\n1,60\n')
        reg = {'MULTI': [
            {'role': 'las', 'path': os.path.join(sdir, 'MULTI_8.5IN.las'),
             'dataset': 'MULTI_8.5IN'},
            {'role': 'las', 'path': os.path.join(sdir, 'MULTI_12.25IN.las'),
             'dataset': 'MULTI_12.25IN'}]}
        p = pm.scan_project(tmp, source_map={'MULTI': sdir}, registered=reg,
                            file_map={'MULTI': reg['MULTI']})
        w = [x for x in p.wells if x.name == 'MULTI'][0]
        src_ds = [d for d in w.source_datasets if d.dtype == 'source']
        check('两个 LAS 数据集并列', len(src_ds) == 2,
              [d.name for d in src_ds])
        check('节点名=数据集名且不重名',
              sorted(d.name for d in src_ds) == ['MULTI_12.25IN', 'MULTI_8.5IN'],
              [d.name for d in src_ds])
        sub = [d for d in w.datasets if d.name.startswith('12.25IN ·')]
        check('数据集产物子目录独立成节点', len(sub) == 1, [d.name for d in w.datasets])
        check('子目录产物路径指向该数据集目录',
              sub and sub[0].path.startswith(ddir), sub[0].path if sub else '')
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(src, ignore_errors=True)


def main():
    print('=' * 66)
    print('  项目-井模型自检')
    print('=' * 66)
    test_variable_colors()
    test_scan()
    test_status_with_source()
    test_source_datasets()
    test_variable_attribution()
    test_filter_group_select()
    test_summary()
    test_robustness()
    test_registered_wells()
    test_multi_datasets()
    print('\n结果: %d 通过, %d 失败' % (len(PASS), len(FAIL)))
    if FAIL:
        print('失败项:')
        for f in FAIL:
            print('  -', f)
    return 0 if not FAIL else 1


if __name__ == '__main__':
    sys.exit(main())
