$pyExe = "C:\Python314\python.exe"
$file = "F:\360\src\logknow\core\bootstrap_knowledge.py"

$code = @'
"""
bootstrap_knowledge.py
logknow 原生知识入库，所有内置知识统一在这里，无外部独立 ingest 程序
校验、入库、建索引、回归测试全部在本文件内
"""
from logknow.core.graph_store import GraphStore
from logknow.core.schema_validator import validate_entity
from logknow.core.lookup import match_methods


BATCH_BASE = [
    {
        "entity_type": "region_strata",
        "country": "孟加拉",
        "basin": "孟加拉盆地",
        "formation": "Bhuban",
        "sub_layer": "Bhuban Upper Gas Sand",
        "lithology": ["石英砂岩", "粉砂岩", "泥岩夹层"],
        "log_response": {
            "gas_sand": {"GR": "25–55", "RT": "8–30", "DEN": "2.38–2.50", "CNL": "12–20", "DT": "72–86"},
            "shale": {"GR": "85–130", "RT": "1–4", "DEN": "2.52–2.62", "CNL": "22–32", "DT": "90–105"}
        },
        "gwc": {"Bhuban-1": "独立气水界面", "Bhuban-2": "独立气水界面"},
        "hydrocarbon_type": "天然气",
        "recommend_methods": []
    }
]

