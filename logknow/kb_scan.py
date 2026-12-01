# -*- coding: utf-8 -*-
"""kb_scan：目录扫描入库。供 logknow 调用，也可独立运行。
判重：路径+文件大小；进度：同目录 scan_state.json；dry-run 不写进度、不写库。
paths 非空时只处理显式给定的文件（仍按 exts 过滤），用于全盘盘点后的定向入库。
"""
import os, json, hashlib, sqlite3, argparse
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.path.join(HERE, 'scan_state.json')
DEFAULT_DB = r'F:\360\src\data\kb\kb.db'


def _db_path(db_path=None):
    if db_path:
        return db_path
    try:
        from logknow import DB_PATH as p
        if p:
            return p
    except Exception:
        pass
    return DEFAULT_DB


def _tables(cur):
    return [r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]


def _add_defaults(cur, table, row):
    """补齐 NOT NULL 且无默认值的列，避免插入失败"""
    for r in cur.execute('PRAGMA table_info(%s)' % table).fetchall():
        name, typ, notnull, dflt, pk = r[1], (r[2] or '').upper(), r[3], r[4], r[5]
        if name in row or pk:
            continue
        if notnull and dflt is None:
            row[name] = 0 if any(k in typ for k in ('INT', 'REAL', 'NUM')) else ''
    return row


def _extract_las(p):
    out = []
    with open(str(p), 'r', encoding='utf-8', errors='ignore') as f:
        for ln in f:
            t = ln.strip()
            if t and not t.startswith('#'):
                out.append(t)
    return '\n'.join(out)


def _extract_xlsx(p):
    try:
        from openpyxl import load_workbook
    except ImportError:
        return None
    wb = load_workbook(str(p), read_only=True, data_only=True)
    out = []
    for ws in wb.worksheets:
        out.append('[Sheet] %s' % ws.title)
        for row in ws.iter_rows(values_only=True):
            cells = ['' if v is None else str(v) for v in row]
            if any(c.strip() for c in cells):
                out.append(' | '.join(cells))
    wb.close()
    return '\n'.join(out)


def _extract_xls(p):
    try:
        import xlrd
    except ImportError:
        return None
    bk = xlrd.open_workbook(str(p))
    out = []
    for sh in bk.sheets():
        out.append('[Sheet] %s' % sh.name)
        for r in range(sh.nrows):
            cells = ['' if v is None else str(v) for v in sh.row_values(r)]
            if any(c.strip() for c in cells):
                out.append(' | '.join(cells))
    return '\n'.join(out)


def _extract(p):
    ext = p.suffix.lower()
    try:
        if ext in ('.txt', '.md', '.csv', '.log', '.json'):
            return p.read_text(encoding='utf-8', errors='ignore')
        if ext == '.las':
            return _extract_las(p)
        if ext in ('.xlsx', '.xlsm'):
            return _extract_xlsx(p)
        if ext == '.xls':
            return _extract_xls(p)
        if ext == '.pdf':
            try:
                import fitz
                d = fitz.open(str(p))
                txt = '\n'.join(pg.get_text() for pg in d)
                d.close()
                if txt.strip():
                    return txt
            except Exception:
                pass
            import warnings
            warnings.filterwarnings('ignore')
            try:
                from pypdf import PdfReader
            except ImportError:
                from PyPDF2 import PdfReader
            return '\n'.join((pg.extract_text() or '') for pg in PdfReader(str(p)).pages)
        if ext == '.docx':
            import docx
            d = docx.Document(str(p))
            return '\n'.join(x.text for x in d.paragraphs)
        if ext == '.pptx':
            from pptx import Presentation
            out = []
            for s in Presentation(str(p)).slides:
                for sh in s.shapes:
                    if hasattr(sh, 'text'):
                        out.append(sh.text)
            return '\n'.join(out)
    except Exception:
        return None
    return None


def _chunks(text, size=1200, overlap=200):
    text = text.replace('\r\n', '\n')
    i = 0
    while i < len(text):
        yield text[i:i + size]
        i += max(1, size - overlap)


