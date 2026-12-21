import numpy as np
import pandas as pd
from scipy import ndimage
from scipy.ndimage import binary_dilation, binary_erosion
from skimage import filters, measure
from skimage.segmentation import watershed
from skimage.feature import canny
from skimage.morphology import remove_small_objects, closing, opening
import os
from pathlib import Path
import logging
import cv2

# 配置日志
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)


from imaging_image_utils import (  # noqa: F401  (R150 共用原语，保留再导出)
    build_fullbore_image, detect_breakouts, normalize_image, pick_dips,
)

_NGI_ARMS = 'ABCDEFGH'



def _read_omri_dlis(file_path):
    """R170b: OMRI（油基泥浆 6 极板电阻率成像）DLIS 定向读取。

    OMIT1..6 各为 (6,) 方位微电阻率（ohmm），共 6×6=36 方位；-999.25 与
    非正电阻率置 NaN（对数域，缺失由 preprocess 中位数填补）。
    返回 DataFrame：MD + OMRI_A_000..OMRI_F_005。
    """
    from dlisio import dlis
    pads = 'ABCDEF'
    primary = 'OMIT'
    target = None
    with dlis.load(str(file_path)) as files:
        # R168b: dlisio 懒加载句柄随 with 退出关闭，curves() 必须在块内完成
        for logical in files:
            for frame in logical.frames:
                names = {c.name: c for c in frame.channels}
                if all('%s%d' % (primary, i + 1) in names for i in range(6)):
                    target = (frame, names)
                    break
            if target:
                break
        if not target:
            raise ValueError('DLIS 中未找到 OMIT1..6 成像通道（非 OMRI 数据）')
        frame, chans = target
        depth_ch = next((chans[n] for n in ('TDEP', 'DEPT', 'DEPTH', 'MD')
                         if n in chans), None)
        if depth_ch is None:
            raise ValueError('OMRI 帧中未找到深度通道')
        depth = _depth_to_m_mri(depth_ch.curves(),
                                getattr(depth_ch, 'units', '') or '')
        cols = {}
        for ai, arm in enumerate(pads):
            ch = chans['%s%d' % (primary, ai + 1)]
            arr = np.asarray(ch.curves(), dtype=float)
            if arr.ndim == 1:
                arr = arr[:, None]
            arr = arr.reshape(len(depth), -1)
            arr[arr <= -900] = np.nan
            arr[arr <= 0] = np.nan
            for j in range(arr.shape[1]):
                vals = arr[:, j]
                with np.errstate(invalid='ignore'):
                    vals = np.log10(np.where(np.isfinite(vals), vals, np.nan))
                cols['OMRI_%s_%03d' % (arm, j)] = vals
        df = pd.DataFrame(cols)
        df.insert(0, 'MD', depth)
        order = np.argsort(depth)
        df = df.iloc[order].reset_index(drop=True)
        logger.info('OMRI 读取：%d 点 × %d 方位',
                    len(df), df.shape[1] - 1)
        # R172: 捕获方位/井斜通道
        ori = {}
        for n in ('P1AZ', 'AZI1', 'P1NO', 'HAZI', 'HAZIM', 'DEVI', 'RB', 'DDEV', 'AZIM'):
            ch = chans.get(n)
            if ch is None:
                continue
            try:
                v = np.asarray(ch.curves(), dtype=float)
            except Exception:
                continue
            if v.ndim == 1 and v.size == len(depth):
                # R176: OMRI 原始帧可能深度递减，必须与排序后的图像同序。
                ori[n] = v[order]
        if ori:
            logger.info('OMRI 方位通道：%s', ','.join(sorted(ori)))
        return df, ori

def _depth_to_m_mri(depth, unit):
    """R168: 按通道单位把深度换算为米。"""
    u = str(unit or '').upper()
    if 'FT' in u or 'FOOT' in u:
        return np.asarray(depth, dtype=float) * 0.3048
    if 'IN' in u:
        factor = 0.1 * 0.0254 if '0.1' in u else 0.0254
        return np.asarray(depth, dtype=float) * factor
    return np.asarray(depth, dtype=float)


def _read_ngi_dlis(file_path):
    """R168: NGI（8 臂 × 24 方位微电阻率成像）DLIS 定向读取。

    优先取校准电阻率 ZTBC_A..H（ohm.m，24 方位 bin），缺失时回退幅度
    ZBAM_A..H（kohm）；深度 TDEP 按单位换算并升序排列，-999.25 与非正
    电阻率置 NaN（对数域处理）。返回 DataFrame：MD + NGI_A_000..NGI_H_023。
    """
    from dlisio import dlis
    primary, fallback = 'ZTBC', 'ZBAM'
    target, prefix = None, None
    found_primary = False
    with dlis.load(str(file_path)) as files:
        # R168b: dlisio 懒加载文件句柄随 with 退出关闭，curves() 必须在块内完成
        for logical in files:
            for frame in logical.frames:
                names = {c.name: c for c in frame.channels}
                if all('%s_%s' % (primary, arm) in names for arm in _NGI_ARMS):
                    target, prefix = (frame, names), primary
                    found_primary = True
                    break
                if (prefix is None and target is None
                        and all('%s_%s' % (fallback, arm) in names for arm in _NGI_ARMS)):
                    target, prefix = (frame, names), fallback
            if found_primary:
                break
        if not target:
            raise ValueError('DLIS 中未找到 NGI 成像通道（ZTBC_A..H / ZBAM_A..H）')
        frame, chans = target
        depth_ch = next((chans[n] for n in ('TDEP', 'DEPT', 'DEPTH', 'MD')
                         if n in chans), None)
        if depth_ch is None:
            raise ValueError('NGI 帧中未找到深度通道')
        depth = _depth_to_m_mri(depth_ch.curves(), getattr(depth_ch, 'units', ''))

        arms = []
        for arm in _NGI_ARMS:
            arr = np.asarray(chans['%s_%s' % (prefix, arm)].curves(), dtype=float)
            if arr.ndim == 1:
                arr = arr[:, None]
            arms.append(arr)
        img = np.concatenate(arms, axis=1)
        if img.shape[0] != len(depth):
            raise ValueError('NGI 图像行数与深度不一致')

        mask = np.isfinite(depth)
        depth, img = depth[mask], img[mask]
        order = np.argsort(depth)
        depth, img = depth[order], img[order]
        img[img <= -999.0] = np.nan  # DLIS 死值
        if prefix == primary:
            img = np.where(img > 0, np.log10(img), np.nan)
            # R176: 保留无效按钮为 NaN；禁止用全井中位数填补，否则制造
            # 垂直假条带并掩盖电极/极板失效。显示层统一以中灰表示无效。

        cols = {'MD': depth}
        for ai, arm in enumerate(_NGI_ARMS):
            for j in range(arms[ai].shape[1]):
                cols['NGI_%s_%03d' % (arm, j)] = img[:, ai * arms[ai].shape[1] + j]
        logger.info('NGI 定向读取：%d 点 × 8臂×%d方位（%s，深度 %.1f-%.1f m，%s）',
                    len(depth), arms[0].shape[1], prefix,
                    depth[0], depth[-1], 'log10(ohm.m)' if prefix == primary else 'kohm')
        # R172: 捕获方位/井斜通道（逐行真方位供产状与崩落换算）
        ori = {}
        for n in ('P1AZ', 'AZI1', 'P1NO', 'HAZI', 'HAZIM', 'DEVI', 'RB', 'DDEV', 'AZIM'):
            ch = chans.get(n)
            if ch is None:
                continue
            try:
                v = np.asarray(ch.curves(), dtype=float)
            except Exception:
                continue
            if v.ndim == 1 and v.size == len(depth):
                ori[n] = v[mask][order]
        if ori:
            logger.info('NGI 方位通道：%s', ','.join(sorted(ori)))
        return pd.DataFrame(cols), ori


