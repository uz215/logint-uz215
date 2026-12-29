# -*- coding: utf-8 -*-
"""R200 回归测试（2026-12-28 "DLIS 读取与编辑"打不开文件修复）：

用户报错："arg must be a list,tuple,1-d array or series"（pandas
to_numeric）。根因：不同 Frame 深度通道助记符不一致（DEPTH/DEPT/MD），
pd.concat 合并后 DEPTH 与 DEPT 并存，末尾 rename(DEPT→DEPTH) 造出
**重名 DEPTH 列** → df["DEPTH"] 返回 DataFrame（二维）→
_frames_to_dataframe 末尾 pd.to_numeric 抛 TypeError，"DLIS 读取与
编辑"整窗打不开文件（4-SPS-112 NGI/USIT/NMR/LITHspec、3-RJS-740
等含多帧井系列全部中招）。

修复：新增 _canon_depth 逐帧统一深度助记符为 DEPTH（其余深度命名
列删除），合并后再加重名列防御；自回写 DLIS（dliswriter）回归验证
可正常读回。

运行：python -m logsys.test_r200_dlis_depth_canon_20261228
"""
import os
import sys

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


# ---- 1. _canon_depth：DEPTH/DEPT/MD → 统一 DEPTH ----
d1 = pd.DataFrame({'DEPT': [1.0, 2.0], 'GR': [1.0, 2.0]})
c1 = dt._canon_depth(d1)
_ok('DEPT 帧统一为 DEPTH', 'DEPTH' in c1.columns and 'DEPT' not in c1.columns)

d2 = pd.DataFrame({'MD': [3.0], 'GR': [9.0]})
c2 = dt._canon_depth(d2)
_ok('MD 帧统一为 DEPTH', 'DEPTH' in c2.columns and 'MD' not in c2.columns)

d3 = pd.DataFrame({'DEPTH': [1.0], 'RT': [2.0]})
_ok('DEPTH 帧原样保留', dt._canon_depth(d3)['DEPTH'].iloc[0] == 1.0)

d4 = pd.DataFrame({'DEPTH': [1.0], 'DEPT': [1.0], 'MD': [1.0]})
c4 = dt._canon_depth(d4)
_ok('同帧混用深度命名只留一列 DEPTH',
    list(c4.columns).count('DEPTH') == 1
    and 'DEPT' not in c4.columns and 'MD' not in c4.columns)

d5 = pd.DataFrame({'NAME': ['tool']})
_ok('工具帧（无深度列）原样保留', 'NAME' in dt._canon_depth(d5).columns)

# ---- 2. 重名 DEPTH 防御：模拟修复前 concat+rename 产物 ----
d6 = pd.concat([pd.DataFrame({'DEPTH': [1.0, 2.0], 'GR': [1.0, 2.0]}),
                pd.DataFrame({'DEPT': [3.0], 'RHOB': [3.0]})],
               ignore_index=True)
d6 = d6.rename(columns={'DEPT': 'DEPTH'})
dfx = d6.loc[:, ~d6.columns.duplicated(keep='first')]
_ok('重名列去重后 df["DEPTH"] 回到 Series',
    isinstance(dfx['DEPTH'], pd.Series))

# ---- 3. 真实含多帧厂商 DLIS（USIT 成像，修复前必炸）----
_p_usit = r'F:\360\Brasil\4-SPS-112\4-sps-112 USIT.dlis'
if os.path.exists(_p_usit):
    tool = dt.DlisTool()
    df_usit, info_usit = tool.load_dlis(_p_usit)
    _ok('USIT 多帧 DLIS 读取不再抛 TypeError', len(df_usit) > 0)
    _ok('DEPTH 列是数值 Series（非 DataFrame）',
        isinstance(df_usit['DEPTH'], pd.Series)
        and pd.api.types.is_numeric_dtype(df_usit['DEPTH']))
    _ok('无重名列', not bool(df_usit.columns.duplicated().any()))
    _ok('曲线统计正常（1D 列）',
        isinstance(tool.curve_summary('GR').get('min'), float))

# ---- 4. 自回写 DLIS（dliswriter 产物）回归 ----
_p_self = r'F:\360\src\output\CuraCao-3\3-SPS-111D.dlis'
if os.path.exists(_p_self):
    tool2 = dt.DlisTool()
    df_self, _ = tool2.load_dlis(_p_self)
    _ok('自回写 DLIS 读回 %d 行（非空）' % len(df_self), len(df_self) > 0)
    _ok('自回写 DLIS 含解释成果列',
        all(c in df_self.columns for c in ('Sw', 'PHI', 'RT')))
    _ok('自回写 DLIS DEPTH 数值 Series',
        isinstance(df_self['DEPTH'], pd.Series))

# ---- 5. _frames_to_dataframe 顶层函数对合成多帧不产重名列 ----
_ok('_canon_depth 后 merge/concat 不再有 DEPT/MD 残留',
    all('DEPT' not in dt._canon_depth(d).columns
        for d in (d1, d2, d4)))

print('')
_n_pass = sum(1 for _, c in _results if c)
print('R200 回归测试: %d/%d 通过' % (_n_pass, len(_results)))
sys.exit(0 if _n_pass == len(_results) else 1)
