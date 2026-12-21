# -*- coding: utf-8 -*-
"""R103 冒烟：菜单五分同级 / 类别唯一源命令 / GR 门槛自适应 / 气显示归位。

做法：logInt.py 是"导入即跑主流程"的巨型脚本，不能直接 import 做离线测试，
故按 AST 抽取目标函数与常量，注入 numpy/pandas/logger 后执行，真实调用这些函数。
"""
import ast
import json
import sys
import types
from pathlib import Path

import numpy as np
import pandas as pd

SRC = Path(r'F:\360\src')
LOGINT = SRC / 'logInt.py'
BROWSER = SRC / 'logsys' / 'project_browser.py'
JOB = SRC / 'logsys' / 'project_job.py'

WANT = {
    '_NON_RESERVOIR_KEYWORDS', '_GR_RES_CUT', 'DEFAULT_CUTOFFS',
    '_CUTOFF_PARAM_DOCS', 'INTERPRETATION_RULES',
    '_gr_res_cutoff', 'calibrate_gr_res_cutoff', '_normalize_petro_params',
    '_reservoir_filter_reasons', '_is_dry_reservoir_point',
    'build_interpretation_rules', 'match_interpretation_rules',
    '_expand_gas_interval_table', 'reassign_mudlog_gas_to_sand',
    'load_petro_models', 'REGION_METHODS', 'detect_region',
    'load_region_method', 'calibrate_region_cutoffs',
    'promote_gas_by_evidence', 'assess_gr_discrimination',
    'load_temperature_profile',
    'extract_field_from_design', 'build_formation_intervals',
    'attach_formation_column', 'sanitize_header_value',
    'sanitize_well_info', 'sync_well_taxonomy_from_docs',
    '_HEADER_LABEL_VALUES',
    'export_las_with_casing', 'canonical_las_country',
    '_LAS_COUNTRY_ALIASES', '_LAS_COUNTRY_PATH_HINTS',
    'reconcile_class_by_sw', 'promote_gas_by_evidence',
    'apply_regional_fluid_type', 'get_active_regional',
    'set_active_regional', '_ACTIVE_REGIONAL',
    'load_special_intervals', 'apply_special_intervals',
    '_SPECIAL_LITH_ALLOWED', '_SPECIAL_INTERP_ALLOWED',
    '_soft_cap_vsh', '_soft_floor_vsh', 'stabilize_vsh_curve',
    'enforce_layer_fluid_order',
    'GRAVITY_ORDER', 'FLUID_FAMILY_MAP', '_GRAV_NAME', '_SEAL_LITHS',
}

fails, oks = [], []


def check(name, cond, detail=''):
    (oks if cond else fails).append(name)
    print(('  PASS ' if cond else '  FAIL ') + name + ((' | ' + detail) if detail else ''))


def load_target_functions():
    tree = ast.parse(LOGINT.read_text(encoding='utf-8'))
    ns = {'np': np, 'pd': pd, 'logger': types.SimpleNamespace(
        info=lambda *a, **k: None, warning=lambda *a, **k: None,
        debug=lambda *a, **k: None, error=lambda *a, **k: None),
        'json': json, 'os': __import__('os'), 'copy': __import__('copy'),
        're': __import__('re'), 'Path': Path}
    nodes = []
    for n in tree.body:
        if isinstance(n, ast.FunctionDef) and n.name in WANT:
            nodes.append(n)
        elif isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Name) and t.id in WANT:
                    nodes.append(n)
    mod = ast.Module(body=nodes, type_ignores=[])
    exec(compile(mod, str(LOGINT), 'exec'), ns)   # noqa: S102
    return ns


def load_constant_detector():
    """R139：从 DataLoader 抽 _detect_constant_segments/_is_sentinel 做真实调用。

    logInt.py 不能直接 import（导入即跑主流程），这里与 load_target_functions
    同法用 AST 抽类内静态方法，注入 numpy/pandas 后执行。
    """
    tree = ast.parse(LOGINT.read_text(encoding='utf-8'))
    cls = next(n for n in tree.body
               if isinstance(n, ast.ClassDef) and n.name == 'DataLoader')
    nodes = [n for n in cls.body
             if isinstance(n, ast.FunctionDef)
             and n.name in ('_detect_constant_segments', '_is_sentinel')]
    ns = {'np': np, 'pd': pd}
    exec(compile(ast.Module(body=nodes, type_ignores=[]),
                 str(LOGINT), 'exec'), ns)   # noqa: S102

    class DummyDataLoader:
        pass

    DummyDataLoader._SENTINEL_VALUES = [
        -999.25, -999.9, -999.99, -9999, -9999.0, -9999.9, -9999.99,
        -99999, -99999.0, -999, -999.0, -888.88, -888, -888.0,
        -777.77, -777, -777.0]
    DummyDataLoader._is_sentinel = staticmethod(ns['_is_sentinel'])
    DummyDataLoader._detect_constant_segments = staticmethod(
        ns['_detect_constant_segments'])
    ns['DataLoader'] = DummyDataLoader
    return DummyDataLoader._detect_constant_segments


