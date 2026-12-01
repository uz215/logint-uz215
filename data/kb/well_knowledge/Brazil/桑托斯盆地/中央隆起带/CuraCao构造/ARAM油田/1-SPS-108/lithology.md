---
title: 1-SPS-108 / 地层岩性
category: lithology
well_name: 1-SPS-108
country: Brazil
basin: 桑托斯盆地
sag: 中央隆起带
structure: CuraCao构造
field: ARAM油田
generator: kb_ingest
region: 桑托斯盆地
updated_at: 2026-11-08 19:14:13
---
# 1-SPS-108 / lithology

## R149 人工修正（2026-11-30）：6475–6978、6978–7040、7040–7134.45 m

> 本井 6475 m 以下不是“整段灰岩”。依据 DWFE/DxFE 双铁指数、RHOB、RT、岩心宏微观鉴定与 WL Composite 重新分段；本节结论优先于下方自动抽取的旧表。

| 顶 m | 底 m | 岩性 | 流体/储层 | 依据 |
|---|---|---|---|---|
| 6475.0 | 6978.0 | volcanic（玄武岩为主，蚀变） | NonReservoir | DWFE 中位 0.080、DxFE 0.014、RHOB 2.813、RT 98.1、GR 86.6；岩心玄武岩 |
| 6978.0 | 7040.0 | dolomite / carbonate | 保留原 OIL（仅 6982.97–6996.99 m 93 点） | DWFE 0.003、DxFE 0.000、RHOB 2.676、RT 56.8、GR 75.9；WL 碳酸盐道；该段无连续薄片 |
| 7040.0 | 7134.4536 | volcanic（玄武岩为主，强蚀变） | NonReservoir | DWFE 0.093、DxFE 0.031、RHOB 2.784、RT 31.9、GR 153.7；7047–7113 m 薄片玄武岩；下段低 RT 不否定 |

关键反例：元素反演在 6475–6978 m 蚀变玄武岩段给出 `VOL_CALCITE≈0.9`，旧逻辑按“单矿物≥0.45 且占矿物≥50%”先定成 limestone，导致 3301 点误判。R149 改为铁质火成岩掩码优先（`DWFE≥0.045`、`DXFE≥0.003` 或 `DWFE≥0.060`、`RHOB≥2.70`、`GR≤180`），火成岩段不再被碳酸盐矿物定名覆盖；火山段孔隙度显示归零。

区域方法与适用边界见专题：`data/kb/topics/巴西深海火成岩识别.md`。曲线拼写统一为 **DWFE、DxFE**（不是 DWxFE），代码曲线名 `DWFE_WALK2`、`DXFE_WALK2`。

## 自动抽取（2026-11-08 18:36）

> 由 `kb_ingest` 从井资料目录抽取；只收无歧义项，待核见本节末。源：`CuraCao-1井数据 .xlsx`、`Curacao-1井2022-0216.pptx`、`（CNLC）巴西古拉绍-1井DST（与PLT&MDT结合）初步分析.pptx`、`巴西阿拉姆项目Curacao-1井跟踪日报(2021-11-14）-1.pdf`、`井目录知识流水线(build_well_knowledge)`

### 层段—岩性（19）

