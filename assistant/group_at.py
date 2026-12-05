# -*- coding: utf-8 -*-
"""任何群里，自己人 @机器人 → 交给 WorkBuddy 专家，或者设提醒（2026-12-04 用户要求，v2026.12.4.3）。

* 怎么发现：会话扫描（discovery，每 5 秒读一次会话列表）发现某个群有新消息，就读这个群的新消息，
  看消息里记的「@了谁」（消息 source 里的 <atuserlist>）有没有机器人这个号。群不用提前监听。
* 谁能用：工作同事、领导、值班同事、群员工名单里的人（名字按机器人看到的，备注优先）；
  勾了「企业微信成员都算员工」时企业微信账号也算。客户 @ 不理（客户群照旧走客服应答）。
* @之后等他停下 GROUP_AT_QUIET_SECONDS 秒（他常接着引用「这张」「还有这张」），把他接着说的算进任务，
  再把群里最近 GROUP_AT_CONTEXT_MINUTES 分钟的聊天、GROUP_AT_MEDIA_HOURS 小时内的图片/文件（他引用的最先）
  一起交给专家，由专家按那句话判断用哪几张（用户选的「智能分析」）。
* 专家的记忆全公司共享（用户要求）：所有群的 @ 都记在同一个人名下（SHARED），每个专家一段对话。
* 提醒：「@小秘 明天 9 点提醒我交报表」→ 到点发回这个群并 @他；「提醒大家」不 @人。
  等他回「确认」/数字选人时，不 @ 也认。
* 回复：发回这个群，第一句 @ 说话的人。
* 员工群（EMPLOYEE_GROUP_LIST，2026-12-04 用户要求，v2026.12.4.4）：群里每条消息、图片、文件都存进
  「员工群资料/<群>/日期.md」和「附件」；不 @ 的消息攒一批（停下 EMPLOYEE_GROUP_WAIT_SECONDS 秒没人说话），
  交给专家旁听（colleague passive），有人问问题/有事要做才回，否则不出声。员工群里人人都算自己人。
* 图片只有缩略图时，要交给专家前点开原图（最多 GROUP_AT_ORIGINAL_MAX 张，会动微信界面；用户选的只在交给专家时点）。
"""
import datetime as dt
import logging
import os
import re
import shutil
import threading
import time

from . import settings
from .customer import strip_timestamp
from .group import is_wecom_staff, staff_names
from .schedule import group_owner

log = logging.getLogger('assistant.group_at')

SHARED = '全公司'                     # 群里 @ 的任务都记在这个名下：专家记忆全公司共享
_AT_TOKEN = re.compile(r'@([^@ \n]{1,40}) ')
_ATLIST = re.compile(r'<atuserlist>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</atuserlist>', re.S)
_MEDIA_KINDS = ('image', 'file', 'video')
_KIND_CN = {'image': '图片', 'file': '文件', 'video': '视频', 'emotion': '表情', 'voice': '语音',
            'link': '链接', 'location': '位置', 'merge': '聊天记录'}


def at_wxids(msg):
    """这条群消息 @ 了哪些人（wxid 列表）。读消息原始行的 source。

    local_id 在不同分片里会重号：带上这条消息所在的分片去读，否则会读错行、还刷一堆警告。"""
    src = ''
    try:
        row = getattr(msg, '_row', None) or {}
        shard = row.get('shard')
        chat = getattr(getattr(msg, '_chat', None), '_wxid', None)
        if shard and chat and getattr(msg, '_db', None) is not None:
            full = msg._db.get_message_row(chat, msg.local_id, shard=shard) or {}
            src = full.get('source') or ''
            if isinstance(src, bytes):
                from wxbot import _decode_cell
                src = _decode_cell(src)
        else:
            src = (msg._full_row() or {}).get('source') or ''
    except Exception:
        return []
    if isinstance(src, bytes):
        src = src.decode('utf-8', 'replace')
    m = _ATLIST.search(str(src))
    if not m:
        return []
    return [x.strip() for x in m.group(1).split(',') if x.strip()]


def mentions_me(text, self_names=()):
    """正文里写了「@机器人名字」（读不到 @ 名单时的后备：手打的 @、或库里没记 atuserlist）。"""
    text = text or ''
    return any(re.search('@' + re.escape(n) + r'(?:[  \n]|$)', text) for n in self_names if n)


