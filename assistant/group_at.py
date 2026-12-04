# -*- coding: utf-8 -*-
"""任何群里，自己人 @机器人 → 交给 WorkBuddy 专家，或者设提醒（2026-12-04 用户要求，v2026.12.4.3）。

* 怎么发现：会话扫描（discovery，每 5 秒读一次会话列表）发现某个群有新消息，就读这个群的新消息，
  看消息里记的「@了谁」（消息 source 里的 <atuserlist>）有没有机器人这个号。群不用提前监听。
* 谁能用：工作同事、领导、值班同事、群员工名单里的人（名字按机器人看到的，备注优先）；
  勾了「企业微信成员都算员工」时企业微信账号也算。客户 @ 不理（客户群照旧走客服应答）。
* @之后等 GROUP_AT_WAIT_SECONDS 秒（他可能接着补发图片），再把群里最近 GROUP_AT_CONTEXT_MINUTES 分钟的
  聊天和图片/文件一起交给专家，由专家按那句话判断用哪几张（用户选的「智能分析」）。
* 专家的记忆全公司共享（用户要求）：所有群的 @ 都记在同一个人名下（SHARED），每个专家一段对话。
* 提醒：「@小秘 明天 9 点提醒我交报表」→ 到点发回这个群并 @他；「提醒大家」不 @人。
  等他回「确认」/数字选人时，不 @ 也认。
* 回复：发回这个群，第一句 @ 说话的人。
"""
import datetime as dt
import logging
import os
import re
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


def strip_mention(text, self_names=()):
    """去掉 @机器人 的那一段（「@A0喵喵代发 澳洲直邮代购 」）。认不出是哪段就去掉第一段。"""
    text = strip_timestamp(text or '')
    names = [n for n in self_names if n]
    hit = False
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
    """回话发回群里：第一句 @ 说话的人，之后的不再 @。"""
    def __init__(self, m, group, person):
        self.m, self.group, self.person = m, group, person
        self._first = True

    def text(self, t):
        at = self.person if self._first else None
        self._first = False
        return self.m.send_text(self.group, t, at=at)

    def file(self, path):
        return self.m.send_file(self.group, path)


