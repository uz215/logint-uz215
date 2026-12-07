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
        df = df.sort_values('MD').reset_index(drop=True)
        logger.info('OMRI 读取：%d 点 × %d 方位',
                    len(df), df.shape[1] - 1)
        return df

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
            # R168b: 少量无效点用有效中位数填补，保持图像逐行连续
            if np.isnan(img).any():
                med = np.nanmedian(img)
                if np.isfinite(med):
                    img = np.where(np.isnan(img), med, img)

        cols = {'MD': depth}
        for ai, arm in enumerate(_NGI_ARMS):
            for j in range(arms[ai].shape[1]):
                cols['NGI_%s_%03d' % (arm, j)] = img[:, ai * arms[ai].shape[1] + j]
        logger.info('NGI 定向读取：%d 点 × 8臂×%d方位（%s，深度 %.1f-%.1f m，%s）',
                    len(depth), arms[0].shape[1], prefix,
                    depth[0], depth[-1], 'log10(ohm.m)' if prefix == primary else 'kohm')
        return pd.DataFrame(cols)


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
            # R150: Techlog 式成像处理参数
            'num_pads': 8, 'pad_gap': 0, 'borehole_diameter': 0.216,
            'image_normalization': 'dynamic', 'dynamic_window': 80,
            'azimuth_offset_deg': 0.0, 'dip_min_quality': 1.25,
            'breakout_dark_threshold': 0.3, 'breakout_min_score': 0.45,
            'image_depth_step': 0.1524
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
                    self.data = _read_ngi_dlis(file_path)
                except ValueError:
                    self.data = _read_omri_dlis(file_path)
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
            if getattr(self, '_ngi_log', False):
                # 对数域缺失值用有效中位数填补，保持图像连续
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
        image = build_fullbore_image(src, num_pads=self.config.get('num_pads', 8),
                                     pad_gap=self.config.get('pad_gap', 0))
        norm = normalize_image(image, mode=self.config.get('image_normalization', 'dynamic'),
                               window=self.config.get('dynamic_window', 80))
        dip, dip_az, dip_q = pick_dips(
            norm, depth, borehole_diameter_m=self.config.get('borehole_diameter', 0.216),
            azimuth_offset_deg=self.config.get('azimuth_offset_deg', 0.0),
            min_quality=self.config.get('dip_min_quality', 1.25))
        bflag, baz, bwidth, _ = detect_breakouts(
            norm, depth, dark_threshold=self.config.get('breakout_dark_threshold', 0.3),
            min_score=self.config.get('breakout_min_score', 0.45),
            window=self.config.get('dynamic_window', 80))
        self.results.update({
            'dip_mag': dip, 'dip_az': dip_az, 'dip_quality': dip_q,
            'breakout_flag': bflag.astype(int), 'breakout_az': baz,
            'breakout_width_deg': bwidth, 'image': norm,
            'image_static': normalize_image(image, mode='static'),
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
        img_path = logvis.visualize_electrical_image(
            norm, depth, dip, dip_az, bflag.astype(bool),
            well_name='FMI', output_dir=str(self.output_dir))
        self.results['image_path'] = str(img_path) if img_path else ''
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

            # R168: 实测成像可达 10 万+ 深度点，逐点 skimage 识别过重；
            # 超过上限时按等间隔抽稀（特征统计），归一化图像/倾角/崩落仍全井计算。
            n = len(depths)
            max_rows = int(self.config.get('feature_sample_max_rows', 4000))
            stride = max(1, int(np.ceil(n / max_rows))) if n > max_rows else 1
            if stride > 1:
                logger.info("特征识别按 1/%d 抽稀：%d -> %d 点", stride, n, int(np.ceil(n / stride)))

            for i in range(0, n, stride):
                depth = depths[i]
                if i % (10 * stride) == 0:  # 每10个处理深度打印一次进度
                    logger.info(f"处理深度: {depth:.2f}m ({i+1}/{n})")

                result = self.identify_features(i)
                if result:
                    porosity_values.append(result['porosity'])
                    pore_counts.append(len(result['pores']))
                    fracture_counts.append(len(result['fractures']))
                else:
                    porosity_values.append(0)
                    pore_counts.append(0)
                    fracture_counts.append(0)

            # 保存结果
            depths_out = depths[::stride] if stride > 1 else depths
            self.results['depth'] = depths_out
            self.results['feature_index'] = np.arange(0, n, stride, dtype=int)
            self.results['porosity'] = np.array(porosity_values)
            self.results['pore_count'] = np.array(pore_counts)
            self.results['fracture_count'] = np.array(fracture_counts)
            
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
        logger.info("电成像可视化完成：%d 张图均由 logvis 生成", len(made or []))
        return str(self.output_dir / 'visualization')

    def run_workflow(self, file_path):
        """运行完整工作流"""
        logger.info("开始微电阻率成像处理工作流")
        
        try:
            # 1. 数据加载
            logger.info("Step 1: 数据加载")
            data = self.load_data(file_path)
            
            # 2. 数据预处理
            logger.info("Step 2: 数据预处理")
            self.preprocess_data()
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
            
            logger.info("微电阻率成像处理工作流完成")
            return self.results
            
        except Exception as e:
            logger.error(f"工作流运行失败: {e}")
            return None

if __name__ == "__main__":
    # 示例用法
    processor = MicroresistivityImagingProcessor()
    # 替换为实际的微电阻率成像数据文件路径
    data_file = "path/to/microresistivity_data.csv"
    processor.run_workflow(data_file)