def strip_mention(text, self_names=()):
    """去掉 @机器人 的那一段（「@A0喵喵代发 澳洲直邮代购 」）。认不出是哪段就去掉第一段。"""
    text = strip_timestamp(text or '')
    names = [n for n in self_names if n]
    hit = False
    # 名字里带空格（「A0喵喵代发 澳洲直邮代购」）时下面按空格切会只去掉前半截，先整段去掉
    for n in sorted(names, key=len, reverse=True):
        m = re.search('@' + re.escape(n) + r'(?:[  \n]|$)', text)
        if m:
            text = text[:m.start()] + text[m.end():]
            hit = True
    if hit:
        return text.strip()
    for m in list(_AT_TOKEN.finditer(text)):
        if m.group(1).strip() in names:
            text = text.replace(m.group(0), '', 1)
            hit = True
    if not hit:
        text = _AT_TOKEN.sub('', text, count=1)
    return text.strip()


def allowed(sender, sender_id=''):
    """自己人：群员工名单、值班同事、领导、工作同事；（勾选时）企业微信账号。"""
    sender = (sender or '').strip()
    names = staff_names() | {n.strip() for n in settings.get_list('WORK_COLLEAGUE_LIST') if n and n.strip()}
    return bool(sender) and sender in names or is_wecom_staff(sender_id)


class GroupReply:
    """回话发回群里：第一句 @ 说话的人，之后的不再 @。
    先回的「稍等」（ack）也 @ 他，但不算第一句：真正的答复还会 @（v2026.12.4.6 用户要求）。"""
    def __init__(self, m, group, person):
        self.m, self.group, self.person = m, group, person
        self._first = True

    def ack(self, t):
        return self.m.send_text(self.group, t, at=self.person)

    def text(self, t):
        at = self.person if self._first else None
        self._first = False
        return self.m.send_text(self.group, t, at=at)

    def file(self, path):
        return self.m.send_file(self.group, path)