def _read_fmi_dlis(file_path):
    """R178: Schlumberger FMI 四极板按钮阵列读取。

    1B 帧 BCEGA1..BCEGD4 已做增益/EMEX 校正，每通道 12 方位，
    4 极板 x 4 行 x 12 = 192 方位。数值为对数电阻率域，保留无效按钮。
    真方位/井斜/速度由 _read_dlis_aux 从 60B/10B/15B 跨帧插值。
    """
    from dlisio import dlis
    pads = 'ABCD'
    names_wanted = ['BCEG%s%d' % (p, r) for p in pads for r in range(1, 5)]
    target = None
    with dlis.load(str(file_path)) as files:
        for logical in files:
            for frame in logical.frames:
                chans = {c.name: c for c in frame.channels}
                if all(n in chans for n in names_wanted):
                    target = (frame, chans)
                    break
            if target:
                break
        if not target:
            raise ValueError('DLIS 中未找到 FMI 按钮通道 BCEGA1..BCEGD4')
        frame, chans = target
        dep_ch = next((chans[n] for n in ('TDEP', 'DEPT', 'DEPTH', 'MD') if n in chans), None)
        if dep_ch is None:
            raise ValueError('FMI 帧中未找到深度通道')
        depth = _depth_to_m_mri(dep_ch.curves(), getattr(dep_ch, 'units', '') or '')
        cols = {'MD': depth}
        offset = 0
        for pad in pads:
            for row in range(1, 5):
                arr = np.asarray(chans['BCEG%s%d' % (pad, row)].curves(), dtype=float)
                if arr.ndim == 1:
                    arr = arr[:, None]
                arr = arr.reshape(len(depth), -1).copy()
                arr[~np.isfinite(arr) | (arr <= -900)] = np.nan
                for j in range(arr.shape[1]):
                    cols['FMI_%s_%03d' % (pad, offset + j)] = arr[:, j]
                offset += arr.shape[1]
        df = pd.DataFrame(cols)
        order = np.argsort(depth)
        df = df.iloc[order].reset_index(drop=True)
        logger.info('FMI 定向读取：%d 点 × 4极板×4行×12方位（深度 %.1f-%.1f m，log10(ohm.m)）',
                    len(df), float(df.MD.iloc[0]), float(df.MD.iloc[-1]))
        return df, {}


