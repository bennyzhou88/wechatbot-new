# -*- coding: utf-8 -*-
"""企业微信界面「看图」部分：窗口比例分区、本地 OCR、未读红点、会话列表和聊天内容解析。

这里不碰鼠标键盘，也不调 Windows 接口，只处理截图（numpy 数组）和 OCR 结果，方便单元测试。
所有区域都按窗口宽高的比例（0.0~1.0）存放，实际像素 = 比例 × 当前窗口大小；
换电脑时用 tools/calibrate_wecom.py 校准，结果写在 workspace/wecom_layout.json。
"""
import json
import logging
import os
import re
import threading
from dataclasses import dataclass

log = logging.getLogger('drivers')

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LAYOUT_FILE = os.path.join(ROOT, 'workspace', 'wecom_layout.json')

# 默认比例：2026-12-02 在开发机企业微信 5.0.13（窗口 986×650，100% 缩放）上量的。
# [左, 上, 右, 下]，都是占窗口宽/高的比例。
DEFAULT_LAYOUT = {
    'session_list': [0.062, 0.100, 0.322, 1.000],   # 左侧会话列表（头像 + 名字 + 预览）
    'badge_zone':   [0.062, 0.100, 0.140, 1.000],   # 未读红点所在的竖条（头像右上角），不含最左侧导航栏的红点
    'session_text': [0.118, 0.100, 0.322, 1.000],   # 会话名字/预览文字（OCR 只认这一块，快）
    'search_box':   [0.078, 0.031, 0.265, 0.085],   # 顶部搜索框
    'chat_title':   [0.330, 0.015, 0.900, 0.068],   # 右侧聊天标题（群名）
    'chat_area':    [0.325, 0.123, 0.995, 0.762],   # 聊天内容区
    'input_box':    [0.345, 0.830, 0.980, 0.940],   # 输入框里打字的位置（不含上面的工具栏）
}
ROI_COLORS = {'session_list': '#3b82f6', 'badge_zone': '#ef4444', 'session_text': '#06b6d4',
              'search_box': '#a855f7', 'chat_title': '#f59e0b', 'chat_area': '#22c55e',
              'input_box': '#ec4899'}
ROI_LABELS = {'session_list': '会话列表', 'badge_zone': '红点区', 'session_text': '会话文字',
              'search_box': '搜索框', 'chat_title': '聊天标题', 'chat_area': '聊天区',
              'input_box': '输入框'}


# ============================================================ 分区
def _valid_roi(v):
    try:
        x0, y0, x1, y1 = (float(a) for a in v)
    except Exception:
        return None
    if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
        return None
    return [x0, y0, x1, y1]


def load_layout(path=None):
    """默认比例 + workspace/wecom_layout.json 里校准过的值（坏的值忽略）。"""
    layout = {k: list(v) for k, v in DEFAULT_LAYOUT.items()}
    path = path or LAYOUT_FILE
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except FileNotFoundError:
        return layout
    except Exception as e:
        log.warning('[企微] 读 %s 失败，用默认比例：%s', path, e)
        return layout
    for k, v in (data.get('rois') or data).items():
        roi = _valid_roi(v) if k in layout else None
        if roi:
            layout[k] = roi
    return layout


def save_layout(layout, path=None, extra=None):
    path = path or LAYOUT_FILE
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = {'说明': '企业微信各区域占窗口宽高的比例 [左, 上, 右, 下]，用 tools/calibrate_wecom.py 生成和预览',
            'rois': {k: [round(x, 4) for x in v] for k, v in layout.items()}}
    if extra:
        data.update(extra)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return path


def roi_px(layout, name, w, h):
    """比例 → 窗口内像素 (x0, y0, x1, y1)。"""
    x0, y0, x1, y1 = layout[name]
    return (int(round(x0 * w)), int(round(y0 * h)), int(round(x1 * w)), int(round(y1 * h)))


def crop(img, box):
    x0, y0, x1, y1 = box
    return img[y0:y1, x0:x1]