BATCH_24TH_OVERSEA_COMBINED = [
    {
        "entity_type": "interpret_method",
        "name": "深层超深层成像测井裂缝评价法",
        "alias": ["成像裂缝识别", "电成像裂缝定量评价"],
        "source": "第24届测井技术年会",
        "applicable_terrain": ["深层", "超深层", "碳酸盐岩", "致密碎屑岩"],
        "applicable_condition": "井温、井压极端；常规三孔隙度约束，成像图像高分辨率；有岩心标定更佳；适合裂缝型储层",
        "input_curves": ["FMI / EMI 成像", "GR", "DEN", "CNL", "DT", "RD"],
        "formula": "phi_frac = f(image_stripe, dip, conductive_anomaly); fracture_aperture 由导电缝宽标定",
        "threshold": {
            "conductive_fracture": "暗条纹、定向、连续，倾角成组；高导缝为流体运移优先通道",
            "resistive_fracture": "亮色条纹，多为胶结闭合缝，储集贡献低"
        },
        "feature": "成像七类模式：块状、条带状、线状、斑状、杂乱、递变、对称沟槽；可拾取产状、古水流、断层、不整合",
        "limitation": "泥浆侵入、井壁垮塌会造成假缝；无岩心标定时裂缝开度定量误差大；深层信噪比下降",
        "case_ref": "塔里木、四川深层碳酸盐岩、致密砂岩",
        "confidence": 0.86
    },
    {
        "entity_type": "interpret_method",
        "name": "DAS 分布式光纤水平井产液剖面解释（FBE）",
        "alias": ["光纤声波产液剖面", "DAS 频带能量法"],
        "source": "第24届测井技术年会",
        "applicable_terrain": ["水平井", "多段压裂井"],
        "applicable_condition": "井下布设光纤；流量区间 10～120 m³/d；适合油水两相、油气水三相产液识别",
        "input_curves": ["DAS 声波频带能量", "流量标定样本", "含水率标定"],
        "formula": "FBE = sum(band_energy); 建立 FBE ~ velocity / water-cut 标定图版",
        "threshold": {
            "oil_phase": "低频能量占优，随流速上升平稳",
            "water_phase": "高频能量抬升明显；高含水率时频带能量突变"
        },
        "limitation": "需要室内+现场标定；多相混流、气泡扰动会降低精度；目前流量区间有限",
        "case_ref": "国内陆上水平井堵调监测",
        "confidence": 0.81
    },
    {
        "entity_type": "interpret_method",
        "name": "CCFET 核测井含气评价（超深致密碎屑岩）",
        "alias": ["CCFET 中子含气识别"],
        "source": "第24届测井技术年会",
        "applicable_terrain": ["超深致密碎屑岩气藏"],
        "applicable_condition": "裸眼/套管条件；目标砂组为致密气；可与常规裸眼测井对比校准",
        "input_curves": ["CCFET 长/短中子计数", "氯函数", "密度函数", "常规三孔隙度"],
        "formula": "S_gas = f(neutron_ratio, chlorine_envelope, density_envelope)",
        "threshold": {
            "gas_zone": "长/短中子计数差异抬升；氯函数包络、密度函数下降；孔隙度、含气饱和度同步走高"
        },
        "limitation": "储层非均质性强、薄互层容易混层；受套管、水泥环影响；需要裸眼资料对标",
        "case_ref": "川中须二段超深致密气",
        "confidence": 0.83
    },
    {
        "entity_type": "interpret_method",
        "name": "成像约束沉积微相拾取法",
        "alias": ["成像测井沉积相识别"],
        "source": "第24届测井技术年会",
        "applicable_terrain": ["碎屑岩三角洲", "辫状河三角洲"],
        "applicable_condition": "成像测井连续；有取心刻度；纵向纹层发育",
        "input_curves": ["成像", "GR", "PE", "DEN", "DT"],
        "formula": "LI = GR / PE; delta_GR -> grain_size",
        "threshold": {
            "subaqueous_distributary_channel": "中砂岩，GR 偏低，成像递变/块状，物性优",
            "mouth_bar": "分选更好，粒度中值稳定，物性最优",
            "interdistributary_bay": "泥质富集，GR 高，平直"
        },
        "limitation": "成像缺失段无法连续划分；厚层均质段相边界模糊；依赖岩心刻度",
        "case_ref": "克深巴什基奇克组辫状河三角洲前缘",
        "confidence": 0.84
    },
    {
        "entity_type": "interpret_method",
        "name": "火成岩 DP 差值岩性识别",
        "alias": ["中子‑密度差值火成岩识别"],
        "source": "第24届测井技术年会",
        "applicable_terrain": ["火山岩", "火成岩潜山"],
        "applicable_condition": "常规测井齐全：DEN, CNL, RD；适合玄武岩、安山岩、英安岩、花岗岩",
        "input_curves": ["DEN", "CNL", "RD", "GR"],
        "formula": "DP = (phi_N - (rho_ma - rho) / (rho_ma - rho_f)) * 100",
        "threshold": {
            "acidic_igneous": "DP ∈ [-6, 6]",
            "neutral": "DP 正向抬升；安山岩电阻率中等偏高",
            "basalt": "DP 明显正向偏移、密度偏高"
        },
        "limitation": "蚀变、裂缝、次生矿物强烈干扰；多矿物叠加时多解性强；优先配合 PE、成像",
        "case_ref": "准噶尔石炭系火成岩",
        "confidence": 0.79
    },
    {
        "entity_type": "interpret_method",
        "name": "元素测井敏感谱岩性识别",
        "alias": ["元素谱岩性识别"],
        "source": "第24届测井技术年会",
        "applicable_terrain": ["复杂岩性", "潜山", "变质岩"],
        "applicable_condition": "元素俘获测井；邻区有标准元素谱库；井数足够做均值‑方差校正",
        "input_curves": ["元素测井 Si, Ca, Fe, Al, Ti, S 等", "GR", "DEN"],
        "formula": "similarity = cosine(spectrum_sample, spectrum_template)",
        "threshold": "相似度高于阈值判定归属；低样本区启用方差收缩校正",
        "limitation": "样本少的时候标准谱漂移；重矿物、蚀变会改变元素谱；成本高",
        "case_ref": "渤海潜山复杂岩性",
        "confidence": 0.80
    },
    {
        "entity_type": "region_strata",
        "country": "中国",
        "basin": "塔里木盆地",
        "formation": "巴什基奇克组",
        "sub_layer": "辫状河三角洲前缘砂组",
        "lithology": ["中砂岩", "细砂岩", "粉砂岩", "泥岩"],
        "log_response": {
            "sand": {"GR": "35–70", "DEN": "2.44–2.54", "CNL": "6–12", "DT": "60–72", "RT": "8–60"},
            "mudstone": {"GR": "80–135", "DEN": "2.52–2.62", "CNL": "16–26", "DT": "78–96", "RT": "1–4"}
        },
        "gwc": None,
        "hydrocarbon_type": "天然气 / 凝析油",
        "recommend_methods": ["深层超深层成像测井裂缝评价法", "成像约束沉积微相拾取法"]
    },
    {
        "entity_type": "region_strata",
        "country": "中国",
        "basin": "四川盆地",
        "formation": "须家河组二段",
        "sub_layer": "TX₂², TX₂³ 砂组",
        "lithology": ["细砂岩", "粉砂岩", "泥岩夹层"],
        "log_response": {
            "tight_sand_gas": {"GR": "40–75", "DEN": "2.48–2.56", "CNL": "5–11", "DT": "58–68", "RT": "20–120"}
        },
        "gwc": None,
        "hydrocarbon_type": "致密气",
        "recommend_methods": ["CCFET 核测井含气评价（超深致密碎屑岩）"]
    },
    {
        "entity_type": "interpret_method",
        "name": "碳酸盐岩孔洞裂缝分域评价法",
        "alias": ["孔洞型储层成像定量评价"],
        "source": "区域测井解释规范",
        "applicable_terrain": ["碳酸盐岩", "礁滩体", "潜山"],
        "applicable_condition": "成像齐全，配合元素测井或核磁；区分孤立洞、串珠洞、高导缝",
        "input_curves": ["FMI", "CMR", "DEN", "CNL", "GR", "PE"],
        "formula": "phi_total = phi_matrix + phi_vug + phi_frac",
        "threshold": {
            "vug_zone": "成像亮色斑点/串珠；核磁长弛豫组分占比抬高；密度降低",
            "fracture_zone": "定向高导条纹；电阻率降低，各向异性明显"
        },
        "limitation": "大溶洞容易造成测井体积平均失真；井壁垮塌误判孔洞；孔洞充填后物性急剧变差",
        "case_ref": "伊朗扎格罗斯碳酸盐岩、哈萨克斯坦滨里海礁滩",
        "confidence": 0.85
    },
    {
        "entity_type": "interpret_method",
        "name": "近海深水浊积砂体流体识别",
        "alias": ["深水扇浊积砂岩油气识别"],
        "source": "区域测井解释规范",
        "applicable_terrain": ["深水浊积扇", "水道砂", "朵叶砂"],
        "applicable_condition": "储层相对疏松；存在明显流体替换效应；邻井有试油标定",
        "input_curves": ["GR", "RD", "RS", "DEN", "DT", "CNL"],
        "formula": "PIMP = log(RD) / DT",
        "threshold": {
            "oil_sand": "GR 低，电阻率抬升，声波时差偏高，密度偏低",
            "water_sand": "电阻率快速压低，时差变化幅度小"
        },
        "limitation": "薄砂层、泥质浊积岩多解性强；重泥浆侵入压制电阻率信号",
        "case_ref": "尼日利亚尼日尔三角洲、安哥拉深水扇",
        "confidence": 0.82
    },
    {
        "entity_type": "region_strata",
        "country": "伊朗",
        "basin": "扎格罗斯盆地",
        "formation": "Asmari",
        "sub_layer": "上部礁滩砂灰岩",
        "lithology": ["粒屑灰岩", "白云质灰岩", "泥灰岩"],
        "log_response": {
            "reservoir": {"GR": "15–45", "DEN": "2.32–2.50", "CNL": "4–10", "DT": "56–70", "RT": "15–200"},
            "non_reservoir": {"GR": "60–110", "DEN": "2.55–2.65", "CNL": "12–22"}
        },
        "gwc": {"Asmari Main": "按构造分块；不同断块 GWC 独立，不能统一赋值"},
        "hydrocarbon_type": "原油、凝析气",
        "recommend_methods": ["碳酸盐岩孔洞裂缝分域评价法"]
    },
    {
        "entity_type": "region_strata",
        "country": "哈萨克斯坦",
        "basin": "滨里海盆地",
        "formation": "Kungurian / Asselian",
        "sub_layer": "礁滩体",
        "lithology": ["礁灰岩", "白云岩", "膏岩夹层"],
        "log_response": {
            "reef_reservoir": {"GR": "10–40", "DEN": "2.28–2.48", "CNL": "3–9", "RT": "30–300"}
        },
        "gwc": {"East Block": "构造独立油水界面，礁体内部呈分隔状"},
        "hydrocarbon_type": "原油、天然气",
        "recommend_methods": ["碳酸盐岩孔洞裂缝分域评价法"]
    },
    {
        "entity_type": "region_strata",
        "country": "尼日利亚",
        "basin": "尼日尔三角洲盆地",
        "formation": "Agbada",
        "sub_layer": "深水水道—朵叶砂体",
        "lithology": ["细—中砂岩", "粉砂岩", "海相泥岩"],
        "log_response": {
            "pay_sand": {"GR": "25–60", "DEN": "2.38–2.52", "CNL": "8–16", "DT": "74–92", "RT": "6–45"},
            "shale": {"GR": "85–140", "DEN": "2.50–2.62"}
        },
        "gwc": {"individual_channel": "每个砂体具有独立流体界面，跨砂体不可套用"},
        "hydrocarbon_type": "原油、伴生气",
        "recommend_methods": ["近海深水浊积砂体流体识别"]
    },
    {
        "entity_type": "region_strata",
        "country": "安哥拉",
        "basin": "下刚果盆地",
        "formation": "Cenomanian–Turonian",
        "sub_layer": "深水浊积扇朵叶砂",
        "lithology": ["石英砂岩", "泥质砂岩", "夹层泥岩"],
        "log_response": {
            "pay": {"GR": "30–65", "DEN": "2.36–2.50", "CNL": "7–14", "DT": "72–90", "RT": "8–60"}
        },
        "gwc": {"turbidite lobe": "朵叶体各自封闭，油水界面互不连通"},
        "hydrocarbon_type": "原油",
        "recommend_methods": ["近海深水浊积砂体流体识别"]
    },
    {
        "entity_type": "region_strata",
        "country": "苏丹",
        "basin": "穆格莱德盆地",
        "formation": "Samma",
        "sub_layer": "Samma 三角洲砂体",
        "lithology": ["长石砂岩", "岩屑砂岩", "湖相泥岩"],
        "log_response": {
            "pay_sand": {"GR": "30–68", "DEN": "2.34–2.48", "CNL": "10–18", "DT": "68–84", "RT": "12–80"},
            "shale": {"GR": "78–125", "DEN": "2.54–2.64", "CNL": "20–30", "DT": "86–102"}
        },
        "gwc": {"Block 6": "断块控制油水界面，各断块独立"},
        "hydrocarbon_type": "原油",
        "recommend_methods": ["近海深水浊积砂体流体识别"]
    },
    {
        "entity_type": "region_strata",
        "country": "南苏丹",
        "basin": "穆格莱德盆地",
        "formation": "Yabus",
        "sub_layer": "Yabus 河流三角洲砂",
        "lithology": ["石英长石砂岩", "粉砂岩", "暗色湖泥岩"],
        "log_response": {
            "pay_sand": {"GR": "28–65", "DEN": "2.33–2.47", "CNL": "9–17", "DT": "66–82", "RT": "10–75"},
            "shale": {"GR": "80–128", "DEN": "2.53–2.63", "CNL": "21–31", "DT": "88–104"}
        },
        "gwc": {"Block 3 / Block 7": "断块分隔，每个构造独立油水界面"},
        "hydrocarbon_type": "原油",
        "recommend_methods": ["近海深水浊积砂体流体识别"]
    },
    {
        "entity_type": "region_strata",
        "country": "马来西亚",
        "basin": "马来盆地",
        "formation": "Miocene Sand",
        "sub_layer": "中新统滨岸-三角洲砂",
        "lithology": ["石英砂岩", "亚岩屑砂岩", "浅海泥岩"],
        "log_response": {
            "gas_sand": {"GR": "22–52", "DEN": "2.32–2.46", "CNL": "11–19", "DT": "70–86", "RT": "15–90"},
            "shale": {"GR": "82–132", "DEN": "2.54–2.64", "CNL": "23–33", "DT": "92–108"}
        },
        "gwc": {"Central Luconia": "礁体独立气水界面，礁间互不通用"},
        "hydrocarbon_type": "天然气、凝析油",
        "recommend_methods": ["碳酸盐岩孔洞裂缝分域评价法"]
    },
    {
        "entity_type": "region_strata",
        "country": "文莱",
        "basin": "文莱盆地",
        "formation": "Setap",
        "sub_layer": "Setap 三角洲砂体",
        "lithology": ["石英砂岩", "岩屑砂岩", "海相泥岩夹层"],
        "log_response": {
            "pay_sand": {"GR": "24–58", "DEN": "2.33–2.47", "CNL": "10–18", "DT": "69–85", "RT": "14–85"},
            "shale": {"GR": "80–130", "DEN": "2.53–2.63", "CNL": "22–32", "DT": "90–106"}
        },
        "gwc": {"Brunei Deep": "砂体条带独立，不跨条带套用界面"},
        "hydrocarbon_type": "原油、伴生气",
        "recommend_methods": ["近海深水浊积砂体流体识别"]
    },
    {
        "entity_type": "region_strata",
        "country": "泰国",
        "basin": "泰国湾盆地",
        "formation": "Miocene Clastic",
        "sub_layer": "中新统滨岸砂坝",
        "lithology": ["石英砂岩", "粉砂岩", "浅海泥岩"],
        "log_response": {
            "gas_sand": {"GR": "20–50", "DEN": "2.30–2.44", "CNL": "10–18", "DT": "68–84", "RT": "12–85"},
            "shale": {"GR": "80–128", "DEN": "2.52–2.62", "CNL": "22–32", "DT": "90–106"}
        },
        "gwc": {"Gulf Central": "砂坝各自封闭，气水界面分砂坝控制"},
        "hydrocarbon_type": "天然气、凝析油",
        "recommend_methods": ["近海深水浊积砂体流体识别"]
    },
    {
        "entity_type": "region_strata",
        "country": "缅甸",
        "basin": "若开盆地",
        "formation": "Pliocene Sand",
        "sub_layer": "上新统深水水道砂",
        "lithology": ["岩屑石英砂岩", "粉砂岩", "半深海泥岩"],
        "log_response": {
            "pay_sand": {"GR": "26–62", "DEN": "2.35–2.49", "CNL": "9–17", "DT": "70–86", "RT": "10–70"},
            "shale": {"GR": "84–132", "DEN": "2.53–2.63", "CNL": "21–31", "DT": "88–104"}
        },
        "gwc": {"Rakhine Deep": "水道砂体独立，不能跨水道共用流体界面"},
        "hydrocarbon_type": "天然气、少量原油",
        "recommend_methods": ["近海深水浊积砂体流体识别"]
    },
    {
        "entity_type": "region_strata",
        "country": "圭亚那",
        "basin": "圭亚那盆地",
        "formation": "Stabroek",
        "sub_layer": "坎潘阶浊积朵叶砂",
        "lithology": ["纯净石英砂岩", "粉砂岩", "远洋泥岩"],
        "log_response": {
            "oil_sand": {"GR": "20–55", "DEN": "2.32–2.46", "CNL": "6–14", "DT": "70–86", "RT": "12–100"},
            "shale": {"GR": "82–130", "DEN": "2.54–2.64", "CNL": "18–28", "DT": "90–106"}
        },
        "gwc": {"Stabroek Block": "每个朵叶体独立油水界面，分隔极强"},
        "hydrocarbon_type": "轻质原油、伴生气",
        "recommend_methods": ["近海深水浊积砂体流体识别"]
    },
    {
        "entity_type": "region_strata",
        "country": "苏里南",
        "basin": "苏里南盆地",
        "formation": "Campanian Turbidite",
        "sub_layer": "坎潘阶深水浊积砂",
        "lithology": ["石英砂岩", "泥质砂岩", "远洋泥岩夹层"],
        "log_response": {
            "pay_sand": {"GR": "25–60", "DEN": "2.34–2.48", "CNL": "7–15", "DT": "72–88", "RT": "10–80"},
            "shale": {"GR": "83–131", "DEN": "2.53–2.63", "CNL": "19–29", "DT": "89–105"}
        },
        "gwc": {"Deep Water Block": "朵叶、水道砂体互相分隔，界面独立"},
        "hydrocarbon_type": "轻质原油、伴生气",
        "recommend_methods": ["近海深水浊积砂体流体识别"]
    }
]


