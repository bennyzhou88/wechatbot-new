# -*- coding: utf-8 -*-
"""企业微信区域校准工具（只截图、只识别，不点击、不输入）。

在机器人电脑上运行一次：
    python tools/calibrate_wecom.py            # 用现有比例画框预览，并写 workspace/wecom_layout.json
    python tools/calibrate_wecom.py --auto     # 先按界面颜色自动微调会话列表右边界、输入框位置
    python tools/calibrate_wecom.py --set chat_area=0.33,0.12,0.99,0.75   # 手动改一个区域
    python tools/calibrate_wecom.py --no-ocr   # 不跑文字识别（只看框）

会生成 workspace/wecom_calibrate.png 并自动打开：
  * 彩色框 = 各个区域（会话列表、红点区、会话文字、搜索框、聊天标题、聊天区、输入框）；
  * 红圈 = 认出来的未读红点；
  * 会话旁边的文字 = 认出的群名（绿色 = 符合群名前缀，会被机器人处理）。
框不对的话，直接改 workspace/wecom_layout.json 里的比例（[左, 上, 右, 下]，0~1），再运行一次看效果。
"""
import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from drivers import wecom_vision as vision  # noqa: E402
from drivers.wecom_driver import capture_window, find_main_hwnd  # noqa: E402

OUT_PNG = os.path.join(ROOT, 'workspace', 'wecom_calibrate.png')


def _font(size):
    from PIL import ImageFont
    for name in ('msyh.ttc', 'simhei.ttf', 'simsun.ttc'):
        try:
            return ImageFont.truetype(os.path.join(os.environ.get('WINDIR', r'C:\Windows'), 'Fonts', name), size)
        except Exception:
            continue
    return ImageFont.load_default()


def _prefixes():
    """从 config.py 读企业微信群名前缀（读不到就空）。"""
    try:
        import importlib
        cfg = importlib.import_module('config')
        return list(getattr(cfg, 'WECOM_GROUP_PREFIXES', []) or [])
    except Exception:
        return []


def main():
    ap = argparse.ArgumentParser(description='企业微信区域校准')
    ap.add_argument('--auto', action='store_true', help='按界面颜色自动微调可拖动的分界线')
    ap.add_argument('--set', action='append', default=[], metavar='区域=左,上,右,下')
    ap.add_argument('--no-ocr', action='store_true')
    ap.add_argument('--no-open', action='store_true', help='不自动打开预览图')
    args = ap.parse_args()

    import numpy as np
    from PIL import ImageDraw

    hwnd = find_main_hwnd()
    if not hwnd:
        print('没找到企业微信主窗口：请先登录企业微信，并把主界面打开（不要最小化）。')
        return 1
    pil = capture_window(hwnd)
    if pil is None:
        print('截图失败：企业微信窗口是不是最小化了？')
        return 1
    img = np.array(pil)
    h, w = img.shape[:2]
    print('企业微信窗口 %d×%d' % (w, h))

    layout = vision.load_layout()
    if args.auto:
        new = vision.suggest_layout(img, layout)
        for k in layout:
            if new[k] != layout[k]:
                print('  自动微调 %s：%s → %s' % (vision.ROI_LABELS[k], layout[k], new[k]))
        layout = new
    for item in args.set:
        try:
            k, v = item.split('=', 1)
            roi = vision._valid_roi(v.split(','))
            if k not in layout or roi is None:
                raise ValueError
            layout[k] = roi
            print('  手动设置 %s = %s' % (k, roi))
        except ValueError:
            print('  --set 格式不对：%s（例：chat_area=0.33,0.12,0.99,0.75，区域名：%s）'
                  % (item, '、'.join(layout)))
            return 1

    draw = ImageDraw.Draw(pil)
    font = _font(max(12, int(h * 0.02)))
    for k, roi in layout.items():
        x0, y0, x1, y1 = vision.roi_px(layout, k, w, h)
        color = vision.ROI_COLORS[k]
        draw.rectangle([x0, y0, x1 - 1, y1 - 1], outline=color, width=2)
        draw.text((x0 + 3, y0 + 2), vision.ROI_LABELS[k], fill=color, font=font)

    badges = vision.find_badges(img, vision.roi_px(layout, 'badge_zone', w, h))
    for bx, by in badges:
        r = max(8, int(h * 0.015))
        draw.ellipse([bx - r, by - r, bx + r, by + r], outline='#ff0000', width=3)
    print('未读红点：%d 个' % len(badges))

    if not args.no_ocr:
        ocr = vision.LocalOcr()
        prefixes = _prefixes()
        sb = vision.roi_px(layout, 'session_text', w, h)
        rows = vision.parse_sessions(ocr.read(vision.crop(img, sb), sb[0], sb[1]),
                                     vision.roi_px(layout, 'session_list', w, h), badges)
        print('\n会话列表（群名前缀：%s）：' % ('、'.join(prefixes) or '未配置 WECOM_GROUP_PREFIXES'))
        for r in rows:
            hit = vision.name_matches_prefix(r.name, prefixes)
            print('  %s %s %s' % ('●' if r.unread else ' ', r.name, '  ← 会处理' if hit else ''))
            draw.rectangle([r.x0 + 1, r.top, r.x1 - 2, r.bottom - 1],
                           outline='#16a34a' if hit else '#9ca3af', width=1)
        tb = vision.roi_px(layout, 'chat_title', w, h)
        title = [l.text for l in ocr.read(vision.crop(img, tb), tb[0], tb[1])]
        print('\n聊天标题：%s' % (' / '.join(title) or '（没认出来）'))
        cb = vision.roi_px(layout, 'chat_area', w, h)
        msgs = vision.parse_messages(ocr.read(vision.crop(img, cb), cb[0], cb[1]), img, cb,
                                     title[0] if title else '')
        print('\n聊天区最后几条：')
        for m in msgs[-8:]:
            print('  %s%s：%s' % (m.when + ' ' if m.when else '', m.sender, m.text[:60]))

    path = vision.save_layout(layout, extra={'校准时窗口大小': [w, h]})
    os.makedirs(os.path.dirname(OUT_PNG), exist_ok=True)
    pil.save(OUT_PNG)
    print('\n比例已写入 %s' % path)
    print('预览图 %s' % OUT_PNG)
    if not args.no_open:
        try:
            os.startfile(OUT_PNG)
        except Exception:
            pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
