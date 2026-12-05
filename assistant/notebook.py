# -*- coding: utf-8 -*-
"""记事本：同事让专家记的事（2026-12-05 用户要求）。

* 每位同事一本：workspace/colleagues/<名字>/记事本.md（私聊记的）；
  全公司一本：workspace/colleagues/全公司/记事本.md（「记到公司：…」、群里 @ 机器人记的、员工群旁听记的）。
* 怎么记：同事说「记住：…」「帮我记一下…」直接记；专家觉得以后用得上的，在答复最后写「【记下】…」「【记到公司】…」，
  代码取出来记好，这几行不发给对方。
* 回忆：每次交给专家的任务都附上记事本（太长只附最新的，告诉专家全文在哪个文件）。
* 文件格式：每条一行「N. [YYYY-MM-DD HH:MM] 内容（谁记的）」，人也可以直接用记事本打开改。
"""
import datetime as dt
import os
import re
import threading

from . import settings

NAME = '记事本.md'
SHARED_COPY = '公司记事本.md'
_HEAD = '# 记事本\n\n'
_LINE = re.compile(r'^\s*(\d+)\.\s*(.+?)\s*$')
_lock = threading.RLock()

# 同事直接说的口令
_ADD = re.compile(r'^(?:请|麻烦)?(?:帮我)?(?:记住|记一下|记下来|记下|记个事|记一笔)(?:吧|哈)?[\s:：,，、]*(.+)$', re.S)
_ADD_SHARED = re.compile(r'^(?:请|麻烦)?(?:帮我)?(?:记到公司(?:记事本)?(?:里|上)?|公司记一下|给公司记一下|记进公司记事本)'
                         r'[\s:：,，、]*(.+)$', re.S)
_LIST = {'记事本', '我的记事本', '看看记事本', '看记事本', '查看记事本', '我的记忆', '你记了什么', '你记得什么', '记了哪些'}
_LIST_SHARED = {'公司记事本', '看看公司记事本', '查看公司记事本', '公司记了什么'}
_DEL = re.compile(r'^(?:(?:忘掉|忘记|不用记)\s*(公司)?\s*(?:记事本?里?的?)?|(?:删掉|删除|去掉|删)\s*(公司)?\s*记事本?里?的?)'
                  r'\s*第?\s*(\d+)\s*条?$')
# 这类话要看上下文才知道记什么（「记住上面这个」），交给专家
_NEEDS_CONTEXT = re.compile(r'^(这|那|上面|刚才|刚刚|上一|前面|图|文件|附件)')
# 专家答复里要记的行
_NOTE = re.compile(r'^\s*[【\[]\s*(记下|记到公司)\s*[】\]]\s*[:：]?\s*(.*?)\s*$')


def path(owner_dir):
    return os.path.join(owner_dir, NAME)


def entries(p):
    """[(编号, 这一行去掉编号后的文字)]"""
    try:
        with open(p, encoding='utf-8') as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    out = []
    for ln in lines:
        m = _LINE.match(ln)
        if m:
            out.append(m.group(2))
    return list(enumerate(out, 1))


def _write(p, items):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    body = _HEAD + ''.join(f'{i}. {t}\n' for i, t in enumerate(items, 1))
    tmp = p + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write(body)
    os.replace(tmp, p)


def _content(item):
    """去掉时间和「（谁记的）」，比较是不是同一件事。"""
    t = re.sub(r'^\[[^\]]*\]\s*', '', item)
    return re.sub(r'（[^（）]{1,30}记）$', '', t).strip()


def add(p, text, by='', now=None):
    """记一条，返回编号；同样的内容已经记过就返回原来的编号。"""
    text = re.sub(r'\s+', ' ', (text or '').strip()).strip('。')
    if not text:
        return 0
    with _lock:
        items = [t for _, t in entries(p)]
        for i, t in enumerate(items, 1):
            if _content(t) == text:
                return i
        stamp = (now or dt.datetime.now()).strftime('%Y-%m-%d %H:%M')
        items.append(f'[{stamp}] {text}' + (f'（{by}记）' if by else ''))
        _write(p, items)
        return len(items)


def remove(p, n):
    """删掉第 n 条，返回删掉的文字；没有返回 None。"""
    with _lock:
        items = [t for _, t in entries(p)]
        if not 1 <= n <= len(items):
            return None
        gone = items.pop(n - 1)
        _write(p, items)
        return gone


_PARTS = re.compile(r'^(?:\[([^\]]*)\]\s*)?(.*?)(?:（([^（）]{1,30})记）)?$', re.S)