def suggest_layout(img, base=None):
    """按界面颜色自动微调两条可拖动的分界：会话列表右边界、输入框上边界。找不到就保持原值。"""
    import numpy as np
    layout = {k: list(v) for k, v in (base or DEFAULT_LAYOUT).items()}
    h, w = img.shape[:2]
    lum = img[..., :3].astype(int).sum(axis=2) // 3
    # 会话列表背景比聊天区略暗：在中间一行从左往右找「暗 → 亮」的跳变
    y = int(h * 0.5)
    row = lum[y]
    lo, hi = int(w * 0.15), int(w * 0.6)
    edge = None
    for x in range(lo, hi):
        if row[x - 1] <= 243 and row[x] >= 246 and np.all(row[x:x + 8] >= 245) and np.all(row[x - 8:x] <= 244):
            edge = x
            break
    if edge:
        r = edge / w
        for k in ('session_list', 'session_text'):
            layout[k][2] = round(r, 4)
        for k in ('chat_title', 'chat_area'):
            layout[k][0] = round(r + 0.003, 4)
        layout['chat_title'][0] = round(r + 0.008, 4)
    # 输入框是一块纯白：在聊天区中线从下往上找纯白块的上边
    x = int(w * (layout['chat_area'][0] + layout['chat_area'][2]) / 2)
    col = lum[:, x]
    bottom = None
    for yy in range(h - 1, int(h * 0.5), -1):
        if col[yy] >= 254:
            bottom = yy if bottom is None else bottom
        elif bottom is not None and bottom - yy > h * 0.08:
            top = yy + 1
            layout['input_box'][1] = round((top + (bottom - top) * 0.3) / h, 4)
            layout['input_box'][3] = round((bottom - (bottom - top) * 0.15) / h, 4)
            layout['chat_area'][3] = round((top - 2) / h, 4)
            break
        else:
            bottom = None
    return layout


# ============================================================ OCR
@dataclass
class Line:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    score: float = 1.0

    @property
    def cx(self):
        return (self.x0 + self.x1) / 2

    @property
    def cy(self):
        return (self.y0 + self.y1) / 2

    @property
    def h(self):
        return self.y1 - self.y0


_CJK_GAP = re.compile(r'(?<=[　-鿿＀-￯])\s+(?=[　-鿿＀-￯])')


def norm_text(s):
    """去掉 OCR 在中文字之间插的空格。"""
    return _CJK_GAP.sub('', (s or '').strip())


def lines_from_result(res, dx=0, dy=0, min_score=0.5):
    """兼容 rapidocr 3.x（结果对象）和 rapidocr_onnxruntime 1.x（(结果列表, 耗时)）。"""
    items = []
    if res is None:
        return items
    if hasattr(res, 'txts'):
        if res.txts is None:
            return items
        triples = zip(res.boxes, res.txts, res.scores)
    else:
        result = res[0] if isinstance(res, tuple) else res
        triples = ((b, t, s) for b, t, s in (result or []))
    for box, txt, score in triples:
        if float(score) < min_score or not str(txt).strip():
            continue
        xs = [float(p[0]) for p in box]
        ys = [float(p[1]) for p in box]
        items.append(Line(norm_text(str(txt)), min(xs) + dx, min(ys) + dy,
                          max(xs) + dx, max(ys) + dy, float(score)))
    return items


class LocalOcr:
    """本地离线 OCR（RapidOCR + onnxruntime），不联网、不收费。第一次用时才加载模型。"""

    def __init__(self):
        self._engine = None
        self._lock = threading.Lock()

    def _load(self):
        try:
            from rapidocr import RapidOCR            # 新包名（支持 Python 3.13/3.14）
        except ImportError:
            try:
                from rapidocr_onnxruntime import RapidOCR   # 旧包名
            except ImportError:
                raise RuntimeError('没装本地 OCR：请运行  pip install rapidocr onnxruntime')
        return RapidOCR()

    def read(self, img, dx=0, dy=0):
        """识别一块截图（numpy RGB），返回 [Line]，坐标加上 (dx, dy) 偏移。"""
        if img is None or img.size == 0:
            return []
        with self._lock:      # onnxruntime 会话不保证多线程安全
            if self._engine is None:
                self._engine = self._load()
            res = self._engine(img)
        return lines_from_result(res, dx, dy)


