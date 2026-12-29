# -*- coding: utf-8 -*-
"""R201 回归测试（2026-12-28 "DLIS 读取与编辑"升级"DLIS 读写"）：

用户需求（参照斯伦贝谢 DLIS 读取程序）：文件头读取+修改、曲线列表
修改（新增/排序）、曲线名信息（long_name 注释/单位）编辑——除现有
功能外全部落地：

1. _extract_well_info 扩全：FileHeader（fh_* 键）、Origin 全字段
   （_ORIGIN_KEYS）、Parameter 参数记录、Channel 维度；
2. DlisTool 新增 set_well_info / set_channel_info / add_curve /
   move_curve；
3. _write_dlis_via_dliswriter 回写 long_name/units、Origin 全字段、
   FileHeader、Parameter 记录；
4. GUI 页签化（数据编辑/文件头/曲线信息/批量）+ 新增曲线对话框 +
   曲线上移/下移；菜单改名「DLIS 读写…」。

运行：python -m logsys.test_r201_dlis_metadata_20261228
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_STDOUT0 = sys.stdout
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import logint.dlis_tool as dt  # noqa: E402

sys.stdout = _STDOUT0

_results = []


def _ok(name, cond):
    _results.append((name, bool(cond)))
    print('  %s %s' % ('PASS' if cond else 'FAIL', name))


_tmpdir = tempfile.mkdtemp(prefix='r201_')

# ---- 1. 合成数据全链路：元数据模型 → dliswriter 回写 → dlisio 读回 ----
n = 50
df = pd.DataFrame({
    'DEPTH': np.linspace(2000.0, 2024.5, n),
    'GR': 80.0 + 5.0 * np.sin(np.linspace(0, 6, n)),
    'RT': 10.0 + 2.0 * np.cos(np.linspace(0, 6, n)),
})
tool = dt.DlisTool()
tool.df = df.copy()
tool._original_df = df.copy()
tool.info = {
    'well': {
        'fh_id': 'R201-FILE', 'fh_sequence_number': '3', 'fh_identifier': '7',
        'well_id': 'API-12345', 'well_name': 'R201-WELL', 'field_name': 'R201FIELD',
        'company': 'R201COMPANY', 'producer_name': 'Schlumberger',
        'run_nr': '12', 'order_number': 'ORDER-888',
        'creation_time': '2026-12-28T10:00:00', 'product': 'logint',
    },
    'parameter': {
        'index_type': 'BOREHOLE-DEPTH',
        'channel_info': {
            # 【R201 设计行为】dliswriter 的 long_name/units 按 ASCII IDENT 序列化
            # （RP66v1 规范限 ASCII），中文注释写盘时剔除——回读为空/ASCII 部分
            'GR': {'unit': 'GAPI', 'description': 'natural gamma ray', 'dimension': 1},
            'RT': {'unit': 'OHMM', 'description': 'deep resistivity', 'dimension': 1},
        },
        'parameter_records': [
            {'name': 'RWR', 'long_name': 'Rw of water', 'values': [0.0235]},
            # 无 Zone 多值参数：dliswriter/RP66 规范强制多值必须挂 Zone，
            # 回写只保首值（R201 设计行为，诊断记 skip_multi_value_params）
            {'name': 'RMED', 'long_name': 'median RT', 'values': [1.0, 2.0, 3.0]},
        ],
    },
}
out1 = os.path.join(_tmpdir, 'r201_synth.dlis')
tool.save_dlis(out1)
_ok('合成 DLIS 回写成功', os.path.isfile(out1))

tool2 = dt.DlisTool()
df2, info2 = tool2.load_dlis(out1)
_ok('读回 %d 行 × DEPTH/GR/RT' % len(df2),
    len(df2) == n and all(c in df2.columns for c in ('DEPTH', 'GR', 'RT')))
w2 = info2.get('well') or {}
_ok('井名回写读回', str(w2.get('well_name')) == 'R201-WELL')
_ok('油田/公司回写读回',
    str(w2.get('field_name')) == 'R201FIELD'
    and str(w2.get('company')) == 'R201COMPANY')
_ok('FileHeader fh_id 回写读回', str(w2.get('fh_id')) == 'R201-FILE')
_ok('run_nr 回写读回（run_number 映射）',
    str(w2.get('run_nr')) in ('12', '12.0'))
_ok('producer_name/creation_time 回写读回',
    str(w2.get('producer_name')) == 'Schlumberger'
    and '2026-12-28' in str(w2.get('creation_time')))
ch2 = (info2.get('parameter') or {}).get('channel_info') or {}
_ok('GR 单位/注释（long_name）回写读回',
    str(ch2.get('GR', {}).get('unit')) == 'GAPI'
    and 'natural gamma' in str(ch2.get('GR', {}).get('description')))
_ok('RT 注释回写读回', 'deep resistivity' in str(ch2.get('RT', {}).get('description')))
recs2 = (info2.get('parameter') or {}).get('parameter_records') or []
_rwr = next((r for r in recs2 if str(r.get('name')).upper() == 'RWR'), None)
_ok('Parameter 单值记录回写读回',
    _rwr is not None and abs(float(np.asarray(_rwr['values']).ravel()[0])
                             - 0.0235) < 1e-9)

# ---- 2. 元数据编辑方法 ----
tool2.set_well_info('field_name', 'EDITED-FIELD')
_ok('set_well_info 生效', str(tool2.info['well']['field_name']) == 'EDITED-FIELD')
tool2.set_channel_info('GR', unit='gAPI', description='Gamma Ray Edited')
_c = tool2.info['parameter']['channel_info']['GR']
_ok('set_channel_info 生效', _c['unit'] == 'gAPI' and _c['description'] == 'Gamma Ray Edited')
try:
    tool2.set_well_info('', 'x')
    _ok('空字段名拒绝', False)
except ValueError:
    _ok('空字段名拒绝', True)

# ---- 3. add_curve：常量 / 等长序列 / 重名与长度校验 ----
tool2.add_curve('FLAG', 1.0, unit='-', description='常量标记')
_ok('新增常量曲线', 'FLAG' in tool2.df.columns
    and float(tool2.df['FLAG'].iloc[0]) == 1.0)
tool2.add_curve('GR2', tool2.df['GR'].to_numpy(float) * 2.0,
                unit='GAPI', description='GR×2')
_ok('新增等长曲线', len(tool2.df['GR2']) == len(tool2.df)
    and abs(float(tool2.df['GR2'].iloc[0])
            - 2.0 * float(tool2.df['GR'].iloc[0])) < 1e-9)
_ok('新增曲线含单位注释元数据',
    tool2.info['parameter']['channel_info']['GR2']['unit'] == 'GAPI')
try:
    tool2.add_curve('GR2', 1.0)
    _ok('重名曲线拒绝', False)
except ValueError:
    _ok('重名曲线拒绝', True)
try:
    tool2.add_curve('BAD', np.arange(7.0))
    _ok('长度不符拒绝', False)
except ValueError:
    _ok('长度不符拒绝', True)

# ---- 4. move_curve 排序 ----
_cols0 = list(tool2.df.columns)
tool2.move_curve('RT', -1)
_cols1 = list(tool2.df.columns)
_ok('上移生效（RT 前移）',
    _cols1.index('RT') == _cols0.index('RT') - 1)
try:
    tool2.move_curve('DEPTH', 1)
    _ok('深度列禁止排序', False)
except ValueError:
    _ok('深度列禁止排序', True)
try:
    tool2.move_curve('RT', -99)
    _ok('越界拒绝', False)
except ValueError:
    _ok('越界拒绝', True)
tool2.move_curve('RT', 1)
_ok('下移还原', list(tool2.df.columns) == _cols0)

# ---- 5. 真实文件编辑回写：自回写 3-SPS-111D.dlis ----
_p = r'F:\360\src\output\CuraCao-3\3-SPS-111D.dlis'
if os.path.exists(_p):
    tool3 = dt.DlisTool()
    df3, info3 = tool3.load_dlis(_p)
    tool3.set_well_info('company', 'R201-REAL-TEST')
    tool3.set_well_info('field_name', 'R201-REAL-FIELD')
    if 'GR' in df3.columns:
        tool3.set_channel_info('GR', description='Gamma Ray (R201)')
    out3 = os.path.join(_tmpdir, 'r201_real.dlis')
    tool3.save_dlis(out3)
    tool4 = dt.DlisTool()
    df4, info4 = tool4.load_dlis(out3)
    w4 = info4.get('well') or {}
    ch4 = (info4.get('parameter') or {}).get('channel_info') or {}
    _ok('真实文件行数保持 %d' % len(df4), len(df4) == len(df3))
    _ok('真实文件公司/油田字段编辑回写读回',
        str(w4.get('company')) == 'R201-REAL-TEST'
        and str(w4.get('field_name')) == 'R201-REAL-FIELD')
    if 'GR' in df4.columns:
        _ok('真实文件 GR 注释回写读回',
            'R201' in str(ch4.get('GR', {}).get('description')))

# ---- 6. GUI 结构与菜单改名（源码断言，离屏）----
_src = open(os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), 'dlis_tool_gui.py'),
    encoding='utf-8').read()
_ok('GUI 页签：文件头/曲线信息/数据编辑',
    all(t in _src for t in ("addTab(hdr, '文件头')",
                            "addTab(chinfo, '曲线信息')",
                            "addTab(single, '数据编辑')")))
_ok('GUI 新增曲线对话框与排序按钮',
    'add_curve_dialog' in _src and '_move_up' in _src and '_move_down' in _src)
_pb = open(os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), 'logsys', 'project_browser.py'),
    encoding='utf-8').read()
_ok('菜单改名「DLIS 读写…」',
    'DLIS 读写…' in _pb and 'DLIS 读取与编辑…' not in _pb)

print('')
_n_pass = sum(1 for _, c in _results if c)
print('R201 回归测试: %d/%d 通过' % (_n_pass, len(_results)))
sys.exit(0 if _n_pass == len(_results) else 1)
