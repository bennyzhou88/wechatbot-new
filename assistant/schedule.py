# -*- coding: utf-8 -*-
"""定时任务：提醒自己、定时给别人/群发消息（2026-12-03 用户要求）。

说法（工作同事私聊机器人）：
  * 提醒自己：「下午 3 点提醒我给客户回电话」「30 分钟后提醒我……」「每周一 9 点提醒我对账」
    → 直接定好，到点只发内容「给客户回电话」（用户选的格式 C）。
  * 给别人/群发：「明天 9 点给小李发：记得交报价单」「每天 18 点在「澳洲订单群」发：……」
    → 先回确认（几点、发给谁、发什么），回「确认」才定好，回「取消」不定。
  * 我的定时 / 取消定时 3 / 补发 3 / 定时帮助。
  * 时间不限（半夜也发）；机器人没开着错过了：晚 30 分钟以内照发，再晚就告诉设的人，可以「补发 N」。

理解时间、对象、内容用 Chat 模型（只做解析，输出 JSON）；内容一字不改照发。
任务存在 workspace/schedules.json（配置页「定时任务」也读写这个文件，所以每次用前看一下文件有没有被改过）。
"""
import datetime as dt
import json
import logging
import os
import re
import threading
import time

from . import settings
from .customer import strip_timestamp

log = logging.getLogger('assistant.schedule')

HELP_TEXT = ('定时和提醒可以这样说：\n'
             '· 提醒自己：下午 3 点提醒我给客户回电话 ／ 30 分钟后提醒我开会\n'
             '· 给别人发：明天 9 点给小李发：记得交报价单\n'
             '· 在群里发：明天 9 点在「澳洲订单群」发：本周订单请今天确认\n'
             '· 重复：每天 ／ 工作日 ／ 每周一 ／ 每月 1 号 9 点……\n'
             '· 查看：我的定时　　取消：取消定时 编号')
_TIME_HINT = ('要几点？可以这样说：\n'
              '· 下午 3 点提醒我{x}\n· 30 分钟后提醒我{x}\n· 每周一 9 点提醒我{x}')

_CONFIRM = {'确认', '确定', '好', '好的', '对', '是', '是的', '可以', '没问题', 'ok', 'OK', 'Ok', '嗯', '行'}
_CANCEL = {'取消', '不要了', '算了', '不用了', '不定了', '不发了'}
_HELP = {'定时帮助', '提醒帮助', '定时怎么用', '提醒怎么用'}
_LIST = {'我的定时', '我的提醒', '定时列表', '提醒列表', '查看定时', '查看提醒'}
_CANCEL_ID = re.compile(r'^(?:取消|删除|删掉)\s*(?:定时|提醒)?\s*(?:第)?\s*(\d+)\s*(?:条|号)?$')
_RESEND_ID = re.compile(r'^补发\s*(?:定时|提醒)?\s*(?:第)?\s*(\d+)\s*(?:条|号)?$')

_TIME_WORDS = re.compile(r'(\d{1,2}\s*[点:：时]|[一二三四五六七八九十两]+\s*点|分钟后|小时后|半小时|明天|后天|今天|今晚|'
                         r'早上|上午|中午|下午|晚上|傍晚|凌晨|每天|每周|每星期|周[一二三四五六日天]|星期|礼拜|工作日|每月|号)')
_SEND_WORDS = re.compile(r'(给|跟|向|对|在).{1,40}?(发|说|讲|通知|告诉)')

_PENDING_MINUTES = 30
_WEEKDAYS = '一二三四五六日'

