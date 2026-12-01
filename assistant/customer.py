# -*- coding: utf-8 -*-
"""客服前台：只应答、不办事。

规则（按你的业务定的，先简单、可预期）：
  1. 新好友 → 发一句打招呼（每人只发一次）。
  2. 客户来消息 → 冷却期内只回一次"在的，请稍等"之类的应答。
  3. 真人（你本人，或同事通过机器人转发了答复）刚接手 → 机器人不再回应答语，
     但客户的后续消息仍然转给同事。
  4. 每批消息都转给 OWNER_NOTIFY_TARGET（负责答复的同事），带上客户编号。
  5. 同事回「#编号 内容」或引用那条转发回复 → relay() 原样转给客户，
     并视为真人已接手（机器人在这个会话里暂停应答）。

具体业务答复以后可以做成技能（比如常见问题自动答），在 handle() 里扩展。
"""
import json
import os
import random
import re
import threading
import time

from . import humanize, settings

_TS_PREFIX = re.compile(r'^\[\d{4}-\d{2}-\d{2}[^\]]*\]\s*')
# 机器人自己发出的消息在 N 秒内又以"自己发的"回流，用来区分是机器人还是真人在回
_ECHO_WINDOW = 180


def strip_timestamp(text):
    return _TS_PREFIX.sub('', text or '').strip()


class CustomerDesk:
    def __init__(self, messenger, clock=time.time, sleeper=time.sleep,
                 rng=random, state_path=None):
        self.m = messenger
        self.clock = clock
        self.sleeper = sleeper
        self.rng = rng
        self._lock = threading.Lock()
        self._state_path = state_path or os.path.join(
            settings.work_dir(), 'customer_state.json')
        self._state = self._load()
        self._recent_bot_sends = {}   # who -> [(time, text)]

    # ------------------------------------------------------------ 状态
    def _load(self):
        try:
            with open(self._state_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except Exception:
            data = {}
        for k in ('greeted', 'last_ack', 'last_human', 'tickets'):
            data.setdefault(k, {})
        data.setdefault('next_ticket', 1)
        return data

    # ------------------------------------------------------------ 客户编号
    def ticket_for(self, who):
        """每个客户一个固定编号（重启后不变）。返回 (编号, 是否新分配)。"""
        with self._lock:
            for tid, name in self._state['tickets'].items():
                if name == who:
                    return int(tid), False
            tid = int(self._state['next_ticket'])
            self._state['tickets'][str(tid)] = who
            self._state['next_ticket'] = tid + 1
            self._save()
            return tid, True

    def customer_of(self, ticket):
        return self._state['tickets'].get(str(ticket))

    def relay(self, ticket, text):
        """把同事的答复转给客户。返回 (成功?, 给同事看的说明)。"""
        who = self.customer_of(ticket)
        if not who:
            return False, f'找不到客户 #{ticket}，请核对编号。'
        text = (text or '').strip()
        if not text:
            return False, f'#{ticket} 后面没有内容，没有转发。'
        # 同事已接手：先标记，机器人不再自动应答
        with self._lock:
            self._state['last_human'][who] = self.clock()
            self._save()
        ok = self._send(who, text)
        if ok is False:
            return False, f'转给 {who}（#{ticket}）失败，请人工处理。'
        return True, f'已转给 {who}（#{ticket}）'

    def _save(self):
        try:
            tmp = self._state_path + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(self._state, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self._state_path)
        except Exception:
            pass

    # ------------------------------------------------------------ 回流识别
    def record_bot_send(self, who, text):
        now = self.clock()
        lst = [(t, s) for t, s in self._recent_bot_sends.get(who, []) if now - t < _ECHO_WINDOW]
        lst.append((now, (text or '').strip()))
        self._recent_bot_sends[who] = lst

    def on_self_message(self, who, text):
        """账号自己发出的消息（机器人或真人）。真人发的会让机器人在这个会话里闭嘴一段时间。"""
        text = (text or '').strip()
        now = self.clock()
        for t, s in self._recent_bot_sends.get(who, []):
            if now - t < _ECHO_WINDOW and s and (s == text or s in text or text in s):
                return False
        with self._lock:
            self._state['last_human'][who] = now
            self._save()
        return True

    def human_active(self, who):
        last = self._state['last_human'].get(who, 0)
        return self.clock() - last < settings.get_float('CUSTOMER_HUMAN_ACTIVE_MINUTES') * 60

    # ------------------------------------------------------------ 主流程
    def _send(self, who, text, delay=True):
        if delay:
            humanize.sleep_before_reply(text, sleeper=self.sleeper)
        self.record_bot_send(who, text)
        return self.m.send_text(who, text)

    def handle(self, who, messages, is_new_friend=False, history=''):
        """处理一个客户合并后的一批消息。返回做了哪些动作（便于测试与日志）。"""
        actions = []
        texts = [strip_timestamp(x) for x in messages if strip_timestamp(x)]

        now = self.clock()
        if self.human_active(who):
            # 真人（你本人或答复的同事）刚接手：不再回"请稍等"，但消息照样转给同事，免得漏看
            actions.append('skip_ack:human_active')
        elif is_new_friend and not self._state['greeted'].get(who):
            greeting = settings.get('CUSTOMER_GREETING')
            if greeting and self._send(who, greeting) is not False:
                with self._lock:
                    self._state['greeted'][who] = now
                    self._state['last_ack'][who] = now
                    self._save()
                actions.append('greet')
        else:
            cooldown = settings.get_float('CUSTOMER_ACK_COOLDOWN_MINUTES') * 60
            if now - self._state['last_ack'].get(who, 0) >= cooldown:
                acks = settings.get_list('CUSTOMER_ACK_MESSAGES')
                if acks and self._send(who, self.rng.choice(acks)) is not False:
                    with self._lock:
                        self._state['last_ack'][who] = now
                        self._save()
                    actions.append('ack')

        target = settings.get('CUSTOMER_FORWARD_TARGET') or settings.get('OWNER_NOTIFY_TARGET')
        if target and target != who:
            tid, first = self.ticket_for(who)
            kind = '新好友' if is_new_friend else '客户'
            body = '\n'.join(texts) if texts else (history or '（无文字内容）')
            note = f"【#{tid} {kind}：{who}】\n{body}"
            if first:
                note += f"\n（回复「#{tid} 内容」或引用这条消息回复，我会转给{who}）"
            self.m.send_text(target, note)
            actions.append('notify')
        return actions
