# -*- coding: utf-8 -*-
"""企业微信外部客户群 ↔ 助理大脑。

  * 客户（名字后缀「@微信」，或不在员工/领导名单里）说话：GroupDesk 等 30 秒，
    期间没有员工说话 → 机器人 @客户 回一句，再把这段对话整理好转给值班同事
    （WECOM_FORWARD_CHANNEL：'wechat' 走个人微信，'wecom' 走企业微信）。
  * 员工（WECOM_STAFF_LIST、群消息员工名单、值班同事、名字带「@公司名」）说话：取消等待中的应答。
  * 领导（LEADER_LIST，名字去掉 @ 后缀后比对）说话：算员工，同时合并几秒后交给领导任务助理，
    助理的回复和文件直接发回这个群。
"""
import logging
import threading
import time

from . import settings
from .group import GroupDesk, staff_names
from .humanize import remove_banned_emojis
from .timezones import dual_stamp

log = logging.getLogger('assistant.wecom')

CUSTOMER, STAFF, LEADER = 'customer', 'staff', 'leader'


def _base(name):
    """「张三@微信」→「张三」。"""
    return (name or '').split('@')[0].strip()


def group_matches(name):
    from drivers.wecom_vision import name_matches_prefix
    return name_matches_prefix(name, settings.get_list('WECOM_GROUP_PREFIXES'))


def classify_sender(name):
    """企业微信群里的发言人 → CUSTOMER / STAFF / LEADER。"""
    name = (name or '').strip()
    base = _base(name)
    leaders = set(settings.get_list('LEADER_LIST'))
    if name in leaders or base in leaders:
        return LEADER
    staff = set(settings.get_list('WECOM_STAFF_LIST')) | staff_names()
    if name in staff or base in staff:
        return STAFF
    if '@' in name:
        suffix = name.split('@', 1)[1].strip()
        if suffix and suffix != '微信':
            return STAFF               # 「@公司名」= 企业内部成员
    return CUSTOMER


class WecomMessenger:
    """企业微信版的 messenger（GroupDesk、领导任务助理都用这个接口发消息）。"""

    def __init__(self, driver):
        self.d = driver
        self.on_sent = []

    def send_text(self, who, text, at=None):
        text = remove_banned_emojis(text)
        if not text:
            return False
        for cb in self.on_sent:
            try:
                cb(who, text)
            except Exception:
                pass
        return self.d.send_text(who, text, at=at)

    def send_file(self, who, path):
        return self.d.send_file(who, path)

    def recent_items(self, who, since_ts=0):
        return None

    def media_file(self, who, item):
        return None

    def history(self, who, limit=50):
        return self.d.get_history(who, limit)


class WecomBridge:
    def __init__(self, driver, personal_messenger=None, ack_writer=None, agent_factory=None,
                 scheduler=None, clock=time.time):
        self.driver = driver
        self.m = WecomMessenger(driver)
        self.personal = personal_messenger
        self.agent_factory = agent_factory          # agent_factory(messenger) -> LeaderAgent
        self._agent = None
        self.clock = clock
        self.group = GroupDesk(self.m, clock=clock, scheduler=scheduler,
                               is_staff=lambda n: classify_sender(n) != CUSTOMER,
                               on_replied=self.forward, quiet=False)
        self.group.ack_writer = ack_writer
        self._leader_buf = {}                       # 群 -> {'msgs': [...], 'timer': Timer}
        self._lock = threading.Lock()

    # ------------------------------------------------------------ 入口
    def on_message(self, u):
        """driver 每读到一条新消息调用一次（u 是 UnifiedMessage）。"""
        group = u.chat_name
        if not group_matches(group):
            return None
        text = (u.content or '').strip() or '[消息]'
        if u.is_self:
            if self.group.on_self_message(group, text):
                log.info('[企微] 群「%s」里我这边有人回复了，等待中的客户消息不再自动回复', group)
            return 'self'
        kind = classify_sender(u.sender)
        log.info('[企微] 群「%s」%s %s：%s', group,
                 {CUSTOMER: '客户', STAFF: '员工', LEADER: '领导'}[kind], u.sender, text[:60])
        self.group.on_message(group, u.sender, text)
        if kind == LEADER:
            self._buffer_leader(group, u.sender, text)
        return kind

    # ------------------------------------------------------------ 转给值班同事
    def forward(self, group, customer, texts, first_ts, reply):
        channel = str(settings.get('WECOM_FORWARD_CHANNEL') or '').strip().lower()
        if not channel:
            return False
        if settings.get('CUSTOMER_FORWARD_DUAL_TIME'):
            stamp = dual_stamp(first_ts)
        else:
            stamp = time.strftime('%m-%d %H:%M', time.localtime(first_ts))
        lines = [f'【企微客户群：{group}｜客户：{customer}】', f'[{stamp}]']
        lines += [f'{customer}：{t}' for t in texts]
        lines.append(f'机器人已回：{reply}')
        lines.append('（请到企业微信群里直接回复客户）')
        note = '\n'.join(lines)
        if channel == 'wecom':
            target = settings.get('WECOM_FORWARD_TARGET') or settings.get('CUSTOMER_FORWARD_TARGET')
            sender = self.m
        else:
            target = settings.get('CUSTOMER_FORWARD_TARGET')
            sender = self.personal
        if not target or sender is None:
            log.warning('[企微] 没配置转发对象，群「%s」的客户消息没有转给值班同事', group)
            return False
        ok = sender.send_text(target, note)
        log.info('[企微] 群「%s」客户 %s 的消息已转给 %s（%s）', group, customer, target,
                 '企业微信' if channel == 'wecom' else '个人微信')
        return ok

    # ------------------------------------------------------------ 领导任务
    def _buffer_leader(self, group, leader, text):
        wait = max(1.0, settings.get_float('LEADER_MERGE_WAIT_SECONDS'))
        with self._lock:
            buf = self._leader_buf.setdefault(group, {'msgs': [], 'timer': None})
            buf['msgs'].append(text)
            if buf['timer']:
                buf['timer'].cancel()
            t = threading.Timer(wait, self._run_leader, args=(group,))
            t.daemon = True
            buf['timer'] = t
        t.start()

    def _run_leader(self, group):
        with self._lock:
            buf = self._leader_buf.pop(group, None)
        if not buf or not buf['msgs']:
            return
        try:
            if self._agent is None:
                if self.agent_factory is None:
                    return
                self._agent = self.agent_factory(self.m)
            # 助理把群当成「领导」：它的回复、生成的文件都发回这个群
            self._agent.handle(group, buf['msgs'])
        except Exception as e:
            log.error('[企微] 群「%s」领导任务失败：%s', group, e, exc_info=True)
            self.m.send_text(group, '收到，这个我这边处理出了点问题，稍后人工跟进一下。')
