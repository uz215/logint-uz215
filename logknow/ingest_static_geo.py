# -*- coding: utf-8 -*-
"""static_geo 区域知识入库的兼容入口（已收敛到 logknow.ingest）。

历史脚本 `python logknow/ingest_static_geo.py` 及 `ingest(gs, dry_run)` 签名保留；
旧 JSON 图谱 GraphStore（logknow/data/graph_store.json）已退役，实际写入
`data/kb/kb.db` 的 entity/fact 表，与 `bootstrap_knowledge.py` 正本一致。
本模块不再实现任何独立入库逻辑，仅做参数兼容与统计输出。
"""
import json
from pathlib import Path

from logknow.bootstrap_knowledge import VALID_GEO_DIRS
from logknow.ingest import ingest as _kb_ingest

BASE = Path(__file__).resolve().parent
STATIC_GEO = BASE / 'static_geo'


def _static_files():
    files = []
    for name in VALID_GEO_DIRS:
        d = STATIC_GEO / name
        if d.is_dir():
            files.extend(sorted(d.glob('*.json')))
    return files


def _count_records():
    n = 0
    for fp in _static_files():
        try:
            raw = json.loads(fp.read_text(encoding='utf-8-sig'))
        except Exception:
            continue
        n += len(raw) if isinstance(raw, list) else 1
    return len(_static_files()), n


def ingest(gs=None, dry_run=False):
    """兼容旧签名。

    :param gs: 历史 GraphStore 对象，保留参数位但不再使用（图谱已落 SQLite）。
    :param dry_run: 历史实现未真正支持，保留参数位。
    :return: 与旧版同形状的统计字典。
    """
    n_files, n_records = _count_records()
    if not dry_run:
        _kb_ingest(mode='static_geo')
    return {
        'n_files': n_files,
        'n_records': n_records,
        'new_countries': [],
        'merged_countries': [],
        'methods_seen': [],
        'edges_added': 0,
    }


def main():
    n_files, n_records = _count_records()
    result = _kb_ingest(mode='static_geo')
    print('入库完成：读取 %d 文件 / %d 条记录（统一入口 logknow.ingest）' % (n_files, n_records))
    print('   图谱库：%s' % result['db'])
    print('   错误：%d' % len(result['errors']))
    for err in result['errors'][:15]:
        print('   ', err)


if __name__ == '__main__':
    main()
