# -*- coding: utf-8 -*-
"""R188 专项解释新列 → 变量库/图例/交互绘图全覆盖自检。

运行：
    python -m logsys.test_special_catalog_20261224

覆盖 special_interpretation.py 写盘的全部 13 列：
分类、单位、刻度、图例命中、磁盘正式库增量保留、logvis 现场条目构造。
"""
from . import variable_catalog as vc
from . import project_model as pm
import logvis as lv

PASS, FAIL = [], []


def check(n, c, d=''):
    (PASS if c else FAIL).append(n)
    print(('  PASS  ' if c else '  FAIL  ') + n + ('' if c else '  ' + str(d)))


SPECIAL_COLS = (
    'NMR_MFI', 'NMR_BVI_FRAC', 'NMR_K_mD', 'NMR_LONG_FRAC',
    'NMR_PORE_THROAT_UM', 'NMR_RES_CLASS', 'IMG_FRAC_SCORE',
    'IMG_FRAC_CONF', 'IMG_SHMAX_AZ', 'IMG_BREAKOUT_FLAG',
    'IMG_OVERGAUGE', 'SPECIAL_INTERPRETATION', 'CROSS_CHECK',
)

QUALITATIVE = {
    'NMR_RES_CLASS': (
        '无资料', '非储层', '有效储层（好）', '有效储层（中等）', '低效/致密',
        '可动流体高（渗透率未标定）', '可动流体中（渗透率未标定）',
        '高束缚水（渗透率未标定）',
    ),
    'IMG_FRAC_CONF': (
        '无', '双证（张开裂缝高置信）', '单证（电成像：需排除泥质条带/层理）',
        '单证（声成像：需排除井壁粗糙/扩径）', '未发育', '无资料',
    ),
    'SPECIAL_INTERPRETATION': (
        '裂缝型有效储层', '高束缚水低产', '常规有效储层', '低效储层',
    ),
}

NUMERIC_EXPECT = {
    'NMR_MFI': ('核磁族', 'v/v', 'linear'),
    'NMR_BVI_FRAC': ('核磁族', 'v/v', 'linear'),
    'NMR_K_mD': ('核磁族', 'mD', 'log'),
    'NMR_LONG_FRAC': ('核磁族', 'v/v', 'linear'),
    'NMR_PORE_THROAT_UM': ('核磁族', 'um', 'log'),
    'IMG_FRAC_SCORE': ('电成像族', '', 'linear'),
    'IMG_SHMAX_AZ': ('电成像族', 'deg', 'linear'),
    'IMG_BREAKOUT_FLAG': ('电成像族', '', 'linear'),
    'IMG_OVERGAUGE': ('电成像族', '', 'linear'),
}


def test_seed_and_disk():
    print('\n== 种子库与磁盘正式库覆盖 ==')
    seed = {vc._key(v['key']): v for v in vc.default_catalog()['variables']}
    live = {vc._key(v['key']): v for v in vc.get_catalog()['variables']}
    for c in SPECIAL_COLS:
        k = vc._key(c)
        check('种子库登记 %s' % c, k in seed, seed.get(k))
        check('磁盘正式库登记 %s' % c, k in live, live.get(k))
    # 用户自定义变量必须保留（不能 reset_defaults 覆盖）
    check('磁盘库保留用户自定义变量 AT10/M2RX/PORD',
          all(vc._key(x) in live for x in ('AT10', 'M2RX', 'PORD')))
    check('磁盘库含 4 个专项解释图例',
          all(vc.legend(x) for x in ('NMR_RES_CLASS', 'IMG_FRAC_CONF',
                                     'SPECIAL_INTERPRETATION', 'CROSS_CHECK')))


def test_classify():
    print('\n== 分类 / 单位 / 刻度 ==')
    for c in SPECIAL_COLS:
        i = vc.classify(c)
        check('%s 不落未分类/错误色' % c,
              i['group'] != '未分类' and i['color'] != 'error', i)
        check('%s 项目模型委托一致' % c,
              pm.classify_variable(c)['group_id'] == i['group_id'])
    for c, (grp, unit, scale) in NUMERIC_EXPECT.items():
        i = vc.classify(c)
        check('%s 族/单位/刻度 %s/%s/%s' % (c, grp, unit, scale),
              i['group'] == grp and (i['unit'] or '') == unit
              and i['scale'] == scale and i['draw_mode'] == scale, i)
    for c in QUALITATIVE:
        i = vc.classify(c)
        check('%s 定性道 + 图例' % c,
              i['draw_mode'] == 'qualitative' and i['legend_id']
              and i['kind'] == 'qualitative', i)


def test_legend_values():
    print('\n== 图例覆盖专项解释全部实际取值 ==')
    for col, vals in QUALITATIVE.items():
        lid = vc.legend_for(col)
        codes = vc.legend_codes(lid)
        for v in vals:
            check('%s 图例命中「%s」' % (col, v),
                  v in codes and bool(codes[v][0]) and bool(codes[v][1]),
                  codes.get(v))
    cc = vc.legend_codes(vc.legend_for('CROSS_CHECK'))
    check('CROSS_CHECK 图例覆盖 6 类提示别名',
          all(k in cc for k in ('LOW_MFI', 'LOW_PERM', 'FRAC_HC',
                                'FRAC_NON_HC', 'HIGH_BVI_NOTE', 'UNSTABLE')),
          list(cc))


def test_logview_item():
    print('\n== logvis 现场曲线条目 ==')
    for c in SPECIAL_COLS:
        item = lv._ad_hoc_curve_item(c)
        check('%s 可构造 CurveItem' % c, item is not None and item.column == c, item)
        if item is None:
            continue
        info = vc.classify(c)
        check('%s 绘图方式/图例一致' % c,
              item.draw_mode == info['draw_mode']
              and item.legend_id == info['legend_id']
              and item.kind == info['kind'],
              (item.draw_mode, item.legend_id, item.kind))
        if c in QUALITATIVE:
            codes = vc.legend_codes(item.legend_id)
            check('%s 首取值命中色块标签' % c,
                  QUALITATIVE[c][0] in codes, codes.get(QUALITATIVE[c][0]))


if __name__ == '__main__':
    test_seed_and_disk()
    test_classify()
    test_legend_values()
    test_logview_item()
    print('\n结果: %d PASS / %d FAIL' % (len(PASS), len(FAIL)))
    if FAIL:
        raise SystemExit(1)