# ============================================================ 未读红点
def find_badges(img, box, min_px=5):
    """在 box 区域里找红色角标，返回 [(cx, cy)]（窗口坐标）。纯像素判断，几毫秒。"""
    import numpy as np
    x0, y0, x1, y1 = box
    a = img[y0:y1, x0:x1, :3].astype(int)
    if a.size == 0:
        return []
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    mask = (r > 200) & (g < 120) & (b < 120) & (r - g > 100)
    rows = mask.sum(axis=1)
    badges = []
    y = 0
    n = len(rows)
    while y < n:
        if rows[y] >= 2:
            start = y
            while y < n and rows[y] >= 1:
                y += 1
            if y - start >= min_px:
                ys, xs = np.nonzero(mask[start:y])
                if len(xs) >= min_px * 2:
                    badges.append((x0 + float(xs.mean()), y0 + start + float(ys.mean())))
        y += 1
    return badges


# ============================================================ 会话列表
_TRAIL_TIME = re.compile(r'\s*(\d{1,2}:\d{2}|\d{1,2}/\d{1,2}|昨天|前天|星期.|周.)$')
_ELLIPSIS = re.compile(r'(\.{2,}|…+|。{2,})$')


@dataclass
class SessionRow:
    name: str
    preview: str
    top: float
    bottom: float
    x0: float
    x1: float
    unread: bool = False

    @property
    def click_box(self):
        return (self.x0, self.top, self.x1, self.bottom)


def clean_session_name(text):
    t = _TRAIL_TIME.sub('', norm_text(text)).strip()
    return t


