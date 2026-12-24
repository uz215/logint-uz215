# -*- coding: utf-8 -*-
"""
DlisTool —— 任意 DLIS 数据读取 / 曲线编辑 / 多格式导出（LAS / CSV / XLSX / DLIS）。

【R190】面向"读取修改任何 DLIS 文件"的增强：
  - 多维通道（NMR 回波 / T2 谱 / 成像阵列 / 直方图）不再跳过，按逐行数组列保留，
    LAS 2.0 导出时自动跳过数组列，DLIS 回写保留维度；
  - 读取诊断 diagnostics：逻辑文件 / 帧 / 二维通道 / 帧失败 / 曲线单位 / 写盘名映射；
  - 曲线编辑：modify_curve / rename_curve / delete_curve / set_curve /
    depth_shift / restore_curve / curve_summary；
  - save_dlis 用 dliswriter 真实回写，缺依赖时明确报错，不再静默存原文件副本。

API（被 dlis_tool_gui.py / data_ops.py / dlis converter.py 调用）：
    tool = DlisTool()
    df, info = tool.load_dlis(fp)                 # 加载 DLIS → DataFrame + 井信息
    tool.modify_curve(curve_name, fn)             # 1D 传 1D，2D 通道传 (n, dim) 2D
    tool.save_dlis(fp)                            # dliswriter 真实回写（含修改与 2D）
    tool.export_las(fp)                           # 导出 LAS 2.0（跳过 2D 通道）
    tool.export_csv(fp)                           # 2D 通道序列化为 JSON 字符串
    tool.export_xlsx(fp)
    succ, fail = tool.batch_convert(in_dir, out_dir, fmt, curve, offset)
    tool.config / tool.save_config()              # dlis_config.json 持久化

dlisio 说明（dlisio 1.0.4 + 兼容 0.x）：
    - 1.0.x: pf = dlisio.dlis.load(path)  → PhysicalFile → .logicalfiles()
    - 0.x  : with dlisio.load(path) as fs:  # 直接是 list[LogicalFile]
    - dlisio 不提供写回 DLIS 曲线数据的 API（只有读），save_dlis 只能做 copy。
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Callable, Tuple, List, Dict, Any, Optional

import numpy as np
import pandas as pd

#: 最近一次 load_dlis 的解析诊断（供 GUI / 调用方展示与排查）
_LAST_PARSE_STATS: Dict[str, Any] = {}


def _array_column_values(arr: np.ndarray) -> Optional[np.ndarray]:
    """把 DLIS 多维通道 (n_depth, d1[, d2...]) 转为逐行 1D 数组；失败返回 None。"""
    a = np.asarray(arr)
    if a.ndim <= 1 or a.shape[0] == 0:
        return None
    if a.ndim > 2:
        a = a.reshape(a.shape[0], -1)
    return a.astype(float)


def _rows_to_object_col(mat: np.ndarray) -> np.ndarray:
    """(n_depth, dim) → 1D object 数组（每元素为一个 1D 数组）。

    不能用 np.array([...], dtype=object)：等长行会被 numpy 推断回 2D 数值数组，
    pandas 会报 "Per-column arrays must each be 1-dimensional"。
    """
    col = np.empty(mat.shape[0], dtype=object)
    for i in range(mat.shape[0]):
        col[i] = mat[i]
    return col


def _is_array_column(s: pd.Series) -> bool:
    """判断 DataFrame 列是否为逐行定长数组（二维通道在 1D DataFrame 中的表达）。"""
    if s.dtype != object or len(s) == 0:
        return False
    first = s.iloc[0]
    return isinstance(first, (list, tuple, np.ndarray))


def _json_array_col_to_2d(raw: np.ndarray) -> Optional[np.ndarray]:
    """CSV / XLSX 中 JSON 化的数组列 → (n_depth, dim) 2D，支持 DLIS 往返。"""
    if raw.ndim != 1 or raw.dtype.kind not in 'USO':
        return None
    parsed = []
    for x in raw:
        if x is None:
            parsed.append(None)
            continue
        try:
            if np.isscalar(x) and pd.isna(x):
                parsed.append(None)
                continue
        except (TypeError, ValueError):
            pass
        t = str(x).strip()
        if not (t.startswith('[') and t.endswith(']')):
            return None
        try:
            parsed.append(json.loads(t))
        except (ValueError, TypeError):
            return None
    elems = [np.asarray(v, dtype=float) for v in parsed if v is not None]
    if not elems or len({e.ndim for e in elems}) != 1 or len({len(e) for e in elems}) != 1:
        return None
    m = len(elems[0])
    out = np.full((len(raw), m), np.nan, dtype=float)
    for i, v in enumerate(parsed):
        if v is not None:
            out[i] = np.asarray(v, dtype=float)
    return out


def _array_to_json(x) -> str:
    """数组列序列化为 CSV / XLSX 可单元格化的紧凑 JSON。"""
    if x is None:
        return ''
    try:
        if np.isscalar(x) and pd.isna(x):
            return ''
    except (TypeError, ValueError):
        pass
    return json.dumps(np.asarray(x, dtype=float).tolist(), separators=(',', ':'))


# ────────────── dlisio 加载：兼容 0.x / 1.x ────────────── #
def _load_logical_files(path: str):
    """
    返回 (pf, list[dlisio LogicalFile])。
    dlisio 1.0.x: pf = dlisio.dlis.load() → PhysicalFile（可迭代 yield LogicalFile）
    dlisio 0.x  : dlisio.load() 直接返回 iterator[LogicalFile]，无 PhysicalFile
    返回 pf 是为了调用方在 finally 里 pf.close()（1.0.x 才需要）
    """
    try:
        import dlisio
    except ImportError as e:
        raise ImportError("需要安装 dlisio：pip install dlisio") from e

    ver = getattr(dlisio, "__version__", "0.0.0")
    major = int(ver.split(".")[0])

    if major >= 1:
        pf = dlisio.dlis.load(path)
        lfs = list(pf)          # PhysicalFile 可迭代 → LogicalFile
        return pf, lfs
    else:
        lfs = list(dlisio.load(path))
        return None, lfs


# ────────────── DLIS → DataFrame + 井信息 ────────────── #
def _extract_well_info(logical_files) -> Dict[str, Any]:
    """
    从 LogicalFile 提取井信息（dlisio 1.x/0.x 统一属性访问）。

    返回结构与 logInt._extract_las_info 一致:
        {'well': {...}, 'parameter': {...}}
    well 段: 井名、油田、公司等（扁平字典，值为 str）
    parameter 段: 额外元信息 + 各 Frame/Channel 描述
    """
    well: Dict[str, str] = {}
    parameter: Dict[str, str] = {}
    channel_info: Dict[str, Any] = {}

    for lf in logical_files:
        # fileheader（属性）
        fh = getattr(lf, "fileheader", None)
        if fh is not None:
            try:
                fn = str(getattr(fh, "filename", "") or getattr(fh, "id", "") or "")
                if fn:
                    well.setdefault("filename", fn)
            except Exception:
                pass

        # origins（属性 → list[Origin]）
        for o in getattr(lf, "origins", []) or []:
            try:
                # 井名
                for key, target in (
                    ("well_name", "well_name"),
                    ("name", "well_name"),
                    ("field_name", "field_name"),
                    ("company", "company"),
                    ("producer_name", "producer_name"),
                    ("run_nr", "run_nr"),
                    ("uom", "uom"),
                    ("api_number", "api_number"),
                ):
                    v = getattr(o, key, None)
                    if v is not None and str(v).strip():
                        well.setdefault(target, str(v).strip())
            except Exception:
                pass

        # channels → parameter.channel_info
        for ch in getattr(lf, "channels", []) or []:
            try:
                ch_name = str(getattr(ch, "name", "") or "").strip()
                if not ch_name:
                    continue
                ch_unit = str(getattr(ch, "units", "") or "").strip()
                ch_desc = str(getattr(ch, "long_name", "") or "").strip()
                channel_info[ch_name] = {
                    "unit": ch_unit,
                    "description": ch_desc,
                }
            except Exception:
                continue

        # frames → 索引类型
        for fr in getattr(lf, "frames", []) or []:
            try:
                idx_type = getattr(fr, "index_type", None)
                if idx_type is not None:
                    parameter.setdefault("index_type", str(idx_type).strip())
                    break
            except Exception:
                continue

    if channel_info:
        parameter["channel_info"] = channel_info

    # DLIS 不像 LAS 有显式 parameter 区，把 well 里未归类的杂项透传到 parameter
    for k, v in list(well.items()):
        if k in ("filename", "well_name", "field_name", "company",
                 "producer_name", "run_nr", "uom", "api_number"):
            continue
        parameter.setdefault(k, v)

    return {"well": well, "parameter": parameter}


def _frames_to_dataframe(logical_files) -> pd.DataFrame:
    """
    把所有 Frame 的 curves 合成一个 DataFrame。

    dlisio 1.0.x 重要事实：
    - PhysicalFile 可迭代 yield LogicalFile
    - LogicalFile.frames 是属性 → list[Frame]
    - Frame.channels 是属性 → list[Channel 描述符]（**Channel 不携带数据**）
    - Frame.curves(strict=True/False) 是方法 → **structured numpy ndarray**
      返回值有 .dtype.names，cv[field_name] 取每列
      strict=False 允许 Channel 重名（自动后缀 0,1,2...）
    - **数据唯读入口就是 frame.curves()**
    """
    frames_data: List[pd.DataFrame] = []
    _n_logical = 0
    _n_frames = 0
    _n_array_channels = 0     # 保留的二维通道数（NMR 回波/T2 谱/成像等）
    _array_names: List[str] = []
    _n_frame_fail = 0         # 整帧构造失败数（异常，必须留痕）
    for lf in logical_files:
        _n_logical += 1
        frames = getattr(lf, "frames", None)
        if callable(frames):
            try:
                frames = frames()
            except Exception:
                frames = []
        frames = list(frames) if frames else []
        _n_frames += len(frames)

        for fr in frames:
            cv = None
            try:
                cv = fr.curves(strict=True)
            except Exception:
                try:
                    cv = fr.curves(strict=False)
                except Exception:
                    continue
            if cv is None or not hasattr(cv, "dtype") or not getattr(cv.dtype, "names", None):
                continue
            try:
                curves_dict = {}
                for name in cv.dtype.names:
                    if name == "FRAMENO":
                        continue
                    arr = cv[name]
                    # 【R190】多维通道不再整列丢弃：NMR 回波 / T2 谱 / 直方图 /
                    # 扫描波 / 成像阵列是 DLIS 的核心内容，旧逻辑跳过多维通道导致
                    # "读取任何 DLIS 文件"时二维资料静默消失。现按逐行 1D 数组存入
                    # object 列（LAS 2.0 导出自动跳过数组列，DLIS 回写保留维度）。
                    if getattr(arr, "ndim", 0) != 1:
                        rows = _array_column_values(arr)
                        if rows is None:
                            continue
                        curves_dict[name] = _rows_to_object_col(rows)
                        _n_array_channels += 1
                        _array_names.append(str(name))
                        continue
                    curves_dict[name] = arr
                if not curves_dict:
                    continue
                df = pd.DataFrame(curves_dict)
            except Exception as _fe:
                # 【R58】帧构造失败必须留痕：此前 except: continue 会让整帧
                # 曲线无声消失（SPS-108 声波帧即如此），故障现场无从追查。
                _n_frame_fail += 1
                if _n_frame_fail <= 3:
                    import traceback as _tb
                    print("[DlisTool] 帧转 DataFrame 失败，该帧曲线被跳过: %s"
                          % _fe)
                    _tb.print_exc(limit=2)
                continue
            if len(df):
                frames_data.append(df)

    _LAST_PARSE_STATS.clear()
    _LAST_PARSE_STATS.update({
        'logical_files': _n_logical, 'frames': _n_frames,
        'array_channels': _n_array_channels, 'array_names': _array_names,
        'frame_failures': _n_frame_fail, 'parsed_frames': len(frames_data),
    })
    if _n_array_channels or _n_frame_fail:
        print("[DlisTool] 帧解析统计: 逻辑文件 %d, 帧 %d, 保留二维通道 %d, "
              "整帧失败 %d, 成功帧 %d" % (_n_logical, _n_frames,
                                      _n_array_channels, _n_frame_fail,
                                      len(frames_data)))

    if not frames_data:
        return pd.DataFrame()

    if len(frames_data) == 1:
        df = frames_data[0]
    else:
        # 多 frame 合并（找出 depth/md 列做对齐主键）
        def _depth_col(d: pd.DataFrame) -> Optional[str]:
            for cand in ("DEPTH", "depth", "MD", "md", "DEPT", "z"):
                if cand in d.columns:
                    return cand
            return None

        depth_cols = [_depth_col(d) for d in frames_data]
        has_depth = all(c is not None for c in depth_cols)
        if has_depth:
            # 【2026-11 修复】基准帧不再取"行数最多"的帧（密集 NMR/声波帧
            # 采样极细、行数远超常规测井帧，会反客为主把输出拉到数十万行、
            # 且常规曲线被稀疏并到该细网格）。改为取"核心测井曲线覆盖最多"
            # 的帧作基准（通常是常规测井主曲线帧：GR/RHOB/NPOR/CAL/RT），
            # 输出保持常规测井深度网格，其余帧（声波/元素/NMR）并回该网格。
            _core = ('GR', 'RHOB', 'DEN', 'CNL', 'NPOR', 'CAL', 'RT', 'PE',
                     'DEPTH', 'MD', 'DEPT')
            def _core_score(d):
                cols = set(str(c).upper() for c in d.columns)
                return sum(1 for c in _core if c in cols)
            base_i = max(range(len(frames_data)),
                         key=lambda i: _core_score(frames_data[i]))
            base = frames_data[base_i].sort_values(depth_cols[base_i]).reset_index(drop=True)
            base_dep = depth_cols[base_i]
            for i, df_i in enumerate(frames_data):
                if i == base_i:
                    continue
                key = depth_cols[i]
                df_s = df_i.rename(columns={key: base_dep}).sort_values(base_dep)
                extra_cols = [c for c in df_s.columns
                              if c != base_dep and c not in base.columns]
                if extra_cols:
                    # 【2026-11 修复】merge_asof 加容差：避免被合并帧（如声波
                    # 帧）深度范围不覆盖基帧时，把所有基帧点外推成端点常数。
                    # 容差取基帧深度步长中位数的 5 倍（留足插值余量），超出
                    # 容差的点得 NaN —— 物理上即"该深度无此曲线"，由下游 NA
                    # 容错处理，而非伪造常数。
                    _step = pd.Series(base[base_dep]).diff().median()
                    _tol = float(_step) * 5.0 if pd.notna(_step) and _step > 0 else None
                    base = pd.merge_asof(
                        base,
                        df_s[[base_dep] + extra_cols].drop_duplicates(base_dep),
                        on=base_dep, direction="nearest", tolerance=_tol)
            df = base
        else:
            df = pd.concat(frames_data, ignore_index=True)

    # 深度列置顶（统一叫 DEPTH）
    for cand in ("DEPTH", "depth", "MD", "md", "DEPT", "z"):
        if cand in df.columns and cand != "DEPTH":
            df = df.rename(columns={cand: "DEPTH"})
            break
    # 深度列转数值、去重复
    if "DEPTH" in df.columns:
        df["DEPTH"] = pd.to_numeric(df["DEPTH"], errors="coerce")
        df = df.sort_values("DEPTH").reset_index(drop=True)
    return df


# ────────────── LAS 构造 ────────────── #
def _dataframe_to_las(df: pd.DataFrame, well_info: Dict[str, Any]):
    """
    pd.DataFrame → lasio.LASFile（LAS 2.0 格式）。
    lasio 0.32 well section 标准 mnemonics:
        WELL, COMP, FLD, LOC, PROV, CNTY, STAT, CTRY, SRVC, DATE, STRT, STOP, STEP, NULL
    不在标准列表里的额外信息用 las.well.add_item() 追加 HeaderItem。
    """
    import lasio

    # _extract_well_info 返回 {'well': {...}, 'parameter': {...}} 嵌套结构；
    # lasio 的 header item 值必须是标量字符串，先扁平化成单层字典。
    ch_info = ((well_info or {}).get("parameter") or {}).get("channel_info") or {}
    flat = dict(well_info or {})
    _inner = flat.pop("well", None)
    if isinstance(_inner, dict):
        for _k, _v in _inner.items():
            flat.setdefault(_k, _v)
    _param = flat.pop("parameter", None)
    if isinstance(_param, dict):
        for _k, _v in _param.items():
            if not isinstance(_v, (dict, list)):
                flat.setdefault(_k, _v)
    for _alias, _target in (('well_name', 'well'), ('field_name', 'field'),
                            ('producer_name', 'producer')):
        if not flat.get(_target) and flat.get(_alias):
            flat[_target] = flat[_alias]
    well_info = flat

    STANDARD_ITEMS = {
        "well":      ("WELL",  "",    "井名"),
        "company":   ("COMP",  "",    "公司"),
        "field":     ("FLD",   "",    "油田"),
        "country":   ("CTRY",  "",    "国家"),
        "producer":  ("SRVC",  "",    "来源"),
        "run_nr":    ("LOC",   "",    "井/运行编号"),
    }

    las = lasio.LASFile()
    las.well.NULL.value = -9999.25

    for info_key, (mnemonic, unit, desc) in STANDARD_ITEMS.items():
        val = well_info.get(info_key) or ""
        try:
            las.well.set_item_value(mnemonic, val)
        except Exception:
            try:
                las.well[mnemonic].value = val
            except Exception:
                pass

    # lasio 0.32 SectionItems 继承 list，直接 append HeaderItem 加额外项
    try:
        from lasio import HeaderItem
        _extra_allowed = {'run_nr', 'api_number', 'uom', 'index_type',
                          'producer_name', 'field_name', 'well_name'}
        for k, v in well_info.items():
            if k in STANDARD_ITEMS or k not in _extra_allowed or isinstance(v, (dict, list)):
                continue
            try:
                las.well.append(HeaderItem(str(k).upper()[:8], str(v), "", k))
            except Exception:
                pass
    except Exception:
        pass

    # 深度（lasio 0.32 的 index 是只读 property，取第一列曲线；
    # 因此必须把 DEPTH 作为第一条 curve 写入，单位取 DLIS channel_info）。
    if "DEPTH" in df.columns:
        dep = df["DEPTH"].to_numpy(dtype=float)
        las.well.STRT.value = float(dep[0]) if len(dep) else 0.0
        las.well.STOP.value = float(dep[-1]) if len(dep) else 0.0
        if len(dep) > 1:
            step = float(np.median(np.diff(dep)))
            las.well.STEP.value = round(step, 6)
        dep_unit = str((ch_info.get("DEPTH") or {}).get("unit", "") or "m")
        try:
            las.append_curve("DEPTH", dep, dep_unit, "DEPTH")
        except Exception:
            pass

    # 曲线（lasio 0.32 签名：append_curve(mnemonic, data, unit='', descr='')）
    # LAS 2.0 只支持一维标量曲线：二维通道（T2 谱/成像阵列）自动跳过，
    # 这些内容随 DLIS 文件保留，不会出现 "ndarray 无法转 float" Whole-frame 失败。
    for col in df.columns:
        if col == "DEPTH":
            continue
        s = df[col]
        if _is_array_column(s):
            continue
        try:
            arr = s.to_numpy(dtype=float)
        except (TypeError, ValueError):
            continue
        arr = np.where(np.isfinite(arr), arr, np.nan)
        meta = ch_info.get(str(col)) or {}
        unit, desc = str(meta.get("unit", "") or ""), str(meta.get("description", "") or "")
        try:
            las.append_curve(col, arr, unit, desc)
        except Exception:
            pass

    return las


# ═══════════════════════════════════════════════════════════════════════════ #
class DlisTool:
    """DLIS 文件读取 / 曲线偏移 / 多格式导出。"""

    CONFIG_FILENAME = "dlis_config.json"
    DEFAULT_CONFIG: Dict[str, Any] = {
        "default_format": "las",
        "batch_curve": "",
        "batch_offset": None,
        "last_in_dir": "",
        "last_out_dir": "",
    }

    def __init__(self, config_path: Optional[str] = None):
        self._config_path = Path(config_path) if config_path else (
            Path(__file__).resolve().parent / self.CONFIG_FILENAME)
        self.config: Dict[str, Any] = dict(self.DEFAULT_CONFIG)
        self.load_config()

        self.df: Optional[pd.DataFrame] = None
        self._original_df: Optional[pd.DataFrame] = None
        self.info: Dict[str, Any] = {}
        self._source_path: Optional[str] = None
        self.diagnostics: Dict[str, Any] = {}

    # ──────── 配置 ──────── #
    def load_config(self) -> None:
        if self._config_path.exists():
            try:
                with open(self._config_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                self.config.update(loaded)
            except Exception:
                pass

    def save_config(self) -> None:
        self._config_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self._config_path, "w", encoding="utf-8") as f:
            json.dump(self.config, f, ensure_ascii=False, indent=2)

    # ──────── 核心操作 ──────── #
    def load_dlis(self, fp: str) -> Tuple[pd.DataFrame, Dict[str, Any]]:
        fp = str(fp)
        if not os.path.isfile(fp):
            raise FileNotFoundError(fp)
        pf, logical_files = _load_logical_files(fp)
        try:
            df = _frames_to_dataframe(logical_files)
            info = _extract_well_info(logical_files)
        finally:
            if pf is not None:
                try:
                    pf.close()
                except Exception:
                    pass
        self.df = df
        self._original_df = df.copy(deep=True)
        self.info = info
        self._source_path = fp
        self.diagnostics = dict(_LAST_PARSE_STATS)
        self.diagnostics['source'] = fp
        self.diagnostics['depth_col'] = 'DEPTH' if 'DEPTH' in df.columns else ''
        return df, info

    # ──────── 曲线编辑 ──────── #
    def _require_df(self) -> pd.DataFrame:
        if self.df is None:
            raise RuntimeError("请先 load_dlis()")
        return self.df

    def _check_curve(self, curve_name: str) -> None:
        df = self._require_df()
        if curve_name not in df.columns:
            raise KeyError(f"曲线不存在: {curve_name}，可用: {list(df.columns)}")

    def modify_curve(self, curve_name: str, fn: Callable[[np.ndarray], np.ndarray]) -> None:
        """对 df[curve_name] 整体应用变换 fn(arr) → new_arr（原地修改）。

        一维曲线传 1D float 数组；二维通道（数组列）传 (n_depth, dim) 2D float 数组，
        因此 `lambda a: a + v` / `lambda a: a * k` 对两者都成立。
        """
        self._check_curve(curve_name)
        df = self._require_df()
        s = df[curve_name]
        if _is_array_column(s):
            mat = np.vstack([np.asarray(x, dtype=float) for x in s.to_numpy()])
            new = np.asarray(fn(mat), dtype=float)
            if new.shape != mat.shape:
                raise ValueError(f"数组列变换后维度变化: {mat.shape} → {new.shape}")
            df[curve_name] = _rows_to_object_col(new)
        else:
            arr = s.to_numpy(dtype=float)
            new = np.asarray(fn(arr), dtype=float)
            if new.shape != arr.shape:
                raise ValueError(f"曲线变换后长度变化: {arr.shape} → {new.shape}")
            df[curve_name] = new

    def rename_curve(self, old: str, new: str) -> None:
        """重命名曲线（深度列 DEPTH 不参与重命名）。"""
        self._check_curve(old)
        if old == 'DEPTH':
            raise ValueError('深度列不可重命名')
        new = str(new).strip()
        if not new:
            raise ValueError('新曲线名不能为空')
        if new in self._require_df().columns:
            raise ValueError(f'曲线已存在: {new}')
        self._require_df().rename(columns={old: new}, inplace=True)
        # 原始值快照同步跟随，否则重命名后「恢复原值」会静默失效
        if self._original_df is not None and old in self._original_df.columns:
            self._original_df.rename(columns={old: new}, inplace=True)
        # 曲线单位/描述同步跟随，避免导出 LAS 后单位丢失
        ch_info = ((self.info.get('parameter') or {}).get('channel_info') or {})
        if old in ch_info:
            ch_info[new] = ch_info.pop(old)

    def delete_curve(self, curve_name: str) -> None:
        """删除曲线（深度列不可删除）。"""
        self._check_curve(curve_name)
        if curve_name == 'DEPTH':
            raise ValueError('深度列不可删除')
        self._require_df().drop(columns=[curve_name], inplace=True)
        if self._original_df is not None and curve_name in self._original_df.columns:
            self._original_df.drop(columns=[curve_name], inplace=True)

    def set_curve(self, curve_name: str, values) -> None:
        """整列替换曲线：支持标量、等长序列或逐行数组。"""
        self._check_curve(curve_name)
        df = self._require_df()
        n = len(df)
        if np.isscalar(values):
            df[curve_name] = np.full(n, float(values))
        elif isinstance(values, (np.ndarray, pd.Series, list, tuple)) and len(values) == n:
            df[curve_name] = list(values)
        else:
            raise ValueError(f"替换值长度需等于深度点数 {n}")

    def depth_shift(self, delta: float) -> None:
        """整体深度平移（采样步长不变，深度列 +delta）；用于校正深度漂移。"""
        df = self._require_df()
        if 'DEPTH' not in df.columns:
            raise RuntimeError('该 DLIS 无 DEPTH 深度列，无法平移')
        self.modify_curve('DEPTH', lambda a: a + float(delta))

    def restore_curve(self, curve_name: str) -> None:
        """把单条曲线恢复为刚读入时的原始值。"""
        self._check_curve(curve_name)
        if self._original_df is None or curve_name not in self._original_df.columns:
            raise ValueError(f'曲线 {curve_name} 无原始值快照可恢复')
        self._require_df()[curve_name] = self._original_df[curve_name].values

    def curve_summary(self, curve_name: str) -> Dict[str, Any]:
        """曲线统计：数点、有效/空值、极值/均值、维度与单位。"""
        self._check_curve(curve_name)
        s = self._require_df()[curve_name]
        meta = ((self.info.get('parameter') or {}).get('channel_info') or {}).get(curve_name) or {}
        if _is_array_column(s):
            mats = [np.asarray(x, dtype=float) for x in s.to_numpy()
                    if x is not None and not (np.isscalar(x) and pd.isna(x))]
            a = np.vstack(mats) if mats else np.empty((0, 0))
            return {'name': curve_name, 'kind': '2D', 'rows': int(len(s)),
                    'valid': int(len(mats)), 'dim': int(a.shape[1]) if a.ndim == 2 else 0,
                    'min': float(np.nanmin(a)) if a.size else None,
                    'max': float(np.nanmax(a)) if a.size else None,
                    'unit': str(meta.get('unit', '') or ''),
                    'description': str(meta.get('description', '') or '')}
        a = pd.to_numeric(s, errors='coerce').to_numpy(dtype=float)
        return {'name': curve_name, 'kind': '1D', 'rows': int(len(a)),
                'valid': int(np.isfinite(a).sum()),
                'min': float(np.nanmin(a)) if np.isfinite(a).any() else None,
                'max': float(np.nanmax(a)) if np.isfinite(a).any() else None,
                'mean': float(np.nanmean(a)) if np.isfinite(a).any() else None,
                'unit': str(meta.get('unit', '') or ''),
                'description': str(meta.get('description', '') or '')}

    # ──────── 导出 ──────── #
    def save_dlis(self, fp: str) -> None:
        """
        把当前 df（含 modify_curve 的偏移）写回全新 DLIS 文件。
        优先用 dliswriter 真实回写；失败则 fallback 到原文件副本（并提示）。
        """
        if self.df is None:
            raise RuntimeError("请先 load_dlis()")

        # ── dliswriter 真实回写（不静默退化成原文件副本：那会丢掉已做的修改）──
        try:
            self._write_dlis_via_dliswriter(fp)
            return
        except ImportError as e:
            raise RuntimeError(
                "写回 DLIS 需要 dliswriter（pip install dliswriter）；"
                "为避免保存未修改的原文件副本，已中止写盘") from e

    def _write_dlis_via_dliswriter(self, fp: str) -> None:
        """用 dliswriter 把 self.df 写为全新 DLIS 文件。"""
        import dliswriter

        dlis = dliswriter.DLISFile()
        lf = dlis.add_logical_file()

        # Origin（dliswriter 要求至少一个）
        _w = self.info.get("well") or {}
        well = (_w.get("well_name") if isinstance(_w, dict) else None) \
            or self.info.get("well_name") or self.info.get("name") or "UNKNOWN"
        field = ((_w.get("field_name") if isinstance(_w, dict) else None)
                 or self.info.get("field") or self.info.get("field_name") or "")
        company = ((_w.get("company") if isinstance(_w, dict) else None)
                   or self.info.get("company") or self.info.get("producer") or "")
        try:
            lf.add_origin("ORIGIN", well_name=str(well), field_name=str(field),
                          company=str(company))
        except Exception:
            try:
                lf.add_origin("ORIGIN", well_name=str(well))
            except Exception:
                pass

        # 找深度列（作为 Frame index + spacing）
        dep_col = None
        for cand in ("DEPTH", "DEPT", "MD", "md", "depth", "z", "Z"):
            if cand in self.df.columns:
                dep_col = cand
                break

        # 构造 Channel（所有 df.columns，不含 FRAMENO）
        channels = []
        index_type = "BOREHOLE-DEPTH" if dep_col else None
        _used_names = set()

        name_map: Dict[str, str] = {}

        def _uniq_name(col_name):
            """DLIS mnemonic ≤8 字符；截断撞名时追加 3 位序号，避免通道重复。"""
            base = str(col_name).strip().replace(' ', '_')[:8] or 'CURVE'
            if base not in _used_names:
                _used_names.add(base)
                name_map[str(col_name)] = base
                return base
            for i in range(1, 1000):
                cand = (base[:5] + '%03d' % i)[:8]
                if cand not in _used_names:
                    _used_names.add(cand)
                    name_map[str(col_name)] = cand
                    return cand
            name_map[str(col_name)] = base
            return base

        _dep_name = _uniq_name(dep_col) if dep_col else None
        for col in self.df.columns:
            if col.upper() == "FRAMENO":
                continue
            # 【R144】二维/数组曲线（NMR T2、阵列电阻率等）保留维度；
            # 不再一律 to_numpy(dtype=float) 把 object 数组压扁/报错。
            raw = self.df[col].to_numpy()
            arr = _json_array_col_to_2d(raw)
            if arr is None and raw.ndim == 1 and raw.dtype == object:
                _elems = []
                _is_array_col = True
                for x in raw:
                    if x is None or (isinstance(x, float) and np.isnan(x)):
                        continue
                    if not isinstance(x, (list, tuple, np.ndarray)):
                        _is_array_col = False
                        break
                    _e = np.asarray(x, dtype=float)
                    if _e.ndim != 1:
                        _is_array_col = False
                        break
                    _elems.append(_e)
                if _is_array_col and _elems:
                    _lens = {len(e) for e in _elems}
                    if len(_lens) == 1:
                        _m = _lens.pop()
                        arr = np.full((len(raw), _m), np.nan, dtype=float)
                        _valid = [i for i, x in enumerate(raw)
                                  if x is not None and not (
                                      isinstance(x, float) and np.isnan(x))]
                        for _j, _i in enumerate(_valid):
                            arr[_i] = np.asarray(raw[_i], dtype=float)
            if arr is None:
                try:
                    arr = raw.astype(float)
                except Exception:
                    continue
            arr = np.where(np.isfinite(arr), arr, np.nan)
            _nm = _dep_name if (dep_col and col == dep_col) else _uniq_name(col)
            try:
                ch = lf.add_channel(_nm, data=arr)
                channels.append(ch)
            except Exception:
                # 极个别 mnemonic / dtype 不兼容：跳过，不拖垮整份 DLIS
                continue

        if not channels:
            raise RuntimeError("没有可用的曲线写入 DLIS")

        # Frame
        spacing = None
        if dep_col and len(self.df) > 1:
            spacing = float(np.median(np.diff(self.df[dep_col].dropna())))
            if not np.isfinite(spacing) or spacing <= 0:
                spacing = None
        try:
            lf.add_frame("FRAME", channels=channels,
                         index_type=index_type, spacing=spacing)
        except TypeError:
            lf.add_frame("FRAME", channels=channels, index_type=index_type)

        # 写文件
        dlis.write(str(fp))
        self.diagnostics['name_map'] = name_map
        print(f"[DlisTool] DLIS 已写回（dliswriter）: {fp}  （{len(channels)} 条曲线）")

    def export_las(self, fp: str) -> None:
        """导出 LAS 文件。lasio 0.32 write 在某些场景有 bug，fallback 到手动 LAS 2.0 文本。"""
        if self.df is None:
            raise RuntimeError("请先 load_dlis()")
        try:
            las = _dataframe_to_las(self.df, self.info)
            try:
                las.write(fp, version=1.2)
            except TypeError:
                las.write(fp)
            return
        except Exception:
            pass
        # ── fallback: 手动拼 LAS 2.0 文本 ──
        self._export_las_text(fp)

    def _export_las_text(self, fp: str) -> None:
        """最简 LAS 2.0 文本（lasio 不可用时的兜底）。"""
        if self.df is None:
            return
        with open(fp, "w", encoding="utf-8") as f:
            f.write("~Version Information\n")
            f.write("VERS                          2.0 : CWLS LOG ASCII STANDARD - VERSION 2.0\n")
            f.write("WRAP                           NO : ONE LINE PER DEPTH STEP\n")
            f.write("~Well Information\n")
            f.write("STRT                           %.6f : START DEPTH\n" % float(self.df["DEPTH"].iloc[0])
                    if "DEPTH" in self.df.columns else 0)
            f.write("STOP                           %.6f : STOP DEPTH\n" % float(self.df["DEPTH"].iloc[-1])
                    if "DEPTH" in self.df.columns else 0)
            if "DEPTH" in self.df.columns and len(self.df) > 1:
                step = float(self.df["DEPTH"].diff().dropna().median())
                f.write("STEP                           %.6f : STEP\n" % step)
            f.write("NULL                         -9999.2500 : NULL VALUE\n")
            _w = self.info.get("well") or {}
            _wn = (_w.get("well_name") if isinstance(_w, dict) else None) \
                or self.info.get("well_name") or "UNKNOWN"
            _comp = (_w.get("company") if isinstance(_w, dict) else None) \
                or self.info.get("company") or ""
            _fld = (_w.get("field_name") if isinstance(_w, dict) else None) \
                or self.info.get("field") or ""
            f.write("WELL                           %s : WELL NAME\n" % _wn)
            f.write("COMP                           %s : COMPANY\n" % _comp)
            f.write("FLD                            %s : FIELD\n" % _fld)
            f.write("SRVC                           %s : SERVICE COMPANY\n" %
                    (self.info.get("producer") or ""))
            f.write("~Curve Information\n")
            col_info = []
            if "DEPTH" in self.df.columns:
                col_info.append(("DEPTH", "", "DEPTH"))
            for col in self.df.columns:
                if col != "DEPTH" and not _is_array_column(self.df[col]):
                    col_info.append((col, "", col))
            for mn, unit, desc in col_info:
                f.write("%-8s  %-8s  %s\n" % (mn[:8], (unit or "")[:8], desc))
            f.write("~Ascii\n")
            for _, row in self.df.iterrows():
                parts = []
                for col, _, _ in col_info:
                    v = row[col]
                    if pd.isna(v):
                        parts.append("-9999.25")
                    else:
                        parts.append("%.6f" % float(v))
                f.write(" ".join(parts) + "\n")

    def _export_flat(self) -> pd.DataFrame:
        """CSV / XLSX 用：数组列序列化为紧凑 JSON，避免 ndarray 无法单元格化。"""
        df = self._require_df().copy()
        for col in df.columns:
            if _is_array_column(df[col]):
                df[col] = df[col].map(_array_to_json)
        return df

    def export_csv(self, fp: str) -> None:
        if self.df is None:
            raise RuntimeError("请先 load_dlis()")
        self._export_flat().to_csv(fp, index=False)

    def export_xlsx(self, fp: str) -> None:
        if self.df is None:
            raise RuntimeError("请先 load_dlis()")
        self._export_flat().to_excel(fp, index=False, engine="openpyxl")

    # ──────── 批量 ──────── #
    def batch_convert(
        self,
        in_dir: str,
        out_dir: str,
        fmt: str = "las",
        curve_name: Optional[str] = None,
        offset: Optional[float] = None,
    ) -> Tuple[List[str], List[Tuple[str, str]]]:
        """
        批量转换：遍历 in_dir 下所有 .dlis / .DLIS 文件。
        succ: 成功输出文件的绝对路径列表
        fail: [(源文件, 错误信息)] 列表
        """
        in_dir = Path(in_dir)
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)

        succ: List[str] = []
        fail: List[Tuple[str, str]] = []

        if fmt not in ("las", "csv", "xlsx", "dlis"):
            raise ValueError(f"不支持的输出格式: {fmt}（las / csv / xlsx / dlis）")

        for src in sorted(in_dir.rglob("*")):
            if src.suffix.lower() != ".dlis":
                continue
            try:
                df, info = self.load_dlis(str(src))
                if curve_name and curve_name in df.columns and offset is not None:
                    self.modify_curve(curve_name, lambda arr: arr + float(offset))

                stem = src.stem
                if fmt == "las":
                    out = out_dir / f"{stem}.las"
                    self.export_las(str(out))
                elif fmt == "csv":
                    out = out_dir / f"{stem}.csv"
                    self.export_csv(str(out))
                elif fmt == "xlsx":
                    out = out_dir / f"{stem}.xlsx"
                    self.export_xlsx(str(out))
                else:  # dlis
                    out = out_dir / f"{stem}.dlis"
                    self.save_dlis(str(out))
                succ.append(str(out))
            except Exception as e:
                fail.append((str(src), str(e)))

        return succ, fail