def split_item(item):
    """「[时间] 内容（谁记）」→ (时间, 内容, 谁)。配置页用。"""
    m = _PARTS.match(item.strip())
    return (m.group(1) or '', (m.group(2) or '').strip(), m.group(3) or '')


def join_item(when, text, by):
    return (f'[{when}] ' if when else '') + text + (f'（{by}记）' if by else '')


def edit(p, n, text):
    """改第 n 条的内容（时间、谁记的不变）；内容空了就删掉。返回 True/False。"""
    text = re.sub(r'\s+', ' ', (text or '').strip())
    with _lock:
        items = [t for _, t in entries(p)]
        if not 1 <= n <= len(items):
            return False
        if not text:
            items.pop(n - 1)
        else:
            when, _old, by = split_item(items[n - 1])
            items[n - 1] = join_item(when, text, by)
        _write(p, items)
        return True


def list_text(p, title):
    items = entries(p)
    if not items:
        return f'{title}还是空的。说「记住：……」就能记下来。'
    lines = [f'{title}（{len(items)} 条）：'] + [f'{i}. {_content(t)}' for i, t in items]
    lines.append('说「忘掉第 N 条」可以删掉。')
    return '\n'.join(lines)


def command(text):
    """同事直接说的记事本口令 → (动作, 公司?, 参数)；不是口令返回 None。
    动作：add / list / del。add 时内容看不出记什么（「记住上面这个」）返回 None，交给专家。"""
    t = (text or '').strip()
    if t in _LIST:
        return ('list', False, None)
    if t in _LIST_SHARED:
        return ('list', True, None)
    m = _DEL.match(t)
    if m:
        return ('del', bool(m.group(1) or m.group(2)), int(m.group(3)))
    for rx, shared in ((_ADD_SHARED, True), (_ADD, False)):
        m = rx.match(t)
        if m:
            body = m.group(1).strip()
            if len(body) < 2 or _NEEDS_CONTEXT.match(body):
                return None
            return ('add', shared, body)
    return None


def take_notes(reply):
    """从专家的答复里取出「【记下】…」「【记到公司】…」行 → (去掉这些行的答复, [(公司?, 内容)])。"""
    keep, notes = [], []
    for ln in (reply or '').splitlines():
        m = _NOTE.match(ln)
        if m:
            if m.group(2):
                notes.append((m.group(1) == '记到公司', m.group(2)))
            continue
        keep.append(ln)
    return '\n'.join(keep).strip(), notes


def prompt_block(own, shared=None, copy_to=None, own_title='记事本'):
    """附在任务里的记事本。own：这个人的记事本路径；shared：公司记事本（和 own 是同一本时传 None）。
    太长只附最新的几条，并告诉专家全文在哪个文件（公司记事本不在专家工作目录里，就复制一份到 copy_to）。"""
    limit = max(500, int(settings.get_float('COLLEAGUE_NOTEBOOK_INLINE_CHARS') or 4000))
    parts, cut = [], []
    books = [(own_title, own, NAME)] + ([('公司记事本', shared, SHARED_COPY)] if shared else [])
    budget = limit
    for title, p, fname in books:
        items = entries(p)
        if not items:
            continue
        lines, used = [], 0
        for i, t in reversed(items):              # 最新的优先
            s = f'{i}. {t}'
            if used + len(s) > budget // len(books) and lines:
                break
            lines.append(s)
            used += len(s) + 1
        lines.reverse()
        if len(lines) < len(items):
            if title == '公司记事本' and copy_to:
                try:
                    os.makedirs(copy_to, exist_ok=True)
                    with open(p, encoding='utf-8') as src, open(os.path.join(copy_to, fname), 'w', encoding='utf-8') as dst:
                        dst.write(src.read())
                except OSError:
                    pass
            cut.append(f'{title}一共 {len(items)} 条，这里只列了最新的 {len(lines)} 条，全部在「{fname}」里')
        parts.append(f'【{title}】\n' + '\n'.join(lines))
    if not parts:
        return ''
    return '\n\n'.join(parts) + ('\n（' + '；'.join(cut) + '，用得上就去翻。）' if cut else '')


NOTE_HINT = ('（记事本：上面如果有【记事本】【公司记事本】，那是之前记下的事，回答时用得上就用，对方问「你记得…吗」就照着答。'
             '对方让你记什么，或者聊到以后用得上的事（客户的习惯和要求、约定、地址电话、价格规矩、做事方法），'
             '在答复最后另起一行写「【记下】一句话写清楚是谁的什么事」{shared}一行一条；'
             '不用记的就别写，已经记过的不要重复记。这几行不会发给对方。）')
SHARED_HINT = '；对全公司都有用的写「【记到公司】……」；'