class GroupAtDesk:
    def __init__(self, messenger, colleagues, schedules, recent, download, self_wxid,
                 self_names=(), skip_group=None, clock=time.time, sleeper=time.sleep, spawn=None,
                 fetch_original=None, quoted=None):
        """recent(群 username, since_ts, limit) -> GetRecentItems 的项；download(群, 项, 目录) -> 路径
        self_wxid：机器人这个号的 wxid；self_names：它在群里可能被 @ 的名字（去掉 @ 那段用）
        skip_group(群名) -> True：这个群归原来的陪聊逻辑管，不处理。spawn(fn)：开线程（测试里同步跑）。
        fetch_original(群, 项, 目录, 群名) -> 路径：本机只有缩略图时点开原图（会动界面）。
        quoted(群, 引用项) -> 被引用的那条图片/文件的项（GetQuotedItem），没有返回 None。"""
        self.quoted = quoted
        self._claimed = set()         # 算进 @ 任务里的后续消息 (群, local_id)：员工群旁听不再交
        self.m = messenger
        self.colleagues = colleagues
        self.schedules = schedules
        self.recent = recent
        self.download = download
        self.fetch_original = fetch_original
        self.self_wxid = self_wxid
        self.self_names = tuple(self_names or ())
        self.skip_group = skip_group or (lambda name: False)
        self.memory = None              # 客户群记忆：@ 发生在客户群里时，把这个群的档案也给专家
        self.clock = clock
        self.sleeper = sleeper
        self.spawn = spawn or (lambda fn: threading.Thread(target=fn, name='group-at', daemon=True).start())
        self._seen = None             # 群 username -> 会话列表里最后一条消息的时间
        self._done = []               # 处理过的 (群, local_id)，防止重复
        self._lock = threading.Lock()
        self._batches = {}            # 员工群名 -> {'uname', 'items', 'first', 'last'}

    # ------------------------------------------------------------ 发现
    def scan(self, rows, nickname_of):
        """每次会话扫描调用。第一次只记基线。"""
        if not (settings.get('GROUP_AT_ENABLE') or employee_groups()):
            return
        cur = {}
        for row in rows or []:
            u = row.get('username') or ''
            if u.endswith('@chatroom'):
                cur[u] = row.get('last_time') or row.get('last_timestamp') or 0
        if self._seen is None:
            self._seen = cur
            return
        changed = [(u, self._seen.get(u)) for u, t in cur.items() if t != self._seen.get(u)]
        self._seen.update(cur)
        for u, prev in changed:
            try:
                name = nickname_of(u) or ''
            except Exception:
                name = ''
            if not name or name == u:
                continue
            if not is_employee_group(name) and self.skip_group(name):
                continue
            since = (int(prev) - 1) if prev else int(self.clock()) - 120
            self._check(u, name, since)
        self.flush_due()

    def _mark(self, key):
        with self._lock:
            if key in self._done:
                return False
            self._done.append(key)
            del self._done[:-4000]
            return True

    def _check(self, uname, group, since):
        try:
            items = self.recent(uname, since, 60) or []
        except Exception as e:
            log.warning('[助理] 读群「%s」的新消息失败：%s', group, e)
            return
        emp = is_employee_group(group)
        for it in items:
            key = (uname, it.get('local_id'))
            if emp and self._mark(('存档',) + key):
                self._archive(uname, group, it)
            if it.get('self'):
                continue
            sender = (it.get('sender') or '').strip()
            sid = it.get('sender_wxid') or ''
            msg = it.get('_msg')
            owner = group_owner(group, sender)
            # 定时任务在等他回「确认」/数字：不 @ 也认
            if (self.schedules is not None and self.schedules.has_pending(owner)
                    and self.schedules.is_reply_word(it.get('text') or '')):
                if self._mark(key):
                    self.spawn(lambda o=owner, t=it.get('text'): self.schedules.handle(o, [t]))
                continue
            at_me = (msg is not None and self.self_wxid in at_wxids(msg)) or \
                mentions_me(it.get('text') or '', self.self_names)
            if not at_me:
                if emp and self._mark(key):
                    self._add_batch(uname, group, it)      # 员工群：不 @ 的也攒起来交给专家看
                continue
            if not self._mark(key):
                continue
            if not settings.get('GROUP_AT_ENABLE'):
                continue
            if not emp and not allowed(sender, sid):
                log.info('[助理] 群「%s」里 %s @了我，不是自己人（工作同事/领导/值班同事/群员工名单），不处理', group, sender)
                continue
            log.info('[助理] 群「%s」里 %s @了我：%s', group, sender, (it.get('text') or '')[:60])
            self.spawn(lambda it=it, u=uname, g=group: self._handle(u, g, it))

    # ------------------------------------------------------------ @ 我
    def _handle(self, uname, group, it):
        sender = (it.get('sender') or '').strip()
        text = strip_mention(it.get('text') or '', self.self_names)
        owner = group_owner(group, sender)
        try:
            names_expert = self.colleagues.names_expert([text]) if text else False
            if (text and not names_expert and self.schedules is not None
                    and self.schedules.handle(owner, [text])):
                return
        except Exception as e:
            log.warning('[助理] 群「%s」的定时任务处理出错：%s', group, e)
        # 等他补发图片/话（「这张」「还有这张」常常是 @ 之后接着引用的），他停下了再交给专家
        follow = self._followups(uname, it)
        context, files, saved = self.context(uname, group, it, follow)
        root = self.colleagues.work_dir(SHARED)
        task = text
        if follow:
            task += '\n他接着又说：\n' + '\n'.join(_line(x, saved.get(_key(x)), root, saved) for x in follow)
        try:
            self.colleagues.handle(SHARED, [task], reply=GroupReply(self.m, group, sender),
                                   speaker=f'{sender}（在群「{group}」里）', context=context, files=files)
        except Exception as e:
            log.error('[助理] 群「%s」里 %s 的任务出错：%s', group, sender, e, exc_info=True)

    def _followups(self, uname, it):
        """@ 之后同一个人接着发的消息：等到他停下 GROUP_AT_QUIET_SECONDS 秒没再发（从 @ 那条算起，
        最多等 GROUP_AT_FOLLOW_MAX_SECONDS 秒），返回这些消息。它们算进这个任务，员工群旁听不再重复交。
        实测 @ 完 20 秒才引用第一张图，所以不能只等几秒。"""
        quiet = max(0.0, settings.get_float('GROUP_AT_QUIET_SECONDS'))
        longest = max(quiet, settings.get_float('GROUP_AT_FOLLOW_MAX_SECONDS'))
        start = self.clock()
        at_t = it.get('time') or start
        who = it.get('sender_wxid') or it.get('sender')
        follow = []
        for _ in range(30):
            last = max([at_t] + [x.get('time') or 0 for x in follow])
            until = min(last + quiet, at_t + longest)
            now = self.clock()
            if now >= until:
                break
            self.sleeper(min(until - now, 10.0))
            try:
                items = self.recent(uname, int(at_t) - 1, 60) or []
            except Exception:
                items = []
            follow = [x for x in items if not x.get('self') and x.get('local_id') != it.get('local_id')
                      and (x.get('sender_wxid') or x.get('sender')) == who
                      and (x.get('time') or 0) >= at_t]
        with self._lock:
            for x in follow:
                self._claimed.add((uname, x.get('local_id')))
        return follow

    def _ref(self, uname, x):
        """引用消息引用的那张图片/那个文件（GetRecentItems 的格式），没有返回 None。结果记在项里。"""
        if x.get('kind') != 'quote' or self.quoted is None:
            return None
        if '_ref' not in x:
            try:
                x['_ref'] = self.quoted(uname, x)
            except Exception as e:
                log.debug('找引用的原消息失败：%s', e)
                x['_ref'] = None
        return x['_ref']

    def _media_path(self, uname, group, x, save_dir, clicks):
        """取这条图片/文件的本地文件，放进 save_dir。图片本机只有缩略图、还有名额（clicks[0]）时点开原图。"""
        try:
            os.makedirs(save_dir, exist_ok=True)
            p = self.download(uname, x, save_dir)
        except Exception as e:
            log.warning('[助理] 取群「%s」的%s失败：%s', group, _KIND_CN.get(x.get('kind'), '附件'), e)
            p = None
        thumb = not p or '_thumb' in os.path.basename(p)
        if x.get('kind') == 'image' and thumb and self.fetch_original is not None and clicks[0] > 0:
            clicks[0] -= 1
            try:
                big = self.fetch_original(uname, x, save_dir, group)
            except Exception as e:
                log.warning('[助理] 点开群「%s」的原图失败：%s', group, e)
                big = None
            if big and os.path.exists(big):
                log.info('[助理] 群「%s」的图片只有缩略图，已点开取到原图', group)
                p = big
        if p and os.path.exists(p):
            if os.path.dirname(os.path.abspath(p)) != os.path.abspath(save_dir):
                dst = os.path.join(save_dir, os.path.basename(p))
                shutil.copyfile(p, dst)
                p = dst
            return p
        return None

    def context(self, uname, group, it, follow=()):
        """群里最近的聊天（文字 + 图片/文件存成文件）→ (给专家的说明, [文件路径], {消息键: 路径})。

        文字只给最近 GROUP_AT_CONTEXT_MINUTES 分钟（不够 GROUP_AT_MIN_LINES 条就往前补）；
        图片/文件往前看 GROUP_AT_MEDIA_HOURS 小时，最多 GROUP_AT_MAX_MEDIA 个——「上面两张」常常是一个
        多小时前发的（2026-12-04 实测）。他引用的那几张最先取。"""
        now = self.clock()
        minutes = max(1.0, settings.get_float('GROUP_AT_CONTEXT_MINUTES'))
        hours = max(minutes / 60.0, settings.get_float('GROUP_AT_MEDIA_HOURS'))
        try:
            items = self.recent(uname, int(now - hours * 3600), 300) or []
        except Exception as e:
            log.warning('[助理] 读群「%s」最近的聊天失败：%s', group, e)
            items = []
        skip = {_key(it)} | {_key(x) for x in follow}
        items = [x for x in items if _key(x) not in skip]
        min_lines = max(0, int(settings.get_float('GROUP_AT_MIN_LINES')))
        talk = [x for x in items if (x.get('time') or 0) >= now - minutes * 60]
        if len(talk) < min_lines:
            talk = items[-min_lines:] if min_lines else talk
        talk = talk[-80:]
        cap = max(0, int(settings.get_float('GROUP_AT_MAX_MEDIA')))
        # 要取的图片/文件：他引用的最先，然后是最近的
        wanted, seen = [], set()
        for x in [it] + list(follow) + talk[::-1]:
            r = self._ref(uname, x)
            if r and _key(r) not in seen:
                seen.add(_key(r))
                wanted.append(r)
        for x in reversed(items):
            if x.get('kind') in _MEDIA_KINDS and _key(x) not in seen:
                seen.add(_key(x))
                wanted.append(x)
        wanted = wanted[:cap]
        root = self.colleagues.work_dir(SHARED)
        saved = {}
        if wanted:
            stamp = dt.datetime.fromtimestamp(now).strftime('%m%d_%H%M%S')
            save_dir = os.path.join(root, '群资料', _safe(group)[:30] + '_' + stamp)
            clicks = [max(0, int(settings.get_float('GROUP_AT_ORIGINAL_MAX')))]
            for x in wanted:                      # 引用的、最新的先取（点原图的名额先给它们）
                p = self._media_path(uname, group, x, save_dir, clicks)
                if p:
                    saved[_key(x)] = p
        mem_part = self._memory_part(group, root)
        if not talk and not saved:
            return '\n\n'.join(([mem_part] if mem_part else []) + [_ARCHIVE_NOTE]), [], saved
        parts = [mem_part] if mem_part else []
        if talk:
            today = dt.datetime.fromtimestamp(now).date()
            lines = [_line(x, saved.get(_key(x)), root, saved,
                           day=dt.datetime.fromtimestamp(x.get('time') or 0).date() != today) for x in talk]
            parts.append(f'下面是群「{group}」最近的聊天，供参考。'
                         '他说的「这份」「这张」「上面的」「刚才那个」多半指这里面的图片或文件'
                         '（「[引用…]」是他引用的那条），需要的话打开对应的文件看；用不上的不用管。\n'
                         + '\n'.join(lines))
        shown = {_key(x) for x in talk}
        shown |={_key(x['_ref']) for x in talk + [it] + list(follow) if x.get('_ref')}
        older = [x for x in wanted if _key(x) not in shown and _key(x) in saved]
        if older:
            older.sort(key=lambda x: x.get('time') or 0)
            parts.append(f'更早一些（{int(hours)} 小时内）群里的图片/文件：\n'
                         + '\n'.join(_line(x, saved.get(_key(x)), root, saved, day=True) for x in older))
        files = [saved[_key(x)] for x in wanted if _key(x) in saved]
        return '\n\n'.join(parts + [_ARCHIVE_NOTE]), files, saved

    def _memory_part(self, group, root):
        """客户群记忆里这个群的档案（专家参考），没有返回 ''。"""
        mem = self.memory
        if mem is None or not settings.get('GROUP_MEMORY_ENABLE'):
            return ''
        try:
            prof = mem.profile(group)
            folder = os.path.relpath(mem.folder(group), root)
        except Exception:
            return ''
        if not prof:
            return ''
        return (f'这个群的客户档案（平时自动整理的，可能有错，以聊天记录为准）：\n{prof}\n'
                f'（更早的完整聊天记录在「{folder}\\聊天记录」里，按月分好了，需要时可以自己查。）')

    # ------------------------------------------------------------ 员工群：存档 + 攒一批交给专家
    def _archive_dir(self, group):
        return os.path.join(self.colleagues.work_dir(SHARED), '员工群资料', _safe(group))

    def _archive(self, uname, group, it):
        """员工群的每条消息记进「员工群资料/<群>/日期.md」，图片/文件存到旁边的「附件」里（不点界面）。"""
        try:
            d = self._archive_dir(group)
            root = self.colleagues.work_dir(SHARED)
            p = None
            if it.get('kind') in _MEDIA_KINDS:
                try:
                    att = os.path.join(d, '附件')
                    os.makedirs(att, exist_ok=True)
                    p = self.download(uname, it, att)
                    # 取到的文件常在微信自己的缓存目录里（不认 save_dir）：复制进「附件」，专家才打得开
                    if p and os.path.exists(p) and \
                            os.path.dirname(os.path.abspath(p)) != os.path.abspath(att):
                        dst = os.path.join(att, os.path.basename(p))
                        shutil.copyfile(p, dst)
                        p = dst
                except Exception as e:
                    log.debug('存员工群附件失败：%s', e)
                    p = None
                if p and os.path.exists(p):
                    it['_archived'] = p
                else:
                    p = None
            day = dt.datetime.fromtimestamp(it.get('time') or self.clock()).strftime('%Y-%m-%d')
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, day + '.md'), 'a', encoding='utf-8') as f:
                f.write(_line(it, p, root) + '\n')
        except Exception as e:
            log.warning('[助理] 员工群「%s」存档失败：%s', group, e)

    def _add_batch(self, uname, group, it):
        now = self.clock()
        with self._lock:
            b = self._batches.setdefault(group, {'uname': uname, 'items': [], 'first': now, 'last': now})
            b['items'].append(it)
            b['last'] = now

    def flush_due(self):
        """员工群里停下 EMPLOYEE_GROUP_WAIT_SECONDS 秒没人说话（或攒了超过 EMPLOYEE_GROUP_MAX_WAIT_MINUTES 分钟），
        就把这一批交给专家。每次扫描调用。"""
        now = self.clock()
        quiet = max(1.0, settings.get_float('EMPLOYEE_GROUP_WAIT_SECONDS'))
        longest = max(1.0, settings.get_float('EMPLOYEE_GROUP_MAX_WAIT_MINUTES')) * 60
        due = []
        with self._lock:
            for g, b in list(self._batches.items()):
                if now - b['last'] >= quiet or now - b['first'] >= longest:
                    due.append((g, self._batches.pop(g)))
        for g, b in due:
            self.spawn(lambda g=g, b=b: self._handle_batch(b['uname'], g, b['items']))

    def _handle_batch(self, uname, group, items):
        with self._lock:
            items = [x for x in items if (uname, x.get('local_id')) not in self._claimed]
        if not is_employee_group(group) or not items:
            return
        root = self.colleagues.work_dir(SHARED)
        save_dir = os.path.join(self._archive_dir(group), '附件')
        clicks = [max(0, int(settings.get_float('GROUP_AT_ORIGINAL_MAX')))]
        files, saved = [], {}
        media = [x for x in reversed(items) if x.get('kind') in _MEDIA_KINDS]
        for x in reversed(items):                 # 引用的图片/文件（「这张」）也要给专家
            r = self._ref(uname, x)
            if r is not None and _key(r) not in {_key(y) for y in media}:
                media.insert(0, r)
        for x in media:
            p = x.get('_archived')
            if x.get('kind') == 'image' and (not p or '_thumb' in os.path.basename(p)):
                p = self._media_path(uname, group, x, save_dir, clicks) or p   # 要给专家看了：缩略图就点开原图
            elif not p:
                p = self._media_path(uname, group, x, save_dir, [0])
            if p:
                x['_archived'] = p
                saved[_key(x)] = p
                files.append(p)
        lines = [_line(x, saved.get(_key(x)), root, saved) for x in items]
        text = f'员工群「{group}」里的新消息：\n' + '\n'.join(lines)
        log.info('[助理] 员工群「%s」攒了 %d 条新消息，交给专家看要不要回', group, len(items))
        try:
            self.colleagues.handle(SHARED, [text], reply=GroupReply(self.m, group, None),
                                   speaker=f'员工群「{group}」里的同事', context=_ARCHIVE_NOTE,
                                   files=files, passive=True)
        except Exception as e:
            log.error('[助理] 员工群「%s」交给专家出错：%s', group, e, exc_info=True)


