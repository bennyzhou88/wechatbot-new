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
             '· 间隔：每隔 2 小时提醒我喝水 ／ 每天 9 点到 18 点每隔 2 小时提醒我…… ／ 每隔 3 天 10 点提醒我……\n'
             '· 结束：后面加「到 12 月 31 日为止」\n'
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
                         r'早上|上午|中午|下午|晚上|傍晚|凌晨|每天|每周|每星期|每隔|隔.{1,3}[天小]|周[一二三四五六日天]|星期|礼拜|工作日|每月|号)')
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
- "repeat": "none" / "daily"（每天）/ "workday"（工作日、周一到周五）/ "weekly"（每周几）/ "monthly"（每月几号）/ "hours"（每隔几小时，「每隔 30 分钟」= 0.5 小时）/ "days"（每隔几天，「隔一天」= 每隔 2 天）
- "weekdays": weekly 时是周几的列表，1=周一 … 7=周日；其它情况 []
- "monthday": monthly 时是几号；其它情况 0
- "every": hours 时隔几小时（可以是小数）、days 时隔几天；其它情况 0
- "window": hours 时只在每天这段时间里提醒，["09:00", "18:00"]（「白天」「上班时间」也按原话换成时间）；没说写 []
- "until": 重复到哪天为止（含那天）"YYYY-MM-DD"，「到月底」「到 12 月 31 号」「提醒一周」都换成具体日期；没说写 ""
- "time": 几点几分，24 小时制 "HH:MM"；「下午 3 点」→"15:00"，「晚上 8 点半」→"20:30"；hours 时是第一次的时间，没说写 ""
- "date": repeat 为 none 时的日期 "YYYY-MM-DD"（「今天」「明天」「下周三」都换成具体日期；只说时间没说哪天：时间还没过就是今天，过了就是明天）；「30 分钟后」这种直接算出 date 和 time；days / hours 时是第一次的日期，没说写 ""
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
    if kind == 'hours':
        n = _num(rep.get('every'))
        w = rep.get('window') or []
        head = f'每天 {w[0]}～{w[1]} ' if len(w) == 2 else ''
        return head + (f'每隔 {_num(n * 60)} 分钟' if n < 1 else f'每隔 {n} 小时')
    if kind == 'days':
        n = int(rep.get('every') or 1)
        return '每天' if n == 1 else f'每隔 {n} 天'
    return ''


def _num(x):
    """2.0 → 2，1.5 → 1.5"""
    x = float(x or 0)
    return int(x) if x == int(x) else round(x, 2)


def repeat_text(rep):
    """完整的重复说明：「每周一 09:00」「每隔 2 小时」「每隔 3 天 10:00，到 12-31 为止」；不重复返回空。"""
    head = describe_repeat(rep)
    if not head:
        return ''
    if rep.get('kind') != 'hours' and rep.get('time'):
        head += ' ' + rep['time']
    if rep.get('until'):
        head += f"，到 {rep['until'][5:]} 为止"
    return head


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


def _hm(s):
    hh, mm = [int(x) for x in str(s).split(':')]
    return dt.time(hh, mm)


def next_time(rep, after):
    """重复任务在 after 之后的下一次时间；算不出或过了结束日期返回 None。"""
    try:
        t = _next_time(rep, after)
    except Exception:
        return None
    until = rep.get('until')
    if t and until:
        try:
            if t.date() > dt.datetime.strptime(until, '%Y-%m-%d').date():
                return None
        except ValueError:
            pass
    return t