PARSE_PROMPT = '''你负责把一句中文微信消息解析成定时任务，只输出一个 JSON，不要别的文字。
现在是 {now}（{weekday}）。说这句话的人叫「{owner}」。

JSON 字段：
- "is_schedule": 这句话是不是要定时提醒或定时发消息（true/false）。普通聊天、让人做事（整理表格等）都是 false。
- "target_type": "self"（提醒说话的人自己，比如「提醒我」）/ "person"（发给某个人）/ "group"（发到某个群）
- "target": 对方的名字，照原话写，不要改字；self 时写 ""
- "text": 到点要发的内容，照原话写，不要改写、不要加「提醒」二字；「提醒我给客户回电话」→「给客户回电话」；「给小李发：记得交表」→「记得交表」；「提醒小李交表」→「交表」
- "repeat": "none" / "daily"（每天）/ "workday"（工作日、周一到周五）/ "weekly"（每周几）/ "monthly"（每月几号）
- "weekdays": weekly 时是周几的列表，1=周一 … 7=周日；其它情况 []
- "monthday": monthly 时是几号；其它情况 0
- "time": 几点几分，24 小时制 "HH:MM"；「下午 3 点」→"15:00"，「晚上 8 点半」→"20:30"
- "date": repeat 为 none 时的日期 "YYYY-MM-DD"（「今天」「明天」「下周三」都换成具体日期；只说时间没说哪天：时间还没过就是今天，过了就是明天）；「30 分钟后」这种直接算出 date 和 time
- "missing": 缺什么就写什么："time"（没说时间）/ "target"（没说发给谁）/ "text"（没说发什么）；不缺写 ""
只输出 JSON。'''


def _now_str(now):
    return now.strftime('%Y-%m-%d %H:%M')


def _parse_dt(s):
    return dt.datetime.strptime(s, '%Y-%m-%d %H:%M')


def describe_repeat(rep):
    kind = (rep or {}).get('kind', 'none')
    if kind == 'daily':
        return '每天'
    if kind == 'workday':
        return '工作日'
    if kind == 'weekly':
        days = sorted(set(int(d) for d in rep.get('weekdays') or []))
        return '每周' + '、'.join(_WEEKDAYS[d - 1] for d in days if 1 <= d <= 7)
    if kind == 'monthly':
        return f"每月 {rep.get('monthday')} 号"
    return ''


def _matches(rep, day):
    kind = rep.get('kind')
    if kind == 'daily':
        return True
    if kind == 'workday':
        return day.weekday() < 5
    if kind == 'weekly':
        return (day.weekday() + 1) in [int(d) for d in rep.get('weekdays') or []]
    if kind == 'monthly':
        want = int(rep.get('monthday') or 0)
        nxt = (day.replace(day=28) + dt.timedelta(days=4))
        last = (nxt - dt.timedelta(days=nxt.day)).day
        return day.day == min(want, last)       # 31 号遇到小月就在月底那天
    return False


def next_time(rep, after):
    """重复任务在 after 之后的下一次时间；算不出返回 None。"""
    try:
        hh, mm = [int(x) for x in rep['time'].split(':')]
    except Exception:
        return None
    day = after.date()
    for _ in range(400):
        cand = dt.datetime.combine(day, dt.time(hh, mm))
        if cand > after and _matches(rep, day):
            return cand
        day += dt.timedelta(days=1)
    return None


def _friendly(when, now):
    d = (when.date() - now.date()).days
    head = {0: '今天', 1: '明天', 2: '后天'}.get(d) or f'{when.month} 月 {when.day} 日'
    if d > 2 or d < 0:
        head += f'（周{_WEEKDAYS[when.weekday()]}）'
    return f'{head} {when:%H:%M}'


def looks_like_schedule(text):
    if '提醒' in text:
        return True
    return bool(_TIME_WORDS.search(text) and _SEND_WORDS.search(text))


def make_llm_parser(llm_factory):
    """返回 parse(text, owner, now) -> dict。用 Chat 模型，只做解析。"""
    def parse(text, owner, now):
        client, model = llm_factory()
        try:
            client = client.with_options(timeout=25, max_retries=1)
        except Exception:
            pass
        prompt = PARSE_PROMPT.format(now=_now_str(now), weekday='周' + _WEEKDAYS[now.weekday()], owner=owner)
        resp = client.chat.completions.create(
            model=model, temperature=0, max_tokens=400,
            messages=[{'role': 'system', 'content': prompt}, {'role': 'user', 'content': text}])
        raw = (resp.choices[0].message.content or '').strip()
        m = re.search(r'\{.*\}', raw, re.S)
        return json.loads(m.group(0) if m else raw)
    return parse