| 顶 m | 底 m | 岩性 | 来源 | 置信 |
|---|---|---|---|---|
| 6450.00 | 6475.00 | 碳酸盐岩 | Curacao-1井2022-0216.pptx@S13 | 0.60 |
| 6304.30 | 6310.00 | An,calcite,Dolo,Qz,Halite | 录井岩性大段(lithall/录井-岩性大段)：M Lula（按井段裁剪） | 0.80 |
| 6310.00 | 6319.00 | Carbonate,Qz,Dolo,Clay,Anhydrite | 录井岩性大段(lithall/录井-岩性大段)：M Lula | 0.80 |
| 6319.00 | 6350.00 | Carbonate,Qz,Dolo,Clay,Anhydrite | 录井岩性大段(lithall/录井-岩性大段)：BVE110 | 0.80 |
| 6350.00 | 6420.00 | Carbonate,Qz,Dolo,Clay,Anhydrite | 录井岩性大段(lithall/录井-岩性大段)：BVE120 | 0.80 |
| 6420.00 | 6439.00 | Carbonate,Qz,Dolo,Clay,Anhydrite | 录井岩性大段(lithall/录井-岩性大段)：BVE130 | 0.80 |
| 6439.00 | 6475.00 | Carbonate,Qz,Dolo,Clay,Anhydrite | 录井岩性大段(lithall/录井-岩性大段)：BVE200 | 0.80 |
| 6475.00 | 6978.00 | volcanic（玄武岩为主，蚀变） | R149：DWFE/DxFE 双铁指数 + 岩心（覆盖原录井 Ca_Spar，cal 误判） | 0.90 |
| 6978.00 | 7040.00 | dolomite / carbonate | R149：DWFE≈0、DxFE=0 + RHOB 2.676 + WL 碳酸盐道 | 0.85 |
| 7040.00 | 7134.45 | volcanic（玄武岩为主，强蚀变） | R149：DWFE/DxFE + 7047–7113 m 薄片玄武岩 | 0.90 |
| 6319.40 | 6337.40 | dolomite | SWC井壁取心(2块)：BVE110 | 0.85 |
| 6362.70 | 6417.10 | dolomite | SWC井壁取心(3块)：BVE120 | 0.85 |
| 6425.60 | 6432.50 | dolomite | SWC井壁取心(2块)：BVE130 | 0.85 |
| 6447.10 | 6471.70 | dolomite | SWC井壁取心(4块)：BVE200 | 0.85 |
| 6985.60 | 7006.30 | dolomite | SWC井壁取心(2块)：未提供 | 0.85 |
| 6319.30 | 6349.70 | limestone | SWC井壁取心(13块)：BVE110 | 0.85 |
| 6352.00 | 6419.50 | limestone | SWC井壁取心(9块)：BVE120 | 0.85 |
| 6422.30 | 6438.10 | limestone | SWC井壁取心(8块)：BVE130 | 0.85 |
| 6439.80 | 6475.20 | limestone | SWC井壁取心(8块)：BVE200 | 0.85 |
| 6312.10 | 6317.00 | limestone | SWC井壁取心(3块)：M Lula | 0.85 |

### 参数（4）