class GroupAtDesk:
    def __init__(self, messenger, colleagues, schedules, recent, download, self_wxid,
                 self_names=(), skip_group=None, clock=time.time, sleeper=time.sleep, spawn=None):
        """recent(群 username, since_ts, limit) -> GetRecentItems 的项；download(群, 项, 目录) -> 路径
        self_wxid：机器人这个号的 wxid；self_names：它在群里可能被 @ 的名字（去掉 @ 那段用）
        skip_group(群名) -> True：这个群归原来的陪聊逻辑管，不处理。spawn(fn)：开线程（测试里同步跑）。"""
        self.m = messenger
        self.colleagues = colleagues
        self.schedules = schedules
        self.recent = recent
        self.download = download
        self.self_wxid = self_wxid
        self.self_names = tuple(self_names or ())
        self.skip_group = skip_group or (lambda name: False)
        self.clock = clock
        self.sleeper = sleeper
        self.spawn = spawn or (lambda fn: threading.Thread(target=fn, name='group-at', daemon=True).start())
        self._seen = None             # 群 username -> 会话列表里最后一条消息的时间
        self._done = []               # 处理过的 (群, local_id)，防止重复
        self._lock = threading.Lock()

    # ------------------------------------------------------------ 发现
    def scan(self, rows, nickname_of):
        """每次会话扫描调用。第一次只记基线。"""
        if not settings.get('GROUP_AT_ENABLE'):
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
            if not name or name == u or self.skip_group(name):
                continue
            since = (int(prev) - 1) if prev else int(self.clock()) - 120
            self._check(u, name, since)

    def _mark(self, key):
        with self._lock:
            if key in self._done:
                return False
            self._done.append(key)
            del self._done[:-2000]
            return True

    def _check(self, uname, group, since):
        try:
            items = self.recent(uname, since, 60) or []
        except Exception as e:
            log.warning('[助理] 读群「%s」的新消息失败：%s', group, e)
            return
        for it in items:
            if it.get('self'):
                continue
            sender = (it.get('sender') or '').strip()
            sid = it.get('sender_wxid') or ''
            key = (uname, it.get('local_id'))
            msg = it.get('_msg')
            owner = group_owner(group, sender)
            # 定时任务在等他回「确认」/数字：不 @ 也认
            if (self.schedules is not None and self.schedules.has_pending(owner)
                    and self.schedules.is_reply_word(it.get('text') or '')):
                if self._mark(key):
                    self.spawn(lambda o=owner, t=it.get('text'): self.schedules.handle(o, [t]))
                continue
            if msg is None or self.self_wxid not in at_wxids(msg):
                continue
            if not self._mark(key):
                continue
            if not allowed(sender, sid):
                log.info('[助理] 群「%s」里 %s @了我，不是自己人（工作同事/领导/值班同事/群员工名单），不处理', group, sender)
                continue
            log.info('[助理] 群「%s」里 %s @了我：%s', group, sender, (it.get('text') or '')[:60])
            self.spawn(lambda it=it, u=uname, g=group: self._handle(u, g, it))

    # ------------------------------------------------------------ 处理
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
        # 等他补发图片/话，再把最近的聊天一起交给专家
        self.sleeper(max(0.0, settings.get_float('GROUP_AT_WAIT_SECONDS')))
        context, files = self.context(uname, group, it)
        try:
            self.colleagues.handle(SHARED, [text], reply=GroupReply(self.m, group, sender),
                                   speaker=f'{sender}（在群「{group}」里）', context=context, files=files)
        except Exception as e:
            log.error('[助理] 群「%s」里 %s 的任务出错：%s', group, sender, e, exc_info=True)

    def context(self, uname, group, it):
        """群里最近的聊天（文字 + 图片/文件存成文件）→ (给专家的说明, [文件路径])。"""
        minutes = max(1.0, settings.get_float('GROUP_AT_CONTEXT_MINUTES'))
        try:
            items = self.recent(uname, int(self.clock() - minutes * 60), 200) or []
        except Exception as e:
            log.warning('[助理] 读群「%s」最近的聊天失败：%s', group, e)
            items = []
        items = [x for x in items if x.get('local_id') != it.get('local_id')][-80:]
        if not items:
            return '', []
        cap = max(0, int(settings.get_float('GROUP_AT_MAX_MEDIA')))
        media = [x for x in items if x.get('kind') in _MEDIA_KINDS][-cap:] if cap else []
        stamp = dt.datetime.fromtimestamp(self.clock()).strftime('%m%d_%H%M%S')
        sub = os.path.join('群资料', re.sub(r'[\\/:*?"<>|\s]+', '_', group)[:30] + '_' + stamp)
        root = self.colleagues.work_dir(SHARED)
        save_dir = os.path.join(root, sub)
        saved = {}
        for x in media:
            try:
                os.makedirs(save_dir, exist_ok=True)
                p = self.download(uname, x, save_dir)
            except Exception as e:
                log.warning('[助理] 取群「%s」的%s失败：%s', group, _KIND_CN.get(x.get('kind'), '附件'), e)
                p = None
            if p and os.path.exists(p):
                if os.path.dirname(os.path.abspath(p)) != os.path.abspath(save_dir):
                    import shutil
                    dst = os.path.join(save_dir, os.path.basename(p))
                    shutil.copyfile(p, dst)
                    p = dst
                saved[id(x)] = p
        lines = []
        for x in items:
            t = dt.datetime.fromtimestamp(x.get('time') or 0).strftime('%H:%M')
            who = '我' if x.get('self') else (x.get('sender') or '?')
            kind = x.get('kind') or 'text'
            body = (x.get('text') or '').strip()
            if kind in _MEDIA_KINDS or kind in _KIND_CN:
                cn = _KIND_CN.get(kind, kind)
                p = saved.get(id(x))
                name = x.get('file_name') or ''
                if p:
                    body = f'[{cn}{(" " + name) if name else ""}，已存成文件 {os.path.relpath(p, root)}]'
                elif kind in _MEDIA_KINDS:
                    body = f'[{cn}{(" " + name) if name else ""}（没取到原件）]'
                else:
                    body = f'[{cn}]{(" " + body) if body and body != "[" + cn + "]" else ""}'
            lines.append(f'[{t}] {who}：{body}')
        head = (f'下面是群「{group}」最近 {int(minutes)} 分钟的聊天，供参考。'
                '他说的「这份」「这张」「上面的」「刚才那个」多半指这里面的图片或文件，'
                '需要的话打开对应的文件看；用不上的不用管。')
        return head + '\n' + '\n'.join(lines), list(saved.values())