def make_db_resolver(wx):
    """返回 resolve(name, kind) -> (确定的名字或 None, 候选名单)。读本机微信数据库；读不到就原样相信。"""
    def resolve(name, kind):
        db = getattr(wx, '_db', None)
        if db is None:
            return name, []
        try:
            if kind == 'group':
                names = [n for u, n in (db.nickname_map() or {}).items() if str(u).endswith('@chatroom') and n]
                if name in names:
                    return name, []
                return None, [n for n in names if name in n][:6]
            hits = db.search_contact(name) or []
            cands = []
            for h in hits:
                shown = h.get('remark') or h.get('nick_name') or ''
                if name in (h.get('remark'), h.get('nick_name')):
                    return shown, []
                if shown and shown not in cands:
                    cands.append(shown)
            return None, cands[:6]
        except Exception as e:
            log.warning('[助理] 查联系人「%s」失败，按原名字处理：%s', name, e)
            return name, []
    return resolve


class ScheduleDesk:
    def __init__(self, messenger, parse=None, resolve=None, path=None, now=None):
        self.m = messenger
        self.parse = parse
        self.resolve = resolve or (lambda name, kind: (name, []))
        self.path = path or os.path.join(settings.work_dir(), 'schedules.json')
        self.now = now or dt.datetime.now
        self._lock = threading.RLock()
        self._mtime = None
        self._data = {'next_id': 1, 'tasks': [], 'history': []}
        self._pending = {}           # 设的人 -> (待确认的任务, 过期时间)
        self._thread = None
        self._load(force=True)

    # ------------------------------------------------------------ 存储（配置页也会改这个文件）
    def _load(self, force=False):
        try:
            mt = os.path.getmtime(self.path)
        except OSError:
            return
        if not force and mt == self._mtime:
            return
        try:
            with open(self.path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, dict):
                data.setdefault('next_id', 1)
                data.setdefault('tasks', [])
                data.setdefault('history', [])
                self._data = data
                self._mtime = mt
        except Exception as e:
            log.warning('[助理] 读定时任务失败：%s', e)

    def _save(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(self._data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
            self._mtime = os.path.getmtime(self.path)
        except Exception as e:
            log.warning('[助理] 保存定时任务失败：%s', e)

    def tasks(self, owner=None):
        with self._lock:
            self._load()
            return [t for t in self._data['tasks'] if owner is None or t['owner'] == owner]

    # ------------------------------------------------------------ 微信里的说法
    def has_pending(self, who):
        p = self._pending.get(who)
        return bool(p and p[1] > self.now())

    @staticmethod
    def is_reply_word(text):
        return strip_timestamp(text) in _CONFIRM | _CANCEL

    def handle(self, who, messages):
        """处理一批消息。是定时相关的就回复并返回 True；不是返回 False（交给专家）。"""
        text = '\n'.join(t for t in (strip_timestamp(x or '') for x in messages) if t).strip()
        if not text:
            return False
        with self._lock:
            self._load()
            if self.has_pending(who):
                if text in _CONFIRM:
                    return self._confirm(who)
                if text in _CANCEL:
                    self._pending.pop(who, None)
                    self.m.send_text(who, '好的，这条不定了。')
                    return True
            if text in _HELP:
                self.m.send_text(who, HELP_TEXT)
                return True
            if text in _LIST:
                self.m.send_text(who, self._list_text(who))
                return True
            m = _CANCEL_ID.match(text)
            if m:
                return self._cancel(who, int(m.group(1)))
            m = _RESEND_ID.match(text)
            if m:
                return self._resend(who, int(m.group(1)))
        if not looks_like_schedule(text) or self.parse is None:
            return False
        try:
            info = self.parse(text, who, self.now()) or {}
        except Exception as e:
            log.warning('[助理] 解析定时任务失败：%s', e)
            if '提醒' in text:
                self.m.send_text(who, '这句我没看懂时间，换个说法再说一次？\n\n' + HELP_TEXT)
                return True
            return False
        if not info.get('is_schedule'):
            return False
        with self._lock:
            return self._from_parsed(who, text, info)

    # ------------------------------------------------------------ 新任务
    def _from_parsed(self, who, text, info):
        now = self.now()
        kind = info.get('target_type') or 'self'
        target = str(info.get('target') or '').strip().strip('「」"“”')
        body = str(info.get('text') or '').strip()
        missing = str(info.get('missing') or '')
        if kind != 'self' and target in ('', '我', '自己', who):
            kind, target = 'self', ''
        if 'text' in missing or not body:
            self.m.send_text(who, '到时候发什么内容？可以这样说：\n· 下午 3 点提醒我给客户回电话\n· 明天 9 点给小李发：记得交报价单')
            return True
        if kind != 'self' and ('target' in missing or not target):
            self.m.send_text(who, f'要发给谁？可以这样说：\n· 明天 9 点给小李发：{body}\n· 明天 9 点在「澳洲订单群」发：{body}')
            return True
        repeat = {'kind': info.get('repeat') or 'none'}
        if repeat['kind'] not in ('none', 'daily', 'workday', 'weekly', 'monthly'):
            repeat['kind'] = 'none'
        when = None
        tm = str(info.get('time') or '').strip()
        if 'time' not in missing and re.fullmatch(r'\d{1,2}:\d{2}', tm):
            if repeat['kind'] == 'none':
                try:
                    when = _parse_dt(f"{info.get('date')} {tm}")
                except Exception:
                    when = None
            else:
                repeat['time'] = tm
                if repeat['kind'] == 'weekly':
                    repeat['weekdays'] = sorted({int(d) for d in info.get('weekdays') or [] if 1 <= int(d) <= 7})
                    if not repeat['weekdays']:
                        repeat = {'kind': 'daily', 'time': tm}
                if repeat['kind'] == 'monthly':
                    repeat['monthday'] = int(info.get('monthday') or 0)
                    if not 1 <= repeat['monthday'] <= 31:
                        when = None
                        repeat = None
                if repeat:
                    when = next_time(repeat, now)
        if when is None:
            self.m.send_text(who, _TIME_HINT.format(x=body))
            return True
        if when <= now:
            self.m.send_text(who, f'{when:%m-%d %H:%M} 已经过了，要哪天几点？换个时间再说一遍就行。')
            return True
        label = ''
        if kind != 'self':
            found, cands = self.resolve(target, 'group' if kind == 'group' else 'person')
            if not found:
                what = '群' if kind == 'group' else '人'
                if cands:
                    self.m.send_text(who, f'找到几个名字像「{target}」的{what}：{"、".join(cands)}。'
                                          f'请用完整的名字再说一遍。')
                else:
                    self.m.send_text(who, f'微信里找不到叫「{target}」的{what}。请用微信里显示的名字（设了备注就用备注）再说一遍。')
                return True
            label = found
        task = {'owner': who, 'kind': kind, 'target': label or who, 'text': body,
                'next': _now_str(when), 'repeat': repeat if repeat and repeat['kind'] != 'none' else {'kind': 'none'},
                'source': text[:200], 'status': 'active'}
        rep = describe_repeat(task['repeat'])
        when_txt = (f"{rep} {task['repeat']['time']}（第一次 {_friendly(when, now)}）" if rep
                    else _friendly(when, now))
        if kind == 'self':
            tid = self._add(task)
            self.m.send_text(who, f'好的，{when_txt} 提醒你：{body}\n'
                                  f'（编号 {tid}。发「我的定时」查看全部，发「取消定时 {tid}」取消这条）')
            return True
        self._pending[who] = (task, now + dt.timedelta(minutes=_PENDING_MINUTES))
        where = f'在群「{label}」里' if kind == 'group' else f'给「{label}」'
        self.m.send_text(who, f'{when_txt} {where}发：{body}\n'
                              f'回「确认」定好，回「取消」不定。时间或内容不对，直接重新说一遍就行。')
        return True

    def _add(self, task):
        task['id'] = int(self._data['next_id'])
        task['created'] = _now_str(self.now())
        self._data['next_id'] = task['id'] + 1
        self._data['tasks'].append(task)
        self._save()
        log.info('[助理] 定时任务 %s：%s 设的，%s → %s：%s', task['id'], task['owner'], task['next'],
                 task['target'], task['text'][:40])
        return task['id']

    def _confirm(self, who):
        task, _exp = self._pending.pop(who)
        tid = self._add(task)
        self.m.send_text(who, f'好的，定好了（编号 {tid}）。发「我的定时」查看全部，发「取消定时 {tid}」取消这条。')
        return True

    def _find(self, who, tid):
        return next((t for t in self._data['tasks'] if t['id'] == tid and t['owner'] == who), None)

    def _cancel(self, who, tid):
        t = self._find(who, tid)
        if not t:
            self.m.send_text(who, f'没有编号 {tid} 的定时。发「我的定时」看看有哪些。')
            return True
        self._data['tasks'].remove(t)
        self._save()
        self.m.send_text(who, f'好的，编号 {tid} 取消了：{self._line(t)}')
        return True

    def _resend(self, who, tid):
        t = self._find(who, tid)
        if not t or t.get('status') != 'missed':
            self.m.send_text(who, f'编号 {tid} 没有需要补发的。')
            return True
        ok = self._send(t)
        self._data['tasks'].remove(t)
        self._history(t, '已补发' if ok else '补发失败')
        self._save()
        if ok and t['kind'] != 'self':
            self.m.send_text(who, f'补发好了：{self._line(t)}')
        return True

    # ------------------------------------------------------------ 列表
    def _line(self, t):
        rep = describe_repeat(t.get('repeat'))
        when = f"{rep} {t['repeat']['time']}" if rep else t['next'][5:]
        who = '提醒自己' if t['kind'] == 'self' else (f"群「{t['target']}」" if t['kind'] == 'group' else f"给「{t['target']}」")
        tail = '（没发出去，可「补发 %d」）' % t['id'] if t.get('status') == 'missed' else ''
        return f"{when} {who}：{t['text']}{tail}"

    def _list_text(self, who):
        mine = [t for t in self._data['tasks'] if t['owner'] == who]
        if not mine:
            return '你现在没有定时。\n\n' + HELP_TEXT
        mine.sort(key=lambda t: t['next'])
        lines = ['你的定时：'] + [f"{t['id']}. {self._line(t)}" for t in mine]
        lines.append('发「取消定时 编号」取消。')
        return '\n'.join(lines)

    # ------------------------------------------------------------ 到点发送
    def _send(self, t):
        to = t['owner'] if t['kind'] == 'self' else t['target']
        try:
            return self.m.send_text(to, t['text']) is not False
        except Exception as e:
            log.error('[助理] 定时任务 %s 发送失败：%s', t.get('id'), e)
            return False

    def _history(self, t, result):
        h = dict(t, result=result, done=_now_str(self.now()))
        self._data['history'] = (self._data.get('history') or [])[-99:] + [h]

    def tick(self):
        """到点的任务发出去。每 10 秒调一次。"""
        now = self.now()
        grace = dt.timedelta(minutes=max(0.0, settings.get_float('SCHEDULE_LATE_GRACE_MINUTES')))
        with self._lock:
            self._load()
            due = [t for t in self._data['tasks']
                   if t.get('status', 'active') == 'active' and _parse_dt(t['next']) <= now]
        for t in due:
            when = _parse_dt(t['next'])
            late = now - when > grace
            ok = None if late else self._send(t)
            notes = []
            with self._lock:
                self._load()
                cur = next((x for x in self._data['tasks'] if x['id'] == t['id']), None)
                if cur is None:                      # 发送期间被取消了
                    continue
                if late:
                    self._history(cur, '错过')
                    notes.append(f"编号 {cur['id']} 原定 {when:%m-%d %H:%M} 的没发出去（当时机器人没开着）："
                                 f"{self._line(cur)}")
                else:
                    self._history(cur, '已发' if ok else '发送失败')
                    if not ok:
                        notes.append(f"编号 {cur['id']} 没发出去（{when:%H:%M}）：{self._line(cur)}。"
                                     f"可能是微信里找不到这个名字，或者微信没登录。")
                rep = cur.get('repeat') or {}
                if rep.get('kind', 'none') != 'none':
                    nxt = next_time(rep, max(now, when))
                    if nxt:
                        cur['next'] = _now_str(nxt)
                        cur['status'] = 'active'
                    else:
                        self._data['tasks'].remove(cur)
                elif late:
                    cur['status'] = 'missed'
                    notes[-1] += f'\n要补发就回「补发 {cur["id"]}」，不要了就回「取消定时 {cur["id"]}」。'
                else:
                    self._data['tasks'].remove(cur)
                self._save()
            for n in notes:
                self.m.send_text(t['owner'], n)

    def start(self, interval=10):
        if self._thread:
            return

        def loop():
            while True:
                try:
                    if settings.get('ASSISTANT_ENABLE'):
                        self.tick()
                except Exception as e:
                    log.error('[助理] 定时任务检查出错：%s', e, exc_info=True)
                time.sleep(interval)
        self._thread = threading.Thread(target=loop, name='assistant-schedule', daemon=True)
        self._thread.start()
        n = len(self.tasks())
        log.info('[助理] 定时任务已启动（现有 %d 条）', n)
