# -*- coding: utf-8 -*-
"""bot.py 和助理框架之间的胶水。bot.py 只调用这里的函数。

ASSISTANT_ENABLE = False（或 setup 没调用）时，每个钩子都直接放行，
bot.py 的原有行为不变。
"""
import logging
import os
import shutil
import threading

from . import roles, settings
from .customer import CustomerDesk
from .discovery import SessionWatcher

log = logging.getLogger('assistant')

_S = None   # 运行时状态，setup 后才有


class BotMessenger:
    """把微信的发送/读取包装成统一接口（智能体、客服都用它）。"""

    def __init__(self, wx, sending_guard):
        self.wx = wx
        self.guard = sending_guard
        self.on_sent = []   # 回调 (who, text)，用于区分"机器人发的"和"真人发的"

    def send_text(self, who, text):
        text = (text or '').strip()
        if not text:
            return False
        for cb in self.on_sent:
            try:
                cb(who, text)
            except Exception:
                pass
        with self.guard():
            try:
                self.wx.SendMsg(msg=text, who=who)
                log.info('[助理] 已发给 %s：%s', who, text[:80])
                return True
            except Exception as e:
                log.error('[助理] 发给 %s 失败：%s', who, e)
                return False

    def send_file(self, who, path):
        with self.guard():
            try:
                ok = self.wx.SendFiles(filepath=path, who=who)
                log.info('[助理] 已发文件给 %s：%s', who, path)
                return ok is not False
            except Exception as e:
                log.error('[助理] 发文件给 %s 失败：%s', who, e)
                return False

    def history(self, who, limit=50):
        try:
            _u, text = self.wx.GetHistoryText(who, limit=limit, max_chars=8000)
            return text or ''
        except Exception as e:
            log.warning('[助理] 读 %s 聊天记录失败：%s', who, e)
            return ''


class _State:
    def __init__(self, wx, messenger, user_names, add_listen, llm_factory):
        self.wx = wx
        self.m = messenger
        self.user_names = user_names
        self.add_listen = add_listen
        self.llm_factory = llm_factory
        self.roles = roles.RoleBook()
        self.desk = CustomerDesk(messenger)
        messenger.on_sent.append(self.desk.record_bot_send)
        self._agent = None
        self._agent_lock = threading.Lock()
        self.watcher = None

    def agent(self):
        with self._agent_lock:
            if self._agent is None:
                from .agent import LeaderAgent
                client, model = self.llm_factory()
                self._agent = LeaderAgent(self.m, client, model)
                log.info('[助理] 智能体已就绪，模型 %s，技能：%s', model,
                         [s.name for s in self._agent.skills])
            return self._agent


# ====================================================================== 钩子
def setup(wx, get_config, user_names, add_listen, sending_guard, llm_factory):
    """bot.py 在微信初始化、监听名单添加完之后调用一次。

    get_config(key, default)     —— bot 的 get_dynamic_config
    user_names                   —— bot 的监听名单（list，会往里追加新客户）
    add_listen(nickname) -> bool —— 让 bot 开始监听一个会话
    sending_guard()              —— 上下文管理器，和 bot 自己的发送互斥
    llm_factory() -> (client, model)
    """
    global _S
    settings.configure(get_config)
    if not settings.get('ASSISTANT_ENABLE'):
        log.info('[助理] 未启用（ASSISTANT_ENABLE = False），保持原聊天机器人行为。')
        return None
    m = BotMessenger(wx, sending_guard)
    _S = _State(wx, m, user_names, add_listen, llm_factory)

    leaders = settings.get_list('LEADER_LIST')
    for name in leaders:
        if name not in user_names and add_listen(name):
            user_names.append(name)
    log.info('[助理] 已启用。领导：%s；转人工通知 → %s', leaders or '（未配置）',
             settings.get('OWNER_NOTIFY_TARGET'))

    # 明确登记的老客户（CUSTOMER_LIST）也纳入监听；LISTEN_LIST 里原有的
    # 聊天对象保持原来的陪聊逻辑，不当客户
    for name in settings.get_list('CUSTOMER_LIST'):
        if name in leaders:
            continue
        if name in user_names or add_listen(name):
            if name not in user_names:
                user_names.append(name)
            _S.roles.add_customer(name)

    if settings.get('CUSTOMER_AUTO_DISCOVER'):
        db = getattr(wx, '_db', None)
        if db is None:
            log.warning('[助理] 拿不到微信数据库，新客户自动发现不可用')
        else:
            _S.watcher = SessionWatcher(
                list_sessions=lambda: db.get_sessions(limit=200),
                nickname_of=db.get_nickname,
                on_new_chat=_on_new_chat,
                is_listened=lambda n: n in _S.user_names)
            _S.watcher.start()
            log.info('[助理] 新客户自动发现已启动')
    return _S