def scan_dir_ingest(root, dry_run=True, exts=('.pdf', '.docx', '.pptx', '.txt', '.md', '.las', '.xlsx', '.xls'),
                    db_path=None, max_files=None, chunk_size=1200, overlap=200, verbose=True,
                    depth=None, paths=None, max_chunks_per_doc=None, text_limit=None):
    db_path = _db_path(db_path)
    state = {}
    if os.path.exists(STATE_PATH):
        try:
            state = json.load(open(STATE_PATH, 'r', encoding='utf-8'))
        except Exception:
            state = {}

    conn = sqlite3.connect(db_path, timeout=60)
    conn.execute('PRAGMA busy_timeout=60000')
    cur = conn.cursor()
    tabs = _tables(cur)
    doc_t = next((t for t in tabs if t.lower() in ('doc', 'docs', 'document', 'documents')), None)
    chk_t = next((t for t in tabs if t.lower() in ('chunk', 'chunks', 'doc_chunk', 'doc_chunks', 'segment', 'segments')), None)
    if not doc_t or not chk_t:
        conn.close()
        return {'ok': False, 'msg': '未找到文档表或切片表', 'tables': tabs, 'db': db_path}

    dcols = [r[1] for r in cur.execute('PRAGMA table_info(%s)' % doc_t).fetchall()]
    ccols = [r[1] for r in cur.execute('PRAGMA table_info(%s)' % chk_t).fetchall()]

    def pick(cols, *c):
        for x in c:
            if x in cols:
                return x
        return None

    d_id = pick(dcols, 'id', 'doc_id', 'uuid')
    d_path = pick(dcols, 'path', 'source', 'file', 'filepath')
    d_title = pick(dcols, 'title', 'name')
    d_text = pick(dcols, 'text', 'content', 'body', 'raw_text')
    c_id = pick(ccols, 'id', 'chunk_id')
    c_doc = pick(ccols, 'doc_id', 'document_id', 'parent_id')
    c_seq = pick(ccols, 'seq', 'seq_no', 'ordinal', 'idx', 'chunk_index')
    c_txt = pick(ccols, 'content', 'text', 'body')

    stat = {'db': db_path, 'doc_table': doc_t, 'chunk_table': chk_t,
            'scanned': 0, 'new': 0, 'skip': 0, 'failed': 0,
            'docs': 0, 'chunks': 0, 'chars': 0, 'errors': []}

    root = Path(root)
    if not root.exists():
        conn.close()
        stat.update({'ok': False, 'msg': '路径不存在：%s' % root})
        return stat

    if paths is not None:
        files = []
        for p in paths:
            fp = Path(p)
            if fp.suffix.lower() in exts and fp.exists():
                files.append(fp)
                if max_files and len(files) >= max_files:
                    break
        dirs_walked = 0
    else:
        skip_dirs = {'$RECYCLE.BIN', 'System Volume Information', 'Windows', 'Program Files'}
        files = []
        dirs_walked = 0
        stop = False
        base_parts = len(root.parts)
        for dp, dns, fns in os.walk(root):
            dirs_walked += 1
            if depth is not None and (len(Path(dp).parts) - base_parts) >= depth:
                dns[:] = []
            dns[:] = [d for d in dns if d not in skip_dirs and not d.startswith('.')]
            if verbose and dirs_walked % 200 == 0:
                print('  ...walked %d dirs, matched %d files' % (dirs_walked, len(files)), flush=True)
            for fn in fns:
                if fn.startswith('~$'):
                    continue
                if Path(fn).suffix.lower() in exts:
                    files.append(Path(dp) / fn)
                    if max_files and len(files) >= max_files:
                        stop = True
                        break
            if stop:
                break

    for fp in files:
        stat['scanned'] += 1
        try:
            size = fp.stat().st_size
            if size > 200 * 1024 * 1024:
                stat['failed'] += 1
                stat['errors'].append('%s: 超过 200MB 跳过' % fp)
                continue
            fid = hashlib.sha256(str(fp).encode('utf-8') + b'|' + str(size).encode()).hexdigest()
        except Exception as e:
            stat['failed'] += 1
            stat['errors'].append('%s: %s' % (fp, e))
            continue

        if state.get(fid) == 1:
            stat['skip'] += 1
            continue

        txt = _extract(fp)
        if not txt or len(txt.strip()) < 80:
            stat['failed'] += 1
            stat['errors'].append('%s: 无有效文本' % fp)
            continue
        # 超大文本/测井曲线文件：只入前 text_limit 字符并限制切片数，避免 kb.db 膨胀
        if text_limit and len(txt) > text_limit:
            txt = txt[:text_limit]

        stat['new'] += 1
        stat['chars'] += len(txt)
        if dry_run:
            continue

        doc_id = hashlib.md5(str(fp).encode('utf-8')).hexdigest()
        row = {}
        if d_id:
            row[d_id] = doc_id
        if d_path:
            row[d_path] = str(fp)
        if d_title:
            row[d_title] = fp.stem
        if d_text:
            row[d_text] = txt
        row = _add_defaults(cur, doc_t, row)
        k = list(row.keys())
        sql = 'INSERT OR IGNORE INTO %s (%s) VALUES (%s)' % (doc_t, ','.join(k), ','.join(['?'] * len(k)))
        cur.execute(sql, [row[x] for x in k])
        stat['docs'] += 1

        for i, seg in enumerate(_chunks(txt, chunk_size, overlap)):
            if max_chunks_per_doc and i >= max_chunks_per_doc:
                break
            cr = {}
            if c_id:
                cr[c_id] = '%s_%d' % (doc_id, i)
            if c_doc:
                cr[c_doc] = doc_id
            if c_seq:
                cr[c_seq] = i
            if c_txt:
                cr[c_txt] = seg
            cr = _add_defaults(cur, chk_t, cr)
            kk = list(cr.keys())
            sql = 'INSERT OR IGNORE INTO %s (%s) VALUES (%s)' % (chk_t, ','.join(kk), ','.join(['?'] * len(kk)))
            cur.execute(sql, [cr[x] for x in kk])
            stat['chunks'] += 1

        state[fid] = 1
        conn.commit()
        if stat['docs'] % 50 == 0:
            try:
                json.dump(state, open(STATE_PATH, 'w', encoding='utf-8'), ensure_ascii=False)
            except Exception:
                pass
        if verbose and stat['docs'] % 50 == 0:
            print('  已入库 %d 篇 / 扫描 %d / 切片 %d' % (stat['docs'], stat['scanned'], stat['chunks']), flush=True)

    conn.commit()
    conn.close()

    if not dry_run:
        try:
            json.dump(state, open(STATE_PATH, 'w', encoding='utf-8'), ensure_ascii=False)
        except Exception:
            pass
    stat['ok'] = True
    return stat


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('root')
    ap.add_argument('--dry', action='store_true')
    ap.add_argument('--db')
    ap.add_argument('--max', type=int)
    ap.add_argument('--depth', type=int)
    a = ap.parse_args()
    from logknow.ingest import ingest as kb_ingest
    print(json.dumps(kb_ingest(a.root, mode='fast', dry_run=a.dry, db_path=a.db, max_files=a.max, depth=a.depth),
                     ensure_ascii=False, indent=2))