# -*- coding: utf-8 -*-
"""客服前台：只应答、不办事。

规则（按你的业务定的，先简单、可预期）：
  1. 新好友 → 发一句打招呼（每人只发一次）。
  2. 客户来消息 → AI 模式（默认）：每批消息由 AI 按内容回一句"收到/稍等"（不答业务，
     两次至少隔 CUSTOMER_AI_ACK_MIN_GAP_SECONDS）；fixed 模式：冷却期内只回一次固定应答语。
     从客户第一条消息算起，在 CUSTOMER_ACK_DELAY_MIN~MAX 秒（默认 10~25）之间随机回，
     不等客户打完字（转给同事才需要等客户打完）。
  3. 真人（你本人，或同事通过机器人转发了答复）刚接手 → 机器人不再回应答语，
     但客户的后续消息仍然转给同事。
  4. 每批消息都转给 OWNER_NOTIFY_TARGET（负责答复的同事），带上客户编号。
  5. 同事回「#编号 内容」或引用那条转发回复 → relay() 原样转给客户，
     并视为真人已接手（机器人在这个会话里暂停应答）。

具体业务答复以后可以做成技能（比如常见问题自动答），在 handle() 里扩展。
"""
import json
import logging
import os
import random
import re
import threading
import time

from . import humanize, settings
from .group import fallback_messages, receipt_text
from .timezones import dual_stamp

log = logging.getLogger('assistant.customer')

_TS_PREFIX = re.compile(r'^\[\d{4}-\d{2}-\d{2}[^\]]*\]\s*')
# 机器人自己发出的消息在 N 秒内又以"自己发的"回流，用来区分是机器人还是真人在回
_ECHO_WINDOW = 180
# 群里客户的编号登记成「群名 + GROUP_SEP + 客户名」，和私聊客户区分开
GROUP_SEP = '\x1f'


def strip_timestamp(text):
    return _TS_PREFIX.sub('', text or '').strip()


def _timer_scheduler(delay, fn):
    t = threading.Timer(delay, fn)
    t.daemon = True
    t.name = 'customer-ack'
    t.start()
    return 'ack_scheduled'


