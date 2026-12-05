# -*- coding: utf-8 -*-
"""群消息回复：在指定前缀的客户群里，客户说话后如果员工一直没回，机器人回一句。

规则（2026-12-02 用户定的）：
  1. 只管群名以「已勾选的前缀」开头的群（配置页「群消息回复」里勾选）。
  2. 员工名单（GROUP_STAFF_LIST，加上值班同事、领导）里的人发的消息不是客户消息，不回。
     账号自己（真人）在群里说话也算员工。
  3. 客户发消息后等 GROUP_REPLY_WAIT_SECONDS 秒（默认 30）：
     这期间有员工在群里说过话 → 机器人不回；没有 → 交给 AI 判断要不要出声。
  4. 员工刚在群里聊过（GROUP_STAFF_ACTIVE_MINUTES 分钟内），说明有人在跟，机器人也不插嘴。
  5. 回什么（2026-12-05 用户要求改）：提示词 prompts/客户群应答.md——多数时候不出声，客户急了才回一句；
     学同事平时在群里的口气（客户群记忆里同事真人说的话当例子）；不 @ 客户。
     不出声也照样转给值班同事（「好的」「谢谢」这类除外）。AI 不可用时，客户急了才发固定的一句。
"""
import logging
import random
import re
import threading
import time

from . import settings

log = logging.getLogger('assistant.group')

_ECHO_WINDOW = 180
PROFILE_HINT = ('【这个群的客户档案：我们内部记的，只用来称呼客户、接上前面的事。档案里的价格、库存、时间、'
                '地址、电话一律不要说出来，也不要让客户知道我们记了档案】\n')
STYLE_HINT = '【同事平时在群里这样跟客户说话（学这个口气和长短，别照抄原句）】\n'
_AT_HEAD = re.compile(r'^(?:@[^\s @]{1,40}[  ]+)+')
_REC_LINE = re.compile(r'^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2})\] ([^：]{1,60})：(.*)$')
_URGENT = re.compile(r'急|快点|赶紧|尽快|马上|怎么还没|还没[^，。]{0,8}[吗么啊呀]|人呢|有人吗|在吗.*在吗|'
                     r'[?？]{2,}|!{2,}|！{2,}|多久|等了|催|投诉|退款')
_TRIVIAL = re.compile(r'^(?:(?:好的?|好滴|好嘞|好吧|嗯+|哦+|噢|ok+|okay|行|可以|谢谢(?:你|啦|了|亲)?|多谢|'
                      r'感谢|收到|知道了|明白了?|👌+|👍+|🙏+|\[表情[^\]]*\]|\[[^\]]{1,4}\])[，,。.!！~～\s]*){1,4}$',
                      re.I)


def _rec_ts(stamp):
    try:
        return time.mktime(time.strptime(stamp, '%Y-%m-%d %H:%M'))
    except ValueError:
        return 0.0


def _timer(delay, fn):
    t = threading.Timer(delay, fn)
    t.daemon = True
    t.name = 'group-reply'
    t.start()
    return 'reply_scheduled'


def enabled_prefixes():
    """已勾选的群名前缀（配置页勾选的存在 GROUP_REPLY_PREFIXES；GROUP_PREFIX_OPTIONS 是全部候选）。"""
    return [p for p in settings.get_list('GROUP_REPLY_PREFIXES') if p]


def group_matches(name):
    name = (name or '').strip()
    return bool(name) and any(name.startswith(p) for p in enabled_prefixes())


def ack_mode_is_ai():
    return str(settings.get('CUSTOMER_ACK_MODE') or '').strip().lower() == 'ai'


def fallback_messages():
    """AI 没给出可用的话时发什么：AI 模式用 CUSTOMER_AI_FALLBACK_MESSAGE（默认「你好，在的」），
    没填或是固定模式就用 CUSTOMER_ACK_MESSAGES。"""
    if ack_mode_is_ai():
        msg = str(settings.get('CUSTOMER_AI_FALLBACK_MESSAGE') or '').strip()
        if msg:
            return [msg]
    return settings.get_list('CUSTOMER_ACK_MESSAGES')


def receipt_text(texts):
    """客户这批全是快递单图片 / PDF 文件：只回「收到，谢谢」（CUSTOMER_RECEIPT_REPLY）。否则返回 ''。"""
    from .media_reader import is_receipt, receipt_reply
    texts = [t for t in (texts or []) if (t or '').strip()]
    if texts and all(is_receipt(t) for t in texts):
        return receipt_reply()
    return ''


def staff_names():
    names = set(settings.get_list('GROUP_STAFF_LIST'))
    names.update(settings.get_list('DUTY_COLLEAGUE_OPTIONS'))
    names.update(settings.get_list('LEADER_LIST'))
    target = settings.get('CUSTOMER_FORWARD_TARGET')
    if target:
        names.add(target)
    return {n.strip() for n in names if n and n.strip()}