def main():
    print('== 1. 菜单层级（交互绘图 与 文件 同级；设置收进文件）==')
    src = BROWSER.read_text(encoding='utf-8')
    menus = [ln.strip() for ln in src.splitlines() if 'mb.addMenu(' in ln]
    check('顶级菜单恰为 文件/数据/解释处理/交互绘图/项目 五个', len(menus) == 5,
          str(menus))
    check('不再有顶级“设置”菜单', not any('设置(&S)' in m for m in menus))
    check('文件菜单含“设置…”入口', '设置…' in src and 'def _menu_settings(' in src)
    check('设置入口承接解释前置/知识库/绘图/高级参数',
          all(k in src for k in ('解释前置', '知识库（logknow）', '绘图（logvis）', '高级参数')))
    check('交互绘图是独立顶级菜单', any('交互绘图(&V)' in m for m in menus))
    _block = src.split("mproc = mb.addMenu('解释处理(&I)')")[1].split('mvis = mb.addMenu')[0]
    check('解释处理菜单内不再挂交互绘图入口', '_show_func_logview))' not in _block)
    for fn in ('_menu_logview_file', '_menu_logview_list'):
        check('入口存在 %s' % fn, ('def %s(' % fn) in src)
    check('曲线节点角色常量已定义（启动不再 NameError）',
          'TREE_COLUMN_ROLE = Qt.UserRole + 200' in src)
    check('数据集节点角色常量已定义',
          'TREE_DATASET_ROLE = Qt.UserRole + 201' in src)

    print('== 2. 类别唯一源（测井/气测/录井图/测试）==')
    sys.path.insert(0, str(SRC / 'logsys'))
    pc = __import__('project_config')
    roles = list(getattr(pc, 'FILE_ROLES', []))
    check('FILE_ROLES 含四类唯一源', all(r in roles for r in ('las', 'gas', 'masterlog', 'test')),
          str(roles))
    check('file_role 认录井图 pdf', pc.file_role(r'Titas 31 (Deep)Masterlog 3570-4920m-2.pdf')
          in ('masterlog',), pc.file_role(r'Titas 31 (Deep)Masterlog 3570-4920m-2.pdf'))
    jb = __import__('project_job')
    cmd = jb.build_command('quicklook', r'F:\360\Bangladesh\titas-31',
                           well_name='TITAS-31', project_root=r'F:\360\src\output',
                           las_file=r'F:\a\well.las',
                           masterlog_file=r'F:\a\Masterlog.pdf', gas_file=r'F:\a\gas.csv')
    txt = ' '.join(cmd) if isinstance(cmd, (list, tuple)) else str(cmd)
    check('quicklook 命令带 --masterlog', '--masterlog' in txt)
    check('quicklook 命令带 --gas', '--gas' in txt)

    print('== 3. GR 门槛自适应（放射性砂岩）==')
    ns = load_target_functions()
    df = pd.DataFrame({
        'GR': np.r_[np.random.normal(260, 8, 300), np.random.normal(278, 6, 300), np.random.normal(60, 5, 200)],
        'IS_CASING': np.r_[np.zeros(600), np.ones(200)],
        'RT': np.random.uniform(3, 30, 800),
    })
    cut = ns['calibrate_gr_res_cutoff'](df, {'gr_max': None})
    check('门槛不低于 120 且随高伽马抬升', cut >= 120 and ns['_gr_res_cutoff']() == cut, 'cut=%.1f' % cut)
    row = pd.Series({'PHI': 0.065, 'VSH': 0.32, 'GR': 261.0, 'LITHOLOGY': 'sandstone', 'RT': 10.0})
    reasons, *_ = ns['_reservoir_filter_reasons'](row, 0.05)
    check('高伽马砂岩不再被 GR 门槛否决', not any(r.startswith('GR=') for r in reasons), str(reasons))
    ns['calibrate_gr_res_cutoff'](df, {'gr_max': 120})
    reasons2, *_ = ns['_reservoir_filter_reasons'](row, 0.05)
    check('井级 gr_max 显式配置可覆盖（120 时判 GR 超标）',
          any(r.startswith('GR=') for r in reasons2), str(reasons2))
    cut2 = ns['calibrate_gr_res_cutoff'](pd.DataFrame({'GR': np.random.normal(55, 10, 400)}),
                                         {'gr_max': None})
    check('常规低伽马井仍是 120', abs(cut2 - 120.0) < 1e-6, 'cut=%.1f' % cut2)

    print('== 4. 解释规则随井级截止值缩放 ==')
    cutoffs = {'por_hc': 0.05, 'por_dry_max': 0.08, 'sw_hc': 0.55, 'sw_deny': 0.70,
               'rt_gas': 8.0, 'rt_oil': 6.0, 'rt_water': None, 'gr_max': 270.0}
    rules = ns['build_interpretation_rules'](cutoffs)
    gas = [r for r in rules if r['key'] == 'GAS'][0]
    check('GAS core RT 门槛已按 rt_gas=8 缩放',
          [c[2] for c in gas['core']] == [8.0, 8.8], str(gas['core']))
    res = ns['match_interpretation_rules'](0.45, 0.06, 10.0, rules)
    check('Sw 0.45 / φ0.06 / RT10 判气（本井口径）', res and res[0] == 'GAS', str(res))
    res2 = ns['match_interpretation_rules'](0.90, 0.06, 4.0, rules)
    check('Sw 0.90 判水', res2 and res2[0] == 'WATER', str(res2))

    print('== 5. 气测层段展开 + 气显示归位 ==')
    gas_csv = Path(r'F:\360\Bangladesh\titas-31\Titas_masterlog_gas.csv')
    if gas_csv.exists():
        gdf = ns['_expand_gas_interval_table'](str(gas_csv), '.csv')
        check('层段式气测表被展开为 0.5m 网格标志', gdf is not None and len(gdf) > 1000,
              'rows=%s' % (len(gdf) if gdf is not None else None))
        cols = set(gdf.columns) if gdf is not None else set()
        check('四类标志列齐全',
              {'GAS_SHOW', 'OIL_SHOW', 'FLUOR', 'GAS_ANOMALY'} <= cols, str(sorted(cols)))
    d = pd.DataFrame({'MD': np.arange(3600, 3620, 0.5)})
    d['LITHOLOGY'] = 'shale'
    d.loc[(d['MD'] >= 3607) & (d['MD'] <= 3609.5), 'LITHOLOGY'] = 'sandstone'
    d['GAS_ANOMALY'] = 0
    d.loc[(d['MD'] >= 3600) & (d['MD'] <= 3602.5), 'GAS_ANOMALY'] = 1   # 落在泥岩里（差 7m）
    d, sh = ns['reassign_mudlog_gas_to_sand'](d, tol_m=8.0, min_sand=0.5)
    moved = d.loc[(d['MD'] >= 3607) & (d['MD'] <= 3609.5), 'GAS_ANOMALY'].sum()
    check('泥岩里的气显示被就近归位到砂体', moved >= 5 and len(sh) >= 1,
          'moved=%s summary=%s' % (moved, sh))
    print('\n== 6. R104：Titas 岩石物理研究参数接入 ==')
    src_int = LOGINT.read_text(encoding='utf-8')
    src_logvis = (Path(LOGINT).parent / 'logvis.py').read_text(encoding='utf-8')
    info_p = Path(r'F:\360\Bangladesh\titas-31\TITAS-31info.json')
    cfg = json.loads(info_p.read_text(encoding='utf-8'))
    check('TITAS-31 区域知识流体类型=气（防整井回退成油）',
          str((cfg.get('区域知识') or {}).get('流体类型') or '').strip() == '气',
          str((cfg.get('区域知识') or {}).get('流体类型')))
    _ar = cfg.get('archie', {})
    check('饱和度模型=修正Simandoux', str(_ar.get('model', '')).lower().startswith('simandoux'))
    check('a/m 取岩心拟合值 1.033 / 2.042',
          abs(float(_ar.get('a', 0)) - 1.033) < 1e-6 and abs(float(_ar.get('m', 0)) - 2.042) < 1e-6,
          'a=%s m=%s' % (_ar.get('a'), _ar.get('m')))
    _segs = _ar.get('Rw分段') or []
    check('Rw 按砂组分 4 段（C5 0.165 / C7 0.11 / Barail 0.10/0.095）', len(_segs) == 4,
          str([(s.get('zone'), s.get('Rw')) for s in _segs]))
    check('C5 段 Rw≈0.165、C7 段 Rw≈0.110',
          any(abs(float(s['Rw']) - 0.165) < 1e-6 for s in _segs)
          and any(abs(float(s['Rw']) - 0.110) < 1e-6 for s in _segs))
    _petro = ns['load_petro_models'](r'F:\360\Bangladesh\titas-31', 'TITAS-31')
    check('孔隙度模型=密度-中子(dn)、GCUR=3.7',
          _petro.get('porosity_method') == 'dn' and abs(_petro.get('vsh_gcur', 0) - 3.7) < 1e-6,
          str(_petro))
    check('代码支持 RW_USED 列与分段日志', 'RW_USED' in src_int and 'Rw 分段' in src_int)
    check('代码支持 GCUR 可配（不再写死 4.0）', '_gcur' in src_int and 'vsh_gcur' in src_int)
    _km = Path(r'F:\360\Bangladesh\titas-31\TITAS-31_petrophysics_knowledge.md')
    check('岩石物理知识已落库（含 Rw 分砂组表）',
          _km.exists() and '0.193' in _km.read_text(encoding='utf-8'),
          str(_km.name))

    # ---- R105: 地区方法库 / 泥质校正 / 相对门槛 / 多证据判气 / logknow 挖掘 ----
    check('地区方法库含 bangladesh（GCUR 3.7 / φsh / rt 倍数 / 多证据）',
          'bangladesh' in ns.get('REGION_METHODS', {})
          and ns['REGION_METHODS']['bangladesh'].get('vsh_gcur') == 3.7
          and ns['REGION_METHODS']['bangladesh'].get('gas_evidence_min') == 2,
          str(list(ns.get('REGION_METHODS', {}))))
    check('孔隙度含泥质校正公式（phi_shale / rho_shale）',
          'porosity_shale_correction' in src_int and 'phi_shale' in src_int
          and '_d_n' in src_int and '_d_d' in src_int)
    check('相对门槛：Rw 倍数 rt_gas=3×Rsh', 'Rsh_measured' in src_int
          and 'rt_gas_ratio_rsh' in src_int)
    check('多证据判气 promote_gas_by_evidence 已接入',
          'promote_gas_by_evidence' in src_int
          and 'def promote_gas_by_evidence' in src_int)
    _kreg = ns['detect_region'](r'F:\360\Bangladesh\titas-31', {}, 'TITAS-31')
    check('地区识别 TITAS-31 → bangladesh', _kreg == 'bangladesh', _kreg)
    try:
        from logknow.logknow import mine_petrophysics_docs
        _mk = mine_petrophysics_docs(r'F:\360\Bangladesh\titas-31', 'TITAS-31')
        check('logknow 文档挖掘出 Rw 候选（含 0.11/0.17/0.18）',
              {0.11, 0.17, 0.18}.issubset(set(_mk.get('Rw候选') or [])),
              str(_mk.get('Rw候选')))
        check('logknow 文档挖掘出砂组顶界（3 个）',
              len(_mk.get('砂组顶界') or {}) >= 3, str(_mk.get('砂组顶界')))
    except Exception as _mk_e:
        check('logknow 文档挖掘可用', False, str(_mk_e))
    check('总结方法文档已生成（孟加拉）',
          Path(r'C:\Users\Administrator\Doubao\chats\2026-11-25\new-chat'
               r'\孟加拉_测井解释总结方法.md').exists())
    _tp = ns['load_temperature_profile'](r'F:\360\Bangladesh\titas-31', 'TITAS-31')
    check('地温表已进配置（GTO Table 8，>=14 点，3600m≈240°F）',
          len(_tp) >= 14 and any(abs(p[0] - 3617.5) < 1 and abs(p[1] - 240) < 1
                                 for p in _tp), str(_tp[:2]))
    check('Rw 温度校正（Arps）已实现并写 TEMP_C',
          'Arps' in src_int and 'TEMP_C' in src_int and '_rw_tcorr' in src_int)
    check('两处饱和度入口都做 Rw 温度校正', '温度校正(入口2' in src_int)
    check('Sw 终裁消除结论矛盾', 'def reconcile_class_by_sw' in src_int
          and 'reconcile_class_by_sw(' in src_int)
    check('地区泥质口径分流（印尼/乍得 GR，孟加拉 GR+RT+DN）',
          'VSH_CURVE_WEIGHTS' in src_int and 'def combine_vsh_by_region' in src_int
          and "'indonesia'" in src_int and "'chad'" in src_int
          and "'gr_rt_dn'" in src_int)
    check('孟加拉饱和度用西门度', "'sw_model': 'simandoux'" in src_int)
    check('无效曲线剔除（解释侧）', 'def drop_invalid_curves' in src_int
          and 'drop_invalid_curves(self.data_processor.data)' in src_int)
    check('质检阶段就剔除无效曲线并进质检报告',
          "qc_report['invalid_curves']" in src_int
          and 'drop_invalid_curves(self.data)' in src_int)
    check('无效曲线剔除（绘图侧 logvis）', 'def _curve_is_dead' in src_logvis
          and '_curve_is_dead(data, curve)' in src_logvis)
    check('泥质同时用 KTH 与伽马（不只 KTH）',
          "'kth': 0.20" in src_int and "_kc in ('KTH', 'KTH_RAW', 'GR_KTH')" in src_int)
    check('地区知识分文件归纳', 'def record_region_knowledge' in src_int
          and 'region_knowledge' in src_int)
    check('电阻率仲裁仅限孟加拉', "lith_arbitration" in src_int and '_rt_arb_on' in src_int)
    check('录井图首页按版式解析（图头/井身结构）',
          'def parse_masterlog_page1' in src_int and "'words'" in src_int
          and 'def _frac_to_num' in src_int)
    check('完钻日期/完钻井深/承包商从开次句取',
          'hole\\s*section\\s*TD' in src_int and 'CCDC' in src_int
          and 'last_section_td' in src_int)
    check('资料抽取规则库与知识落盘', 'DOC_EXTRACT_RULES' in src_int
          and 'def learn_well_knowledge_from_docs' in src_int
          and '_doc_knowledge.json' in src_int)
    check('层表孔隙度单位统一（PHI 优先、POR 百分数归一）',
          "_phi = _med('PHI')" in src_int and '_phi = _phi / 100.0' in src_int)
    _lay = Path(r'F:\360\src\logsys\layers.py').read_text(encoding='utf-8')
    check('logsys/layers.py 同步单位归一', 'median()) > 1.5' in _lay)
    check('quicklook 知识清单功能已接入流程',
          'def write_quicklook_knowledge_checklist' in src_int
          and 'write_quicklook_knowledge_checklist(well_dir' in src_int)
    check('地区方法含深度归位容差（8 m）',
          ns['REGION_METHODS']['bangladesh'].get('depth_shift_tol_m') == 8.0)
    check('井级模型走模块级覆盖（子对象也能拿到 dn/地温表）',
          '_PETRO_OVERRIDE' in src_int and '子对象覆盖已刷新' in src_int)
    check('泥质导电占满置 Sw=1（修 run16 Sw=0 反向 bug）',
          "data.loc[_num <= 0, 'Sw'] = 1.0" in src_int)
    check('泥岩不算 Sw（归 0，仅储层计算）',
          '泥岩/非储层 Sw 归 0' in src_int and "_sh_mask" in src_int)
    check('图头字段取自录井图/设计（结构化）',
          '图头字段来自录井图/地质设计' in src_int
          and "_mlf.get('company')" in src_int)
    check('文档派生解释参数写回 info.json',
          'def apply_doc_derived_params' in src_int
          and '文档派生解释参数生效' in src_int)
    check('quicklook 录井图路径随结构化结果返回',
          "'masterlog_file': ''" in src_int
          and "_ml_file = _pre_docs.get('masterlog_file')" in src_int)
    check('quicklook well_name 在文档派生参数前绑定',
          src_int.index('well_name = well_dir.name') <
          src_int.rindex('apply_doc_derived_params(well_dir, well_name)'))

    print('== R109. 地层分段 / 气田名 / 盆地 ==')
    check('地区知识含盆地（孟加拉=Bengal/Surma）',
          'Basin' in str(ns['REGION_METHODS']['bangladesh'].get('basin', '')),
          str(ns['REGION_METHODS']['bangladesh'].get('basin')))
    check('气田名从设计 location 段取（situated at ... Field）',
          'situated' in src_int and 'def extract_field_from_design' in src_int)
    for _p in list(Path(r'F:\360\Bangladesh\titas-31').glob('*_doc_knowledge.json')) \
            + list(Path(r'F:\360\Bangladesh\titas-31').glob('*info.json')):
        _cfg = json.loads(_p.read_text(encoding='utf-8'))
        _tops = (((_cfg.get('design') or {}).get('formation_tops'))
                 or ((_cfg.get('地质设计') or {}).get('formation_tops')) or [])
        if _tops:
            break
    _iv = ns['build_formation_intervals'](_tops, 45.0, 4920.0) if _tops else []
    check('地层顶推出连续分段（含井口未细分段）',
          len(_iv) == 4 and _iv[0][0] == 45.0 and _iv[-1][1] == 4920.0,
          str([(n, round(a), round(b)) for a, b, n in _iv]))
    check('地层分段可写成 FORMATION 列',
          'def attach_formation_column' in src_int
          and "data['FORMATION']" in src_int)
    _df = pd.DataFrame({'MD': [100.0, 4000.0, 4900.0]})
    _d2 = ns['attach_formation_column'](
        _df, None, {'design': {'formation_tops': _tops}})
    check('FORMATION 按深度归段正确',
          list(_d2['FORMATION']) == ['上部地层（未细分）', 'Lower Bhuban', 'Barail-2'],
          str(list(_d2.get('FORMATION', []))))
    _vis = (SRC / 'logvis.py').read_text(encoding='utf-8')
    check('quicklook 地层道（FORM）单独一道并可绘制',
          "'FORM':       '地层道'" in _vis and 'IDX_FORM' in _vis
          and "_q_layout.insert(0, ('FORM'" in _vis)
    check('地层道按段画线画名（薄段只留界线）',
          'facecolor=' in _vis and 'rotation=90' in _vis and 'if _h > 12' in _vis)
    check('缺失项不再误报 field/basin（有回填路径）',
          'extract_field_from_design' in src_int
          and "if not _hdr.get('basin')" in src_int)
    check('图头标签串脏值一律判空（不写"Well Type"这类标签）',
          ns['sanitize_header_value']('Well Co-ordinates') == ''
          and ns['sanitize_header_value']('Well Type') == ''
          and ns['sanitize_header_value']('BGFCL') == 'BGFCL'
          and ns['sanitize_header_value']('0') == '')
    check('图头应用环节跳过脏值',
          '_sv2 = sanitize_header_value(_sv)' in src_int)
    check('知识库框架按资料重写（盆地名做路径安全，旧框架作废）',
          'def sync_well_taxonomy_from_docs' in src_int
          and '_dir_safe' in src_int
          and 'taxonomy.json.superseded-r109' in src_int)
    check('地层分段一次映射（不再切碎重复写段名）',
          'np.searchsorted(_edges' in src_int)
    check('完钻日期与录井图末段最晚日期交叉校验',
          'def latest_date_in_text' in src_int
          and "out['fields']['end_date_doc_max']" in src_int
          and 'end_date_source' in src_int)
    check('完钻日期排除作业事件（卡钻 Pipe stuck 不算）',
          "_EVENT = re.compile" in src_int and 'pipe\\s*stuck' in src_int
          and 'excluded_event' in src_int
          and "end_date_events_excluded" in src_int)
    _vis = (SRC / 'logvis.py').read_text(encoding='utf-8')
    check('绘图滚轮=上下滚动（Ctrl 才缩放）',
          'def wheelEvent' in _vis and 'self.pan(-dy / 120.0' in _vis)
    check('绘图右侧深度滚动条与滚轮同源',
          'self.vscroll = QScrollBar' in _vis and 'def _on_scrollbar' in _vis)
    check('画布下方常驻读值条',
          'self.readout = QLabel' in _vis and 'self.readout.setText' in _vis)
    check('标注形状：矩形 / 直线 / 多边形 + 清除',
          'def add_shape' in _vis and 'def _draw_shapes' in _vis
          and "self.btn_shape_poly" in _vis)
    check('Delete 键删除曲线/道',
          'QKeySequence.Delete' in _vis and 'def _delete_selected_in_track_tree' in _vis)
    check('曲线道头带左右刻度/单位/对数',
          '左刻度' in _vis and 'def _fmt_short' in _vis
          and 'ax.get_xscale() == ' in _vis)
    check('曲线属性可手改（名/色/线型/刻度/量程）',
          'class _CurveEditDialog' in _vis and 'def apply_to(self, spec: CurveSpec)' in _vis)
    check('道属性可手改（道名/道宽/网格）',
          'class _TrackEditDialog' in _vis and 'track.name = self.ed_name' in _vis)
    check('保存模板携带刻度等曲线属性',
          "'tracks': [t.to_dict() for t in self.tracks]" in _vis)
    check('导出多种图像格式（含 SVG/EPS/TIFF）',
          'def _export_image' in _vis and "*.svg *.jpg" in _vis and "*.eps" in _vis)
    check('道头每条曲线各自一条刻度线+刻度名+左右刻度（曲线同色）',
          'def _header_curve_rows' in _vis
          and 'for i, (label, color, left, right, mid, ls) in enumerate(rows)' in _vis
          and '[pos.x0, pos.x1], [y_line, y_line], color=color' in _vis
          and 'ha=\'center\', va=\'bottom\', fontsize=fs + 0.2,' in _vis
          and 'y_line + 0.0062' in _vis
          and "ha='left', va='center', fontsize=fs" in _vis)
    check('R118 刻度线跨道横向对齐：单曲线在最下，等间距向上，单位在刻度线下',
          'HEADER_ROW_STEP' in _vis and 'HEADER_BASE_GAP' in _vis
          and 'row_base = yb + HEADER_BASE_GAP' in _vis
          and 'y_line = row_base + i * HEADER_ROW_STEP' in _vis
          and "y_line - 0.0062" in _vis)
    check('R118 刻度线线型跟随曲线线型',
          "ls = getattr(c, 'linestyle', '') or 'solid'" in _vis
          and 'line_ls = ls if' in _vis and 'linestyle=line_ls' in _vis)
    check('R119 阵列/气测组分同道自动异色（自动+拖入）',
          'AUTO_CURVE_PALETTE' in _vis and 'def assign_distinct_curve_colors' in _vis
          and 'def _next_distinct_curve_color' in _vis
          and 'assign_distinct_curve_colors(curves)' in _vis
          and 'spec.color = _next_distinct_curve_color' in _vis
          and 'assign_distinct_curve_colors(getattr(_t' in _vis)
    check('R120 深度道 1:N 比例尺 + 可改刻度间距',
          'depth_scale_den' in _vis and 'depth_step' in _vis
          and 'ed_depth_scale' in _vis and 'ed_depth_step' in _vis
          and "f'1:{den:g}'" in _vis
          and 'custom = float(getattr(t, \'depth_step\'' in _vis
          and '道属性…（含深度比例尺）' in _vis)
    _br = BROWSER.read_text(encoding='utf-8')
    _job = JOB.read_text(encoding='utf-8')
    check('R121 无 df 的井空曲线道不再取 None.columns',
          "df = getattr(self.well_data, 'df', None)" in _vis
          and 'if df is None:' in _vis and 'if not cols:' in _vis
          and 'df = well_data.df if well_data.df is not None else pd.DataFrame()' in _vis
          and _vis.count('if col is None or df is None') >= 2)
    check('R121 退出清理：关图窗/释放画布/终止作业子进程/退出事件循环',
          'def release_resources' in _vis and 'def closeEvent(self, event)' in _vis
          and 'def _shutdown_all' in _br and 'def _on_window_close' in _br
          and 'def _prune_logview_windows' in _br
          and '_app.quit' in _br and 'def shutdown(self, timeout' in _job
          and "'/T', '/F'" in _job and 'runner.shutdown' in _br)
    check('R122 图头块：表1-3/LAS 信息区 + 图例图片 + 与道解耦',
          'class HeaderBlockSpec' in _vis and 'def default_header_block' in _vis
          and 'def _draw_header_block' in _vis and 'def _build_header_design' in _vis
          and 'def _apply_header_design' in _vis and 'legend_image' in _vis)
    check('R122 图头随布局保存/载入，静态首图也带 header',
          "'header':" in _vis and "payload['header']" in _vis
          and 'HeaderBlockSpec.from_dict(hdr)' in _vis)
    check('R122 道单击选中 + 拖放按最近道命中 + 类型不匹配提示',
          'currentItemChanged.connect(self._on_track_current)' in _vis
          and 'def _on_track_current' in _vis
          and 'best_dx > max((pos.x1 - pos.x0) * 0.72' in _vis
          and '不接收普通曲线' in _vis and 'set_selected_track' in _vis)
    check('R123 同道多曲线按各自刻度归一化绘制（不再共用并集轴）',
          'def _curve_x_to_unit' in _vis
          and 'xnorm = self._curve_x_to_unit(vals, c.scale, lo, hi)' in _vis
          and 'ax.set_xlim(0, 1)' in _vis
          and 'np.log10(hi) - np.log10(lo)' in _vis)
    check('R118 快速图/综合图首次出图落 logvis 可编辑布局（不覆盖已改布局）',
          'def save_static_logvis_layout' in _vis
          and 'results[\'logvis_layout\']' in _vis
          and 'HEADER_MAX_FRAC' in _vis)
    check('R144 每次出图均落可编辑 logvis 布局（已有基础布局则时间戳另存）',
          'logvis_{_dt.now().strftime("%Y%m%d_%H%M%S")}.json' in _vis
          and "payload['grid'] = GridSpec().to_dict()" in _vis
          and '本次出图另存' in _vis)
    check('R144 解释成果 LAS 写入全部数值计算参数',
          '_numeric_cols' in src_int
          and 'LAS 计算参数导出' in src_int
          and 'for c in raw_keys + interp_keys + _numeric_cols' in src_int)
    _dlis_src = (SRC / 'logint' / 'dlis_tool.py').read_text(encoding='utf-8')
    _dops_src = (SRC / 'logsys' / 'data_ops.py').read_text(encoding='utf-8')
    check('R144 解释成果 DLIS 支持二维通道与唯一 mnemonic',
          'export_dlis_with_interpretation' in src_int
          and 'def _uniq_name' in _dlis_src
          and 'arr = np.full((len(raw), _m)' in _dlis_src)
    check('R144 数据导出可读 LAS/DLIS 并转其它格式',
          'def _read_source' in _dops_src
          and "ext == '.dlis'" in _dops_src
          and "ext == 'dlis'" in _dops_src)
    check('R117 道右键菜单：之前/之后插入道 + 删除道',
          'def contextMenuEvent' in _vis and 'def _on_track_menu' in _vis
          and '在此道之前插入道' in _vis and '在此道之后插入道' in _vis
          and '二维数据道（NMR/阵列）' in _vis and 'def _insert_track_at' in _vis
          and 'def _delete_track_by_id' in _vis and 'def insert_track' in _vis)
    check('R134 道头上下分隔线与外框同色同宽',
          'for yy in (top, top - hf)' in _vis
          and 'TRACK_FRAME_LW' in _vis
          and 'def _draw_track_frames' in _vis)
    check('点道头即可编辑该道曲线/道属性',
          'self.on_header_click' in _vis and 'def _on_header_click' in _vis)
    check('R133 首次装载整井全显（不再只给 3/4 井段）',
          'span0 = min(full * 0.75 if full > MIN_SPAN * 4 else full' not in _vis
          and 'self.top, self.bottom = self.full_top, self.full_bottom' in _vis)
    check('R133 同井重装数据保留已调深度窗口（不跳回）',
          'keep_view' in _vis
          and 'self.top, self.bottom = _prev[2], _prev[3]' in _vis)
    check('整井全显时滚轮自动收窗再滚（滑块不占满）',
          'if full > MIN_SPAN and span >= full - 1e-6' in _vis)
    check('横向整幅时左右拖自动拉宽，不必先点按钮',
          'if self.hzoom <= 1.0 and abs(dx) > 8' in _vis)
    check('深度滚动条常显（18px，带滑块/箭头样式）',
          'setMinimumWidth(18)' in _vis and 'QScrollBar::handle:vertical' in _vis)
    check('道头重绘前先清理，滚动不叠加',
          'def _clear_header_artists' in _vis and 'self._clear_header_artists()' in _vis)
    check('深度(m)进道头（曲线区不再画 0.985 处的旧标题）',
          'ax.text(0.5, 0.985' not in _vis
          and "== 'depth' and title and '(' not in title" in _vis)
    check('横向缩放按钮（拉宽/缩窄/整幅）+ 横向滚动条',
          'self.hscroll = QScrollBar(Qt.Horizontal)' in _vis and 'def _hzoom_step' in _vis
          and 'def _hzoom_fit' in _vis)
    check('纵向缩放按钮（深度放大/缩小）随时可缩',
          '深度放大' in _vis and '深度缩小' in _vis and 'def _vzoom_step' in _vis)
    check('Ctrl/Shift 滚轮同时读按键状态（滚轮缩放不会被吞）',
          'QApplication.keyboardModifiers()' in _vis)
    check('左右侧栏可拖动缩放（画布最小宽度已放开）',
          'TrackCanvas(mid, width=320, height=360)' in _vis
          and 'splitter.setSizes([260, 1000, 300])' in _vis
          and 'splitter.setHandleWidth(8)' in _vis)
    check('左右拖动 + Shift 横向滚 + Ctrl+Shift 横向缩放',
          'self.hshift = min(max(h0 - dx' in _vis and 'if shift:' in _vis
          and 'ctrl and shift' in _vis)
    check('横向平移只挪 axes 不重算曲线（拖动跟手）',
          'def _reposition_axes' in _vis and 'self._reposition_axes()' in _vis)
    check('点道头可编辑深度道/任意道（按 track_id 开对话框）',
          'def _edit_track_dialog' in _vis and 'self._edit_track_dialog(track_id)' in _vis)

    print('== R139. 常值段检测向量化（QC 性能根因）==')
    det = load_constant_detector()
    idx = pd.RangeIndex(13)
    dep = pd.Series(np.arange(13, dtype=float), index=idx)
    flat = pd.Series([5.0] * 13, index=idx)
    m = det(flat, dep)
    check('13 点同一值、深度跨度 12m → 整段判常值',
          bool(m.all()))

    gap = pd.Series([5.0] * 6 + [np.nan] + [5.0] * 6, index=idx)
    m = det(gap, dep)
    check('NaN 作为游程边界：两侧 5m 常值各自标记，NaN 本身不标记',
          bool(m.iloc[:6].all()) and not bool(m.iloc[6])
          and bool(m.iloc[7:].all()))

    sent = pd.Series([1, 1, -999.25, -999.25, 1, 1, 2, 2, 2, 2],
                     index=pd.RangeIndex(10))
    m = det(sent, pd.Series(np.arange(10, dtype=float),
                            index=pd.RangeIndex(10)))
    check('哨兵值分段，不把哨兵两侧短段误并成 5m 常值', not bool(m.any()))

    varying = pd.Series(np.arange(13, dtype=float), index=idx)
    check('逐点变化曲线不误判常值', not bool(det(varying, dep).any()))

    src_block = LOGINT.read_text(encoding='utf-8').split(
        'def _detect_constant_segments')[1].split('def _detect_porosity')[0]
    check('常值段检测已去掉逐游程 pandas groupby 循环',
          'for gid, group in' not in src_block
          and 'np.bincount' in src_block)

    src_vis = (Path(LOGINT).parent / 'logvis.py').read_text(encoding='utf-8')
    check('matplotlib GridSpec 与 R135 网格设置 GridSpec 不再同名冲突',
          'from matplotlib.gridspec import GridSpec as MplGridSpec' in src_vis
          and 'MplGridSpec(1, _n_tracks' in src_vis
          and 'class GridSpec:' in src_vis)

    print('== R140. 成果 LAS 头段按本井井信息写出（不再写死 Jabung）==')
    exp = ns['export_las_with_casing']

    def _las_val(text, mnem):
        for line in text.splitlines():
            if line.strip().startswith(mnem + '.'):
                return line.split(':', 1)[0].split(mnem + '.', 1)[1].strip()
        return '<MISSING>'

    _df = pd.DataFrame({'MD': [100.0, 101.0], 'GR': [10.0, 20.0]})
    _pb = SRC / '_r140_brasil.las'
    exp(_df, _pb, well_name='1-SPS-108',
        well_info={'company': 'Petrobras', 'well_name': '1-SPS-108',
                   'field_name': 'Aram', 'country': 'Br',
                   'state_or_province': '', 'log_date': '30-Dec-2021'},
        source_dir=r'F:\360\Brasil\Curacao-1')
    _tb = _pb.read_text(encoding='utf-8')
    check('1-SPS-108 成果 LAS：COMP=Petrobras / FLD=Aram / LOC=Brazil / PROV 留空 / DATE 有值',
          _las_val(_tb, 'COMP') == 'Petrobras'
          and _las_val(_tb, 'FLD') == 'Aram'
          and _las_val(_tb, 'LOC') == 'Brazil'
          and _las_val(_tb, 'PROV') == ''
          and _las_val(_tb, 'DATE') == '30-Dec-2021')
    check('成果 LAS 头段不再出现 Jabung/Indonesia/Jabung Tengah 演示值',
          'Jabung' not in _tb and 'Indonesia' not in _tb)

    _pt = SRC / '_r140_titas.las'
    exp(_df, _pt, well_name='TITAS-31',
        well_info={'well_name': 'TITAS-31', 'field_name': 'Titas Gas Field',
                   'country': 'Bangladesh'},
        source_dir=r'F:\360\Bangladesh\titas-31')
    _tt = _pt.read_text(encoding='utf-8')
    check('TITAS-31 成果 LAS：FLD=Titas Gas Field / LOC=Bangladesh / PROV 留空',
          _las_val(_tt, 'FLD') == 'Titas Gas Field'
          and _las_val(_tt, 'LOC') == 'Bangladesh'
          and _las_val(_tt, 'PROV') == '')

    _pp = SRC / '_r140_pathonly.las'
    exp(_df, _pp, well_name='X-1',
        well_info={'field_name': 'X Field'}, source_dir=r'F:\360\Brasil\X-1')
    check('井信息无国家时按源井目录推断国家（Brasil→Brazil）',
          _las_val(_pp.read_text(encoding='utf-8'), 'LOC') == 'Brazil')

    _src_export = LOGINT.read_text(encoding='utf-8').split(
        'def export_las_with_casing')[1].split('def _merge_casing_segs')[0]
    check('成果 LAS 导出源码不再写死 FLD/LOC/PROV 演示值',
          "('FLD', 'Jabung'" not in _src_export
          and "('LOC', 'Indonesia'" not in _src_export
          and "('PROV', 'Jabung Tengah'" not in _src_export)

    for _f in (_pb, _pt, _pp):
        try:
            _f.unlink(missing_ok=True)
        except Exception:
            pass

    print('== R141. 气层判据去重 + 低 Sw 不造气 + 区域流体定案 ==')
    ns.setdefault('_ACTIVE_REGIONAL', {})
    _set_reg = ns['set_active_regional']
    _get_reg = ns['get_active_regional']
    _set_reg({})

    _sw_df = pd.DataFrame({
        'MD': [100.0, 101.0, 102.0],
        'PHI': [0.10, 0.10, 0.10],
        'VSH': [0.20, 0.20, 0.20],
        'LITHOLOGY': ['limestone'] * 3,
        'Sw': [0.30, 0.30, 0.90],
        'RT': [100.0, 100.0, 10.0],
        'INTERPRETATION': ['OIL', 'WATER', 'GAS'],
    })
    _sw_out, _sw_n = ns['reconcile_class_by_sw'](_sw_df)
    check('低 Sw 只把 WATER 翻为 OIL，不再把 OIL 升成 GAS',
          _sw_out.loc[0, 'INTERPRETATION'] == 'OIL'
          and _sw_out.loc[1, 'INTERPRETATION'] == 'OIL'
          and _sw_out.loc[2, 'INTERPRETATION'] == 'WATER'
          and _sw_n['up'] == 1 and _sw_n['down'] == 1)

    _gas_df = pd.DataFrame({
        'MD': [100.0, 200.0, 300.0],
        'RT': [10.0, 10.0, 10.0],
        'CGI': [0.70, 0.70, 0.70],
        'NDI': [0.10, 0.10, 0.10],
        'RTI': [-0.20, -0.20, -0.20],
        'GAS_SHOW': [0, 0, 1],
        'INTERPRETATION': ['OIL'] * 3,
    })
    _gas_out, _gas_n = ns['promote_gas_by_evidence'](
        _gas_df, {'rt_gas': 50.0}, {'gas_evidence_min': 2})
    check('CGI(NDI 饱和)单独一项不再把 OIL 升 GAS（不再 CGI+NDI 重复计数）',
          _gas_out.loc[0, 'INTERPRETATION'] == 'OIL'
          and _gas_out.loc[1, 'INTERPRETATION'] == 'OIL')
    check('CGI + 直接气测/荧光两项证据才升 GAS',
          _gas_out.loc[2, 'INTERPRETATION'] == 'GAS' and _gas_n == 1)

    _reg_df = pd.DataFrame({
        'MD': [100.0, 101.0, 102.0],
        'INTERPRETATION': ['GAS', 'OIL', 'DRY'],
        'ITP': ['GAS', 'OIL', 'DRY'],
    })
    _set_reg({'流体类型': '油'})
    _n_oil = ns['apply_regional_fluid_type'](_reg_df)
    check('区域知识[流体类型=油] 把全井 GAS 定案为 OIL，DRY 不动',
          _n_oil == 1
          and _reg_df.loc[0, 'INTERPRETATION'] == 'OIL'
          and _reg_df.loc[2, 'INTERPRETATION'] == 'DRY'
          and _reg_df.loc[0, 'ITP'] == 'OIL')
    _set_reg({'流体类型': '气'})
    _reg_df2 = pd.DataFrame({'MD': [100.0], 'INTERPRETATION': ['OIL'],
                             'ITP': ['OIL']})
    _n_gas = ns['apply_regional_fluid_type'](_reg_df2)
    check('区域知识[流体类型=气] 把 OIL 定案为 GAS',
          _n_gas == 1 and _reg_df2.loc[0, 'INTERPRETATION'] == 'GAS')
    _set_reg({})

    _src_gas = LOGINT.read_text(encoding='utf-8')
    check('R141 源码：REG 复核要求气层 RT 下限、区域流体定案已接入',
          '_rt_gas' in _src_gas.split('def rejudge_gas_by_reg_whole')[1].split('def layered_interpretation_by_cutoff')[0]
          and 'apply_regional_fluid_type(_pd_rf)' in _src_gas
          and "'流体类型'" in _src_gas)

    print('== R142. 6464m 特殊层段保留（砂岩/干层）==')
    _si = ns['load_special_intervals'](
        r'output\1-SPS-108', '1-SPS-108', r'F:\360\Brasil\Curacao-1')
    check('6464m + R149 三段特殊层段配置可读：4 段',
          len(_si) == 4
          and abs(_si[0]['top'] - 6463.9) < 1e-6
          and abs(_si[0]['base'] - 6465.4) < 1e-6
          and _si[0]['lithology'] == 'sandstone'
          and _si[0]['interpretation'] == 'DRY'
          and abs(_si[1]['top'] - 6475.0) < 1e-6
          and abs(_si[1]['base'] - 6978.0) < 1e-6
          and _si[1]['lithology'] == 'volcanic'
          and _si[1]['interpretation'] == 'NonReservoir'
          and abs(_si[2]['top'] - 6978.0) < 1e-6
          and abs(_si[2]['base'] - 7040.0) < 1e-6
          and _si[2]['lithology'] == 'dolomite'
          and _si[2]['interpretation'] == ''
          and abs(_si[3]['top'] - 7040.0) < 1e-6
          and _si[3]['lithology'] == 'volcanic')

    _sp_df = pd.DataFrame({
        'MD': [6463.0, 6464.0, 6465.0, 6466.0],
        'LITHOLOGY': ['shale'] * 4,
        'INTERPRETATION': ['NonReservoir'] * 4,
        'ITP': ['NonReservoir'] * 4,
    })
    _n_sp = ns['apply_special_intervals'](_sp_df, _si)
    check('特殊层段按深度强制 sandstone/DRY，段外不动',
          _n_sp == 2
          and _sp_df.loc[1, 'LITHOLOGY'] == 'sandstone'
          and _sp_df.loc[2, 'LITHOLOGY'] == 'sandstone'
          and _sp_df.loc[1, 'INTERPRETATION'] == 'DRY'
          and _sp_df.loc[0, 'LITHOLOGY'] == 'shale'
          and _sp_df.loc[3, 'LITHOLOGY'] == 'shale')

    print('== R143. VSH 曲线稳定化 + 气水顺序 ==')
    _cap = ns['_soft_cap_vsh'](pd.Series([0.20, 0.32, 0.40, 0.60, 1.00]))
    check('软夹持连续且不产生 0.32 同值平台',
          _cap.max() < 0.3200001
          and _cap.nunique() >= 4
          and (_cap.diff().dropna() >= 0).all())
    _flo = ns['_soft_floor_vsh'](pd.Series([0.0, 0.25, 0.32, 0.45, 0.60]))
    check('软下限连续且不产生 0.45 同值平台',
          _flo.min() >= 0.0 and _flo.nunique() >= 4
          and (_flo.diff().dropna() >= 0).all())

    _sv = pd.DataFrame({
        'MD': [1, 2, 3, 4, 5, 6],
        'VSH': [np.nan, 0.30, 0.62, 0.28, 0.31, 0.29],
        'VSH_GR': [0.65, 0.30, 0.31, 0.28, 0.31, 0.29],
    })
    _n_sv = ns['stabilize_vsh_curve'](_sv)
    check('VSH 缺测由 GR 回填，单点毛刺被平滑',
          _n_sv > 0
          and not np.isnan(_sv.loc[0, 'VSH'])
          and 0.40 < _sv.loc[0, 'VSH'] < 0.70
          and abs(_sv.loc[2, 'VSH'] - 0.31) < 0.08)

    _lo_df = pd.DataFrame({
        'MD': [10.0, 11.0, 13.0, 14.0],
        'LAYER_ID': [1, 1, 2, 2],
        'LITHOLOGY': ['sandstone'] * 4,
        'INTERPRETATION': ['WATER', 'WATER', 'GAS', 'GAS'],
        'ITP': ['WATER', 'WATER', 'GAS', 'GAS'],
    })
    _n_lo = ns['enforce_layer_fluid_order'](_lo_df)
    check('层级气水顺序：水上气下整层互换',
          _n_lo == 4
          and set(_lo_df.loc[0:1, 'INTERPRETATION']) == {'GAS'}
          and set(_lo_df.loc[2:3, 'INTERPRETATION']) == {'WATER'})

    print('\n汇总: PASS %d / FAIL %d' % (len(oks), len(fails)))
    if fails:
        print('失败项:', fails)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