def _next_time(rep, after):
    kind = rep.get('kind')
    if kind == 'hours':
        step = dt.timedelta(hours=float(rep['every']))
        if step < dt.timedelta(minutes=10):
            return None
        w = rep.get('window') or []
        if len(w) == 2:                       # 每天从开始时间起，每隔 N 小时，到结束时间为止
            ws, we = _hm(w[0]), _hm(w[1])
            day = after.date()
            for _ in range(400):
                t, end = dt.datetime.combine(day, ws), dt.datetime.combine(day, we)
                while t <= end:
                    if t > after:
                        return t
                    t += step
                day += dt.timedelta(days=1)
            return None
        anchor = _parse_dt(rep['start'])      # 第一次的时间，之后每隔 N 小时
        if anchor > after:
            return anchor
        k = int((after - anchor) / step) + 1
        return anchor + k * step
    if kind == 'days':
        every = max(1, int(rep.get('every') or 1))
        start = dt.datetime.strptime(rep['start'][:10], '%Y-%m-%d').date()
        tm = _hm(rep['time'])
        day = start if after.date() <= start else start + dt.timedelta(days=(after.date() - start).days // every * every)
        for _ in range(3):
            cand = dt.datetime.combine(day, tm)
            if cand > after:
                return cand
            day += dt.timedelta(days=every)
        return None
    tm = _hm(rep['time'])
    day = after.date()
    for _ in range(400):
        cand = dt.datetime.combine(day, tm)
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
        # Qwen3 默认先「思考」一大段，400 个字不够用、内容就是空的：加 /no_think 关掉（同 integration.no_think_suffix）
        tail = '\n/no_think' if 'qwen3' in str(model or '').lower() else ''
        resp = client.chat.completions.create(
            model=model, temperature=0, max_tokens=400,
            messages=[{'role': 'system', 'content': prompt}, {'role': 'user', 'content': text + tail}])
        raw = re.sub(r'<think>.*?</think>', '', resp.choices[0].message.content or '', flags=re.S).strip()
        m = re.search(r'\{.*\}', raw, re.S)
        return json.loads(m.group(0) if m else raw)
    return parse


MAX_CHOICES = 9


def make_db_resolver(wx):
    """返回 find(name, kind) -> [(发送用的名字, 给人看的说明), ...]：名字里含这几个字的都算（不分大小写），
    一模一样的排前面。读本机微信数据库；读不到就原样相信（只返回它自己）。"""
    def find(name, kind):
        db = getattr(wx, '_db', None)
        if db is None:
            return [(name, name)]
        key = name.lower()
        try:
            out = []
            if kind == 'group':
                for u, n in (db.nickname_map() or {}).items():
                    if str(u).endswith('@chatroom') and n and key in n.lower() and (n, n) not in out:
                        out.append((n, n))
            else:
                for h in db.search_contact(name) or []:
                    u = str(h.get('username') or '')
                    if u.endswith('@chatroom') or u.startswith('gh_'):
                        continue
                    remark, nick = (h.get('remark') or '').strip(), (h.get('nick_name') or '').strip()
                    if key not in remark.lower() and key not in nick.lower():
                        continue
                    send = remark or nick
                    label = f'{remark}（微信名：{nick}）' if remark and nick and remark != nick else send
                    if send and all(send != s for s, _ in out):
                        out.append((send, label))
            out.sort(key=lambda x: (x[0].lower() != key, len(x[0])))   # 一模一样的、短的排前面
            return out
        except Exception as e:
            log.warning('[助理] 查联系人「%s」失败，按原名字处理：%s', name, e)
            return [(name, name)]
    return find


GROUP_SEP = '\x1f'
_EVERYONE = ('大家', '所有人', '各位', '群里', '本群', '这个群', '群里的人')


def group_owner(group, person):
    """在群里@机器人设的定时：设的人记成「群名\x1f人名」，回话和到点提醒都发回这个群并@他。"""
    return f'{group}{GROUP_SEP}{person}'


def split_owner(owner):
    """→ (群名或 None, 人名)。"""
    if GROUP_SEP in (owner or ''):
        g, p = owner.split(GROUP_SEP, 1)
        return g, p
    return None, owner


class ScheduleDesk:
    def __init__(self, messenger, parse=None, find=None, path=None, now=None):
        self.m = messenger
        self.parse = parse
        self.find = find or (lambda name, kind: [(name, name)])
        self._choosing = {}          # 设的人 -> (还没定对象的任务, [(发送名, 说明)], 过期时间)
        self.path = path or os.path.join(settings.work_dir(), 'schedules.json')
        self.now = now or dt.datetime.now
        self._lock = threading.RLock()
        self._mtime = None
        self._data = {'next_id': 1, 'tasks': [], 'history': []}
        self._pending = {}           # 设的人 -> (待确认的任务, 过期时间)
        self._thread = None
        self._load(force=True)

    def _say(self, owner, text, at=True):
        """回话给设的人：私聊直接发；群里设的发回群并@他（at=False 不@）。"""
        group, person = split_owner(owner)
        if group:
            return self.m.send_text(group, text, at=person if (at and person) else None)
        return self.m.send_text(owner, text)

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
        """有在等他回「确认」或回数字选人的。"""
        p = self._pending.get(who)
        c = self._choosing.get(who)
        return bool((p and p[1] > self.now()) or (c and c[2] > self.now()))

    @staticmethod
    def is_reply_word(text):
        t = strip_timestamp(text).rstrip('.。号')
        return t in _CONFIRM | _CANCEL or (t.isdigit() and len(t) <= 2)

    def handle(self, who, messages):
        """处理一批消息。是定时相关的就回复并返回 True；不是返回 False（交给专家）。"""
        text = '\n'.join(t for t in (strip_timestamp(x or '') for x in messages) if t).strip()
        if not text:
            return False
        with self._lock:
            self._load()
            if who in self._choosing and self._pick_choice(who, text):
                return True
            p = self._pending.get(who)
            if p and p[1] > self.now():
                if text in _CONFIRM:
                    return self._confirm(who)
                if text in _CANCEL:
                    self._pending.pop(who, None)
                    self._say(who, '好的，这条不定了。')
                    return True
            if text in _HELP:
                self._say(who, HELP_TEXT)
                return True
            if text in _LIST:
                self._say(who, self._list_text(who))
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
            info = self.parse(text, split_owner(who)[1], self.now()) or {}
        except Exception as e:
            log.warning('[助理] 解析定时任务失败：%s', e)
            if '提醒' in text:
                self._say(who, '这句我没看懂时间，换个说法再说一次？\n\n' + HELP_TEXT)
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
        group, speaker = split_owner(who)
        at_owner = True
        if kind != 'self' and target in ('', '我', '自己', who, speaker):
            kind, target = 'self', ''
        if group and (kind != 'self' and target in _EVERYONE + (group,)
                      or kind == 'self' and any(w in text for w in _EVERYONE[:3])):
            kind, target, at_owner = 'self', '', False     # 群里「提醒大家」：发回这个群，不@人
        if 'text' in missing or not body:
            self._say(who, '到时候发什么内容？可以这样说：\n· 下午 3 点提醒我给客户回电话\n· 明天 9 点给小李发：记得交报价单')
            return True
        if kind != 'self' and ('target' in missing or not target):
            self._say(who, f'要发给谁？可以这样说：\n· 明天 9 点给小李发：{body}\n· 明天 9 点在「澳洲订单群」发：{body}')
            return True
        repeat = {'kind': info.get('repeat') or 'none'}
        if repeat['kind'] not in ('none', 'daily', 'workday', 'weekly', 'monthly', 'hours', 'days'):
            repeat['kind'] = 'none'
        until = str(info.get('until') or '').strip()
        if repeat['kind'] != 'none' and re.fullmatch(r'\d{4}-\d{2}-\d{2}', until):
            if until < now.strftime('%Y-%m-%d'):
                self._say(who, f'结束日期 {until} 已经过了，要提醒到哪天？换个说法再说一遍就行。')
                return True
            repeat['until'] = until
        when = None
        tm = str(info.get('time') or '').strip()
        if repeat['kind'] in ('hours', 'days'):
            r = self._interval(who, repeat, info, tm, now)
            if r is True:
                return True
            repeat, when = r
        elif 'time' not in missing and re.fullmatch(r'\d{1,2}:\d{2}', tm):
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
            self._say(who, _TIME_HINT.format(x=body))
            return True
        if when <= now:
            self._say(who, f'{when:%m-%d %H:%M} 已经过了，要哪天几点？换个时间再说一遍就行。')
            return True
        task = {'owner': who, 'kind': kind, 'target': who, 'text': body,
                'next': _now_str(when), 'repeat': repeat if repeat and repeat['kind'] != 'none' else {'kind': 'none'},
                'source': text[:200], 'status': 'active'}
        if not at_owner:
            task['at'] = False
        self._choosing.pop(who, None)
        self._pending.pop(who, None)
        if kind == 'self':
            tid = self._add(task)
            self._say(who, f'好的，{self._when_txt(task)} 提醒你：{body}\n'
                                  f'（编号 {tid}。发「我的定时」查看全部，发「取消定时 {tid}」取消这条）')
            return True
        # 找人/找群：名字里含这几个字的都算（2026-12-04 用户要求：说 Heidi 找到好几个就问是哪个）
        what = '群' if kind == 'group' else '人'
        cands = list(self.find(target, 'group' if kind == 'group' else 'person') or [])
        if not cands:
            self._say(who, f'微信里找不到名字里有「{target}」的{what}。'
                                  f'请用微信里显示的名字（设了备注就用备注）再说一遍。')
            return True
        if len(cands) == 1:
            return self._ask_confirm(who, task, cands[0][0])
        shown = cands[:MAX_CHOICES]
        lines = [f'找到 {len(cands)} 个名字里有「{target}」的{what}，是哪一个？回数字就行：']
        lines += [f'{i}. {label}' for i, (_send, label) in enumerate(shown, 1)]
        if len(cands) > len(shown):
            lines.append(f'（还有 {len(cands) - len(shown)} 个没列出来，名字说完整一点能找得更准）')
        lines.append('都不是就回「取消」，或者换个名字重新说一遍。')
        self._choosing[who] = (task, shown, now + dt.timedelta(minutes=_PENDING_MINUTES))
        self._say(who, '\n'.join(lines))
        return True

    def _interval(self, who, repeat, info, tm, now):
        """每隔几小时 / 几天：返回 (repeat, 第一次时间)；要追问时返回 True。"""
        try:
            every = float(info.get('every') or 0)
        except (TypeError, ValueError):
            every = 0
        has_tm = bool(re.fullmatch(r'\d{1,2}:\d{2}', tm))
        w = info.get('window')
        w = [str(x).strip() for x in w] if isinstance(w, list) else []
        if not has_tm and repeat['kind'] == 'days' and w and re.fullmatch(r'\d{1,2}:\d{2}', w[0]):
            tm, has_tm = w[0], True          # 本机 Qwen3 实测：「隔一天晚上 8 点」把时间写进了 window
        date = str(info.get('date') or '').strip()
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', date):
            date = ''
        if repeat['kind'] == 'hours':
            if every < 0.5:
                self._say(who, '最短每隔半小时提醒一次。可以这样说：每隔 2 小时提醒我喝水')
                return True
            repeat['every'] = _num(every)
            if len(w) == 2 and all(re.fullmatch(r'\d{1,2}:\d{2}', x) for x in w) and _hm(w[0]) < _hm(w[1]):
                repeat['window'] = [f'{_hm(x):%H:%M}' for x in w]
                return repeat, next_time(repeat, now)
            if has_tm:                       # 说了从几点开始
                first = _parse_dt(f"{date or now.strftime('%Y-%m-%d')} {tm}")
            else:                            # 没说：从现在起隔 N 小时第一次
                first = (now + dt.timedelta(hours=every)).replace(second=0, microsecond=0)
            repeat['start'] = _now_str(first)
            # 开始的钟点已经过了：按「从那时起每隔 N 小时」排，下一次是现在之后最近的那个
            return repeat, next_time(repeat, max(now, first - dt.timedelta(minutes=1)))
        if every < 1 or every != int(every):
            self._say(who, '隔几天？可以这样说：每隔 3 天 10 点提醒我对账')
            return True
        if not has_tm:
            self._say(who, _TIME_HINT.format(x=str(info.get('text') or '').strip()))
            return True
        repeat['every'], repeat['time'] = int(every), f'{_hm(tm):%H:%M}'
        # 没说哪天、或者说的那天这个钟点已经过了：从下一个还没过的这个钟点开始（今天过了就明天）
        if not date or dt.datetime.combine(dt.datetime.strptime(date, '%Y-%m-%d').date(), _hm(tm)) <= now:
            date = now.strftime('%Y-%m-%d') if dt.datetime.combine(now.date(), _hm(tm)) > now \
                else (now + dt.timedelta(days=1)).strftime('%Y-%m-%d')
        repeat['start'] = date
        return repeat, next_time(repeat, dt.datetime.strptime(date, '%Y-%m-%d') - dt.timedelta(minutes=1))

    def _when_txt(self, task):
        when, now = _parse_dt(task['next']), self.now()
        rep = repeat_text(task['repeat'])
        return f"{rep}（第一次 {_friendly(when, now)}）" if rep else _friendly(when, now)

    def _ask_confirm(self, who, task, target):
        task['target'] = target
        self._pending[who] = (task, self.now() + dt.timedelta(minutes=_PENDING_MINUTES))
        where = f'在群「{target}」里' if task['kind'] == 'group' else f'给「{target}」'
        self._say(who, f'{self._when_txt(task)} {where}发：{task["text"]}\n'
                              f'回「确认」定好，回「取消」不定。时间或内容不对，直接重新说一遍就行。')
        return True

    def _pick_choice(self, who, text):
        """正在选人：回数字或完整名字就选中；回「取消」不定；说别的就当没在选。返回 True 表示处理了。"""
        task, cands, exp = self._choosing[who]
        if exp <= self.now():
            self._choosing.pop(who, None)
            return False
        pick = None
        num = text.strip().rstrip('.。号')
        if num.isdigit():
            i = int(num)
            if not 1 <= i <= len(cands):
                self._say(who, f'回 1 到 {len(cands)} 之间的数字就行，都不是就回「取消」。')
                return True
            pick = cands[i - 1]
        else:
            pick = next((c for c in cands if text in c), None)
        if pick:
            self._choosing.pop(who, None)
            return self._ask_confirm(who, task, pick[0])
        if text in _CANCEL:
            self._choosing.pop(who, None)
            self._say(who, '好的，这条不定了。')
            return True
        self._choosing.pop(who, None)
        return False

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
        self._say(who, f'好的，定好了（编号 {tid}）。发「我的定时」查看全部，发「取消定时 {tid}」取消这条。')
        return True

    def _find(self, who, tid):
        return next((t for t in self._data['tasks'] if t['id'] == tid and t['owner'] == who), None)

    def _cancel(self, who, tid):
        t = self._find(who, tid)
        if not t:
            self._say(who, f'没有编号 {tid} 的定时。发「我的定时」看看有哪些。')
            return True
        self._data['tasks'].remove(t)
        self._save()
        self._say(who, f'好的，编号 {tid} 取消了：{self._line(t)}')
        return True

    def _resend(self, who, tid):
        t = self._find(who, tid)
        if not t or t.get('status') != 'missed':
            self._say(who, f'编号 {tid} 没有需要补发的。')
            return True
        ok = self._send(t)
        self._data['tasks'].remove(t)
        self._history(t, '已补发' if ok else '补发失败')
        self._save()
        if ok and t['kind'] != 'self':
            self._say(who, f'补发好了：{self._line(t)}')
        return True

    # ------------------------------------------------------------ 列表
    def _line(self, t):
        when = repeat_text(t.get('repeat') or {}) or t['next'][5:]
        who = ('提醒大家' if t.get('at') is False else '提醒自己') if t['kind'] == 'self' else (f"群「{t['target']}」" if t['kind'] == 'group' else f"给「{t['target']}」")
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
        try:
            if t['kind'] == 'self':
                return self._say(t['owner'], t['text'], at=t.get('at', True)) is not False
            return self.m.send_text(t['target'], t['text']) is not False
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
                        if rep.get('until'):         # 到了结束日期：告诉设的人一声
                            notes.append(f"编号 {cur['id']} 到 {rep['until'][5:]} 结束了，以后不再提醒：{cur['text']}")
                elif late:
                    cur['status'] = 'missed'
                    notes[-1] += f'\n要补发就回「补发 {cur["id"]}」，不要了就回「取消定时 {cur["id"]}」。'
                else:
                    self._data['tasks'].remove(cur)
                self._save()
            for n in notes:
                self._say(t['owner'], n)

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