def is_wecom_account(sender_id):
    """个人微信数据库里，企业微信账号的 ID 以 @openim 结尾。"""
    return str(sender_id or '').strip().lower().endswith('@openim')


def is_wecom_staff(sender_id):
    """勾选了「群里的企业微信成员都算员工」，且这个人是企业微信账号。"""
    return bool(settings.get('GROUP_WECOM_AS_STAFF')) and is_wecom_account(sender_id)


class GroupDesk:
    def __init__(self, messenger, clock=time.time, scheduler=None, rng=random,
                 is_staff=None, on_replied=None, quiet=True):
        """quiet=True（个人微信客户群，2026-12-05 起）：多数时候不出声、不 @ 客户；
        quiet=False（已封存的企业微信桥接）：照旧每批都回、@ 客户。"""
        self.quiet = quiet
        """is_staff(名字) -> bool：谁算员工（默认看名单；企业微信还看「@公司名」后缀）。
        on_replied(群, 客户, 客户说的话列表, 第一条的时间, 机器人回的话)：机器人回完之后调用（转给值班同事）。
        """
        self.m = messenger
        self.is_staff = is_staff or (lambda name: name in staff_names())
        self.on_replied = on_replied
        self.clock = clock
        self.scheduler = scheduler or _timer
        self.rng = rng
        self.ack_writer = None          # 和私聊共用：ack_writer(上下文行, 新消息) -> 一句话
        self.memory = None              # 客户群记忆（group_memory.GroupMemory）：档案 + 更早的聊天
        self._lock = threading.Lock()
        self._pending = {}              # (群, 客户) -> {'first': 时间, 'texts': [...]}
        self._last_staff = {}           # 群 -> 员工最后一次说话的时间
        self._last_reply = {}           # (群, 客户) -> 机器人最后一次回他的时间
        self._dialog = {}               # 群 -> [(时间, 名字, 文字)]，给 AI 当上下文
        self._bot_sends = {}            # 群 -> [(时间, 文字)]，用来认出机器人自己发的消息回流

    # ------------------------------------------------------------ 记录
    def _remember(self, group, name, text):
        text = (text or '').strip()
        if not text:
            return
        now = self.clock()
        lst = [x for x in self._dialog.get(group, []) if now - x[0] < 2 * 3600][-15:]
        lst.append((now, name, text))
        self._dialog[group] = lst

    def _staff_spoke(self, group, name, text):
        with self._lock:
            self._last_staff[group] = self.clock()
        self._remember(group, f'员工{name}' if name else '员工', text)

    def on_self_message(self, group, text):
        """账号自己在群里发的消息：机器人发的回流不算，真人发的算员工回复。返回是否算员工。"""
        text = (text or '').strip()
        now = self.clock()
        for t, s in self._bot_sends.get(group, []):
            if now - t < _ECHO_WINDOW and s and (s == text or s in text or text in s):
                return False
        self._staff_spoke(group, '', text)
        return True

    # ------------------------------------------------------------ 收消息
    def is_staff_message(self, sender, sender_id=''):
        return self.is_staff((sender or '').strip()) or is_wecom_staff(sender_id)

    def on_message(self, group, sender, text, sender_id='', lag=0.0, media=None):
        """群里别人发的一条消息。返回 'staff' / 'scheduled' / 'merged'。

        sender_id：发送人的微信内部 ID。勾选了「企业微信成员都算员工」时，
        ID 以 @openim 结尾（企业微信账号）的人自动算员工。
        lag：这条消息实际到达后已经过了几秒（图片/表情要先识图），从等待时间里扣掉。
        """
        sender = (sender or '').strip()
        if self.is_staff_message(sender, sender_id):
            self._staff_spoke(group, sender, text)
            log.info('[助理] 群「%s」里员工 %s 说话了，这个群里等待中的客户消息不再自动回复', group, sender)
            return 'staff'
        lag = max(0.0, float(lag or 0))
        now = self.clock() - lag
        self._remember(group, sender or '客户', text)
        key = (group, sender)
        with self._lock:
            p = self._pending.get(key)
            if p is not None:
                p['texts'].append(text)
                p['media'].append(media)
                return 'merged'
            # media 和 texts 一一对应：这条消息的原件路径（图片/文件），没有就是 None
            self._pending[key] = {'first': now, 'texts': [text], 'media': [media]}
        # 设定秒数上下随机 5 秒（30 → 25～35 秒），显得不那么机械
        wait = max(1.0, settings.get_float('GROUP_REPLY_WAIT_SECONDS') + self.rng.uniform(-5, 5) - lag)
        log.info('[助理] 群「%s」客户 %s 发来消息，%.0f 秒内没有员工回复就由机器人回', group, sender, wait)
        self.scheduler(wait, lambda: self._fire(group, sender))
        return 'scheduled'

    # ------------------------------------------------------------ 到点
    def _fire(self, group, sender):
        key = (group, sender)
        with self._lock:
            p = self._pending.pop(key, None)
            last_staff = self._last_staff.get(group, 0)
        if not p:
            return None
        try:
            now = self.clock()
            if last_staff >= p['first']:
                log.info('[助理] 群「%s」员工已经回复，机器人不回 %s', group, sender)
                return 'skip:staff_replied'
            active = settings.get_float('GROUP_STAFF_ACTIVE_MINUTES') * 60
            if last_staff and p['first'] - last_staff < active:
                log.info('[助理] 群「%s」员工刚聊过，机器人不插嘴（%s）', group, sender)
                return 'skip:staff_active'
            if now - self._last_reply.get(key, 0) < settings.get_float('CUSTOMER_AI_ACK_MIN_GAP_SECONDS'):
                return 'skip:too_soon'
            receipt = receipt_text(p['texts'])
            waited, count, urgent = self._waiting(group, sender, p)
            quiet_min = max(0.0, settings.get_float('GROUP_QUIET_MINUTES'))
            if self.quiet and not receipt and not urgent and waited < quiet_min:
                # 客户不急、也还没等多久：机器人不出声（本机 Qwen3-8B 实测让模型自己判断时常常乱回），
                # 只转给值班同事；到 GROUP_QUIET_MINUTES 分钟还没人理再看一次
                log.info('[助理] 群「%s」%s 的消息先不出声，转给值班同事', group, sender)
                if not trivial(p['texts']):
                    self._forward(group, sender, p, None)
                    self.scheduler(max(1.0, (quiet_min - waited) * 60), lambda: self._recheck(group, sender, p))
                return 'skip:quiet'
            text = receipt or self._ai_text(group, p['texts'], first=p['first'], sender=sender,
                                            waiting=(waited, count, urgent))
            if text == '':
                # AI 判断不用出声（2026-12-05 用户要求：客户群里机器人多数时候不出声，客户急了才回）。
                # 不出声也照样转给值班同事，除非只是「好的」「谢谢」这类
                log.info('[助理] 群「%s」%s 的消息机器人不出声', group, sender)
                if self.quiet and not trivial(p['texts']):
                    self._forward(group, sender, p, None)
                return 'skip:ai'
            kind = 'receipt' if receipt else ('ai_reply' if text else 'reply')
            if not text:
                # AI 用不了：客户看起来急了才发固定的一句，不然只转给同事
                acks = fallback_messages() if (urgent or not self.quiet) else []
                text = self.rng.choice(acks) if acks else ''
            if not text:
                if not self.quiet:
                    return None
                if not trivial(p['texts']):
                    self._forward(group, sender, p, None)
                return 'skip:quiet'
            self._bot_sends.setdefault(group, []).append((now, text))
            # 客户群里一律不 @ 客户（2026-12-05 用户要求），直接发
            ok = self.m.send_text(group, text, at=None if self.quiet else (sender or None))
            if ok is False:
                return None
            self._remember(group, '我', text)
            with self._lock:
                self._last_reply[key] = now
            self._forward(group, sender, p, text)
            return kind
        except Exception:
            log.exception('群「%s」自动回复 %s 失败', group, sender)
            return None

    def _recheck(self, group, sender, p):
        """客户说完 GROUP_QUIET_MINUTES 分钟了：还是没人理（员工没说话、机器人没回、他也没再发），回一句。
        已经转给过值班同事，这里不再转。"""
        key = (group, sender)
        with self._lock:
            if key in self._pending:
                return 'skip:new_batch'            # 他又说话了：那一批自己会处理
            last_staff = self._last_staff.get(group, 0)
            last_reply = self._last_reply.get(key, 0)
        if last_staff >= p['first'] or last_reply >= p['first']:
            return 'skip:answered'
        try:
            minutes, count, _urgent = self._waiting(group, sender, p)
            text = self._ai_text(group, p['texts'], first=p['first'], sender=sender,
                                 waiting=(minutes, count, True))
            if text == '':
                return 'skip:ai'
            if not text:
                acks = fallback_messages()
                text = self.rng.choice(acks) if acks else ''
            if not text:
                return None
            now = self.clock()
            self._bot_sends.setdefault(group, []).append((now, text))
            if self.m.send_text(group, text) is False:
                return None
            self._remember(group, '我', text)
            with self._lock:
                self._last_reply[key] = now
            return 'late_reply'
        except Exception:
            log.exception('群「%s」回 %s 失败', group, sender)
            return None

    def _forward(self, group, sender, p, text):
        if not self.on_replied:
            return
        try:
            media = list(p.get('media') or [])
            if any(media):
                self.on_replied(group, sender, list(p['texts']), p['first'], text, media=media)
            else:
                self.on_replied(group, sender, list(p['texts']), p['first'], text)
        except Exception:
            log.exception('群「%s」转发给值班同事失败', group)

    def _waiting(self, group, sender, p):
        """这位客户等了多久没人理：(分钟, 没人回的消息条数, 看起来急不急)。
        从记录（客户群记忆）或内存里的对话往回数，直到我们（员工/这个号）说过话为止。"""
        now = self.clock()
        first = p['first']
        count = len(p['texts'])
        rows = []                              # [(时间, 是不是我们, 是不是这位客户, 文字)]
        mem = self.memory
        if mem is not None and settings.get('GROUP_MEMORY_ENABLE'):
            try:
                for ln in mem.recent_lines(group, before=first, n=60):
                    m = _REC_LINE.match(ln)
                    if m:
                        who = m.group(2)
                        rows.append((_rec_ts(m.group(1)), who.startswith('我方') or who.endswith('（员工）'),
                                     who == sender, m.group(3)))
            except Exception:
                rows = []
        if not rows:
            rows = [(ts, name == '我' or name.startswith('员工'), name == sender, t)
                    for ts, name, t in self._dialog.get(group, []) if ts < first - 1]
        texts = list(p['texts'])
        for ts, ours, his, t in reversed(rows):
            if ours:
                break
            if his:
                first = min(first, ts or first)
                count += 1
                texts.append(t)
        minutes = max(0.0, (now - first) / 60.0)
        urgent = any(_URGENT.search(t or '') for t in texts) or count >= 4 or (minutes >= 15 and count >= 2)
        return minutes, count, urgent

    def _memory_context(self, group, first):
        """客户群记忆打开时：档案（加上不许说出来的提醒）+ 记录里客户这批话之前的聊天。没有返回 None。"""
        mem = self.memory
        if mem is None or not settings.get('GROUP_MEMORY_ENABLE'):
            return None
        try:
            prof = mem.profile(group)
            older = mem.recent_lines(group, before=first,
                                     n=int(settings.get_float('GROUP_MEMORY_CONTEXT_LINES')))
        except Exception as e:
            log.debug('读客户群记忆失败：%s', e)
            return None
        if not prof and not older:
            return None
        return ([PROFILE_HINT + prof + '\n'] if prof else []), list(older)

    def _ai_text(self, group, texts, first=None, sender='', waiting=None):
        """AI 写一句；'' = AI 说不用回；None = 不可用。"""
        if self.ack_writer is None or \
                str(settings.get('CUSTOMER_ACK_MODE') or '').strip().lower() != 'ai':
            return None
        n = len(texts)
        lines = [f'{name}：{t}' for _ts, name, t in self._dialog.get(group, [])]
        context = lines[:-n] if n else lines
        head = []
        mem = self._memory_context(group, first)
        if mem is not None:
            head, older = mem
            # 记录里有更早的聊天就用记录（比内存里 2 小时 15 句全）；还没有就照旧用内存里的
            context = older or context
            try:
                examples = self.memory.style_examples(group)
            except Exception:
                examples = []
            if examples:
                head = head + [STYLE_HINT + '\n'.join('- ' + e for e in examples) + '\n']
        if waiting:
            minutes, count, urgent = waiting
            head = head + ['【现在的情况】客户「%s」从 %d 分钟前开始说，到现在我们没人回他，一共 %d 条。%s' % (
                sender or '客户', int(minutes), count, '看起来有点急。' if urgent else '')]
        who = sender or '客户'
        try:
            reply = self.ack_writer(head + context, [f'{who}：{t}' for t in texts])
        except Exception as e:
            log.warning('群里 AI 应答失败，改用固定应答语：%s', e)
            return None
        reply = (reply or '').strip()
        if '</think>' in reply:
            reply = reply.split('</think>', 1)[1].strip()
        reply = reply.splitlines()[0].strip().strip('"“”\'「」') if reply else ''
        if not reply:
            return None
        if reply.replace('。', '').replace('.', '') in ('不回复', '[不回复]', '（不回复）') or \
                reply.startswith('不回复'):
            return ''
        if len(reply) > 60:
            return None
        return _AT_HEAD.sub('', reply).strip() or None      # 模型自己写了「@某某」也去掉


def trivial(texts):
    """客户只说了「好的」「谢谢」「嗯」、发了个表情：不用转给同事。"""
    texts = [str(t or '').strip() for t in texts or []]
    return bool(texts) and all(_TRIVIAL.match(t) for t in texts if t)