_ARCHIVE_NOTE = '（员工群以前的聊天和资料都存在「员工群资料」里，按群名和日期分好了，需要时可以自己查。）'


def _safe(name):
    return re.sub(r'[\\/:*?"<>|\s]+', '_', name or '').strip('._') or 'group'


def _key(x):
    """一条消息的唯一键：local_id 在不同分片里会重号，带上分片。"""
    row = getattr(x.get('_msg'), '_row', None)
    shard = row.get('shard') if isinstance(row, dict) else None
    return (x.get('local_id'), shard)


def _line(x, path, root, saved=None, day=False):
    """一条消息写成「[HH:MM] 名字：内容」；图片/文件写存好的文件位置；引用写出引用的是哪张图/哪个文件。"""
    t = dt.datetime.fromtimestamp(x.get('time') or 0).strftime('%m-%d %H:%M' if day else '%H:%M')
    who = '我' if x.get('self') else (x.get('sender') or '?')
    kind = x.get('kind') or 'text'
    body = (x.get('text') or '').strip()
    ref = x.get('_ref')
    if kind == 'quote' and ref:
        said = re.sub(r'^\[引用消息\]\s*', '', body)
        r = _line(ref, (saved or {}).get(_key(ref)), root, day=True)
        r = r.split('：', 1)[-1]
        rt = dt.datetime.fromtimestamp(ref.get('time') or 0).strftime('%m-%d %H:%M')
        return f'[{t}] {who}：{said}  [引用 {ref.get("sender") or "?"} {rt} 发的 {r.strip("[]")}]'
    if kind in _MEDIA_KINDS or kind in _KIND_CN:
        cn = _KIND_CN.get(kind, kind)
        name = x.get('file_name') or ''
        label = cn + ((' ' + name) if name else '')
        if path:
            try:
                rel = os.path.relpath(path, root)
            except ValueError:
                rel = path
            body = f'[{label}，已存成文件 {rel}]'
        elif kind in _MEDIA_KINDS:
            body = f'[{label}（没取到原件）]'
        else:
            body = f'[{cn}]' + ((' ' + body) if body and body != f'[{cn}]' else '')
    return f'[{t}] {who}：{body}'


def employee_groups():
    return [g.strip() for g in settings.get_list('EMPLOYEE_GROUP_LIST') if g and str(g).strip()]


def is_employee_group(name):
    return bool(name) and name in employee_groups()
