# -*- coding: utf-8 -*-
"""logknow 统一入库入口（唯一对外入口）。

所有入库请求都经 ``ingest(source, mode=...)`` 分派；原各模块退为后端实现：

    mode=fulltext   md/docx 全文 → doc/chunk/FTS + 轻量实体/事实（logsys.knowledge.ingest）
    mode=rich       PDF/PPTX 富文本 → doc/chunk/FTS（logsys.knowledge.ingest_rich）
    mode=fast       快速分块 → doc/chunk（logknow.kb_scan）
    mode=graph      原件归档 + 结构化知识 → entity/fact（logknow.bootstrap_knowledge）
    mode=static_geo static_geo/*.json → entity/fact（GeoKnowledgeLoader）

旧函数名（ingest_file/ingest_directory/ingest_markdown）保留为兼容包装，
内部一律转回本入口；数据格式、错误处理与业务行为与历史实现一致。
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any, Dict, Optional

MODES = ("fulltext", "rich", "fast", "graph", "static_geo")
DEFAULT_FAST_EXTS = ('.pdf', '.docx', '.pptx', '.txt', '.md', '.las', '.xlsx', '.xls')
DEFAULT_TEXT_EXTS = ('.md', '.docx')


def _legacy():
    from logsys.knowledge import ingest as legacy
    return legacy


def _bootstrap():
    from logknow import bootstrap_knowledge as bk
    return bk


def _db_path(db_path=None) -> str:
    if db_path:
        return str(db_path)
    bk = _bootstrap()
    return str(getattr(bk, 'DB_PATH', Path(__file__).resolve().parents[1] / 'data' / 'kb' / 'kb.db'))


def ingest(source=None, mode: str = 'fulltext', *, conn=None, db_path=None,
           dry_run: bool = False, force: bool = False, exts=None,
           limit: Optional[int] = None, max_files: Optional[int] = None,
           depth: Optional[int] = None, chunk_size: int = 1200,
           overlap: int = 200, verbose: bool = True, stats_out: Optional[Dict] = None,
           paths=None, max_chunks_per_doc: Optional[int] = None,
           text_limit: Optional[int] = None, **kwargs: Any):
    """统一入库入口。

    :param source: 文件/目录路径；``static_geo`` 模式可为 None。
    :param mode: fulltext | rich | fast | graph | static_geo。
    :param conn: 已有 sqlite3 连接（fulltext/rich 使用；为 None 时由后端自行处理）。
    :param db_path: fast/static_geo 使用的库路径，缺省走 logknow 的统一库路径。
    :param dry_run: 仅 fast 模式支持，统计但不写库。
    :param force: fulltext 模式强制重入已存在文档。
    :param exts: 目录扫描扩展名，按模式取各自默认。
    :param limit/max_files/depth: 目录扫描上限（分别对应 fulltext/rich/fast）。
    :param paths: 仅 fast 模式生效；显式文件列表，绕过目录遍历（用于全盘盘点后的定向入库）。
    :param max_chunks_per_doc/text_limit: 仅 fast 模式生效；单文档切片上限与文本截断，防止 LAS 等超大文件撑爆库。
    :return: 各后端原样返回值（str / dict / tuple），保持历史格式。
    """
    mode = str(mode or 'fulltext').lower()
    if mode not in MODES:
        raise ValueError('unsupported ingest mode: %s (available: %s)' % (mode, ', '.join(MODES)))
    if source is None and mode != 'static_geo':
        raise ValueError('source is required for mode=%s' % mode)

    if mode == 'fulltext':
        legacy = _legacy()
        p = str(source)
        if os.path.isdir(p):
            return legacy._ingest_directory_impl(conn, p, limit=limit, force=force,
                                                 exts=exts or DEFAULT_TEXT_EXTS)
        return legacy._ingest_file_impl(conn, p, force=force)

    if mode == 'rich':
        from logsys.knowledge.ingest_rich import ingest_rich_file, ingest_rich_directory
        p = str(source)
        if os.path.isdir(p):
            return ingest_rich_directory(conn, p, limit=limit)
        return ingest_rich_file(conn, p)

    if mode == 'fast':
        from logknow.kb_scan import scan_dir_ingest
        return scan_dir_ingest(str(source), dry_run=dry_run, exts=exts or DEFAULT_FAST_EXTS,
                               db_path=db_path, max_files=max_files, chunk_size=chunk_size,
                               overlap=overlap, verbose=verbose, depth=depth, paths=paths,
                               max_chunks_per_doc=max_chunks_per_doc, text_limit=text_limit)

    bk = _bootstrap()
    if mode == 'graph':
        return bk.scan_docs_in_path(str(source), stats_out=stats_out)

    loader = bk.GeoKnowledgeLoader(Path(_db_path(db_path)))
    errors = loader.run()
    return {'ok': not errors, 'db': str(loader.db_path), 'errors': errors}


# ---- 旧函数名兼容包装：任何调用最终都回到 ingest() 单一入口 ----
def ingest_markdown(conn, path: str, force: bool = False) -> str:
    return ingest(path, mode='fulltext', conn=conn, force=force)


def ingest_file(conn, path: str, force: bool = False) -> str:
    return ingest(path, mode='fulltext', conn=conn, force=force)


def ingest_directory(conn, root: str, limit: Optional[int] = None, force: bool = False,
                     exts=DEFAULT_TEXT_EXTS) -> dict:
    return ingest(root, mode='fulltext', conn=conn, force=force, limit=limit, exts=exts)


def backfill_classification(db_path=None, batch_size: int = 5000,
                            dry_run: bool = False, limit: Optional[int] = None) -> dict:
    """给 category 为空的存量 doc 补齐分类（domain/tech_type/tech_minor/scope/country）。

    分类口径复用 logsys.knowledge.ingest.classify_knowledge / detect_country，
    不覆盖已有 category；仅写 6 个分类列，doc/chunk 正文与 id 不变。
    """
    legacy = _legacy()
    path = _db_path(db_path)
    conn = sqlite3.connect(path, timeout=60)
    conn.execute('PRAGMA busy_timeout=60000')
    cur = conn.cursor()
    sql = "SELECT id, path, title, country FROM doc WHERE category IS NULL OR TRIM(category)=''"
    if limit:
        sql += ' LIMIT %d' % int(limit)
    rows = cur.execute(sql).fetchall()
    stat = {'db': path, 'total': len(rows), 'updated': 0, 'dry_run': dry_run,
            'countries': {}, 'domains': {}}
    params = []
    for i, (doc_id, doc_path, title, country) in enumerate(rows, 1):
        domain, tech_major, tech_minor = legacy.classify_knowledge(doc_path or '', title or '')
        country = (country or '').strip() or legacy.detect_country(doc_path or '', title or '')
        scope = '国别' if country else 'global'
        params.append((domain, tech_major, tech_minor, country, scope, doc_id))
        stat['domains'][domain] = stat['domains'].get(domain, 0) + 1
        if country:
            stat['countries'][country] = stat['countries'].get(country, 0) + 1
        if i % 50000 == 0:
            print('  classified %d/%d' % (i, len(rows)), flush=True)
    if not dry_run and params:
        for i in range(0, len(params), batch_size):
            conn.executemany(
                'UPDATE doc SET category=?, tech_type=?, tech_minor=?, country=?, scope=? WHERE id=?',
                params[i:i + batch_size]
            )
            conn.commit()
            stat['updated'] = min(len(params), i + batch_size)
    conn.close()
    return stat


__all__ = [
    'MODES', 'ingest', 'ingest_file', 'ingest_directory', 'ingest_markdown',
    'backfill_classification',
]
