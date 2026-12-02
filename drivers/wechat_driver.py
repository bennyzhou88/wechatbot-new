# -*- coding: utf-8 -*-
"""个人微信驱动：包一层现有的 wxbot.WeChat，不改它的收发逻辑。

现在 bot.py 还是直接用 wxbot；这个类是给以后的统一消息总线用的。
wxbot.WeChat.SendMsg / SendFiles 本身已经拿了全局界面锁。
"""
import logging

from .base import WECHAT, ChatDriver, UnifiedMessage

log = logging.getLogger('drivers')


def to_unified(msg, who, is_group=False):
    """把 wxbot.WxMessage 转成 UnifiedMessage。"""
    is_self = getattr(msg, 'attr', '') == 'self'
    return UnifiedMessage(
        platform=WECHAT, chat_id=who, chat_name=who,
        sender=getattr(msg, 'sender', '') or '',
        content=getattr(msg, 'content', '') or '',
        msg_type=getattr(msg, 'type', '') or 'text',
        is_group=is_group, is_self=is_self, raw=msg)


class WeChatDriver(ChatDriver):
    platform = WECHAT

    def __init__(self, wx):
        self.wx = wx            # wxbot.WeChat 实例

    def start(self, on_message):
        # 个人微信的收消息仍由 bot.py 的 AddListenChat 负责
        self._on_message = on_message

    def send_text(self, chat_name, text, at=None):
        try:
            if at:
                self.wx.SendMsg(msg=text, who=chat_name, at=at)
            else:
                self.wx.SendMsg(msg=text, who=chat_name)
            return True
        except Exception as e:
            log.error('[个微] 发给 %s 失败：%s', chat_name, e)
            return False

    def send_file(self, chat_name, path):
        try:
            return self.wx.SendFiles(filepath=path, who=chat_name) is not False
        except Exception as e:
            log.error('[个微] 发文件给 %s 失败：%s', chat_name, e)
            return False

    def get_history(self, chat_name, limit=50):
        try:
            _u, text = self.wx.GetHistoryText(chat_name, limit=limit, max_chars=8000)
            return text or ''
        except Exception as e:
            log.warning('[个微] 读 %s 聊天记录失败：%s', chat_name, e)
            return ''
