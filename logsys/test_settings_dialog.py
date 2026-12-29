# -*- coding: utf-8 -*-
"""R150 设置中心回归：五页签、配置读写、图版写回、项目源根写回。"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)

from logsys import qtgui as _qg  # noqa: E402  (先触发 fitz 预加载，避免 onnxruntime 与 Qt DLL 冲突)

app = _qg.get_app()

from logsys import project_config as pcfg  # noqa: E402
from logsys.project_browser import _SettingsDialog, _read_pdf_mode  # noqa: E402

FAILS = []


def check(name, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + name + ((' | ' + str(detail)) if detail else ''))
    if not ok:
        FAILS.append(name)


def main():
    tmp = tempfile.mkdtemp(prefix='logint_settings_')
    try:
        os.makedirs(os.path.join(tmp, 'templates'))
        src_cfg = os.path.join(SRC, 'logint.json')
        if os.path.exists(src_cfg):
            shutil.copy2(src_cfg, os.path.join(tmp, 'logint.json'))
        else:
            # logint.json 属本机配置（gitignore），干净检出时用最小种子替代
            seed = {
                'interpretation': {'min_porosity': 0.05},
                'vsh_method': 6,
                'kb_framework': {
                    'enabled': True, 'gate_min': 60,
                    'core_categories': ['basic_data'],
                    'weights': {'region': 30, 'clause': 25, 'cases': 20,
                                'entry': 15, 'well': 10},
                },
            }
            with open(os.path.join(tmp, 'logint.json'), 'w', encoding='utf-8') as f:
                json.dump(seed, f, ensure_ascii=False, indent=2)
        for name in ('qlpt.json', 'cmpt.json'):
            shutil.copy2(os.path.join(SRC, 'templates', name),
                         os.path.join(tmp, 'templates', name))
        proj = os.path.join(tmp, 'project')
        os.makedirs(proj)
        pcfg.save_config(proj, {'version': 1, 'source_roots': [], 'wells': {}})

        # 先验证 0 值不被默认值覆盖（此前 `or default` 会把 0 当成缺省）
        cfg0 = json.load(open(os.path.join(tmp, 'logint.json'), encoding='utf-8'))
        cfg0['kb_framework']['weights']['region'] = 0
        with open(os.path.join(tmp, 'logint.json'), 'w', encoding='utf-8') as f:
            json.dump(cfg0, f, ensure_ascii=False, indent=2)

        dlg = _SettingsDialog(None, project_root=proj, repo_root=tmp)
        check('五个设置页签', dlg.tabs.count() == 5, dlg.tabs.count())
        titles = [dlg.tabs.tabText(i) for i in range(dlg.tabs.count())]
        check('页签名称完整', titles == ['解释前置', '知识库（logknow）', '绘图（logvis）',
                                         '项目资料', '高级参数'], titles)
        check('高级参数表非空', dlg.adv_table.rowCount() > 20, dlg.adv_table.rowCount())
        check('PDF 默认矢量', _read_pdf_mode(tmp) == 'vector', _read_pdf_mode(tmp))
        check('零权重原样保留', dlg._field_value('kb_framework.weights.region') == 0,
              dlg._field_value('kb_framework.weights.region'))
        for path, w, kind in dlg._fields:
            if path == 'kb_framework.weights.region':
                w.setValue(30)

        dlg.pdf_mode_combo.setCurrentIndex(dlg.pdf_mode_combo.findData('raster'))
        dlg.den_m_spin.setValue(500)
        dlg.den_ft_spin.setValue(480)
        dlg.core_cats_edit.setText('basic_data,lithology,log_interpretation,testing')
        dlg.source_roots_edit.setPlainText(os.path.join(tmp, 'srcA') + '\n' +
                                          os.path.join(tmp, 'srcB'))
        os.makedirs(os.path.join(tmp, 'srcA'))
        os.makedirs(os.path.join(tmp, 'srcB'))
        ok, msg = dlg.apply()
        check('保存成功', ok, msg)

        check('PDF 已写回位图', _read_pdf_mode(tmp) == 'raster', _read_pdf_mode(tmp))
        ql = json.load(open(os.path.join(tmp, 'templates', 'qlpt.json'), encoding='utf-8'))
        cm = json.load(open(os.path.join(tmp, 'templates', 'cmpt.json'), encoding='utf-8'))
        check('qlpt 米制比例尺写回', ql['figure']['curve_scale_den']['m'] == 500,
              ql['figure']['curve_scale_den'])
        check('qlpt 英制比例尺写回', ql['figure']['curve_scale_den']['ft'] == 480,
              ql['figure']['curve_scale_den'])
        check('cmpt 比例尺写回', cm['figure']['curve_scale'] == '1:500'
              and cm['figure']['curve_scale_den'] == 480,
              (cm['figure']['curve_scale'], cm['figure']['curve_scale_den']))
        li = json.load(open(os.path.join(tmp, 'logint.json'), encoding='utf-8'))
        check('解释前置写回', li['interpretation']['min_porosity'] == 0.08,
              li['interpretation']['min_porosity'])
        check('原 vsh_method=6 未被擅自改写', li.get('vsh_method') == 6,
              li.get('vsh_method'))
        check('知识库分类写回', li['kb_framework']['core_categories'] ==
              ['basic_data', 'lithology', 'log_interpretation', 'testing'],
              li['kb_framework']['core_categories'])
        check('权重仍为 100', sum(li['kb_framework']['weights'].values()) == 100,
              li['kb_framework']['weights'])
        pc = pcfg.load_config(proj)
        check('项目源根写回', len(pc['source_roots']) == 2, pc['source_roots'])
        check('项目井记录未丢', 'wells' in pc, pc.keys())

        # 高级参数里半截 JSON 必须被拦下，不能静默存成字符串
        row = None
        for r in range(dlg.adv_table.rowCount()):
            if dlg.adv_table.item(r, 0).text() == 'casing.dt_min':
                row = r
                break
        check('高级参数含 casing.dt_min', row is not None)
        if row is not None:
            old = dlg.adv_table.item(row, 1).text()
            dlg.adv_table.item(row, 1).setText('[bad')
            ok2, msg2 = dlg.apply()
            check('半截 JSON 被拒', (not ok2) and 'casing.dt_min' in msg2, msg2)
            dlg.adv_table.item(row, 1).setText(old)
        dlg.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print('\nRESULT:', 'PASS' if not FAILS else 'FAIL %d: %s' % (len(FAILS), FAILS))
    return 0 if not FAILS else 1


if __name__ == '__main__':
    raise SystemExit(main())