class CustomerDesk:
    def __init__(self, messenger, clock=time.time, sleeper=time.sleep,
                 rng=random, state_path=None, scheduler=None):
        self.m = messenger
        self.clock = clock
        self.sleeper = sleeper
        self.rng = rng
        # scheduler(秒, 函数)：到点执行应答。默认后台定时器；测试里换成立即执行
        self.scheduler = scheduler or _timer_scheduler
        self._pending_ack = {}        # who -> {'new_friend': bool}：已排好、还没发的应答
        self._lock = threading.Lock()
        self._state_path = state_path or os.path.join(
            settings.work_dir(), 'customer_state.json')
        self._state = self._load()
        self._recent_bot_sends = {}   # who -> [(time, text)]
        # AI 应答：ack_writer(对话上下文行, 客户这次的消息) -> 一句话 / None。
        # 由 integration 注入；没有就只用固定应答语
        self.ack_writer = None
        self._dialog = {}             # who -> [(time, '客户'/'我', text)]，只在内存里，给 AI 当上下文
        self._seen = {}               # who -> 最近一次在收消息时（annotate_incoming）登记的时间

    # ------------------------------------------------------------ 状态
    def _load(self):
        try:
            with open(self._state_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except Exception:
            data = {}
        for k in ('greeted', 'last_ack', 'last_human', 'tickets', 'last_forward'):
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
        """把同事的答复转给客户。返回 (成功?, 给同事看的说明)。

        群里的客户（编号登记成「群名\\x1f客户名」）：发回那个群，不 @ 客户（2026-12-05 用户要求：客户群里一律不 @）。
        """
        who = self.customer_of(ticket)
        if not who:
            return False, f'找不到客户 #{ticket}，请核对编号。'
        text = (text or '').strip()
        if not text:
            # 只写了「#3」：后面的图片/文件跟着这个编号转（见 relay_media），这里什么都不发
            return True, ''
        if GROUP_SEP in who:
            group, cust = who.split(GROUP_SEP, 1)
            ok = self.m.send_text(group, text)
            if ok is False:
                return False, f'转到群「{group}」给 {cust}（#{ticket}）失败，请人工处理。'
            return True, f'已转到群「{group}」给 {cust}（#{ticket}）'
        # 同事已接手：先标记，机器人不再自动应答
        with self._lock:
            self._state['last_human'][who] = self.clock()
            self._save()
        ok = self._send(who, text)
        if ok is False:
            return False, f'转给 {who}（#{ticket}）失败，请人工处理。'
        self._remember(who, '我', text)
        return True, f'已转给 {who}（#{ticket}）'

    def relay_media(self, ticket, path):
        """同事发的图片/文件/视频转给客户（跟着同事上一条「#编号」）。返回 (成功?, 说明)。"""
        who = self.customer_of(ticket)
        if not who:
            return False, f'找不到客户 #{ticket}，图片/文件没有转。'
        name = os.path.basename(path)
        if GROUP_SEP in who:
            group, cust = who.split(GROUP_SEP, 1)
            ok = self.m.send_file(group, path)
            if ok is False:
                return False, f'{name} 转到群「{group}」（#{ticket}）失败，请人工处理。'
            return True, f'{name} 已转到群「{group}」（#{ticket}）'
        with self._lock:
            self._state['last_human'][who] = self.clock()
            self._save()
        ok = self.m.send_file(who, path)
        if ok is False:
            return False, f'{name} 转给 {who}（#{ticket}）失败，请人工处理。'
        return True, f'{name} 已转给 {who}（#{ticket}）'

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
            self.sleeper(humanize.relay_delay())   # 只有 relay 用：同事的答复转给客户
        self.record_bot_send(who, text)
        return self.m.send_text(who, text)

    # ------------------------------------------------------------ 应答（"在的，请稍等"）
    def _ai_mode(self):
        return self.ack_writer is not None and \
            str(settings.get('CUSTOMER_ACK_MODE') or '').strip().lower() == 'ai'

    def _remember(self, who, role, text):
        text = (text or '').strip()
        if not text:
            return
        now = self.clock()
        lst = [x for x in self._dialog.get(who, []) if now - x[0] < 2 * 3600][-11:]
        lst.append((now, role, text))
        self._dialog[who] = lst

    def ack_delay(self, lag=0.0):
        """从客户发消息算起，在 [MIN, MAX] 秒之间随机一个时刻应答。

        lag：发现这条消息时已经过去了多少秒（最坏情况），从等待时间里扣掉，保证不超过 MAX。
        AI 模式还要给模型留出思考时间（最多 CUSTOMER_ACK_AI_TIMEOUT_SECONDS），
        所以到点时刻的上限再往前挪这么多。
        """
        lo = max(0.0, settings.get_float('CUSTOMER_ACK_DELAY_MIN_SECONDS'))
        hi = max(lo, settings.get_float('CUSTOMER_ACK_DELAY_MAX_SECONDS'))
        if self._ai_mode():
            hi = max(lo, hi - max(0.0, settings.get_float('CUSTOMER_ACK_AI_TIMEOUT_SECONDS')))
        d = self.rng.uniform(lo, hi) - max(0.0, lag)
        return max(1.0, min(d, hi - max(0.0, lag)))

    def schedule_ack(self, who, is_new_friend=False, lag=0.0, text=None, texts=None):
        """客户来消息时排一次应答。已经排着的不重复排（客户分几段发也只应答一次）。

        text：收消息时（annotate_incoming）登记的这一条；texts：没经过登记的一批（新会话补处理）。
        """
        with self._lock:
            if text is not None:
                self._seen[who] = self.clock()
                self._remember(who, '客户', text)
            new = [t for t in ([text] if text is not None else (texts or [])) if (t or '').strip()]
            if text is None:
                for t in new:
                    self._remember(who, '客户', t)
            p = self._pending_ack.get(who)
            if p is not None:
                p['new_friend'] = p['new_friend'] or is_new_friend
                p['texts'].extend(new)
                return 'ack_scheduled'
            self._pending_ack[who] = {'new_friend': is_new_friend, 'texts': new}
        return self.scheduler(self.ack_delay(lag), lambda: self._fire_ack(who))

    def _ai_ack_text(self, who, texts):
        """让 AI 写一句应答。返回文字；'' 表示 AI 认为不用回；None 表示 AI 不可用/出错。"""
        if not self._ai_mode() or not texts:
            return None
        n = len(texts)
        context = [f'{role}：{t}' for _ts, role, t in self._dialog.get(who, [])][:-n or None]
        try:
            reply = self.ack_writer(context, list(texts))
        except Exception as e:
            log.warning('AI 应答失败，改用固定应答语：%s', e)
            return None
        reply = (reply or '').strip()
        if '</think>' in reply:
            reply = reply.split('</think>', 1)[1].strip()
        reply = reply.strip().splitlines()[0].strip().strip('"“”\'「」') if reply.strip() else ''
        if not reply:
            return None
        if reply.replace('。', '').replace('.', '') in ('不回复', '[不回复]', '（不回复）'):
            return ''
        if len(reply) > 60:      # 跑题、长篇大论：不发，用固定应答语
            log.warning('AI 应答太长，改用固定应答语：%s', reply[:80])
            return None
        return reply

    def _fire_ack(self, who):
        """到点了：按当时的情况决定打招呼 / 应答 / 不说话。"""
        with self._lock:
            p = self._pending_ack.pop(who, None) or {'new_friend': False, 'texts': []}
        try:
            now = self.clock()
            if self.human_active(who):
                # 真人（你本人或答复的同事）刚接手：不再回"请稍等"
                return 'skip_ack:human_active'
            if p['new_friend'] and not self._state['greeted'].get(who):
                greeting = settings.get('CUSTOMER_GREETING')
                if greeting and self._send(who, greeting, delay=False) is not False:
                    self._remember(who, '我', greeting)
                    with self._lock:
                        self._state['greeted'][who] = now
                        self._state['last_ack'][who] = now
                        self._save()
                    return 'greet'
                return None
            last = self._state['last_ack'].get(who, 0)
            text = None
            receipt = receipt_text(p.get('texts') or [])
            if receipt:
                # 快递单图片 / PDF：只回「收到，谢谢」
                if self._send(who, receipt, delay=False) is not False:
                    self._remember(who, '我', receipt)
                    with self._lock:
                        self._state['last_ack'][who] = now
                        self._save()
                    return 'receipt'
                return None
            if self._ai_mode():
                # AI 模式：客户每发一批消息都回一句（按内容回），只是别刷屏
                if now - last < settings.get_float('CUSTOMER_AI_ACK_MIN_GAP_SECONDS'):
                    return None
                text = self._ai_ack_text(who, p.get('texts') or [])
                if text == '':
                    log.info('AI 判断 %s 这句不用回', who)
                    return 'skip_ack:ai'
            elif now - last < settings.get_float('CUSTOMER_ACK_COOLDOWN_MINUTES') * 60:
                return None
            kind = 'ai_ack' if text else 'ack'
            if not text:
                acks = fallback_messages()
                text = self.rng.choice(acks) if acks else ''
            if text and self._send(who, text, delay=False) is not False:
                self._remember(who, '我', text)
                with self._lock:
                    self._state['last_ack'][who] = now
                    self._save()
                return kind
            return None
        except Exception:
            log.exception('给 %s 发应答失败', who)
            return None

    def handle(self, who, messages, is_new_friend=False, history='', lag=0.0):
        """处理一个客户合并后的一批消息。返回做了哪些动作（便于测试与日志）。

        应答不在这里同步发：客户第一条消息到达时（integration.annotate_incoming）就已排好，
        保证在 CUSTOMER_ACK_DELAY_MIN~MAX 秒内回；这里只补排一次（新会话、漏排时）。
        """
        actions = []
        texts = [strip_timestamp(x) for x in messages if strip_timestamp(x)]

        # 收消息时已经排过应答的不再排（否则同一批消息会应答两次）；
        # 新会话的第一批消息没经过收消息钩子，这里补排
        if is_new_friend or self.clock() - self._seen.get(who, 0) > 120:
            act = self.schedule_ack(who, is_new_friend=is_new_friend, lag=lag, texts=texts)
            if act:
                actions.append(act)

        target = settings.get('CUSTOMER_FORWARD_TARGET') or settings.get('OWNER_NOTIFY_TARGET')
        if target and target != who:
            self._forward(who, target, texts, is_new_friend, history)
            actions.append('notify')
        return actions

    # ------------------------------------------------------------ 转给值班同事
    def _is_bot_text(self, text):
        canned = set(settings.get_list('CUSTOMER_ACK_MESSAGES'))
        canned.add(str(settings.get('CUSTOMER_AI_FALLBACK_MESSAGE') or '').strip())
        canned.add(str(settings.get('CUSTOMER_GREETING') or '').strip())
        return text.strip() in canned

    def _forward(self, who, target, texts, is_new_friend, history):
        """把客户消息转给值班同事。

        * 这一轮第一次转（之前没转过，或上次转发已超过 N 天）：附上 N 天内的聊天记录（双方都有）；
          之后只转客户新发的消息。N = CUSTOMER_FORWARD_HISTORY_DAYS。
        * 图片/视频/文件/表情：文字里标「[图片 ①]」，紧接着把原件按顺序发给同事；
          链接写出标题和网址。取不到原件的（微信没下载、表情加密）只留文字说明。
        * 读不到结构化记录时（老版本底层库），退回原来的纯文字转发。
        """
        tid, first = self.ticket_for(who)
        kind = '新好友' if is_new_friend else '客户'
        now = self.clock()
        days = max(0.0, settings.get_float('CUSTOMER_FORWARD_HISTORY_DAYS'))
        window_start = now - days * 86400
        last = float(self._state['last_forward'].get(who, 0) or 0)
        fresh_round = last < window_start
        since = window_start if fresh_round else last

        getter = getattr(self.m, 'recent_items', None)
        items = getter(who, since_ts=since) if getter else None
        media = []
        if items:
            if fresh_round:
                items = [i for i in items if not (i['self'] and self._is_bot_text(i.get('text', '')))]
            else:
                items = [i for i in items if not i['self']]
        if items:
            lines, media = self._format_items(who, items)
            body = '\n'.join(lines)
            with self._lock:
                self._state['last_forward'][who] = max(i['time'] for i in items) or now
                self._save()
        else:
            body = '\n'.join(texts) if texts else (history or '（无文字内容）')
            with self._lock:
                self._state['last_forward'][who] = now
                self._save()

        note = f"【#{tid} {kind}：{who}】\n{body}"
        # 不写「引用这条消息回复，我会转给…」（用户 2026-12-03 要求），引用回复功能照旧
        ok = self.m.send_text(target, note)
        if ok is False:
            log.warning('[助理] 客户 %s 的消息转给值班同事 %s 失败', who, target)
        else:
            log.info('[助理] 客户 %s 的消息已转给值班同事 %s（#%s）', who, target, tid)
        for path in media:
            self.m.send_file(target, path)

    def forward_group(self, group, customer, texts, first_ts, reply=None, media=None):
        """群里客户说话、机器人代答之后，把客户的话转给值班同事（2026-12-03 用户要求）。

        同事引用这条或回「#编号 内容」，机器人把内容发回群里并 @ 这位客户。
        """
        target = settings.get('CUSTOMER_FORWARD_TARGET') or settings.get('OWNER_NOTIFY_TARGET')
        if not target:
            log.warning('[助理] 没设置值班同事，群「%s」客户 %s 的消息没有转发', group, customer)
            return False
        if target == group:
            return False
        tid, first = self.ticket_for(f'{group}{GROUP_SEP}{customer}')
        header = f'【#{tid} 群客户：{customer}｜群：{group}】'
        # 客户群记忆（v2026.12.5.0 用户要求）：这一轮第一次转，在最前面附上档案里「进行中的事」
        days = max(0.0, settings.get_float('CUSTOMER_FORWARD_HISTORY_DAYS'))
        fresh = float(self._state['last_forward'].get(group + GROUP_SEP, 0) or 0) < self.clock() - days * 86400
        notes = self._memory_notes(group) if fresh else []
        if notes:
            header = '\n'.join([header, '进行中的事：'] + notes + ['——'])
        # 和私聊一样（2026-12-03 用户要求）：这个群这一轮第一次转，附上 N 天内全群所有人的聊天记录；
        # 之后只转上次转发以来的新消息（机器人/账号自己发的不再重复）
        lines, files = self._group_items(group)
        if lines:
            ok = self.m.send_text(target, '\n'.join([header] + lines))
            if ok is False:
                log.warning('[助理] 群「%s」客户 %s 的消息转给 %s 失败', group, customer, target)
            else:
                log.info('[助理] 群「%s」客户 %s 的消息已转给值班同事 %s（#%s，%d 行）',
                         group, customer, target, tid, len(lines))
                for path in files:
                    self.m.send_file(target, path)
            return ok
        # 读不到群记录（老版本底层库/读库出错）：只转客户这一批话
        if first_ts and settings.get('CUSTOMER_FORWARD_DUAL_TIME'):
            stamp = dual_stamp(first_ts)
        else:
            stamp = time.strftime('%m-%d %H:%M', time.localtime(first_ts or self.clock()))
        lines = [header]
        # 图片/文件原件：文字里标「[图片 ①，见下方]」，转完文字再按顺序发原件
        media = list(media or [])
        files = []
        circled = '①②③④⑤⑥⑦⑧⑨⑩'
        max_media = int(settings.get_float('CUSTOMER_FORWARD_MAX_MEDIA'))
        for i, t in enumerate(texts):
            if not t:
                continue
            path = media[i] if i < len(media) else None
            if path and len(files) < max_media:
                files.append(path)
                n = len(files)
                mark = circled[n - 1] if n <= len(circled) else str(n)
                label = '文件' if t.startswith(('[文件', '[PDF')) else '图片'
                t = f'{t} [{label} {mark}，见下方]'
            lines.append(f'[{stamp}] {customer}：{t}')
        # 不写「机器人已先回」和「引用这条消息回复…」（用户 2026-12-03 要求：怕被认出是外挂）；
        # 引用这条回复、或回「#编号 内容」仍然会发回群里并 @ 客户
        ok = self.m.send_text(target, '\n'.join(lines))
        if ok is False:
            log.warning('[助理] 群「%s」客户 %s 的消息转给 %s 失败', group, customer, target)
        else:
            log.info('[助理] 群「%s」客户 %s 的消息已转给值班同事 %s（#%s）', group, customer, target, tid)
            for path in files:
                self.m.send_file(target, path)
        with self._lock:
            self._state['last_forward'][group + GROUP_SEP] = self.clock()
            self._save()
        return ok

    def _memory_notes(self, group):
        mem = getattr(self, 'memory', None)
        if mem is None or not settings.get('GROUP_MEMORY_ENABLE'):
            return []
        try:
            return list(mem.open_items(group))[:15]
        except Exception as e:
            log.debug('读客户群档案失败：%s', e)
            return []

    def _group_items(self, group):
        """群转发要带的记录：(行列表, 原件路径列表)。读不到返回 ([], [])。

        * 这个群 N 天内没转过（N = CUSTOMER_FORWARD_HISTORY_DAYS）：N 天内全群所有人的话，
          账号自己发的也带（机器人回过什么、员工用这个号回过什么，同事都要知道），固定应答语除外；
        * 转过：只带上次转发之后别人新说的话。
        * 太长时只留最近 GROUP_FORWARD_HISTORY_MAX_LINES 条。
        """
        getter = getattr(self.m, 'recent_items', None)
        if not getter:
            return [], []
        key = group + GROUP_SEP
        now = self.clock()
        days = max(0.0, settings.get_float('CUSTOMER_FORWARD_HISTORY_DAYS'))
        window_start = now - days * 86400
        last = float(self._state['last_forward'].get(key, 0) or 0)
        fresh_round = last < window_start
        items = getter(group, since_ts=window_start if fresh_round else last)
        if not items:
            return [], []
        if fresh_round:
            items = [i for i in items if not (i['self'] and self._is_bot_text(i.get('text', '')))]
        else:
            items = [i for i in items if not i['self']]
        if not items:
            return [], []
        cap = int(settings.get_float('GROUP_FORWARD_HISTORY_MAX_LINES'))
        dropped = 0
        if cap > 0 and len(items) > cap:
            dropped = len(items) - cap
            items = items[-cap:]
        lines, media = self._format_items(group, items, group_chat=True)
        if dropped:
            lines.insert(0, f'（更早的 {dropped} 条省略）')
        with self._lock:
            self._state['last_forward'][key] = max(i['time'] for i in items) or now
            self._save()
        return lines, media

    def _format_items(self, who, items, group_chat=False):
        max_media = int(settings.get_float('CUSTOMER_FORWARD_MAX_MEDIA'))
        circled = '①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳'
        names = {'image': '图片', 'video': '视频', 'file': '文件', 'emotion': '表情'}
        lines, media = [], []
        fetch = getattr(self.m, 'media_file', None)
        allowed = None
        if group_chat:
            # 群里记录长、图多：原件名额留给最近的几张（客户刚发的那张一定要到），表情不转原件
            idx = [k for k, it in enumerate(items) if it.get('kind') in ('image', 'video', 'file')]
            allowed = set(idx[-max_media:]) if max_media > 0 else set()
        for k, it in enumerate(items):
            kind = it.get('kind')
            text = it.get('text') or ''
            if group_chat and kind == 'emotion':
                cap = _emoji_caption_of(it)
                content = f'[表情：{cap}]' if cap else '[表情]'
            elif kind in names:
                label = names[kind]
                if kind == 'file' and it.get('file_name'):
                    label += ' ' + it['file_name']
                path = None
                if allowed is not None:
                    if fetch and k in allowed:
                        path = fetch(who, it)
                elif fetch and len(media) < max_media:
                    path = fetch(who, it)
                if path:
                    media.append(path)
                    n = len(media)
                    content = f"[{label} {circled[n - 1] if n <= len(circled) else n}，见下方]"
                elif (k not in allowed) if allowed is not None else len(media) >= max_media:
                    content = f"[{label}，太多了没转，请到电脑微信里看]"
                elif kind == 'emotion':
                    content = '[表情]'
                else:
                    content = f"[{label}，微信里还没下载，请到电脑微信里看]"
            elif kind == 'link':
                title = re.sub(r'^\[(卡片|链接)\]\s*', '', text)
                content = f"[链接] {title} {it.get('url', '')}".strip()
            elif kind == 'voice':
                # 微信设置了语音自动转文字时，底层会把转出来的文字放在 text 里。
                # 刚收到的语音可能还没转好：等一会（转好就走，最多 VOICE_TRANSCRIPT_WAIT_SECONDS 秒）
                if not text and it.get('_msg') is not None and \
                        self.clock() - (it.get('time') or 0) < settings.get_float('VOICE_TRANSCRIPT_WAIT_SECONDS'):
                    from .voice import wait_transcript
                    text = wait_transcript(it['_msg'])
                content = f'[语音] {text}' if text else '[语音，没有转文字，请到电脑微信里听]'
            else:
                content = text
            if not content:
                continue
            ts = it.get('time') or 0
            if not ts:
                stamp = ''
            elif settings.get('CUSTOMER_FORWARD_DUAL_TIME'):
                stamp = dual_stamp(ts)       # 我在上海、领导在悉尼：两个时间都标
            else:
                stamp = time.strftime('%m-%d %H:%M', time.localtime(ts))
            if it.get('self'):
                speaker = '我'
            elif group_chat:
                speaker = it.get('sender') or '群成员'
            else:
                speaker = who
            lines.append(f"[{stamp}] {speaker}：{content}")
        return lines, media


def _emoji_caption_of(item):
    """群记录里的表情：取表情自带的文字（没有返回 ''）。"""
    m = item.get('_msg')
    if m is None:
        return ''
    try:
        from .media_reader import _emoji_xml, emoji_caption
        return emoji_caption(_emoji_xml(m)) or ''
    except Exception:
        return ''