def inject_base_batches(store: GraphStore):
    for ent in BATCH_BASE:
        ok, msg = validate_entity(ent)
        if not ok:
            raise ValueError(f"基础批次校验失败: {msg}, name={ent.get('name') or ent.get('formation')}")
        store.upsert_entity(ent)


def inject_batch_24th_oversea(store: GraphStore):
    for ent in BATCH_24TH_OVERSEA_COMBINED:
        ok, msg = validate_entity(ent)
        if not ok:
            raise ValueError(f"年会/海外批次校验失败: {msg}, name={ent.get('name') or ent.get('formation')}")
        store.upsert_entity(ent)
    store.build_method_index()


def run_regression_tests():
    checks = [
        {
            "desc": "伊朗 Asmari 碳酸盐岩",
            "query": dict(country="伊朗", basin="扎格罗斯盆地", formation="Asmari", target="vug_fracture"),
            "must_have": ["碳酸盐岩孔洞裂缝分域评价法"]
        },
        {
            "desc": "尼日利亚深水浊积砂流体识别",
            "query": dict(country="尼日利亚", basin="尼日尔三角洲盆地", formation="Agbada", target="fluid"),
            "must_have": ["近海深水浊积砂体流体识别"]
        },
        {
            "desc": "塔里木巴什基奇克裂缝方法",
            "query": dict(country="中国", basin="塔里木盆地", formation="巴什基奇克组", target="fracture"),
            "must_have": ["深层超深层成像测井裂缝评价法"]
        },
        {
            "desc": "苏丹穆格莱德盆地",
            "query": dict(country="苏丹", basin="穆格莱德盆地", formation="Samma", target="fluid"),
            "must_have": ["近海深水浊积砂体流体识别"]
        },
        {
            "desc": "马来西亚马来盆地礁体",
            "query": dict(country="马来西亚", basin="马来盆地", target="vug_fracture"),
            "must_have": ["碳酸盐岩孔洞裂缝分域评价法"]
        },
        {
            "desc": "泰国湾盆地中新统砂",
            "query": dict(country="泰国", basin="泰国湾盆地", target="fluid"),
            "must_have": ["近海深水浊积砂体流体识别"]
        },
        {
            "desc": "圭亚那 Stabroek 深水浊积砂",
            "query": dict(country="圭亚那", basin="圭亚那盆地", target="fluid"),
            "must_have": ["近海深水浊积砂体流体识别"]
        }
    ]
    for ck in checks:
        res = match_methods(**ck["query"])
        got_names = [m["name"] for m in res.get("methods", [])]
        for want in ck["must_have"]:
            if want not in got_names:
                raise AssertionError(f"回归失败 [{ck['desc']}] 找不到 {want}")


def bootstrap() -> GraphStore:
    store = GraphStore()
    inject_base_batches(store)
    inject_batch_24th_oversea(store)
    run_regression_tests()
    return store


if __name__ == "__main__":
    bootstrap()
'@

Set-Content -Path $file -Value $code -Encoding UTF8
Write-Host "✅ bootstrap_knowledge.py 已完整重写（新增：泰国、缅甸、圭亚那、苏里南）" -ForegroundColor Green

Push-Location "F:\360\src"
Write-Host "`n=== 执行 logknow bootstrap ===" -ForegroundColor Cyan
& $pyExe -m logknow.core.bootstrap_knowledge

if ($LASTEXITCODE -eq 0) {
    Write-Host "`n✅ 全部校验、入库、回归通过，logint 可调用" -ForegroundColor Green
} else {
    Write-Host "`n❌ 校验 / 入库报错，停止，不会留下半残图谱" -ForegroundColor Red
    exit 1
}
Pop-Location
