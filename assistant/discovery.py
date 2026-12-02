# -*- coding: utf-8 -*-
"""发现新会话：新加的好友、不在监听名单里的老客户。

原项目只监听 LISTEN_LIST 里写死的昵称，新客户发消息机器人收不到。
这里定时读会话列表（纯读库，不动界面）：
  * 第一次扫描只记基线，不打扰任何人；
  * 之后出现**新的私聊会话** → 当作新好友；
  * 已有但没在监听的私聊**有了新动静** → 交给回调判断（是不是客户发来的）。

自动通过好友申请：wechatauto 目前没有这个接口，建议在手机微信
「我 → 设置 → 朋友权限 → 加我为朋友时需要验证」关掉，对方一加就是好友，
会话一出现这里就能发现并打招呼。
"""
import logging
import threading
import time

from . import roles, settings

log = logging.getLogger('assistant.discovery')


def _signature(row):
    """会话行的"指纹"：有新消息时会变（不依赖具体字段名，各版本库字段不一）。"""
    items = []
    for k, v in sorted(row.items()):
        if k in ('unread_count', 'unread', 'is_hidden'):
            continue
        if isinstance(v, (int, float, str)):
            items.append((k, v))
    return repr(items)


class SessionWatcher:
    def __init__(self, list_sessions, nickname_of, on_new_chat,
                 is_listened=lambda name: False, on_scan=None):
        """
        list_sessions(): -> [{'username': ..., ...}]（wx._db.get_sessions）
        nickname_of(username): -> 备注/昵称
        on_new_chat(username, nickname, brand_new: bool)
        is_listened(nickname): 已经在监听的会话不重复处理
        on_scan(rows): 每次扫描（包括第一次）都拿到完整会话列表，用来接入客户群
        """
        self.list_sessions = list_sessions
        self.nickname_of = nickname_of
        self.on_new_chat = on_new_chat
        self.is_listened = is_listened
        self.on_scan = on_scan
        self._seen = None   # username -> signature
        self._stop = threading.Event()

    def scan(self):
        rows = self.list_sessions() or []
        current = {}
        for row in rows:
            u = row.get('username')
            if u:
                current[u] = _signature(row)
        if self.on_scan is not None:
            try:
                self.on_scan(rows)
            except Exception as e:
                log.warning('接入客户群失败: %s', e)
        if self._seen is None:
            self._seen = current
            log.info('[助理] 会话基线已记录：%d 个会话。之后有新消息的私聊会被接入客服', len(current))
            if rows:
                log.info('[助理] 会话记录字段：%s', sorted(rows[0].keys()))
            return []
        events = []
        for u, sig in current.items():
            old = self._seen.get(u)
            if old == sig:
                continue
            try:
                nick = self.nickname_of(u) or u
            except Exception:
                nick = u
            if roles.is_system_session(u, nick):
                continue
            if self.is_listened(nick) or self.is_listened(u):
                log.debug('会话 %s 有新动静，已在监听中，交给监听处理', nick)
                continue
            brand_new = old is None
            log.info('[助理] 发现会话有新动静：%s（%s）%s', nick, u, '，是新会话' if brand_new else '')
            events.append((u, nick, brand_new))
        self._seen = current
        for u, nick, brand_new in events:
            try:
                self.on_new_chat(u, nick, brand_new)
            except Exception as e:
                log.warning('处理新会话 %s 失败: %s', nick, e)
        return events

    def run_forever(self):
        while not self._stop.is_set():
            try:
                if settings.get('ASSISTANT_ENABLE') and settings.get('CUSTOMER_AUTO_DISCOVER'):
                    self.scan()
            except Exception as e:
                log.warning('扫描会话列表失败: %s', e)
            self._stop.wait(max(5.0, settings.get_float('DISCOVERY_SCAN_INTERVAL')))

    def stop(self):
        self._stop.set()

    def start(self):
        t = threading.Thread(target=self.run_forever, name='SessionWatcher', daemon=True)
        t.start()
        return t