def parse_sessions(lines, box, badges=()):
    """把会话列表区域的 OCR 结果拼成一行行会话（名字 + 预览），并标出带红点的。"""
    if not lines:
        return []
    x0, y0, x1, y1 = box
    left = min(l.x0 for l in lines)
    col = [l for l in lines if l.x0 < left + (x1 - x0) * 0.15]
    col.sort(key=lambda l: l.y0)
    hs = sorted(l.h for l in col) or [16]
    lh = max(8.0, hs[len(hs) // 2])
    rows = []
    prev_y = None
    for l in col:
        if prev_y is None or l.y0 - prev_y > 1.6 * lh:
            rows.append({'name': l, 'preview': None})
        elif rows[-1]['preview'] is None:
            rows[-1]['preview'] = l
        prev_y = l.y0
    out = []
    for i, r in enumerate(rows):
        top = r['name'].y0 - 0.8 * lh
        bottom = rows[i + 1]['name'].y0 - 0.8 * lh if i + 1 < len(rows) else r['name'].y0 + 3 * lh
        bottom = min(bottom, y1)
        out.append(SessionRow(clean_session_name(r['name'].text),
                              norm_text(r['preview'].text) if r['preview'] else '',
                              max(top, y0), bottom, x0, x1))
    for bx, by in badges:
        for row in out:
            if row.top - lh <= by <= row.bottom:
                row.unread = True
                break
    return out


def _strip_title(s):
    s = norm_text(s)
    s = re.sub(r'[（(]\d+[)）]$', '', s)       # 群名后面的人数「(12)」
    return _ELLIPSIS.sub('', s).strip()


def title_matches(title, target):
    """标题栏 OCR 出来的群名和目标群名是否一致（容忍会话列表里的名字被截断成「…」）。"""
    t, g = _strip_title(title), _strip_title(target)
    if not t or not g:
        return False
    if t == g:
        return True
    n = min(len(t), len(g))
    return n >= 4 and (t.startswith(g) or g.startswith(t))


def name_matches_prefix(name, prefixes):
    name = norm_text(name)
    return any(p and name.startswith(norm_text(p)) for p in prefixes or [])


# ============================================================ 聊天内容
@dataclass
class ChatMsg:
    sender: str
    text: str
    is_self: bool = False
    y: float = 0.0
    when: str = ''

    def key(self):
        return (self.sender, self.text, self.is_self)


_TIME_ONLY = re.compile(r'^(\d{4}/)?(\d{1,2}/\d{1,2}\s*)?(昨天|前天|星期.|上午|下午)?\s*\d{1,2}:\d{2}(:\d{2})?$')
_HEADER = re.compile(r'^(.*?)\s*((\d{4}/)?\d{1,2}/\d{1,2}\s*)?(\d{1,2}:\d{2}(:\d{2})?)?$')


def _ink(img, l, ox=0, oy=0):
    """文字的颜色深浅：取框里最暗那 5% 像素的亮度。黑字 ≈ 0~70，灰色名字 ≈ 100~170，水印 > 180。"""
    import numpy as np
    x0, y0 = int(max(0, l.x0 - ox)), int(max(0, l.y0 - oy))
    x1, y1 = int(l.x1 - ox), int(l.y1 - oy)
    a = img[y0:y1, x0:x1, :3]
    if a.size == 0:
        return 0.0
    lum = a.astype(int).sum(axis=2).ravel() / 3
    return float(np.percentile(lum, 5))


def _join(a, b):
    if a and b and a[-1].isascii() and a[-1].isalnum() and b[0].isascii() and b[0].isalnum():
        return a + ' ' + b
    return a + b


def parse_messages(lines, img, box, chat_name=''):
    """聊天区 OCR 结果 → [ChatMsg]（从上到下）。

    规则：右半边的是自己发的；左边灰色小字是「发送人 + 时间」（都在同一竖列）；左边黑字是消息内容；
    居中的纯时间是时间分隔线；很浅的字（水印）丢掉。
    比消息正文明显缩进的字是图片/卡片里面的内容，不当消息，记一条「[图片]」。
    纯图片（里面没字）认不出来。
    """
    x0, y0, x1, y1 = box
    mid = (x0 + x1) / 2
    aw = x1 - x0
    hs = sorted(l.h for l in lines) or [16]
    lh = max(8.0, hs[len(hs) // 2])
    rows = []
    for l in sorted(lines, key=lambda l: (l.y0, l.x0)):
        ink = _ink(img, l)
        if ink > 180:
            continue                                   # 水印
        rows.append((l, ink))
    left = [(l, ink) for l, ink in rows
            if not (l.x0 > mid - aw * 0.05 and l.x1 > x1 - aw * 0.2)
            and not (abs(l.cx - mid) < aw * 0.12 and _TIME_ONLY.match(l.text))]
    heads = [l.x0 for l, ink in left if ink > 95 and ('@' in l.text or _HEADER.match(l.text).group(4))]
    head_x = min(heads) if heads else (min(l.x0 for l, _ in left) if left else x0)
    head_tol = aw * 0.008
    body_max = head_x + aw * 0.04          # 正文最多比名字列缩进这么多，再往右就是图片里的字

    msgs = []
    cur_sender, cur_when = chat_name, ''
    last = None            # (ChatMsg, 上一行底边)
    for l, ink in rows:
        if abs(l.cx - mid) < aw * 0.12 and _TIME_ONLY.match(l.text):
            cur_when = l.text
            last = None
            continue
        is_self = l.x0 > mid - aw * 0.05 and l.x1 > x1 - aw * 0.2
        if not is_self and ink > 95 and abs(l.x0 - head_x) <= head_tol:
            m = _HEADER.match(l.text)
            name = (m.group(1) if m else l.text).strip()
            if m and m.group(4):
                cur_when = (m.group(2) or '') + m.group(4)
            cur_sender = name or chat_name
            last = None
            continue
        if not is_self and l.x0 > body_max:
            if last and l.y0 < last[1]:
                continue                       # 和正文同一行的图标（文件卡片右边的图标等）
            if not (msgs and msgs[-1].sender == cur_sender and msgs[-1].text == '[图片]'):
                msgs.append(ChatMsg(cur_sender, '[图片]', False, l.y0, cur_when))
            last = None
            continue
        sender = '我' if is_self else cur_sender
        if last and last[0].is_self == is_self and last[0].sender == sender and l.y0 - last[1] < 0.9 * lh:
            last[0].text = _join(last[0].text, l.text)
            last = (last[0], l.y1)
            continue
        m = ChatMsg(sender, l.text, is_self, l.y0, cur_when)
        msgs.append(m)
        last = (m, l.y1)
    return msgs


def new_messages(prev_keys, msgs, first_cap=5):
    """和上次读到的比，找出新增的消息。

    prev_keys=None 表示第一次看这个群：只取最后一条自己的消息之后、别人发的（最多 first_cap 条）。
    """
    keys = [m.key() for m in msgs]
    if prev_keys is None:
        tail = []
        for m in reversed(msgs):
            if m.is_self:
                break
            tail.append(m)
        return list(reversed(tail[:first_cap]))
    prev = list(prev_keys)
    for k in range(min(len(prev), len(keys)), 0, -1):
        tail = prev[-k:]
        for j in range(len(keys) - k, -1, -1):
            if keys[j:j + k] == tail:
                return msgs[j + k:]
    return msgs[-first_cap:]
