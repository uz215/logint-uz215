# -*- coding: utf-8 -*-
"""提交包共享工具（R172）：成果 LAS 导出 + 处理报告生成。

各处理模块（声波/声成像/电成像/核磁）统一通过本模块产出提交包：
- 成果数据 LAS：标准曲线名 + 单位 + 说明，死值统一 -999.25
- 处理报告 md：输入 / 参数 / 处理链 / QC 结论 / 成果清单

约定：报告与 LAS 落在各模块 output_dir 内，由智能流水线汇总登记。
"""
from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)


def write_result_las(out_path, md, curves, well='', null=-999.25):
    """写成果 LAS 2.0。

    参数
    ----
    out_path: 输出 .las 路径
    md: 深度数组（米，等间距升序）
    curves: {曲线名: (值数组, 单位, 说明)}；NaN 统一写 null
    well: 井名
    返回 out_path；失败抛异常（提交包必须有成果数据，不允许静默跳过）。
    """
    import lasio
    md = np.asarray(md, dtype=float)
    if md.size == 0 or not np.all(np.isfinite(md)):
        raise ValueError('成果 LAS 深度列存在非有限值，拒绝写出')
    las = lasio.LASFile()
    las.well.WELL = well or 'UNKNOWN'
    las.well.DATE = datetime.now().strftime('%Y-%m-%d %H:%M')
    las.other = '由智能测井流水线自动生成（成果数据）'
    las.append_curve('MD', md, unit='m', descr='Measured Depth')
    written = []
    for name, item in curves.items():
        vals, unit, descr = item
        v = np.asarray(vals, dtype=float).copy()
        if v.size != md.size:
            logger.warning('LAS 导出跳过 %s：长度 %d != 深度 %d', name, v.size, md.size)
            continue
        v[~np.isfinite(v)] = null
        las.append_curve(name, v, unit=unit or '', descr=descr or name)
        written.append(name)
    if not written:
        raise ValueError('成果 LAS 无有效曲线可写')
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    las.write(str(out_path), version=2.0)
    logger.info('成果 LAS 已写出：%s（曲线 %d 条）', out_path, len(written))
    return str(out_path), written


def write_processing_report(out_dir, filename, title, sections):
    """写处理报告 md。

    sections: [(小节标题, 正文 str 或 list[str]), ...]，正文原样写入。
    报告头部自动记录生成时间。返回报告绝对路径。
    """
    lines = ['# %s' % title, '',
             '- 生成时间：%s' % datetime.now().isoformat(timespec='seconds'),
             '- 生成方：智能测井流水线（logInt）', '']
    for head, body in sections:
        lines.append('## %s' % head)
        lines.append('')
        if isinstance(body, str):
            lines.append(body)
        else:
            lines.extend(str(b) for b in body)
        lines.append('')
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / filename
    path.write_text('\n'.join(lines), encoding='utf-8')
    logger.info('处理报告已写出：%s', path)
    return str(path)


def deliverable_summary(out_dir, images, data_files, report):
    """登记提交包内容清单（供流水线结果 JSON 引用）。"""
    return {'out_dir': str(out_dir),
            'images': [str(i) for i in images if i],
            'data_files': [str(d) for d in data_files if d],
            'report': str(report) if report else None}