| 参数 | 值 | 单位 | 来源 |
|---|---|---|---|
| 孔隙度 | 6.0 | % | 巴西阿拉姆项目Curacao-1井跟踪日报(2021-11-14）-1.pdf@P8 |
| 含油饱和度 | 70.8 | % | CuraCao-1井数据 .xlsx@SHEET:认识 |
| 渗透率 | 8.7 | mD | （CNLC）巴西古拉绍-1井DST（与PLT&MDT结合）初步分析.pptx@S17 |
| 孔隙度（钻井取心物性统计） | 4.4 | % | 钻井取心物性统计（井目录标定表） |

### 待核（4）

- CT_GEG_001_22_SPS-108_petro_macro &amp; micro PA（火成岩壁心宏微观鉴定报告）.pdf@P6：250.0-300.0 m 超出本井解释井段 6304-7030 m，未入库（疑地表/岩心编号）
- Curacao-1井阶段汇报（测井）.pptx@S15：120.0-180.0 m 超出本井解释井段 6304-7030 m，未入库（疑地表/岩心编号）
- 录井岩性大段(lithall/录井-岩性大段)：未提供：6300.0-6302.0 m 完全在本井解释井段 6304-7030 m 之外，未入库
- SWC井壁取心(21块)：未提供：取样跨度 502.0 m（6536.9-7038.9），非连续岩性段，未入库

> 原“7040.0-7130.0 m 超出旧解释井段 6304-7030 m”一条已由 R149 解除：该段按火成岩纳入 7040.0–7134.4536 m。

```json
{
  "zones": [
    {
      "top": 6300.0,
      "base": 6302.0,
      "lith": "An,calcite,Dolo,Qz,Halite",
      "formation": "未提供",
      "source": "lithall/录井-岩性大段"
    },
    {
      "top": 6302.0,
      "base": 6310.0,
      "lith": "An,calcite,Dolo,Qz,Halite",
      "formation": "M Lula",
      "source": "lithall/录井-岩性大段"
    },
    {
      "top": 6310.0,
      "base": 6319.0,
      "lith": "Carbonate,Qz,Dolo,Clay,Anhydrite",
      "formation": "M Lula",
      "source": "lithall/录井-岩性大段"
    },
    {
      "top": 6319.0,
      "base": 6350.0,
      "lith": "Carbonate,Qz,Dolo,Clay,Anhydrite",
      "formation": "BVE110",
      "source": "lithall/录井-岩性大段"
    },
    {
      "top": 6350.0,
      "base": 6420.0,
      "lith": "Carbonate,Qz,Dolo,Clay,Anhydrite",
      "formation": "BVE120",
      "source": "lithall/录井-岩性大段"
    },
    {
      "top": 6420.0,
      "base": 6439.0,
      "lith": "Carbonate,Qz,Dolo,Clay,Anhydrite",
      "formation": "BVE130",
      "source": "lithall/录井-岩性大段"
    },
    {
      "top": 6439.0,
      "base": 6475.0,
      "lith": "Carbonate,Qz,Dolo,Clay,Anhydrite",
      "formation": "BVE200",
      "source": "lithall/录井-岩性大段"
    },
    {
      "top": 6475.0,
      "base": 6978.0,
      "lith": "volcanic",
      "formation": "未提供",
      "source": "R149 DWFE/DxFE + 岩心玄武岩（覆盖原录井 Ca_Spar，cal）"
    },
    {
      "top": 6978.0,
      "base": 7040.0,
      "lith": "dolomite/carbonate",
      "formation": "未提供",
      "source": "R149 DWFE≈0、DxFE=0 + WL 碳酸盐道"
    },
    {
      "top": 7040.0,
      "base": 7134.4536,
      "lith": "volcanic",
      "formation": "未提供",
      "source": "R149 DWFE/DxFE + 7047–7113 m 薄片玄武岩"
    }
  ],
  "xrd_bins": [
    {
      "top": 4700.0,
      "base": 4750.0,
      "n": 3,
      "minerals": {
        "XRD_CAL": {
          "n": 3,
          "min": 0.1695,
          "median": 0.198,
          "max": 0.223
        },
        "XRD_DOL": {
          "n": 3,
          "min": 0.023,
          "median": 0.08,
          "max": 0.1
        },
        "XRD_QTZ": {
          "n": 3,
          "min": 0.251,
          "median": 0.302,
          "max": 0.333
        },
        "XRD_KFD": {
          "n": 3,
          "min": 0.144,
          "median": 0.205,
          "max": 0.224
        },
        "XRD_PLG": {
          "n": 3,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        }
      },
      "formation": "未提供",
      "lith_inferred": "mixed",
      "depth_basis": "mud_logging(approx)"
    },
    {
      "top": 4750.0,
      "base": 4800.0,
      "n": 6,
      "minerals": {
        "XRD_CAL": {
          "n": 6,
          "min": 0.143,
          "median": 0.2915,
          "max": 0.458
        },
        "XRD_DOL": {
          "n": 6,
          "min": 0.047,
          "median": 0.1708,
          "max": 0.212
        },
        "XRD_QTZ": {
          "n": 6,
          "min": 0.086,
          "median": 0.212,
          "max": 0.2995
        },
        "XRD_KFD": {
          "n": 6,
          "min": 0.144,
          "median": 0.1527,
          "max": 0.16
        },
        "XRD_PLG": {
          "n": 6,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        }
      },
      "formation": "未提供",
      "lith_inferred": "mixed",
      "depth_basis": "mud_logging(approx)"
    },
    {
      "top": 4800.0,
      "base": 4850.0,
      "n": 5,
      "minerals": {
        "XRD_CAL": {
          "n": 5,
          "min": 0.287,
          "median": 0.367,
          "max": 0.443
        },
        "XRD_DOL": {
          "n": 5,
          "min": 0.048,
          "median": 0.1065,
          "max": 0.172
        },
        "XRD_QTZ": {
          "n": 5,
          "min": 0.108,
          "median": 0.144,
          "max": 0.173
        },
        "XRD_KFD": {
          "n": 5,
          "min": 0.187,
          "median": 0.203,
          "max": 0.2435
        },
        "XRD_PLG": {
          "n": 5,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        }
      },
      "formation": "未提供",
      "lith_inferred": "mixed",
      "depth_basis": "mud_logging(approx)"
    },
    {
      "top": 4850.0,
      "base": 4900.0,
      "n": 2,
      "minerals": {
        "XRD_CAL": {
          "n": 2,
          "min": 0.231,
          "median": 0.283,
          "max": 0.335
        },
        "XRD_DOL": {
          "n": 2,
          "min": 0.062,
          "median": 0.1457,
          "max": 0.2295
        },
        "XRD_QTZ": {
          "n": 2,
          "min": 0.095,
          "median": 0.1327,
          "max": 0.1705
        },
        "XRD_KFD": {
          "n": 2,
          "min": 0.2,
          "median": 0.2465,
          "max": 0.293
        },
        "XRD_PLG": {
          "n": 2,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        }
      },
      "formation": "未提供",
      "lith_inferred": "mixed",
      "depth_basis": "mud_logging(approx)"
    },
    {
      "top": 5600.0,
      "base": 5650.0,
      "n": 5,
      "minerals": {
        "XRD_CAL": {
          "n": 5,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_DOL": {
          "n": 5,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_QTZ": {
          "n": 5,
          "min": 0.013,
          "median": 0.081,
          "max": 0.436
        },
        "XRD_KFD": {
          "n": 5,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_PLG": {
          "n": 5,
          "min": 0.235,
          "median": 0.322,
          "max": 0.419
        }
      },
      "formation": "未提供",
      "lith_inferred": "mixed",
      "depth_basis": "mud_logging(approx)"
    },
    {
      "top": 5650.0,
      "base": 5700.0,
      "n": 6,
      "minerals": {
        "XRD_CAL": {
          "n": 6,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_DOL": {
          "n": 6,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_QTZ": {
          "n": 6,
          "min": 0.0,
          "median": 0.003,
          "max": 0.013
        },
        "XRD_KFD": {
          "n": 6,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_PLG": {
          "n": 6,
          "min": 0.0,
          "median": 0.0,
          "max": 0.137
        }
      },
      "formation": "未提供",
      "lith_inferred": "mixed",
      "depth_basis": "mud_logging(approx)"
    },
    {
      "top": 5700.0,
      "base": 5750.0,
      "n": 5,
      "minerals": {
        "XRD_CAL": {
          "n": 5,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_DOL": {
          "n": 5,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_QTZ": {
          "n": 5,
          "min": 0.0,
          "median": 0.0,
          "max": 0.04
        },
        "XRD_KFD": {
          "n": 5,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_PLG": {
          "n": 5,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        }
      },
      "formation": "未提供",
      "lith_inferred": "mixed",
      "depth_basis": "mud_logging(approx)"
    },
    {
      "top": 5750.0,
      "base": 5800.0,
      "n": 6,
      "minerals": {
        "XRD_CAL": {
          "n": 6,
          "min": 0.0,
          "median": 0.014,
          "max": 0.216
        },
        "XRD_DOL": {
          "n": 6,
          "min": 0.0,
          "median": 0.0,
          "max": 0.059
        },
        "XRD_QTZ": {
          "n": 6,
          "min": 0.0,
          "median": 0.1502,
          "max": 0.325
        },
        "XRD_KFD": {
          "n": 6,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_PLG": {
          "n": 6,
          "min": 0.0,
          "median": 0.0,
          "max": 0.257
        }
      },
      "formation": "未提供",
      "lith_inferred": "mixed",
      "depth_basis": "mud_logging(approx)"
    },
    {
      "top": 5800.0,
      "base": 5850.0,
      "n": 5,
      "minerals": {
        "XRD_CAL": {
          "n": 5,
          "min": 0.0,
          "median": 0.015,
          "max": 0.1075
        },
        "XRD_DOL": {
          "n": 5,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_QTZ": {
          "n": 5,
          "min": 0.189,
          "median": 0.367,
          "max": 0.405
        },
        "XRD_KFD": {
          "n": 5,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_PLG": {
          "n": 5,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0995
        }
      },
      "formation": "未提供",
      "lith_inferred": "clastic(quartz-rich)",
      "depth_basis": "mud_logging(approx)"
    },
    {
      "top": 5850.0,
      "base": 5900.0,
      "n": 6,
      "minerals": {
        "XRD_CAL": {
          "n": 6,
          "min": 0.0,
          "median": 0.0,
          "max": 0.027
        },
        "XRD_DOL": {
          "n": 6,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_QTZ": {
          "n": 6,
          "min": 0.0,
          "median": 0.02,
          "max": 0.06
        },
        "XRD_KFD": {
          "n": 6,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_PLG": {
          "n": 6,
          "min": 0.0,
          "median": 0.0,
          "max": 0.188
        }
      },
      "formation": "未提供",
      "lith_inferred": "mixed",
      "depth_basis": "mud_logging(approx)"
    },
    {
      "top": 5900.0,
      "base": 5950.0,
      "n": 6,
      "minerals": {
        "XRD_CAL": {
          "n": 6,
          "min": 0.0,
          "median": 0.0,
          "max": 0.066
        },
        "XRD_DOL": {
          "n": 6,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_QTZ": {
          "n": 6,
          "min": 0.0,
          "median": 0.0415,
          "max": 0.09
        },
        "XRD_KFD": {
          "n": 6,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_PLG": {
          "n": 6,
          "min": 0.0,
          "median": 0.0,
          "max": 0.104
        }
      },
      "formation": "未提供",
      "lith_inferred": "mixed",
      "depth_basis": "mud_logging(approx)"
    },
    {
      "top": 5950.0,
      "base": 6000.0,
      "n": 5,
      "minerals": {
        "XRD_CAL": {
          "n": 5,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_DOL": {
          "n": 5,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_QTZ": {
          "n": 5,
          "min": 0.0,
          "median": 0.0,
          "max": 0.014
        },
        "XRD_KFD": {
          "n": 5,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_PLG": {
          "n": 5,
          "min": 0.0,
          "median": 0.0,
          "max": 0.066
        }
      },
      "formation": "未提供",
      "lith_inferred": "mixed",
      "depth_basis": "mud_logging(approx)"
    },
    {
      "top": 6000.0,
      "base": 6050.0,
      "n": 6,
      "minerals": {
        "XRD_CAL": {
          "n": 6,
          "min": 0.0,
          "median": 0.0,
          "max": 0.005
        },
        "XRD_DOL": {
          "n": 6,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0195
        },
        "XRD_QTZ": {
          "n": 6,
          "min": 0.0,
          "median": 0.0858,
          "max": 0.277
        },
        "XRD_KFD": {
          "n": 6,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_PLG": {
          "n": 6,
          "min": 0.0,
          "median": 0.077,
          "max": 0.248
        }
      },
      "formation": "未提供",
      "lith_inferred": "mixed",
      "depth_basis": "mud_logging(approx)"
    },
    {
      "top": 6050.0,
      "base": 6100.0,
      "n": 5,
      "minerals": {
        "XRD_CAL": {
          "n": 5,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_DOL": {
          "n": 5,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_QTZ": {
          "n": 5,
          "min": 0.193,
          "median": 0.441,
          "max": 0.561
        },
        "XRD_KFD": {
          "n": 5,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_PLG": {
          "n": 5,
          "min": 0.0,
          "median": 0.0,
          "max": 0.1445
        }
      },
      "formation": "未提供",
      "lith_inferred": "clastic(quartz-rich)",
      "depth_basis": "mud_logging(approx)"
    },
    {
      "top": 6100.0,
      "base": 6150.0,
      "n": 6,
      "minerals": {
        "XRD_CAL": {
          "n": 6,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_DOL": {
          "n": 6,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_QTZ": {
          "n": 6,
          "min": 0.015,
          "median": 0.0705,
          "max": 0.593
        },
        "XRD_KFD": {
          "n": 6,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_PLG": {
          "n": 6,
          "min": 0.0,
          "median": 0.037,
          "max": 0.188
        }
      },
      "formation": "未提供",
      "lith_inferred": "mixed",
      "depth_basis": "mud_logging(approx)"
    },
    {
      "top": 6150.0,
      "base": 6200.0,
      "n": 4,
      "minerals": {
        "XRD_CAL": {
          "n": 4,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_DOL": {
          "n": 4,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_QTZ": {
          "n": 4,
          "min": 0.016,
          "median": 0.0385,
          "max": 0.095
        },
        "XRD_KFD": {
          "n": 4,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_PLG": {
          "n": 4,
          "min": 0.024,
          "median": 0.144,
          "max": 0.285
        }
      },
      "formation": "未提供",
      "lith_inferred": "mixed",
      "depth_basis": "mud_logging(approx)"
    },
    {
      "top": 6200.0,
      "base": 6250.0,
      "n": 6,
      "minerals": {
        "XRD_CAL": {
          "n": 6,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_DOL": {
          "n": 6,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_QTZ": {
          "n": 6,
          "min": 0.013,
          "median": 0.0195,
          "max": 0.192
        },
        "XRD_KFD": {
          "n": 6,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_PLG": {
          "n": 6,
          "min": 0.0,
          "median": 0.0515,
          "max": 0.139
        }
      },
      "formation": "未提供",
      "lith_inferred": "mixed",
      "depth_basis": "mud_logging(approx)"
    },
    {
      "top": 6250.0,
      "base": 6300.0,
      "n": 4,
      "minerals": {
        "XRD_CAL": {
          "n": 4,
          "min": 0.0,
          "median": 0.0125,
          "max": 0.099
        },
        "XRD_DOL": {
          "n": 4,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_QTZ": {
          "n": 4,
          "min": 0.031,
          "median": 0.0885,
          "max": 0.107
        },
        "XRD_KFD": {
          "n": 4,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_PLG": {
          "n": 4,
          "min": 0.0,
          "median": 0.0,
          "max": 0.088
        }
      },
      "formation": "未提供",
      "lith_inferred": "mixed",
      "depth_basis": "mud_logging(approx)"
    },
    {
      "top": 6300.0,
      "base": 6350.0,
      "n": 8,
      "minerals": {
        "XRD_CAL": {
          "n": 8,
          "min": 0.013,
          "median": 0.294,
          "max": 0.519
        },
        "XRD_DOL": {
          "n": 8,
          "min": 0.0,
          "median": 0.254,
          "max": 0.2935
        },
        "XRD_QTZ": {
          "n": 8,
          "min": 0.09,
          "median": 0.157,
          "max": 0.289
        },
        "XRD_KFD": {
          "n": 8,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_PLG": {
          "n": 8,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        }
      },
      "formation": "BVE110",
      "lith_inferred": "limestone",
      "depth_basis": "mud_logging(approx)"
    },
    {
      "top": 6350.0,
      "base": 6400.0,
      "n": 7,
      "minerals": {
        "XRD_CAL": {
          "n": 7,
          "min": 0.0,
          "median": 0.562,
          "max": 0.725
        },
        "XRD_DOL": {
          "n": 7,
          "min": 0.0,
          "median": 0.262,
          "max": 0.329
        },
        "XRD_QTZ": {
          "n": 7,
          "min": 0.05,
          "median": 0.152,
          "max": 0.26
        },
        "XRD_KFD": {
          "n": 7,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_PLG": {
          "n": 7,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        }
      },
      "formation": "BVE120",
      "lith_inferred": "limestone",
      "depth_basis": "mud_logging(approx)"
    },
    {
      "top": 6400.0,
      "base": 6450.0,
      "n": 5,
      "minerals": {
        "XRD_CAL": {
          "n": 5,
          "min": 0.244,
          "median": 0.38,
          "max": 0.54
        },
        "XRD_DOL": {
          "n": 5,
          "min": 0.329,
          "median": 0.371,
          "max": 0.403
        },
        "XRD_QTZ": {
          "n": 5,
          "min": 0.056,
          "median": 0.137,
          "max": 0.281
        },
        "XRD_KFD": {
          "n": 5,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_PLG": {
          "n": 5,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        }
      },
      "formation": "BVE130",
      "lith_inferred": "carbonate(mixed)",
      "depth_basis": "mud_logging(approx)"
    },
    {
      "top": 6450.0,
      "base": 6500.0,
      "n": 6,
      "minerals": {
        "XRD_CAL": {
          "n": 6,
          "min": 0.049,
          "median": 0.109,
          "max": 0.212
        },
        "XRD_DOL": {
          "n": 6,
          "min": 0.174,
          "median": 0.3675,
          "max": 0.423
        },
        "XRD_QTZ": {
          "n": 6,
          "min": 0.217,
          "median": 0.2695,
          "max": 0.36
        },
        "XRD_KFD": {
          "n": 6,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_PLG": {
          "n": 6,
          "min": 0.0,
          "median": 0.065,
          "max": 0.324
        }
      },
      "formation": "BVE200",
      "lith_inferred": "mixed",
      "depth_basis": "mud_logging(approx)"
    },
    {
      "top": 6500.0,
      "base": 6550.0,
      "n": 1,
      "minerals": {
        "XRD_CAL": {
          "n": 1,
          "min": 0.285,
          "median": 0.285,
          "max": 0.285
        },
        "XRD_DOL": {
          "n": 1,
          "min": 0.025,
          "median": 0.025,
          "max": 0.025
        },
        "XRD_QTZ": {
          "n": 1,
          "min": 0.112,
          "median": 0.112,
          "max": 0.112
        },
        "XRD_KFD": {
          "n": 1,
          "min": 0.0,
          "median": 0.0,
          "max": 0.0
        },
        "XRD_PLG": {
          "n": 1,
          "min": 0.196,
          "median": 0.196,
          "max": 0.196
        }
      },
      "formation": "未提供",
      "lith_inferred": "mixed",
      "depth_basis": "mud_logging(approx)"
    }
  ],
  "auto_ingest": {
    "generated_at": "2026-11-08 18:36",
    "intervals": [
      {
        "top": 6450.0,
        "base": 6475.0,
        "lith": "碳酸盐岩",
        "cat": "lithology",
        "src": "Curacao-1井2022-0216.pptx@S13",
        "conf": 0.6
      },
      {
        "top": 6304.3,
        "base": 6310.0,
        "lith": "An,calcite,Dolo,Qz,Halite",
        "cat": "lithology",
        "src": "录井岩性大段(lithall/录井-岩性大段)：M Lula（按井段裁剪）",
        "conf": 0.8
      },
      {
        "top": 6310.0,
        "base": 6319.0,
        "lith": "Carbonate,Qz,Dolo,Clay,Anhydrite",
        "cat": "lithology",
        "src": "录井岩性大段(lithall/录井-岩性大段)：M Lula",
        "conf": 0.8
      },
      {
        "top": 6319.0,
        "base": 6350.0,
        "lith": "Carbonate,Qz,Dolo,Clay,Anhydrite",
        "cat": "lithology",
        "src": "录井岩性大段(lithall/录井-岩性大段)：BVE110",
        "conf": 0.8
      },
      {
        "top": 6350.0,
        "base": 6420.0,
        "lith": "Carbonate,Qz,Dolo,Clay,Anhydrite",
        "cat": "lithology",
        "src": "录井岩性大段(lithall/录井-岩性大段)：BVE120",
        "conf": 0.8
      },
      {
        "top": 6420.0,
        "base": 6439.0,
        "lith": "Carbonate,Qz,Dolo,Clay,Anhydrite",
        "cat": "lithology",
        "src": "录井岩性大段(lithall/录井-岩性大段)：BVE130",
        "conf": 0.8
      },
      {
        "top": 6439.0,
        "base": 6475.0,
        "lith": "Carbonate,Qz,Dolo,Clay,Anhydrite",
        "cat": "lithology",
        "src": "录井岩性大段(lithall/录井-岩性大段)：BVE200",
        "conf": 0.8
      },
      {
        "top": 6475.0,
        "base": 6978.0,
        "lith": "volcanic",
        "cat": "lithology",
        "src": "R149 DWFE/DxFE + 岩心玄武岩（覆盖原录井 Ca_Spar，cal）",
        "conf": 0.9
      },
      {
        "top": 6978.0,
        "base": 7040.0,
        "lith": "dolomite/carbonate",
        "cat": "lithology",
        "src": "R149 DWFE≈0、DxFE=0 + WL 碳酸盐道",
        "conf": 0.85
      },
      {
        "top": 7040.0,
        "base": 7134.4536,
        "lith": "volcanic",
        "cat": "lithology",
        "src": "R149 DWFE/DxFE + 7047–7113 m 薄片玄武岩",
        "conf": 0.9
      },
      {
        "top": 6319.4,
        "base": 6337.4,
        "lith": "dolomite",
        "cat": "lithology",
        "src": "SWC井壁取心(2块)：BVE110",
        "conf": 0.85
      },
      {
        "top": 6362.7,
        "base": 6417.1,
        "lith": "dolomite",
        "cat": "lithology",
        "src": "SWC井壁取心(3块)：BVE120",
        "conf": 0.85
      },
      {
        "top": 6425.6,
        "base": 6432.5,
        "lith": "dolomite",
        "cat": "lithology",
        "src": "SWC井壁取心(2块)：BVE130",
        "conf": 0.85
      },
      {
        "top": 6447.1,
        "base": 6471.7,
        "lith": "dolomite",
        "cat": "lithology",
        "src": "SWC井壁取心(4块)：BVE200",
        "conf": 0.85
      },
      {
        "top": 6985.6,
        "base": 7006.3,
        "lith": "dolomite",
        "cat": "lithology",
        "src": "SWC井壁取心(2块)：未提供",
        "conf": 0.85
      },
      {
        "top": 6319.3,
        "base": 6349.7,
        "lith": "limestone",
        "cat": "lithology",
        "src": "SWC井壁取心(13块)：BVE110",
        "conf": 0.85
      },
      {
        "top": 6352.0,
        "base": 6419.5,
        "lith": "limestone",
        "cat": "lithology",
        "src": "SWC井壁取心(9块)：BVE120",
        "conf": 0.85
      },
      {
        "top": 6422.3,
        "base": 6438.1,
        "lith": "limestone",
        "cat": "lithology",
        "src": "SWC井壁取心(8块)：BVE130",
        "conf": 0.85
      },
      {
        "top": 6439.8,
        "base": 6475.2,
        "lith": "limestone",
        "cat": "lithology",
        "src": "SWC井壁取心(8块)：BVE200",
        "conf": 0.85
      },
      {
        "top": 6312.1,
        "base": 6317.0,
        "lith": "limestone",
        "cat": "lithology",
        "src": "SWC井壁取心(3块)：M Lula",
        "conf": 0.85
      }
    ],
    "params": {
      "孔隙度": {
        "value": 6.0,
        "unit": "%",
        "cat": "lithology",
        "src": "巴西阿拉姆项目Curacao-1井跟踪日报(2021-11-14）-1.pdf@P8",
        "conf": 0.6
      },
      "含油饱和度": {
        "value": 70.8,
        "unit": "%",
        "cat": "lithology",
        "src": "CuraCao-1井数据 .xlsx@SHEET:认识",
        "conf": 0.6
      },
      "渗透率": {
        "value": 8.7,
        "unit": "mD",
        "cat": "lithology",
        "src": "（CNLC）巴西古拉绍-1井DST（与PLT&MDT结合）初步分析.pptx@S17",
        "conf": 0.6
      },
      "孔隙度（钻井取心物性统计）": {
        "value": 4.4,
        "unit": "%",
        "cat": "lithology",
        "src": "钻井取心物性统计（井目录标定表）",
        "conf": 0.85
      }
    },
    "levels": [],
    "sources": [
      "CuraCao-1井数据 .xlsx",
      "Curacao-1井2022-0216.pptx",
      "井目录知识流水线(build_well_knowledge)",
      "巴西阿拉姆项目Curacao-1井跟踪日报(2021-11-14）-1.pdf",
      "（CNLC）巴西古拉绍-1井DST（与PLT&MDT结合）初步分析.pptx"
    ],
    "pending": [
      "CT_GEG_001_22_SPS-108_petro_macro &amp; micro PA（火成岩壁心宏微观鉴定报告）.pdf@P6：250.0-300.0 m 超出本井解释井段 6304-7030 m，未入库（疑地表/岩心编号）",
      "Curacao-1井阶段汇报（测井）.pptx@S15：120.0-180.0 m 超出本井解释井段 6304-7030 m，未入库（疑地表/岩心编号）",
      "录井岩性大段(lithall/录井-岩性大段)：未提供：6300.0-6302.0 m 完全在本井解释井段 6304-7030 m 之外，未入库",
      "SWC井壁取心(21块)：未提供：取样跨度 502.0 m（6536.9-7038.9），非连续岩性段，未入库"
    ]
  }
}
```