def enabled():
    return _S is not None and bool(settings.get('ASSISTANT_ENABLE'))


def role_of(who, is_group=False):
    if not enabled():
        return roles.OTHER
    return _S.roles.role_of(who, is_group)


def wait_seconds(who, default):
    """消息合并等待时间：客户/领导各自可配，其它会话用原来的 QUEUE_WAITING_TIME。"""
    r = role_of(who)
    if r == roles.CUSTOMER:
        return settings.get_float('CUSTOMER_MERGE_WAIT_SECONDS')
    if r == roles.LEADER:
        return settings.get_float('LEADER_MERGE_WAIT_SECONDS')
    return default


def bypass_legacy_features(who):
    """客户/领导会话不走原来的提醒解析、表情包等"陪聊"功能。"""
    return role_of(who) in (roles.CUSTOMER, roles.LEADER)


def on_self_message(who, text):
    if enabled() and role_of(who) == roles.CUSTOMER:
        if _S.desk.on_self_message(who, text):
            log.info('[助理] 检测到真人在和 %s 聊，机器人暂停应答', who)


def annotate_incoming(msg, who, content):
    """领导发来的文件：找到本地路径，复制到工作目录，告诉智能体在哪。"""
    if not enabled() or role_of(who) != roles.LEADER or getattr(msg, 'type', '') != 'file':
        return content
    name = ''
    try:
        name = msg.file_name()
        src = msg.local_file_path()
    except Exception as e:
        log.warning('[助理] 解析文件消息失败：%s', e)
        src = None
    if not src:
        return (f'[收到文件 {name or "（文件名未知）"}] 本地还没有这个文件'
                '（微信没自动下载）。请在微信里点开下载后，再说一声"文件下好了"。')
    dst_dir = settings.work_dir('inbox')
    dst = os.path.join(dst_dir, os.path.basename(src))
    try:
        shutil.copyfile(src, dst)
    except Exception as e:
        log.warning('[助理] 复制文件失败，直接用原路径：%s', e)
        dst = src
    if _S._agent is not None:
        _S._agent.allowed_files.add(os.path.abspath(dst))
    else:
        _pending_files.add(os.path.abspath(dst))
    return f'[收到文件 {name}] 本地路径: {dst}'


_pending_files = set()


def handle_batch(who, messages):
    """处理合并后的一批消息。返回 True 表示助理已处理，bot 不要再走原逻辑。"""
    if not enabled():
        return False
    r = role_of(who)
    if r not in (roles.CUSTOMER, roles.LEADER):
        return False
    # 放到独立线程：智能体一次任务可能要几十秒，客服应答也有随机延迟，
    # 不能卡住 bot 处理其他人消息的那个线程
    threading.Thread(target=_run_batch, args=(who, r, list(messages)),
                     name=f'assistant-{r}', daemon=True).start()
    return True


def _run_batch(who, r, messages):
    if r == roles.CUSTOMER:
        try:
            _S.desk.handle(who, messages)
        except Exception as e:
            log.error('[助理] 客服处理 %s 失败：%s', who, e, exc_info=True)
        return
    if r == roles.LEADER:
        try:
            agent = _S.agent()
            agent.allowed_files.update(_pending_files)
            _pending_files.clear()
            agent.handle(who, messages)
        except Exception as e:
            log.error('[助理] 处理领导 %s 的任务失败：%s', who, e, exc_info=True)
            _S.m.send_text(who, '收到，这个我这边处理出了点问题，稍后人工跟进一下。')
            target = settings.get('OWNER_NOTIFY_TARGET')
            if target:
                _S.m.send_text(target, f'【助理出错】领导 {who} 的任务没处理成功：{e}')


def _on_new_chat(username, nickname, brand_new):
    """会话列表里出现了没在监听的私聊。"""
    name = nickname or username
    if name in settings.get_list('CUSTOMER_IGNORE_LIST') or name in settings.get_list('LEADER_LIST'):
        return
    if name == settings.get('OWNER_NOTIFY_TARGET'):
        return
    history = _S.m.history(name, 10)
    last = history.strip().splitlines()[-1] if history.strip() else ''
    if not brand_new and '] 我：' in last:
        # 老会话里是"我"先说话（真人在主动联系别人），不当新客户
        log.info('[助理] %s 有新动静但最后一句是自己发的，暂不接入', name)
        return
    if not _S.add_listen(name):
        log.warning('[助理] 无法监听新会话 %s', name)
        return
    if name not in _S.user_names:
        _S.user_names.append(name)
    _S.roles.add_customer(name)
    log.info('[助理] 接入%s：%s', '新好友' if brand_new else '新客户会话', name)
    # 触发发现的那条消息在开始监听之前，监听收不到，这里补处理一次
    recent = history.strip().splitlines()[-5:] if history.strip() else []
    _S.desk.handle(name, recent, is_new_friend=brand_new, history=history)