class MicroresistivityImagingProcessor:
    """微电阻率成像处理器"""
    
    def __init__(self, config=None):
        """初始化处理器"""
        self.config = config or self._get_default_config()
        self.data = None
        self.processed_data = None
        self.results = {}
        self.output_dir = Path(self.config.get('output_dir', 'output/microresistivity'))
        self.output_dir.mkdir(parents=True, exist_ok=True)
    
    def _get_default_config(self):
        """获取默认配置"""
        return {
            'output_dir': 'output/microresistivity',
            'resistivity_threshold': 0.5,  # 相对阈值
            'min_pore_size': 5,  # 最小孔隙尺寸（像素）
            'min_fracture_length': 10,  # 最小裂缝长度（像素）
            'sigma': 2,  # 高斯滤波标准差
            'canny_sigma': 1,  # Canny边缘检测标准差
            'closing_kernel_size': 3,  # 闭运算核大小
            'opening_kernel_size': 2,  # 开运算核大小
            'porosity_calculation_method': 'area_fraction',  # 孔隙度计算方法
            'min_area': 50,  # 最小面积阈值
            'vug_area_threshold': 200,  # 溶孔面积阈值
            'vug_elongation_threshold': 0.5,  # 溶孔细长度阈值
            'fracture_elongation_threshold': 0.7,  # 裂缝细长度阈值
            'fracture_abs_threshold': 0.20,  # R183: 2D 裂缝低阻绝对阈值（动态图 0-1）
            'fracture_max_width': 8,  # R183: 裂缝最大井周宽度（列），排除连片层理
            'fracture_vertical_kernel': 5,  # R183: 纵向闭运算核（连接断续裂缝）
            # R150: Techlog 式成像处理参数
            'num_pads': 8, 'pad_gap': 0, 'borehole_diameter': 0.216,
            'image_normalization': 'dynamic', 'dynamic_window': 80,
            'azimuth_offset_deg': 0.0, 'dip_min_quality': 1.25,
            'breakout_dark_threshold': 0.3, 'breakout_min_score': 0.45,
            'image_depth_step': 0.00254,
            'pad_order': None, 'seam_blend_columns': 0,
            'orient_to_north': True,
            # R172: 构造倾角估计滑窗与成果命名
            'regional_dip_window_m': 20.0,
            'well_name': 'FMI',
        }
    
    def load_data(self, file_path):
        """加载微电阻率成像数据"""
        try:
            file_path = Path(file_path)
            file_ext = file_path.suffix.lower()
            
            logger.info(f"正在加载微电阻率成像数据: {file_path}")
            
            if file_ext == '.dlis':
                # R168: NGI 定向读取；R170b: OMRI（油基 6 极板）回退
                try:
                    df, ori = _read_ngi_dlis(file_path)
                except ValueError:
                    try:
                        df, ori = _read_omri_dlis(file_path)
                    except ValueError:
                        df, ori = _read_fmi_dlis(file_path)
                # R178: 极板数由实际通道契约决定，不能沿用默认 8 极板。
                if any(str(c).startswith('FMI_') for c in df.columns):
                    self.config['num_pads'] = 4
                    self._pad_az_channel = 'P1NO_FBST'
                elif any(str(c).startswith('OMRI_') for c in df.columns):
                    self.config['num_pads'] = 6
                else:
                    self.config['num_pads'] = 8
                self.data = df
                self._orientation = ori or {}
                # R176: 成像帧之外的 60B/10B 等帧含真方位、井斜和电缆速度，
                # 必须按深度插值到成像采样点，不能只读成像帧。
                aux = self._read_dlis_aux(file_path, df['MD'].to_numpy(dtype=float))
                self._orientation.update(aux.get('orientation', {}))
                self._aux_meta = aux.get('meta', {})
                self._regularize_depth()
                self._ngi_log = True
                logger.info(f"数据加载成功，共 {len(self.data)} 条记录")
                return self.data
            elif file_ext in ['.csv', '.las']:
                # 加载数据文件
                if file_ext == '.csv':
                    # 假设CSV格式为：深度, 极板1通道1, 极板1通道2, ..., 极板n通道m
                    self.data = pd.read_csv(file_path)
                elif file_ext == '.las':
                    try:
                        import lasio
                        las = lasio.read(file_path)
                        self.data = las.df().reset_index()
                    except ImportError:
                        logger.error("需要安装lasio库: pip install lasio")
                        return None
                
                # 按深度排序
                depth_cols = ['MD', 'DEPTH', 'Depth', 'depth']
                depth_col = next((col for col in depth_cols if col in self.data.columns), None)
                if depth_col:
                    self.data = self.data.sort_values(depth_col).reset_index(drop=True)
                    # 统一深度列名为MD
                    if depth_col != 'MD':
                        self.data = self.data.rename(columns={depth_col: 'MD'})
                
                logger.info(f"数据加载成功，共 {len(self.data)} 条记录")
                return self.data
            elif file_ext in ['.jpg', '.jpeg', '.png', '.bmp', '.tiff', '.tif']:
                # 加载图像文件，支持中文路径
                try:
                    # 使用np.fromfile和cv2.imdecode处理中文路径
                    image_data = np.fromfile(str(file_path), dtype=np.uint8)
                    self.image_data = cv2.imdecode(image_data, cv2.IMREAD_GRAYSCALE)
                    if self.image_data is None:
                        raise FileNotFoundError(f"无法加载图像，请检查路径: {file_path}")
                    logger.info(f"图像加载成功，尺寸: {self.image_data.shape}")
                    return self.image_data
                except Exception as e:
                    logger.error(f"加载图像时出错: {e}")
                    raise FileNotFoundError(f"无法加载图像，请检查路径: {file_path}")
            else:
                raise ValueError(f"不支持的文件格式: {file_ext}")
        except Exception as e:
            logger.error(f"数据加载失败: {e}")
            return None
    
    @staticmethod
    def _read_dlis_aux(file_path, depth):
        """R176: 跨帧读取速度/井斜/真方位，角度先解缠再插值。"""
        from dlisio import dlis
        wanted = ('CS', 'CVEL', 'P1AZ', 'AZI1', 'P1NO', 'P1NO_FBST', 'HAZI', 'HAZIM',
                  'INCL', 'SDEV', 'DEVI', 'DEVIM', 'ACCQ', 'MAGQ',
                  'C1', 'C2', 'FBCR', 'TENS', 'STIT')
        angle = {'P1AZ', 'AZI1', 'P1NO', 'P1NO_FBST', 'HAZI', 'HAZIM', 'RB'}
        found = {}
        with dlis.load(str(file_path)) as files:
            for logical in files:
                for frame in logical.frames:
                    chans = {str(c.name).upper(): c for c in frame.channels}
                    dep_ch = next((chans[k] for k in ('TDEP', 'DEPT', 'DEPTH', 'MD')
                                   if k in chans), None)
                    if dep_ch is None:
                        continue
                    try:
                        dd = _depth_to_m_mri(dep_ch.curves(), getattr(dep_ch, 'units', '') or '')
                        dd = np.asarray(dd, dtype=float).ravel()
                        okd = np.isfinite(dd)
                        if okd.sum() < 2:
                            continue
                        # R176: OMRI 原始帧深度递减；通道值与深度同序排序。
                        sort = np.argsort(dd[okd])
                        sorted_dd = dd[okd][sort]
                        if np.any(np.diff(sorted_dd) <= 0):
                            continue
                        for name in wanted:
                            ch = chans.get(name)
                            if ch is None:
                                continue
                            vv = np.asarray(ch.curves(), dtype=float).ravel()
                            if vv.size != dd.size:
                                continue
                            vv = vv.copy()
                            vv[~np.isfinite(vv) | (vv <= -900) | (vv >= 9999)] = np.nan
                            vv = vv[okd][sort]
                            good = np.isfinite(vv)
                            if good.sum() < 2:
                                continue
                            old = found.get(name)
                            if old is None or good.sum() > old[0].sum():
                                found[name] = (good, sorted_dd[good], vv[good],
                                               str(getattr(ch, 'units', '') or ''))
                    except Exception as exc:
                        logger.warning('辅助帧 %s 读取失败：%s', frame.name, exc)
        orientation, meta = {}, {}
        for name, (good, dd, vv, unit) in found.items():
            if name in angle:
                vv = np.rad2deg(np.interp(depth, dd, np.unwrap(np.deg2rad(vv)))) % 360.0
                orientation[name] = vv
            elif name in ('CS', 'CVEL'):
                factor = 0.3048 / 60.0 if 'FT' in unit.upper() else 1.0
                vv = np.interp(depth, dd, vv) * factor
                orientation[name] = vv
            elif name in ('ACCQ', 'MAGQ'):
                orientation[name] = np.interp(depth, dd, vv)
            else:
                orientation[name] = np.interp(depth, dd, vv)
            meta[name] = unit
        if orientation:
            logger.info('跨帧辅助通道：%s', ','.join(sorted(orientation)))
        return {'orientation': orientation, 'meta': meta}

    def _regularize_depth(self):
        """R176: 仅对非均匀深度采样重采样；速度曲线用于质检而非伪校正。"""
        if self.data is None or 'MD' not in self.data:
            return
        dep = self.data['MD'].to_numpy(dtype=float)
        if dep.size < 3:
            return
        step = np.diff(dep)
        med = float(np.median(step))
        self._processing_qc = []
        cv = float(np.std(step) / med) if med > 0 else float('inf')
        corrected = bool(med <= 0 or cv > 0.01)
        if corrected:
            target = np.arange(dep[0], dep[-1] + med * 0.5, med)
            cols = {}
            for col in self.data.columns:
                if col == 'MD':
                    continue
                v = self.data[col].to_numpy(dtype=float)
                good = np.isfinite(v)
                cols[col] = (np.interp(target, dep[good], v[good])
                             if good.sum() >= 2 else np.full(target.size, np.nan))
            self.data = pd.DataFrame(cols, index=target)
            self.data.insert(0, 'MD', target)
            for key, arr in list(getattr(self, '_orientation', {}).items()):
                self._orientation[key] = np.interp(target, dep, arr)
            dep = target
        speed = next((self._orientation[k] for k in ('CS', 'CVEL')
                      if k in getattr(self, '_orientation', {})), None)
        dev = next((self._orientation[k] for k in ('INCL', 'SDEV', 'DEVI', 'DEVIM')
                    if k in getattr(self, '_orientation', {})), None)
        self._processing_qc.append(('深度采样', '%.5f m' % med,
                                    '非均匀，已重采样' if corrected else '均匀，无需速度校正'))
        if speed is not None:
            self._processing_qc.append(('测井速度', 'P5/中位/P95=%.2f/%.2f/%.2f m/min' %
                                        tuple(np.percentile(speed, [5, 50, 95])),
                                        '速度仅作质检；深度已采样时不重复校正'))
        if dev is not None:
            self._processing_qc.append(('井斜', '中位=%.2f deg，最大=%.2f deg' %
                                        (np.median(dev), np.max(dev)),
                                        '真方位参与图像定向与产状换算'))

    def _compose_image(self):
        """R179: 电极统计均衡→保留极板原始边界/空隙→逐行真北定向。"""
        raw = self.processed_data.get('resistivity_raw',
                                      self.processed_data.get('resistivity'))
        arr = np.asarray(raw, dtype=float)
        npads = int(self.config.get('num_pads', 8))
        pl = arr.shape[1] // npads
        pads = arr[:, :npads * pl].reshape(arr.shape[0], npads, pl).copy()
        order = self.config.get('pad_order')
        if order:
            order = [str(x).upper() for x in order]
            base = 'ABCDEFGH'
            if sorted(order) == sorted(base[:npads]):
                pads = pads[:, [base.index(x) for x in order], :]
        # 只做稳健位置均衡，不按极板拉伸方差（会放大低噪声极板噪声）。
        offsets = np.nanmedian(pads, axis=2)
        fallback = float(np.nanmedian(pads))
        offsets = np.where(np.isfinite(offsets), offsets, fallback)
        pads -= (offsets - fallback)[:, :, None]
        image = pads.reshape(arr.shape[0], npads * pl)
        # R179: 不对极板接缝插值或填平；无数据处保持 NaN/空白。
        ew = 0
        # 接缝质量：边界相邻差 / 极板内相邻差（中位数），仅统计有效点。
        seam_jumps, within_jumps = [], []
        for p in range(npads - 1):
            b = (p + 1) * pl
            pair = np.abs(image[:, b] - image[:, b - 1])
            seam_jumps.append(pair[np.isfinite(pair)])
        for p in range(npads):
            lo, hi = p * pl + ew, (p + 1) * pl - ew
            if hi - lo > 1:
                delta = np.abs(np.diff(image[:, lo:hi], axis=1))
                within_jumps.append(delta[np.isfinite(delta)])
        seam_jumps = [x for x in seam_jumps if x.size]
        within_jumps = [x for x in within_jumps if x.size]
        seam_med = float(np.median(np.concatenate(seam_jumps))) if seam_jumps else np.nan
        within_med = float(np.median(np.concatenate(within_jumps))) if within_jumps else np.nan
        self.results['image_seam_jump_ratio'] = seam_med / max(within_med, 1e-12)
        self._feature_image = image.copy()
        ori = getattr(self, '_orientation', {})
        preferred = getattr(self, '_pad_az_channel', None)
        az_ch = preferred if preferred in ori else next((k for k in ('P1AZ', 'AZI1', 'P1NO', 'HAZI') if k in ori), None)
        az = np.asarray(ori[az_ch], dtype=float) if az_ch else None
        oriented = False
        if (self.config.get('orient_to_north', True) and az is not None
                and az.size == image.shape[0] and np.isfinite(az).mean() > 0.5):
            az = np.where(np.isfinite(az), az % 360.0, 0.0)
            shift = np.rint((az - 180.0 / npads) / 360.0 * image.shape[1]).astype(int)
            idx = (np.arange(image.shape[1])[None, :] - shift[:, None]) % image.shape[1]
            image = np.take_along_axis(image, idx, axis=1)
            oriented = True
        self.results['image_orientation'] = ('%s 逐行真北定向（极板1中心为方位基准）' % az_ch
                                             if oriented else '仪器参考方位（未定向）')
        self.results['image_equalization'] = '极板中位数统计均衡（非出厂电极标定）'
        self.results['image_seam_blend_columns'] = ew
        logger.info('电成像合成：%d极板×%d方位，保留极板边界不插值，%s',
                    npads, pl, self.results['image_orientation'])
        return image

    def preprocess_data(self):
        """预处理数据"""
        if hasattr(self, 'image_data') and self.image_data is not None:
            # 处理图像数据
            # 高斯模糊，减少噪声的影响
            blurred = cv2.GaussianBlur(self.image_data, (5, 5), 0)
            
            # 使用Otsu's方法自动找到最佳阈值，将低电阻率区域分离出来
            _, binary_mask = cv2.threshold(blurred, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
            
            # 形态学操作，开运算（先腐蚀后膨胀）用于去除小的白色噪点
            kernel = np.ones((3,3), np.uint8)
            cleaned_mask = cv2.morphologyEx(binary_mask, cv2.MORPH_OPEN, kernel, iterations=1)
            
            # 闭运算（先膨胀后腐蚀）用于填充孔洞内部的小黑点，使区域更完整
            filled_mask = cv2.morphologyEx(cleaned_mask, cv2.MORPH_CLOSE, kernel, iterations=2)
            
            self.processed_data = {
                'image': self.image_data,
                'blurred': blurred,
                'binary_mask': binary_mask,
                'filled_mask': filled_mask
            }
            
            logger.info("图像数据预处理完成")
            return self.processed_data
        elif self.data is not None:
            # 处理数据文件
            # 提取电阻率数据列（排除深度列）
            depth_col = 'MD'
            resistivity_cols = [col for col in self.data.columns if col != depth_col]
            
            # R168: 标准化电阻率数据（0-1 范围，NaN 感知；NGI 走对数域）
            resistivity_data = self.data[resistivity_cols].apply(
                pd.to_numeric, errors='coerce').values.astype(float)
            finite = np.isfinite(resistivity_data)
            if not finite.any():
                raise ValueError('电阻率数据全部无效')
            resistivity_raw = resistivity_data.copy()
            if getattr(self, '_ngi_log', False):
                # 仅特征分割使用填补值；原始成像合成保留 NaN。
                med = np.median(resistivity_data[finite])
                resistivity_data = np.where(finite, resistivity_data, med)
                finite = np.isfinite(resistivity_data)
            min_res = float(resistivity_data[finite].min())
            max_res = float(resistivity_data[finite].max())
            if max_res <= min_res:
                max_res = min_res + 1.0
            fill = (np.median(resistivity_data[finite]) - min_res) / (max_res - min_res)
            normalized_data = np.where(finite,
                                       (resistivity_data - min_res) / (max_res - min_res),
                                       fill)
            
            # 保存预处理后的数据
            self.processed_data = {
                'depth': self.data[depth_col].values,
                'resistivity': normalized_data,
                'resistivity_raw': resistivity_raw,
                'min_res': min_res,
                'max_res': max_res
            }
            
            logger.info("数据文件预处理完成")
            return self.processed_data
        else:
            logger.error("数据未加载")
            return None
    
    def analyze_image(self):
        """分析微电阻率成像图，识别溶孔和裂缝并计算孔隙度"""
        if not hasattr(self, 'processed_data') or self.processed_data is None:
            logger.error("数据未预处理")
            return None
        
        if 'filled_mask' in self.processed_data:
            # 处理图像数据
            filled_mask = self.processed_data['filled_mask']
            image = self.processed_data['image']
            
            height, width = image.shape
            total_pixels = height * width
            
            # 查找连通组件，即独立的孔隙或裂缝区域
            num_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(filled_mask, connectivity=8)
            
            # 过滤掉背景标签 (label 0)
            vug_count = 0
            fracture_count = 0
            total_pore_area = 0
            
            # 用于可视化的彩色图像
            color_img = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
            
            for i in range(1, num_labels): # 从1开始，跳过背景
                area = stats[i, cv2.CC_STAT_AREA]
                
                # 定义一个最小面积阈值，过滤掉太小的噪点
                min_area = self.config['min_area']
                if area < min_area:
                    continue

                # 获取该连通区域的轮廓，用于计算周长等特征
                mask_single_component = (labels == i).astype(np.uint8) * 255
                contours, _ = cv2.findContours(mask_single_component, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                
                if not contours:
                    continue
                    
                cnt = contours[0]
                perimeter = cv2.arcLength(cnt, True)
                
                if perimeter == 0:
                    continue

                # 计算细长度 (Elongation)，这是区分溶孔和裂缝的关键指标
                # 细长度接近0表示圆形（溶孔），接近1表示线性（裂缝）
                elongation = 1 - (4 * area) / (perimeter * perimeter)

                # 根据面积和细长度进行分类
                if area > self.config['vug_area_threshold'] and elongation < self.config['vug_elongation_threshold']: # 大面积且不细长 -> 溶孔
                    vug_count += 1
                    # 溶孔用绿色绘制
                    cv2.drawContours(color_img, [cnt], 0, (0, 255, 0), 1)
                elif area > min_area and elongation > self.config['fracture_elongation_threshold']: # 小面积但很细长 -> 裂缝
                    fracture_count += 1
                    # 裂缝用红色绘制
                    cv2.drawContours(color_img, [cnt], 0, (0, 0, 255), 1)
                
                # 累加所有有效孔隙的面积
                total_pore_area += area

            # 计算孔隙度
            porosity = (total_pore_area / total_pixels) * 100
            
            # 保存结果
            result = {
                'porosity': porosity,
                'vug_count': vug_count,
                'fracture_count': fracture_count,
                'total_pore_area': total_pore_area,
                'total_pixels': total_pixels,
                'color_img': color_img
            }
            
            return result
        else:
            logger.error("不是图像数据")
            return None
    
    def interpolate_pad_gaps(self, pad_image, gap_width=5):
        """处理极板间的空白区域，使用插值方法填充
        
        Args:
            pad_image: 极板数据图像，形状为 (num_pads, pad_length)
            gap_width: 极板间空白区域的宽度（像素）
            
        Returns:
            full_wellbore_image: 全井眼图像，包含插值后的空白区域
        """
        num_pads, pad_length = pad_image.shape
        
        # 计算全井眼图像的宽度
        full_width = pad_length * num_pads + gap_width * (num_pads - 1)
        full_wellbore_image = np.zeros((num_pads, full_width))
        
        # 填充极板数据
        for i in range(num_pads):
            start_col = i * (pad_length + gap_width)
            end_col = start_col + pad_length
            full_wellbore_image[:, start_col:end_col] = pad_image
        
        # 对极板间的空白区域进行插值
        for i in range(num_pads - 1):
            # 计算当前极板的结束列和下一个极板的开始列
            current_end = (i + 1) * pad_length + i * gap_width
            next_start = current_end + gap_width
            
            # 提取当前极板的最后一列和下一个极板的第一列
            current_col = pad_image[:, -1]
            next_col = pad_image[:, 0]
            
            # 在空白区域进行线性插值
            for j in range(gap_width):
                # 计算插值权重
                weight = (j + 1) / (gap_width + 1)
                interpolated_col = current_col * (1 - weight) + next_col * weight
                full_wellbore_image[:, current_end + j] = interpolated_col
        
        return full_wellbore_image
    
    def identify_features(self, depth_index):
        """识别特定深度的溶孔和裂缝"""
        if self.processed_data is None:
            logger.error("数据未预处理")
            return None
        
        # 获取该深度的电阻率数据
        resistivity_slice = self.processed_data['resistivity'][depth_index, :]
        
        # R170b: 极板数取配置（NGI/8 极板默认，OMRI/6 极板）
        num_pads = int(self.config.get('num_pads', 8))
        pad_length = len(resistivity_slice) // num_pads
        pad_image = resistivity_slice[:num_pads * pad_length].reshape(num_pads, pad_length)
        
        # 处理极板间的空白区域，生成全井眼图像
        full_wellbore_image = self.interpolate_pad_gaps(pad_image)
        
        # 1. 高斯滤波降噪
        image_smoothed = filters.gaussian(full_wellbore_image, sigma=self.config['sigma'])
        
        # 2. 阈值分割识别低电阻率区域（可能是孔隙或裂缝）
        # R168: 实测电阻率动态范围大，固定 0-1 阈值常失配；可改用逐行分位阈值
        threshold = self.config['resistivity_threshold']
        pct = self.config.get('threshold_percentile')
        if pct is not None:
            threshold = float(np.nanpercentile(image_smoothed, float(pct)))
        binary_image = image_smoothed < threshold
        
        # 3. 形态学操作
        # 闭运算（先膨胀后腐蚀）填充小空洞
        closing_kernel = np.ones((self.config['closing_kernel_size'], self.config['closing_kernel_size']))
        binary_image = closing(binary_image, closing_kernel)
        
        # 开运算（先腐蚀后膨胀）去除小物体
        opening_kernel = np.ones((self.config['opening_kernel_size'], self.config['opening_kernel_size']))
        binary_image = opening(binary_image, opening_kernel)
        
        # 4. 移除小物体
        # R150: max_size 会删大留小，语义用反；应保留 >=min_pore_size 的连通域
        binary_image = remove_small_objects(binary_image, min_size=int(self.config['min_pore_size']))
        
        # 5. 分割连通区域
        labels = measure.label(binary_image)
        regions = measure.regionprops(labels)
        
        # 6. 识别溶孔和裂缝
        pores = []
        fractures = []
        
        for region in regions:
            # 计算区域的长宽比
            if region.area > 0:
                minr, minc, maxr, maxc = region.bbox
                width = maxc - minc
                height = maxr - minr
                aspect_ratio = max(width, height) / min(width, height) if min(width, height) > 0 else 0
                
                # 裂缝通常是长条形的，长宽比大
                if aspect_ratio > 3 and (width > self.config['min_fracture_length'] or height > self.config['min_fracture_length']):
                    fractures.append(region)
                else:
                    pores.append(region)
        
        # 7. 计算孔隙度
        total_pixels = full_wellbore_image.size
        pore_pixels = np.sum(binary_image)
        porosity = pore_pixels / total_pixels
        
        result = {
            'image': full_wellbore_image,
            'binary_image': binary_image,
            'labels': labels,
            'pores': pores,
            'fractures': fractures,
            'porosity': porosity
        }
        
        return result

    def _detect_fractures_2d(self, image, depth):
        """R183: 在深度×井周方位 2D 成像图上识别裂缝（正确坐标系）。

        原 identify_features 把单深度 1D reshape 成 (pad,az)，bbox 覆盖整幅，
        裂缝恒为1、不可用。本方法在完整 2D 图上做逐行自适应阈值 + 形态学，
        只保留细长连通域（长宽比>3，长度>=min_fracture_length）作为裂缝。

        返回 (count_by_depth, boxes_by_depth)，boxes 为 (minr,minc,maxr,maxc)
        直接是 2D 图的 (深度行, 井周列)，可用于成像图标注。
        """
        from skimage import filters as _filters, measure as _measure, morphology as _morph
        from scipy import ndimage as _ndi
        img = np.asarray(image, dtype=float)
        d = np.asarray(depth, dtype=float)
        n_dep, n_az = img.shape
        cnt = np.zeros(n_dep, dtype=int)
        boxes = [[] for _ in range(n_dep)]
        if n_dep == 0 or n_az == 0:
            return cnt, boxes
        finite = np.isfinite(img)
        if finite.sum() == 0:
            return cnt, boxes
        # 归一化到 0-1（死值置中值）
        med = float(np.nanmedian(img[finite]))
        work = np.where(finite, img, med)
        lo, hi = float(np.nanmin(work)), float(np.nanmax(work))
        if hi > lo:
            work = (work - lo) / (hi - lo)
        else:
            work = np.zeros_like(work)
        # R183b: 全局绝对低阻阈值（不用逐行分位——逐行分位每行强制产生低阻点，
        # 闭运算后连成全井细长带，裂缝铺满全井）。默认动态图 0.25 以下为裂缝候选。
        thr = float(self.config.get('fracture_abs_threshold', 0.25))
        binary = work < thr
        # 纵向闭运算连接断续裂缝
        vlen = max(3, int(self.config.get('fracture_vertical_kernel', 5)))
        kernel = np.ones((vlen, 1), dtype=bool)
        binary = _ndi.binary_closing(binary, structure=kernel)
        binary = _morph.remove_small_objects(binary,
                                             min_size=int(self.config.get('min_fracture_pixels', 30)))
        labels = _measure.label(binary)
        min_len = int(self.config.get('min_fracture_length', 10))
        max_w = max(4, int(self.config.get('fracture_max_width', 8)))
        n_frac = 0
        for region in _measure.regionprops(labels):
            minr, minc, maxr, maxc = [int(x) for x in region.bbox]
            h, w = maxr - minr, maxc - minc
            ar = max(h, w) / max(min(h, w), 1)
            # 裂缝：沿深度延伸的细长低阻带，且宽度受限（排除连片低阻层理）
            if h >= min_len and ar >= 5.0 and w <= max_w:
                n_frac += 1
                for r in range(minr, maxr):
                    cnt[r] += 1
                    boxes[r].append((minr, minc, maxr, maxc))
        logger.info('R183 2D 裂缝识别：%d 个深度有裂缝，共 %d 裂缝段',
                    int(np.sum(cnt > 0)), int(cnt.sum()))
        return cnt, boxes

    def compute_advanced_features(self):
        """R150: 全井眼静/动态归一化图像 + 层面/裂缝倾角 + 井壁崩落。"""
        src = None
        depth = None
        if self.processed_data is not None and 'resistivity' in self.processed_data:
            src = self.processed_data['resistivity']
            depth = np.asarray(self.processed_data['depth'], dtype=float)
        elif getattr(self, 'image_data', None) is not None:
            src = self.image_data
            step = float(self.config.get('image_depth_step', 0.1524))
            depth = np.arange(src.shape[0], dtype=float) * step
        if src is None:
            return None
        # R176: 原始对数域只做一次静/动态归一化；先合成再归一化，
        # 不再把 preprocess 的全局归一化结果送入第二次归一化。
        image = self._compose_image() if 'resistivity' in self.processed_data else \
            build_fullbore_image(src, num_pads=self.config.get('num_pads', 8),
                                 pad_gap=self.config.get('pad_gap', 0))
        norm = normalize_image(image, mode=self.config.get('image_normalization', 'dynamic'),
                               window=self.config.get('dynamic_window', 80))
        # R172: 逐行真方位（P1AZ/HAZIM 等方位通道参与产状与崩落换算）
        ori = getattr(self, '_orientation', {}) or {}
        preferred = getattr(self, '_pad_az_channel', None)
        az_ch = preferred if preferred in ori else next((k for k in ('P1AZ', 'AZI1', 'P1NO', 'HAZIM', 'HAZI', 'RB') if k in ori), None)
        az_ref = None
        az_source = '仪器参考方位（无可用方位通道）'
        if az_ch is not None:
            cand = np.asarray(ori[az_ch], dtype=float)
            if cand.size == len(depth) and np.isfinite(cand).mean() > 0.5:
                az_ref = np.nan_to_num(cand, nan=0.0)
                az_source = '%s 逐行真方位' % az_ch
        # 图像已逐行真北定向时，不能再把工具方位加到拾取方位上（会二次旋转）。
        north_image = '真北定向' in self.results.get('image_orientation', '')
        dip_az_ref = None if north_image else az_ref
        dip, dip_az, dip_q = pick_dips(
            norm, depth, borehole_diameter_m=self.config.get('borehole_diameter', 0.216),
            azimuth_offset_deg=0.0 if north_image else self.config.get('azimuth_offset_deg', 0.0),
            min_quality=self.config.get('dip_min_quality', 1.25),
            azimuth_ref=dip_az_ref)
        bflag, baz, bwidth, _ = detect_breakouts(
            norm, depth, dark_threshold=self.config.get('breakout_dark_threshold', 0.3),
            min_score=self.config.get('breakout_min_score', 0.45),
            window=self.config.get('dynamic_window', 80),
            azimuth_ref=dip_az_ref)
        # R172: 构造倾角估计（滑动极矢量均值）与残余倾角
        from scipy.ndimage import uniform_filter as _uf
        win_m = float(self.config.get('regional_dip_window_m', 20.0))
        dz = float(np.median(np.diff(depth))) if len(depth) > 1 else 0.1524
        w_win = max(3, int(round(win_m / max(dz, 1e-6))))
        ww = np.isfinite(dip) & np.isfinite(dip_az) & (dip > 0) & (dip <= 90)
        wt = ww.astype(float)
        dip_r = np.deg2rad(np.where(np.isfinite(dip), dip, 0.0))
        az_r = np.deg2rad(np.where(np.isfinite(dip_az), dip_az, 0.0))
        sx = _uf(np.sin(dip_r) * np.sin(az_r) * wt, size=w_win, mode='nearest')
        sy = _uf(np.sin(dip_r) * np.cos(az_r) * wt, size=w_win, mode='nearest')
        sz = _uf(np.cos(dip_r) * wt, size=w_win, mode='nearest')
        sw = np.maximum(_uf(wt, size=w_win, mode='nearest'), 1e-6)
        with np.errstate(invalid='ignore'):
            reg_dip = np.degrees(np.arccos(np.clip(sz / sw, -1.0, 1.0)))
            reg_az = np.degrees(np.arctan2(sx / sw, sy / sw)) % 360.0
            reg_dip = np.where(sw > 0.05, reg_dip, np.nan)
            reg_az = np.where(sw > 0.05, reg_az, np.nan)
            res_dip = np.where(ww, dip - reg_dip, np.nan)
        self.results.update({
            'dip_mag': dip, 'dip_az': dip_az, 'dip_quality': dip_q,
            'breakout_flag': bflag.astype(int), 'breakout_az': baz,
            'breakout_width_deg': bwidth, 'image': norm,
            'image_static': normalize_image(image, mode='static'),
            'regional_dip': reg_dip, 'regional_az': reg_az,
            'residual_dip': res_dip, 'azimuth_source': az_source,
        })

        viz_dir = self.output_dir / 'visualization'
        viz_dir.mkdir(exist_ok=True, parents=True)
        import logvis
        # R171d: 成果图顺序——先静态/动态归一化图，再孔隙度/孔缝/样本切片
        try:
            logvis.visualize_imaging_static_dynamic(
                self.results.get('image_static'), self.results.get('image'),
                depth=depth,
                prefix='fmi', title='电成像', output_dir=str(self.output_dir))
        except Exception as exc:
            logger.warning('静态/动态归一化图生成失败：%s', exc)
        # R178: Techlog 风格单张长图（用户明确不分页），保留标准静/动态图。
        try:
            ori = getattr(self, '_orientation', {}) or {}
            logvis.visualize_imaging_static_dynamic(
                self.results.get('image_static'), self.results.get('image'),
                depth=depth, prefix='fmi', title='电成像',
                output_dir=str(self.output_dir), output_style='techlog',
                aux_curves=ori, well_name=self.config.get('well_name', 'FMI'))
        except Exception as exc:
            logger.warning('Techlog 风格图生成失败：%s', exc)
        img_path = logvis.visualize_electrical_image(
            norm, depth, dip, dip_az, bflag.astype(bool),
            well_name=self.config.get('well_name', 'FMI'), output_dir=str(self.output_dir))
        self.results['image_path'] = str(img_path) if img_path else ''
        # R172: 倾角矢量（tadpole）+ 崩落方位道
        try:
            tp = logvis.visualize_tadpole(
                depth, dip, dip_az, quality=dip_q, breakout_az=baz,
                well_name=self.config.get('well_name', 'FMI'),
                output_dir=str(self.output_dir))
            self.results['tadpole_path'] = str(tp) if tp else ''
        except Exception as exc:
            logger.warning('tadpole 图生成失败：%s', exc)
            self.results['tadpole_path'] = ''
        np.save(str(viz_dir / 'fmi_normalized_image.npy'), norm)
        logger.info('电成像进阶处理完成：%s，倾角拾取 %d 点，崩落 %d 点',
                    img_path, int(np.isfinite(dip).sum()), int(np.asarray(bflag).sum()))
        return self.results

    def process_all_depths(self):
        """处理所有深度"""
        if self.processed_data is None:
            logger.error("数据未预处理")
            return None
        
        if 'depth' in self.processed_data:
            # 处理数据文件
            depths = self.processed_data['depth']
            porosity_values = []
            pore_counts = []
            fracture_counts = []
            # R183: 保存每个抽稀深度的裂缝连通域 bbox，供成像图裂缝标注使用。
            fracture_boxes = []

            # R168: 实测成像可达 10 万+ 深度点，逐点 skimage 识别过重；
            # 超过上限时按等间隔抽稀（特征统计），归一化图像/倾角/崩落仍全井计算。
            n = len(depths)
            max_rows = int(self.config.get('feature_sample_max_rows', 4000))
            stride = max(1, int(np.ceil(n / max_rows))) if n > max_rows else 1
            if stride > 1:
                logger.info("特征识别按 1/%d 抽稀：%d -> %d 点", stride, n, int(np.ceil(n / stride)))

            # R183: 裂缝识别改用 2D 成像图（深度×井周），修正原 identify_features
            # 把 1D 行 reshape 成 pad×az 导致 bbox 覆盖整幅、裂缝恒为1的缺陷。
            static_img = self.results.get('image_static')
            if static_img is None:
                static_img = self.results.get('image')
            frac_cnt_2d, frac_boxes_2d = self._detect_fractures_2d(static_img, depths)

            for i in range(0, n, stride):
                depth = depths[i]
                if i % (10 * stride) == 0:  # 每10个处理深度打印一次进度
                    logger.info(f"处理深度: {depth:.2f}m ({i+1}/{n})")

                result = self.identify_features(i)
                if result:
                    porosity_values.append(result['porosity'])
                    pore_counts.append(len(result['pores']))
                else:
                    porosity_values.append(0)
                    pore_counts.append(0)
                # R183: 裂缝来自 2D 识别（正确坐标系）
                fracture_counts.append(int(frac_cnt_2d[i]))
                fracture_boxes.append(frac_boxes_2d[i])

            # 保存结果
            depths_out = depths[::stride] if stride > 1 else depths
            self.results['depth'] = depths_out
            self.results['feature_index'] = np.arange(0, n, stride, dtype=int)
            self.results['porosity'] = np.array(porosity_values)
            self.results['pore_count'] = np.array(pore_counts)
            self.results['fracture_count'] = np.array(fracture_counts)
            self.results['fracture_boxes'] = fracture_boxes  # R183: 2D bbox
            self.results['fracture_count_2d'] = frac_cnt_2d    # R183: 全井逐点裂缝数
            self.results['fracture_boxes_2d'] = frac_boxes_2d  # R183: 全井逐点 bbox
            self.results['feature_depth'] = depths_out.copy()

            # 保存到CSV文件
            results_df = pd.DataFrame({
                'MD': depths_out,
                'Porosity': porosity_values,
                'Pore_Count': pore_counts,
                'Fracture_Count': fracture_counts
            })
            for key in ('dip_mag', 'dip_az', 'dip_quality', 'breakout_flag',
                        'breakout_az', 'breakout_width_deg'):
                extra = self.results.get(key)
                if extra is not None and len(extra) == len(depths):
                    # R168: 特征识别抽稀时，逐点产物同步抽稀对齐
                    results_df[key] = np.asarray(extra)[::stride]
            output_csv = self.output_dir / 'microresistivity_results.csv'
            results_df.to_csv(output_csv, index=False)
            logger.info(f"结果保存至: {output_csv}")
            
            return self.results
        else:
            logger.error("不是深度数据")
            return None
    
    def visualize_results(self):
        """R166：绘图全部委托 logvis，本处仅整理代表深度样本。"""
        if not self.results and not hasattr(self, 'processed_data'):
            logger.error("无结果可可视化")
            return None
        samples = []
        if 'depth' in self.results:
            dep = self.results['depth']
            rows = self.results.get('feature_index')
            if rows is None or len(rows) != len(dep):
                rows = np.arange(len(dep), dtype=int)
            n = len(dep)
            for k in sorted({0, n // 4, n // 2, 3 * n // 4, n - 1}):
                if 0 <= k < n:
                    res = self.identify_features(int(rows[k]))
                    if res is not None:
                        samples.append((dep[k], res['image'],
                                        res['binary_image'], res['porosity']))
        import logvis
        made = logvis.visualize_fmi_results(
            self.results, str(self.output_dir), samples=samples,
            color_img=self.results.get('color_img'))
        # R183: 成像图上自动标注裂缝——静态归一化图上叠加抽稀深度识别到的
        # 裂缝连通域轮廓，红色标注，供裂缝识别与人工核查。
        if (self.results.get('fracture_boxes_2d') is not None
                and self.results.get('image_static') is not None):
            try:
                # R183: 用全井 2D 识别结果（逐深度 bbox），而非抽稀近似
                all_dep = self.processed_data.get('depth') if self.processed_data else None
                marked = logvis.visualize_fmi_fracture_marked(
                    self.results.get('image_static'),
                    all_dep if all_dep is not None else self.results.get('feature_depth'),
                    self.results.get('fracture_boxes_2d'),
                    self.results.get('fracture_count_2d'),
                    depth=all_dep if all_dep is not None else self.results.get('depth'),
                    well_name=self.config.get('well_name', 'FMI'),
                    output_dir=str(self.output_dir))
                if marked:
                    logger.info("裂缝标注图已生成：%s", marked)
            except Exception as exc:
                logger.warning('裂缝标注图生成失败：%s', exc)
        logger.info("电成像可视化完成：%d 张图均由 logvis 生成", len(made or []))
        return str(self.output_dir / 'visualization')

    def _write_deliverables(self, well):
        """R172: 提交包——成果 LAS（产状/崩落/构造倾角）+ 统计汇总 CSV + 处理报告。"""
        from deliverable_utils import (deliverable_summary, write_processing_report,
                                       write_result_las)
        res = self.results
        if self.processed_data is not None and 'depth' in self.processed_data:
            dep = np.asarray(self.processed_data['depth'], dtype=float)
        elif getattr(self, 'image_data', None) is not None:
            step = float(self.config.get('image_depth_step', 0.1524))
            dep = np.arange(np.asarray(self.image_data).shape[0], dtype=float) * step
        else:
            dep = np.asarray(res.get('depth', []), dtype=float)
        if dep.size == 0:
            return None
        curves = {}
        def _add(name, arr, unit, descr):
            a = np.asarray(arr, dtype=float)
            if a.size == dep.size:
                curves[name] = (a, unit, descr)
        _add('DIP', res.get('dip_mag'), 'deg', '倾角')
        _add('DIP_AZ', res.get('dip_az'), 'deg', '倾角方位')
        _add('DIP_QUALITY', res.get('dip_quality'), '', '倾角拾取质量')
        _add('BREAKOUT_FLAG', res.get('breakout_flag'), '', '崩落标志')
        _add('BREAKOUT_AZ', res.get('breakout_az'), 'deg', '崩落方位')
        _add('BREAKOUT_WIDTH', res.get('breakout_width_deg'), 'deg', '崩落张角')
        _add('REGIONAL_DIP', res.get('regional_dip'), 'deg', '构造倾角估计（滑窗矢量均值）')
        _add('REGIONAL_AZ', res.get('regional_az'), 'deg', '构造倾向估计')
        _add('RESIDUAL_DIP', res.get('residual_dip'), 'deg', '残余倾角（倾角-构造倾角）')
        ori = getattr(self, '_orientation', {})
        for name, keys, unit, descr in (
                ('LOG_SPEED', ('CS', 'CVEL'), 'm/min', '电缆测井速度'),
                ('DEVI', ('INCL', 'SDEV', 'DEVI', 'DEVIM'), 'deg', '井斜'),
                ('TOOL_AZ', ('P1AZ', 'AZI1', 'P1NO', 'HAZI'), 'deg', '工具/极板1真方位')):
            key = next((k for k in keys if k in ori), None)
            if key:
                _add(name, ori[key], unit, '%s（%s）' % (descr, key))
        dep_s = np.asarray(res.get('depth', []), dtype=float)
        feature_aligned = dep_s.size == dep.size
        if feature_aligned:
            _add('VUG_POROSITY', res.get('porosity'), 'v/v', '溶孔面孔率（抽稀口径）')
            _add('PORE_COUNT', res.get('pore_count'), '', '溶孔数（抽稀口径）')
            _add('FRACT_COUNT', res.get('fracture_count'), '', '裂缝数（抽稀口径）')
        las_path = self.output_dir / 'microresistivity_results.las'
        _las, written = write_result_las(las_path, dep, curves, well=well)

        dip = np.asarray(res.get('dip_mag', []), dtype=float)
        dip_az = np.asarray(res.get('dip_az', []), dtype=float)
        bflag = np.asarray(res.get('breakout_flag', []), dtype=float)
        reg = np.asarray(res.get('regional_dip', []), dtype=float)
        rows = [('有效倾角拾取数', '%d（%.1f%%）' % (int(np.isfinite(dip).sum()),
                                                  100.0 * np.isfinite(dip).mean() if dip.size else 0)),
                ('崩落点数', '%d（%.1f%%）' % (int(np.nansum(bflag)),
                                              100.0 * np.nanmean(bflag) if bflag.size else 0)),
                ('构造倾角中位（估计）', '%.2f deg' % float(np.nanmedian(reg)) if np.isfinite(reg).any() else '无'),
                ('方位基准', res.get('azimuth_source', '仪器参考方位')),
                ('溶孔/裂缝统计', '抽稀逐点口径，见 microresistivity_results.csv')
                if not feature_aligned else
                ('溶孔孔隙度中位', '%.4f' % float(np.nanmedian(res.get('porosity', [np.nan]))))]
        for k, value, note in getattr(self, '_processing_qc', []):
            rows.append((k, '%s；%s' % (value, note)))
        qc_path = self.output_dir / 'image_processing_qc.csv'
        pd.DataFrame(getattr(self, '_processing_qc', []), columns=['质检项', '统计', '处理说明']).to_csv(
            qc_path, index=False, encoding='utf-8-sig')
        stat_path = self.output_dir / 'feature_summary.csv'
        pd.DataFrame(rows, columns=['指标', '数值']).to_csv(stat_path, index=False,
                                                           encoding='utf-8-sig')
        # R174b: 报告必须与流水线交付清单一致，不能只列高级图/tadpole。
        priority = ['fmi_techlog_image.png', 'fmi_static_image.png', 'fmi_dynamic_image.png',
                    'fmi_fracture_marked.png', 'fmi_advanced_image.png', 'FMI_tadpole.png',
                    'porosity_depth.png', 'pore_fracture_count.png']
        viz_dir = self.output_dir / 'visualization'
        candidates = [viz_dir / n for n in priority]
        candidates += sorted(viz_dir.glob('sample_*.png'))
        candidates += [self.output_dir / 'FMI_tadpole.png']
        images = []
        for path in candidates:
            if path.is_file() and str(path) not in images:
                images.append(str(path))
        report = write_processing_report(
            self.output_dir, 'microresistivity_report.md',
            '%s 电成像处理报告' % well,
            [('输入', ['文件井名：%s' % well, '深度范围：%.1f - %.1f m（%d 行）' %
                      (float(np.nanmin(dep)), float(np.nanmax(dep)), dep.size)]),
             ('方位与构造', ['方位基准：%s' % res.get('azimuth_source', ''),
                           '构造倾角窗口：%.0f m（滑动极矢量均值）' %
                           float(self.config.get('regional_dip_window_m', 20.0))]),
             ('统计', ['%s：%s' % (k, v) for k, v in rows]),
             ('成果清单', ['成果 LAS：%s（%d 曲线）' % (las_path, len(written)),
                         '统计汇总：%s' % stat_path,
                         '图像处理质检：%s' % qc_path,
                         '合成方向：%s' % res.get('image_orientation', ''),
                         '电极处理：%s' % res.get('image_equalization', ''),
                         '极板接缝：保留原始边界与空白，不插值；边界/极板内跳变中位比=%.3f' %
                         float(res.get('image_seam_jump_ratio', np.nan)),
                         '成果图：%s' % '; '.join(Path(x).name for x in images if x)])])
        res.update({'las': str(las_path), 'las_curves': written,
                    'summary_csv': str(stat_path), 'report': report,
                    'deliverable': deliverable_summary(self.output_dir, images,
                                                       [las_path, stat_path, qc_path], report)})
        logger.info('电成像提交包完成：LAS %d 曲线，统计 %d 项', len(written), len(rows))
        return res.get('deliverable')

    def run_workflow(self, file_path):
        """运行完整工作流"""
        logger.info("开始微电阻率成像处理工作流")
        
        try:
            # 1. 数据加载
            logger.info("Step 1: 数据加载")
            data = self.load_data(file_path)
            
            # 2. 数据预处理
            logger.info("Step 2: 井斜/速度质检与深度采样检查")
            self.preprocess_data()
            logger.info("Step 2a: 电极均衡、极板合成、方向校正")
            # R150: 静/动态归一化 + 倾角 + 崩落（在逐深度孔隙识别之前）
            logger.info("Step 2b: 全井眼图像 / 倾角 / 崩落")
            self.compute_advanced_features()
            
            # 3. 处理数据
            logger.info("Step 3: 数据处理")
            file_ext = Path(file_path).suffix.lower()
            if file_ext in ['.jpg', '.jpeg', '.png', '.bmp']:
                # 处理图像数据
                result = self.analyze_image()
                if result:
                    self.results = result
                    # 保存结果到CSV
                    results_df = pd.DataFrame({
                        'Porosity (%)': [result['porosity']],
                        'Vug Count': [result['vug_count']],
                        'Fracture Count': [result['fracture_count']],
                        'Total Pore Area (pixels)': [result['total_pore_area']],
                        'Total Pixels': [result['total_pixels']]
                    })
                    output_csv = self.output_dir / 'microresistivity_results.csv'
                    results_df.to_csv(output_csv, index=False)
                    logger.info(f"结果保存至: {output_csv}")
            else:
                # 处理深度数据
                self.process_all_depths()
            
            # 4. 结果可视化
            logger.info("Step 4: 结果可视化")
            self.visualize_results()
            
            # 5. 提交包（R172）：成果 LAS + 统计汇总 + 处理报告
            logger.info("Step 5: 提交包（LAS/统计/报告）")
            try:
                self._write_deliverables(Path(file_path).stem)
            except Exception as exc:
                logger.warning("提交包生成失败：%s", exc)
            
            logger.info("微电阻率成像处理工作流完成")
            return self.results
            
        except Exception as e:
            logger.error(f"工作流运行失败: {e}")
            return None

if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if len(sys.argv) < 2:
        raise SystemExit("用法：python microresistivity_imaging.py <NGI/OMRI dlis 或 csv/las>")
    processor = MicroresistivityImagingProcessor()
    processor.run_workflow(sys.argv[1])
