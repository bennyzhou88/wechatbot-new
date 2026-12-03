# -*- coding: utf-8 -*-
"""身份路由：这个会话是领导、客户，还是交给原来的聊天逻辑。"""
from . import settings

LEADER = 'leader'
CUSTOMER = 'customer'
WORKER = 'worker'      # 工作同事：私聊里说的话交给 WorkBuddy 专家（WORK_COLLEAGUE_LIST）
OTHER = 'other'

# 微信内置会话 / 公众号 / 服务号，不当客户
_SYSTEM_PREFIXES = ('gh_', 'weixin', 'fmessage', 'medianote', 'floatbottle',
                    'qqmail', 'qmessage', 'tmessage', 'newsapp', 'notifymessage',
                    'brandsessionholder', 'brandservicesessionholder', '@placeholder')
_SYSTEM_NAMES = {'filehelper', '文件传输助手', '微信团队', '微信支付', '服务通知',
                 '订阅号', '服务号', '腾讯新闻', '朋友推荐消息'}


def is_system_session(username, nickname=''):
    u = (username or '').lower()
    if u.endswith('@chatroom') or u.endswith('@openim'):
        return True
    if any(u.startswith(p) for p in _SYSTEM_PREFIXES):
        return True
    return u in _SYSTEM_NAMES or (nickname or '') in _SYSTEM_NAMES


class RoleBook:
    """记住哪些会话是客户（自动发现的），领导名单直接读配置。"""

    def __init__(self):
        self._customers = set()

    def add_customer(self, who):
        self._customers.add(who)

    def is_known_customer(self, who):
        return who in self._customers

    def role_of(self, who, is_group=False):
        if not settings.get('ASSISTANT_ENABLE'):
            return OTHER
        if who in settings.get_list('LEADER_LIST'):
            return LEADER
        if is_group:
            return OTHER
        if who in settings.get_list('WORK_COLLEAGUE_LIST'):
            return WORKER
        if who in settings.get_list('CUSTOMER_IGNORE_LIST'):
            return OTHER
        if who in (settings.get('OWNER_NOTIFY_TARGET'), settings.get('CUSTOMER_FORWARD_TARGET')):
            return OTHER
        if who in settings.get_list('DUTY_COLLEAGUE_OPTIONS'):
            return OTHER
        if who in self._customers or who in settings.get_list('CUSTOMER_LIST'):
            return CUSTOMER
        return OTHER
