# -*- coding: utf-8 -*-
"""bot.py 和助理框架之间的胶水。bot.py 只调用这里的函数。

ASSISTANT_ENABLE = False（或 setup 没调用）时，每个钩子都直接放行，
bot.py 的原有行为不变。
"""
import logging
import os
import re
import shutil
import threading
import time

from . import roles, settings
from .customer import CustomerDesk, strip_timestamp
from .discovery import SessionWatcher
from .group import GroupDesk, group_matches
from .humanize import remove_banned_emojis
from .media_reader import read_media
from .voice import voice_line, wait_transcript

log = logging.getLogger('assistant')

_S = None   # 运行时状态，setup 后才有


class BotMessenger:
    """把微信的发送/读取包装成统一接口（智能体、客服都用它）。

    发出去的文字一律先去掉禁用表情（BANNED_EMOJIS，默认是微信的「微笑」，领导说显得嘲讽客户）。
    """

    def __init__(self, wx, sending_guard):
        self.wx = wx
        self.guard = sending_guard
        self.on_sent = []   # 回调 (who, text)，用于区分"机器人发的"和"真人发的"

    def send_text(self, who, text, at=None):
        """at：群里要 @ 的人（群成员名）。真 @ 失败时退回在文字前面写「@名字」。"""
        text = remove_banned_emojis(text)
        if not text:
            return False
        for cb in self.on_sent:
            try:
                cb(who, text)
            except Exception:
                pass
        with self.guard():
            if at:
                try:
                    self.wx.SendMsg(msg=text, who=who, at=at)
                    log.info('[助理] 已发到群 %s（@%s）：%s', who, at, text[:80])
                    return True
                except Exception as e:
                    log.warning('[助理] 在 %s 里 @%s 失败，改成直接写名字：%s', who, at, e)
                    text = f'@{at} {text}'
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

    def recent_items(self, who, since_ts=0):
        """since_ts 之后的消息（结构化，含图片/文件等）。底层不支持或出错时返回 None。"""
        fn = getattr(self.wx, 'GetRecentItems', None)
        if fn is None:
            return None
        try:
            return fn(who, since_ts=since_ts)
        except Exception as e:
            log.warning('[助理] 读 %s 最近消息失败：%s', who, e)
            return None

    def media_file(self, who, item):
        """把一条图片/视频/文件/表情消息取到本地，返回路径；取不到返回 None。"""
        fn = getattr(self.wx, 'DownloadItemMedia', None)
        if fn is None:
            return None
        try:
            try:  # 图片本机有大图就发大图（测试机实测转给值班同事的是缩略图）
                return fn(who, item, save_dir=settings.work_dir('customer_media'), prefer_full=True)
            except TypeError:  # 旧版 wxbot 没有 prefer_full
                return fn(who, item, save_dir=settings.work_dir('customer_media'))
        except Exception as e:
            log.warning('[助理] 取 %s 的附件失败：%s', who, e)
            return None

    def history(self, who, limit=50):
        try:
            _u, text = self.wx.GetHistoryText(who, limit=limit, max_chars=8000)
            return text or ''
        except Exception as e:
            log.warning('[助理] 读 %s 聊天记录失败：%s', who, e)
            return ''


ACK_PROMPT_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               'prompts', '客服应答.md')
_FALLBACK_ACK_PROMPT = ('你是公司微信客服的前台，只用一句不超过 25 个字的话告诉客户消息收到了、马上回复。'
                        '不回答任何具体业务（价格、库存、时间），不自称机器人。只输出那句话。')


def load_ack_prompt():
    """客服应答的提示词：prompts/客服应答.md（配置页的 Prompt 编辑里能改，改完下一条消息就生效）。"""
    try:
        with open(ACK_PROMPT_FILE, 'r', encoding='utf-8') as f:
            text = f.read().strip()
        return text or _FALLBACK_ACK_PROMPT
    except OSError:
        return _FALLBACK_ACK_PROMPT


GROUP_ACK_PROMPT_FILE = os.path.join(os.path.dirname(ACK_PROMPT_FILE), '客户群应答.md')


def load_group_ack_prompt():
    """客户群代答的提示词：prompts/客户群应答.md（v2026.12.5.1：更少出声、学同事口气）；没有就用私聊那份。"""
    try:
        with open(GROUP_ACK_PROMPT_FILE, 'r', encoding='utf-8') as f:
            return f.read().strip() or load_ack_prompt()
    except OSError:
        return load_ack_prompt()


# 客服应答模型、档案整理模型（v2026.12.5.1 用户要求和 Chat 模型分开，配置页各一页）：
# 地址留空 = 用 Chat 模型的地址和 Key（模型名填了就换模型名）。改完下一条消息就生效。
MODEL_SLOTS = {
    'ack': ('CUSTOMER_ACK_BASE_URL', 'CUSTOMER_ACK_API_KEY', 'CUSTOMER_ACK_MODEL'),
    'memory': ('GROUP_MEMORY_BASE_URL', 'GROUP_MEMORY_API_KEY', 'GROUP_MEMORY_MODEL'),
}
_slot_clients = {}


def model_client(slot, llm_factory):
    """(client, 模型名)。单独设了地址就用自己的，否则跟 Chat 模型。"""
    kb, kk, km = MODEL_SLOTS[slot]
    base = str(settings.get(kb) or '').strip().rstrip('/')
    model = str(settings.get(km) or '').strip()
    if not base:
        client, default = llm_factory()
        return client, model or default
    base = re.sub(r'/(chat/completions|models)$', '', base)
    key = str(settings.get(kk) or '').strip() or 'none'
    client = _slot_clients.get((base, key))
    if client is None:
        from openai import OpenAI
        client = _slot_clients[(base, key)] = OpenAI(base_url=base, api_key=key)
    return client, model or llm_factory()[1]


def make_ack_writer(llm_factory, prompt=load_ack_prompt,
                    ask='请写出这次发给客户的那一句话。'):
    """返回 ack_writer(context_lines, new_texts) -> 一句话。用客服应答模型（没单独设就是 Chat 模型）。
    context_lines 开头以「【」开头的几项（档案、同事口气、现在的情况）各自单独一段。"""
    def write(context_lines, new_texts):
        client, model = model_client('ack', llm_factory)
        timeout = max(1.0, settings.get_float('CUSTOMER_ACK_AI_TIMEOUT_SECONDS'))
        try:
            client = client.with_options(timeout=timeout, max_retries=0)
        except Exception:
            pass
        parts = []
        context_lines = list(context_lines or [])
        while context_lines and context_lines[0].startswith('【'):
            parts.append(context_lines.pop(0).strip())
        if context_lines:
            parts.append('前面的对话（时间顺序）：\n' + '\n'.join(context_lines))
        parts.append('客户刚发来的消息：\n' + '\n'.join(new_texts))
        parts.append(ask + no_think_suffix(model))
        resp = client.chat.completions.create(
            model=model, temperature=0.8, max_tokens=200,
            messages=[{'role': 'system', 'content': prompt()},
                      {'role': 'user', 'content': '\n\n'.join(parts)}])
        return resp.choices[0].message.content or ''
    return write


def no_think_suffix(model):
    """Qwen3 默认先「思考」一大段再答，客服应答只等 6 秒、整理档案也慢：消息末尾加 /no_think 关掉。
    只对名字里有 qwen3 的模型加（别的模型不认这个写法）。"""
    return '\n/no_think' if 'qwen3' in str(model or '').lower() else ''


def make_summarizer(llm_factory):
    """客户群档案整理用：summarize(system, user) -> 文字。用档案整理模型（没单独设就是 Chat 模型），等得久一些。"""
    def summarize(system, user):
        client, model = model_client('memory', llm_factory)
        try:
            client = client.with_options(
                timeout=max(30.0, settings.get_float('GROUP_MEMORY_AI_TIMEOUT_SECONDS')), max_retries=1)
        except Exception:
            pass
        resp = client.chat.completions.create(
            model=model, temperature=0.2, max_tokens=3000,
            messages=[{'role': 'system', 'content': system},
                      {'role': 'user', 'content': user + no_think_suffix(model)}])
        return resp.choices[0].message.content or ''
    return summarize


class _State:
    def __init__(self, wx, messenger, user_names, add_listen, llm_factory):
        self.wx = wx
        self.m = messenger
        self.user_names = user_names
        self.add_listen = add_listen
        self.llm_factory = llm_factory
        self.roles = roles.RoleBook()
        self.desk = CustomerDesk(messenger)
        self.desk.ack_writer = make_ack_writer(llm_factory)
        messenger.on_sent.append(self.desk.record_bot_send)
        self.group = GroupDesk(messenger, on_replied=self.desk.forward_group)
        self.group.ack_writer = make_ack_writer(
            llm_factory, prompt=load_group_ack_prompt,
            ask='要回的话，写出发到群里的那一句话；不用回就只输出：不回复')
        from .colleague import ColleagueDesk
        self.colleagues = ColleagueDesk(messenger)   # 工作同事 → WorkBuddy 专家
        from .schedule import ScheduleDesk, make_db_resolver, make_llm_parser
        self.schedules = ScheduleDesk(messenger, parse=make_llm_parser(llm_factory),
                                      find=make_db_resolver(wx))   # 提醒 / 定时发消息
        self.group_names = {}        # 群 username -> (群名, 查的时间)；60 秒后重查
        self.group_listen_fail = {}  # 群名 -> 上次监听失败的时间
        self.wecom = None            # 企业微信桥接（WECOM_ENABLE 打开后才有）
        self.group_at = None         # 任何群里自己人 @机器人（group_at.GroupAtDesk）
        self.memory = None           # 客户群记忆（group_memory.GroupMemory）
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
    global _S, _deferred
    settings.configure(get_config)
    if not settings.get('ASSISTANT_ENABLE'):
        log.info('[助理] 总开关关着，保持原聊天机器人行为。在配置页打开开关后会自动接管，不用重启。')
        # 记下参数：运行中在配置页打开总开关时再真正启动（见 enabled()）
        _deferred = (wx, get_config, user_names, add_listen, sending_guard, llm_factory)

        def _watch_switch():
            while _S is None and _deferred is not None:
                time.sleep(5)
                enabled()
        threading.Thread(target=_watch_switch, name='assistant-switch', daemon=True).start()
        return None
    _deferred = None
    m = BotMessenger(wx, sending_guard)
    _S = _State(wx, m, user_names, add_listen, llm_factory)

    leaders = settings.get_list('LEADER_LIST')
    forward = settings.get('CUSTOMER_FORWARD_TARGET')
    colleagues = [forward] if forward else []
    colleagues += [n for n in settings.get_list('DUTY_COLLEAGUE_OPTIONS') if n not in colleagues]
    workers = [w for w in settings.get_list('WORK_COLLEAGUE_LIST') if w not in leaders + colleagues]
    for name in leaders + [c for c in colleagues if c not in leaders] + workers:
        if name not in user_names and add_listen(name):
            user_names.append(name)
    if workers:
        log.info('[助理] 工作同事（任务交给 WorkBuddy 专家）：%s', workers)
    log.info('[助理] 已启用。领导：%s；客户消息转给：%s；给本人的提醒 → %s',
             leaders or '（未配置）', forward or settings.get('OWNER_NOTIFY_TARGET'),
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
            _S.group_at = _make_group_at(wx, db)
            _S.memory = _make_group_memory(wx)

            def on_scan(rows):
                listen_customer_groups(rows, db.get_nickname)
                if _S.group_at is not None and enabled():
                    _S.group_at.scan(rows, _group_name_of(db))   # 任何群里自己人 @机器人
                if _S.memory is not None and enabled():
                    _S.memory.scan(rows, _group_name_of(db))     # 客户群记忆
            _S.watcher = SessionWatcher(
                list_sessions=lambda: db.get_sessions(limit=200),
                nickname_of=db.get_nickname,
                on_new_chat=_on_new_chat,
                is_listened=lambda n: n in _S.user_names,
                on_scan=on_scan)
            _S.watcher.start()
            log.info('[助理] 新客户自动发现已启动')
    _S.schedules.start()
    if not WECOM_SEALED:
        threading.Thread(target=_watch_wecom_switch, name='wecom-switch', daemon=True).start()
    return _S


def _make_group_memory(wx):
    """客户群记忆：存聊天、整理档案（开关 GROUP_MEMORY_ENABLE，运行中打开也会接上）。"""
    from .group_memory import GroupMemory
    try:
        mem = GroupMemory(
            recent=lambda u, since, limit, offset=0: (
                wx.GetRecentItems(u, since_ts=since, limit=limit, offset=offset) if offset
                else wx.GetRecentItems(u, since_ts=since, limit=limit)),
            summarize=make_summarizer(_S.llm_factory),
            is_bot_text=_S.desk._is_bot_text)
    except Exception as e:
        log.warning('[助理] 客户群记忆启动失败：%s', e)
        return None
    mem.start()
    _S.m.on_sent.append(mem.record_bot_send)   # 记下机器人自己发的话：不当成同事的口气去学
    _S.group.memory = mem
    _S.desk.memory = mem
    if _S.group_at is not None:
        _S.group_at.memory = mem
    return mem


def _make_group_at(wx, db):
    """任何群里自己人 @机器人 → 专家 / 提醒。拿不到自己的 wxid 就不开。"""
    from .group_at import GroupAtDesk
    try:
        me = db.get_self_info() or {}
    except Exception as e:
        log.warning('[助理] 读不到机器人自己的微信号，群里 @ 功能不可用：%s', e)
        return None
    wxid = me.get('username') or ''
    if not wxid:
        return None
    names = [me.get(k) for k in ('nick_name', 'nickname', 'remark', 'alias') if me.get(k)]
    log.info('[助理] 群里 @ 我（%s）的自己人，任务交给专家 / 设提醒', names[0] if names else wxid)
    return GroupAtDesk(
        _S.m, _S.colleagues, _S.schedules,
        recent=lambda u, since, limit: wx.GetRecentItems(u, since_ts=since, limit=limit),
        download=_download_full(wx),
        fetch_original=_fetch_original(wx),
        quoted=(lambda u, item: wx.GetQuotedItem(u, item)) if hasattr(wx, 'GetQuotedItem') else None,
        self_wxid=wxid, self_names=names,
        # 监听名单里、又不是客户群的群：归原来的陪聊逻辑管（它自己会回 @），这里不插手
        skip_group=lambda name: name in _S.user_names and not group_matches(name))


def _download_full(wx):
    """给专家的图：本机有大图先拿大图（旧版 wxbot 没有 prefer_full 参数时照旧）。"""
    def download(u, item, d):
        try:
            return wx.DownloadItemMedia(u, item, save_dir=d, prefer_full=True)
        except TypeError:
            return wx.DownloadItemMedia(u, item, save_dir=d)
    return download


def _fetch_original(wx):
    """点开原图要动微信界面：和发消息互斥（拿发送锁），FetchImageOriginal 里再拿界面锁。"""
    if not hasattr(wx, 'FetchImageOriginal'):
        return None

    def fetch(u, item, d, group):
        with _S.m.guard():
            return wx.FetchImageOriginal(u, item, save_dir=d, chat_name=group)
    return fetch


def _group_name_of(db):
    def name_of(u):
        cached = _S.group_names.get(u)
        if cached and cached[0]:
            return cached[0]
        return db.get_nickname(u)
    return name_of


# ---------------------------------------------------------------- 企业微信
# 2026-12-03 用户要求封存：改用两个个人微信，企业微信代码（assistant/wecom.py、drivers/wecom_*.py、
# drivers/human.py、tools/*_wecom.py）原样留着，但启动时不开监视线程、不导入，WECOM_ENABLE 打开也不启动。
# 要恢复：把这里改成 False。
WECOM_SEALED = True


def _watch_wecom_switch():
    """WECOM_ENABLE 打开时启动企业微信轮询（运行中打开也行）；关掉时轮询自己停下。"""
    while _S is not None:
        if _S.wecom is None and enabled() and settings.get('WECOM_ENABLE'):
            try:
                start_wecom()
            except Exception as e:
                log.error('[助理] 企业微信启动失败：%s', e, exc_info=True)
                return
        time.sleep(5)


def start_wecom(driver=None):
    """创建企业微信驱动和桥接，开始轮询。driver 可传假的（测试用）。"""
    if WECOM_SEALED and driver is None:
        log.info('[助理] 企业微信功能已封存，不启动')
        return None
    from .wecom import WecomBridge
    if driver is None:
        from drivers.wecom_driver import WecomDriver
        driver = WecomDriver(
            prefixes=lambda: settings.get_list('WECOM_GROUP_PREFIXES'),
            enabled=lambda: bool(enabled() and settings.get('WECOM_ENABLE')),
            poll_seconds=lambda: settings.get_float('WECOM_POLL_SECONDS'),
            real_at=lambda: bool(settings.get('WECOM_REAL_AT')))

    def agent_factory(messenger):
        from .agent import LeaderAgent
        client, model = _S.llm_factory()
        return LeaderAgent(messenger, client, model)

    bridge = WecomBridge(driver, personal_messenger=_S.m, ack_writer=_S.desk.ack_writer,
                         agent_factory=agent_factory)
    _S.wecom = bridge
    driver.start(bridge.on_message)
    log.info('[助理] 企业微信已接入。客户群前缀：%s；转发渠道：%s',
             settings.get_list('WECOM_GROUP_PREFIXES') or '（未配置）',
             settings.get('WECOM_FORWARD_CHANNEL') or '不转发')
    return bridge


_deferred = None            # 启动时总开关关着：留着 setup 的参数，打开时再启动
_deferred_lock = threading.Lock()


def enabled():
    """总开关（配置页可随时切换，不用重启）。关→开时在这里补做一次启动。"""
    on = bool(settings.get('ASSISTANT_ENABLE'))
    if on and _S is None and _deferred is not None:
        with _deferred_lock:
            if _S is None and _deferred is not None:
                log.info('[助理] 检测到总开关已打开，开始接管客服前台和领导任务')
                try:
                    setup(*_deferred)
                except Exception as e:
                    log.error('[助理] 运行中启动失败：%s', e, exc_info=True)
    return _S is not None and on


RELAYER = 'relayer'   # 负责答复客户、但不在领导名单里的同事：只认「#编号 回复」


def role_of(who, is_group=False):
    if not enabled():
        return roles.OTHER
    r = _S.roles.role_of(who, is_group)
    if r == roles.OTHER and not is_group and who and _is_colleague(who):
        return RELAYER
    return r


def _is_colleague(name):
    """当前值班同事，或值班名单里的任何一位（换班后，上一班的同事仍可用「#编号」答复）。"""
    return name == settings.get('CUSTOMER_FORWARD_TARGET') or name in settings.get_list('DUTY_COLLEAGUE_OPTIONS')


# ---------------------------------------------------------------- 同事答复转给客户
_RELAY_RE = re.compile(r'^[#＃](\d+)\s*[:：,，]?\s*(.*)$', re.S)
_QUOTE_RE = re.compile(r'^\[引用<(.*?)>消息\]:\s*(.*)$', re.S)
_TICKET_IN_NOTE = re.compile(r'【[#＃](\d+)\s')


def parse_relay(message):
    """「#3 内容」或引用一条「【#3 客户：xx】」转发后回复 → (3, 内容)；不是则 None。"""
    text = strip_timestamp(message)
    m = _QUOTE_RE.match(text)
    if m:
        t = _TICKET_IN_NOTE.search(m.group(1))
        if t:
            return int(t.group(1)), m.group(2).strip()
        return None
    m = _RELAY_RE.match(text)
    if m:
        return int(m.group(1)), m.group(2).strip()
    return None


def split_relays(messages):
    relays, rest = [], []
    for msg in messages:
        r = parse_relay(msg)
        (relays if r else rest).append(r or msg)
    return relays, rest


def colleague_wait(who):
    """工作同事的合并等待秒数：先看 WORK_COLLEAGUE_WAIT 里给他单独设的，没有用 COLLEAGUE_MERGE_WAIT_SECONDS。"""
    per = settings.get('WORK_COLLEAGUE_WAIT')
    if isinstance(per, dict) and who in per:
        try:
            return max(0.0, float(per[who]))      # 0 = 不等，下一轮检查就交（约 1 秒）
        except (TypeError, ValueError):
            pass
    return max(0.0, settings.get_float('COLLEAGUE_MERGE_WAIT_SECONDS'))


def wait_seconds(who, default, messages=None):
    """消息合并等待时间：客户/领导各自可配，其它会话用原来的 QUEUE_WAITING_TIME。

    领导/同事这批消息全是「#编号 回复」时只等 RELAY_WAIT_SECONDS，尽快转给客户。
    """
    r = role_of(who)
    if r == roles.CUSTOMER:
        return settings.get_float('CUSTOMER_MERGE_WAIT_SECONDS')
    if r == roles.WORKER:
        if messages and all(parse_relay(m) for m in messages):
            return settings.get_float('RELAY_WAIT_SECONDS')
        if (messages and _S is not None and _S.schedules.has_pending(who)
                and all(_S.schedules.is_reply_word(m) for m in messages)):
            return settings.get_float('RELAY_WAIT_SECONDS')     # 定时的「确认」「取消」快点回
        return colleague_wait(who)
    if r in (roles.LEADER, RELAYER):
        if messages and all(parse_relay(m) for m in messages):
            return settings.get_float('RELAY_WAIT_SECONDS')
        if r == RELAYER:
            return settings.get_float('RELAY_WAIT_SECONDS')
        return settings.get_float('LEADER_MERGE_WAIT_SECONDS')
    return default


def bypass_legacy_features(who):
    """客户/领导会话、客户群不走原来的提醒解析、表情包、主动发消息等"陪聊"功能。"""
    return role_of(who) in (roles.CUSTOMER, roles.LEADER, RELAYER, roles.WORKER) or \
        (enabled() and group_matches(who))


def listen_customer_groups(rows, nickname_of):
    """会话列表里群名匹配「群消息回复」前缀、还没监听的群 → 开始监听。

    每次扫描都跑一遍，所以配置页里新勾选的前缀几秒内就生效。
    """
    if not enabled():
        return []
    added = []
    now = time.time()
    recheck = _GROUP_RECHECK_SECONDS
    for row in rows or []:
        u = row.get('username') or ''
        if not u.endswith('@chatroom'):
            continue
        # 群名缓存一段时间后重新查：机器人运行中新建的群，刚出现时库里可能还没有群名
        # （或者还是默认的「张三、李四…」），改名后要能认出来。
        cached = _S.group_names.get(u)
        if cached is None or now - cached[1] >= recheck:
            try:
                name = nickname_of(u) or ''
            except Exception:
                name = ''
            if name == u:               # 库里还没有这个群：get_nickname 原样返回 id
                name = ''
            _S.group_names[u] = (name, now)
        else:
            name = cached[0]
        if not name or name in _S.user_names or not group_matches(name):
            continue
        fails = _S.group_listen_fail.get(name)
        if fails and now - fails < recheck:
            continue                    # 刚失败过，过一会儿再试，不要每次扫描都试
        try:
            ok = _S.add_listen(name)
        except Exception as e:
            log.warning('[助理] 监听客户群 %s 出错：%s', name, e)
            ok = False
        if ok:
            _S.group_listen_fail.pop(name, None)
            _S.user_names.append(name)
            added.append(name)
            log.info('[助理] 开始监听客户群：%s', name)
        else:
            if name not in _S.group_listen_fail:
                log.warning('[助理] 客户群 %s 暂时监听不上，%d 秒后再试', name, recheck)
            _S.group_listen_fail[name] = now
    return added


_GROUP_RECHECK_SECONDS = 60


def on_group_message(msg, who, sender, content):
    """群里别人发的消息。属于「群消息回复」管的群就由这里处理，返回 True（bot 不再走原来的群聊逻辑）。"""
    if not enabled() or not group_matches(who):
        return False
    sender_id = getattr(msg, 'sender_wxid', '') or ''
    if not (content or '').strip():
        content = _MEDIA_PLACEHOLDER.get(getattr(msg, 'type', ''), '[消息]')

    def deliver(text, lag=0.0, path=None):
        try:
            _S.group.on_message(who, sender, text, sender_id=sender_id, lag=lag, media=path)
        except Exception as e:
            log.warning('[助理] 处理群 %s 的消息失败：%s', who, e)

    if getattr(msg, 'type', '') in _READABLE_MEDIA and not _S.group.is_staff_message(sender, sender_id):
        # 图片/表情/文件：先看懂再交给群回复（识图要几秒，放到后台线程，不卡收消息）
        _read_media_then(msg, content, deliver)
    else:
        deliver(content)
    return True


_READABLE_MEDIA = ('image', 'emotion', 'file')
_FORWARD_MEDIA = ('image', 'file')      # 原件要转给值班同事的


def _read_media_then(msg, placeholder, deliver):
    t0 = time.time()

    def run():
        text, path = None, None
        try:
            text, path = read_media(msg)
        except Exception as e:
            log.warning('[助理] 识别图片/表情失败：%s', e)
        if getattr(msg, 'type', '') not in _FORWARD_MEDIA:
            path = None             # 表情不转原件，文字里写了意思就够
        deliver(text or placeholder, time.time() - t0, path)
    _run_async(run)


def _run_async(fn):
    """后台跑（测试里换成直接调用）。"""
    threading.Thread(target=fn, name='media-reader', daemon=True).start()


def on_self_message(who, text):
    if enabled() and group_matches(who):
        if _S.group.on_self_message(who, text):
            log.info('[助理] 群「%s」里我这边有人回复了，等待中的客户消息不再自动回复', who)
        return
    if enabled() and role_of(who) == roles.CUSTOMER:
        if _S.desk.on_self_message(who, text):
            log.info('[助理] 检测到真人在和 %s 聊，机器人暂停应答', who)


_MEDIA_PLACEHOLDER = {'image': '[图片]', 'video': '[视频]', 'emotion': '[表情]',
                      'file': '[文件]', 'voice': '[语音]', 'location': '[位置]',
                      'link': '[链接]', 'merge': '[聊天记录]'}


def annotate_incoming(msg, who, content):
    """每条收到的消息都会经过这里（还没合并）。

    客户：第一条消息一到就排好应答，保证 10~25 秒内回，不等客户打完字。
    领导发来的文件：找到本地路径，复制到工作目录，告诉智能体在哪。
    """
    if enabled() and role_of(who) == roles.CUSTOMER:
        if not (content or '').strip():
            # 图片/视频/表情等消息的文字内容是空的，bot.py 会当成「消息内容为空」丢掉，
            # 这一批就不会转给同事。补一个占位文字让它进队列；
            # 转发时按数据库里的原消息发原件，占位文字本身不会出现在转发里。
            content = _MEDIA_PLACEHOLDER.get(getattr(msg, 'type', ''), '[消息]')

        def deliver(text, lag=0.0, path=None):
            try:
                _S.desk.schedule_ack(who, text=text, lag=lag)
            except Exception as e:
                log.warning('[助理] 给 %s 排应答失败：%s', who, e)

        if getattr(msg, 'type', '') in _READABLE_MEDIA:
            _read_media_then(msg, content, deliver)   # 先看懂图片/表情再按意思回
        else:
            deliver(content)
        return content
    if not enabled():
        return content
    r = role_of(who)
    mtype = getattr(msg, 'type', '')
    if _can_relay(who, r):
        if parse_relay(content or ''):
            _note_relay_text(who, content)          # 记下编号：接下来的图片/文件跟着它转
        elif mtype in _RELAY_MEDIA:
            if _active_ticket(who):
                _queue_media_relay(who, msg)
                return ''                           # 原件转给客户了，这条不再进队列
            if r == RELAYER:
                _S.m.send_text(who, '这个不知道要转给哪位客户，请先回「#编号」（或引用那条转发回复一句），'
                                    '再在 2 分钟内发图片/文件。')
                return ''
    if mtype == 'voice' and r in (roles.LEADER, roles.WORKER):
        return _voice_placeholder(msg)
    if r == roles.WORKER and mtype in ('file', 'image'):
        return _worker_attachment(msg, who, content)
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

# ---------------------------------------------------------------- 语音：等微信转好文字再交给智能体/专家
_VOICE_TOKEN = re.compile(r'\[语音待转文字:(\d+)\]')
_voice_pending = {}
_voice_seq = [0]
_voice_lock = threading.Lock()


def _voice_placeholder(msg):
    """领导/工作同事的语音：已经转好就直接用文字；还没转好先占个位，处理这批消息时再等（最多 30 秒）。"""
    try:
        text = (msg.voice_text() or '').strip()
    except Exception:
        text = ''
    if text:
        return voice_line(text)
    with _voice_lock:
        _voice_seq[0] += 1
        n = _voice_seq[0]
        _voice_pending[n] = msg
    return f'[语音待转文字:{n}]'


def _resolve_voices(messages):
    def sub(m):
        with _voice_lock:
            msg = _voice_pending.pop(int(m.group(1)), None)
        return voice_line(wait_transcript(msg) if msg is not None else '')
    return [_VOICE_TOKEN.sub(sub, x) if isinstance(x, str) else x for x in messages]


# ---------------------------------------------------------------- 同事发的图片/文件转给客户
# 规则（2026-12-03 用户定的）：同事先回「#编号 …」或引用转发回复，之后 2 分钟内发的图片/文件/视频
# 都转给这位客户；没有编号可跟的不转，提醒同事先回编号。
_RELAY_MEDIA = ('image', 'file', 'video')
_relay_cv = threading.Condition()
_relay_cursor = {}       # 同事 -> (编号, 时间)
_relay_inflight = {}     # 同事 -> 还没发出去的「#编号」文字条数（图片要排在文字后面发）
_media_queues = {}       # 同事 -> queue.Queue


def _can_relay(who, r):
    return r in (roles.LEADER, RELAYER) or (r == roles.WORKER and _is_colleague(who))


def _note_relay_text(who, content):
    ticket = parse_relay(content)[0]
    with _relay_cv:
        _relay_cursor[who] = (ticket, time.time())
        _relay_inflight[who] = _relay_inflight.get(who, 0) + 1


def _relay_text_done(who, n):
    with _relay_cv:
        _relay_inflight[who] = max(0, _relay_inflight.get(who, 0) - n)
        _relay_cv.notify_all()


def _active_ticket(who):
    with _relay_cv:
        cur = _relay_cursor.get(who)
    if cur and time.time() - cur[1] <= settings.get_float('MEDIA_RELAY_WINDOW_SECONDS'):
        return cur[0]
    return None


def _queue_media_relay(who, msg):
    import queue
    ticket = _active_ticket(who)
    with _relay_cv:
        q = _media_queues.get(who)
        new = q is None
        if new:
            q = _media_queues[who] = queue.Queue()
    q.put((ticket, msg))
    if new:
        threading.Thread(target=_media_relay_worker, args=(who, q), name='media-relay', daemon=True).start()


def _fetch_media(who, msg, tries=10):
    item = {'kind': getattr(msg, 'type', ''), 'local_id': getattr(msg, 'local_id', None), '_msg': msg}
    for i in range(tries):
        path = _S.m.media_file(who, item)
        if path and os.path.exists(path):
            return path
        time.sleep(1)                     # 微信可能还在下载
    return None


def _media_relay_worker(who, q):
    """一个同事一条队列，按发的顺序转；先等前面的「#编号」文字转出去，图片再跟上。"""
    while True:
        ticket, msg = q.get()
        try:
            with _relay_cv:
                _relay_cv.wait_for(lambda: _relay_inflight.get(who, 0) == 0, timeout=60)
            label = {'image': '图片', 'file': '文件', 'video': '视频'}.get(getattr(msg, 'type', ''), '文件')
            path = _fetch_media(who, msg)
            if not path:
                _S.m.send_text(who, f'#{ticket} 的{label}本地还没下载好，没有转过去。请在电脑微信里点开它，再发一次。')
                continue
            ok, note = _S.desk.relay_media(ticket, path)
            log.info('[助理] 同事 %s 的%s：%s', who, label, note)
            if not ok:
                _S.m.send_text(who, note)
        except Exception as e:
            log.error('[助理] 转同事 %s 的图片/文件出错：%s', who, e, exc_info=True)


def _worker_attachment(msg, who, content):
    """工作同事发来的文件/图片：放进他的工作目录，下一条任务一起交给 WorkBuddy 专家。"""
    kind = getattr(msg, 'type', '')
    name, src = '', None
    try:
        if kind == 'file':
            name = msg.file_name() or ''
            src = msg.local_file_path()
        else:
            src = msg.download()
            name = os.path.basename(src) if src else ''
    except Exception as e:
        log.warning('[助理] 取同事 %s 发来的%s失败：%s', who, '文件' if kind == 'file' else '图片', e)
    label = '文件' if kind == 'file' else '图片'
    if not src or not os.path.exists(src):
        return (f'[发来{label} {name}，但本地还没有（微信没自动下载）。请在电脑微信里点开下载后，'
                f'再说一声"文件下好了"]')
    try:
        dst = _S.colleagues.add_file(who, src, name)
    except Exception as e:
        log.warning('[助理] 保存同事 %s 的%s失败：%s', who, label, e)
        return f'[发来{label} {name}，保存失败：{e}]'
    return f'[发来{label} {os.path.basename(dst)}]'


_ASSISTANT_ROLES = (roles.CUSTOMER, roles.LEADER, RELAYER, roles.WORKER)


def takes_batch(who):
    """这个人的消息是否由助理处理。是的话 bot 不用等别的消息发完就能分派：
    助理在后台线程里处理，真正发消息时仍然一条一条排队。"""
    try:
        return enabled() and role_of(who) in _ASSISTANT_ROLES
    except Exception:
        return False


def handle_batch(who, messages):
    """处理合并后的一批消息。返回 True 表示助理已处理，bot 不要再走原逻辑。"""
    if not enabled():
        return False
    r = role_of(who)
    if r not in _ASSISTANT_ROLES:
        return False
    # 放到独立线程：智能体一次任务可能要几十秒，客服应答也有随机延迟，
    # 不能卡住 bot 处理其他人消息的那个线程
    threading.Thread(target=_run_batch, args=(who, r, list(messages)),
                     name=f'assistant-{r}', daemon=True).start()
    return True


def ensure_forward_target_listened():
    """值班同事可能在运行中被换掉（配置页「值班同事」）：新同事也要监听，才收得到他的「#编号」答复。"""
    name = settings.get('CUSTOMER_FORWARD_TARGET')
    if not name or name in _S.user_names:
        return
    try:
        if _S.add_listen(name):
            _S.user_names.append(name)
            log.info('[助理] 值班同事已切换为 %s，已开始监听', name)
        else:
            log.warning('[助理] 监听值班同事 %s 失败（名字在微信里找不到？）', name)
    except Exception as e:
        log.warning('[助理] 监听值班同事 %s 出错：%s', name, e)


def _run_batch(who, r, messages):
    if r == roles.CUSTOMER:
        try:
            ensure_forward_target_listened()
            _S.desk.handle(who, messages)
        except Exception as e:
            log.error('[助理] 客服处理 %s 失败：%s', who, e, exc_info=True)
        return
    messages = _resolve_voices(messages)   # 语音：等微信转好文字（最多 30 秒）
    if r == roles.WORKER:
        rest = messages
        if _is_colleague(who):                 # 也是值班同事：「#编号 回复」照样转给客户
            relays, rest = split_relays(messages)
            if relays:
                _do_relays(who, relays)
        if rest and not _S.colleagues.names_expert(rest):
            # 提醒 / 定时发消息（「下午 3 点提醒我……」「明天 9 点给小李发：……」「我的定时」「确认」……）
            try:
                if _S.schedules.handle(who, rest):
                    return
            except Exception as e:
                log.error('[助理] 处理 %s 的定时任务失败：%s', who, e, exc_info=True)
        if rest:
            try:
                _S.colleagues.handle(who, rest)
            except Exception as e:
                log.error('[助理] 处理同事 %s 的任务失败：%s', who, e, exc_info=True)
                _S.m.send_text(who, f'这个没处理成功：{e}')
        return
    rest = messages
    if r in (roles.LEADER, RELAYER):
        relays, rest = split_relays(messages)
        if relays:
            _do_relays(who, relays)
        if r == RELAYER:
            if rest:
                log.info('[助理] %s 的消息不是「#编号 回复」格式，不处理：%s', who, rest[0][:60])
            return
        if not rest:
            return
    if r == roles.LEADER:
        messages = rest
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
                _S.m.send_text(target, f'领导{who}的任务没处理成功：{e}')


def _do_relays(who, relays):
    results = []
    try:
        for ticket, text in relays:
            try:
                ok, note = _S.desk.relay(ticket, text)
            except Exception as e:
                ok, note = False, f'转给 #{ticket} 出错：{e}'
            log.info('[助理] 转发答复 #%s：%s', ticket, note or '（只有编号，后面的图片/文件跟着转）')
            if not ok:
                results.append(note)
    finally:
        _relay_text_done(who, len(relays))     # 排在后面的图片/文件可以发了
    # 成功的不回执（用户 2026-12-03 要求，少发程序味的消息，结果看日志）；失败的一定要告诉同事
    if results:
        _S.m.send_text(who, '\n'.join(results))


_HISTORY_LINE = re.compile(r'^\[[^\]]*\]\s*([^：]+)：(.*)$')


def _start_worker_chat(name, history):
    """运行中新加进名单的工作同事发来消息：开始监听，并补处理触发发现的那几句（监听前到的收不到）。"""
    if not _S.add_listen(name):
        log.warning('[助理] 无法监听工作同事 %s（名字在微信里找不到？）', name)
        return
    if name not in _S.user_names:
        _S.user_names.append(name)
    log.info('[助理] 接入工作同事：%s', name)
    pending = []
    for line in (history or '').strip().splitlines():
        m = _HISTORY_LINE.match(line.strip())
        if not m:
            continue
        if m.group(1).strip() == '我':
            pending = []                   # 只要我最后一次说话之后，同事说的
        else:
            pending.append(m.group(2).strip())
    pending = [p for p in pending if p][-5:]
    if pending:
        threading.Thread(target=_run_batch, args=(name, roles.WORKER, pending),
                         name='assistant-worker', daemon=True).start()


def _on_new_chat(username, nickname, brand_new):
    """会话列表里出现了没在监听的私聊。"""
    t0 = time.time()
    if not enabled():          # 运行中关掉了总开关：新会话不再接入
        return
    name = nickname or username
    if name in settings.get_list('CUSTOMER_IGNORE_LIST') or name in settings.get_list('LEADER_LIST'):
        log.info('[助理] %s 在忽略名单/领导名单里，不当客户', name)
        return
    history = _S.m.history(name, 10)
    if name in settings.get_list('WORK_COLLEAGUE_LIST'):
        _start_worker_chat(name, history)
        return
    if name == settings.get('OWNER_NOTIFY_TARGET') or _is_colleague(name):
        log.info('[助理] %s 是值班同事/本人提醒对象，不当客户', name)
        return
    last = history.strip().splitlines()[-1] if history.strip() else ''
    if not brand_new and '] 我：' in last:
        # 老会话里是"我"先说话（真人在主动联系别人），不当新客户
        log.info('[助理] %s 有新动静但最后一句是自己发的，暂不接入', name)
        return
    if not _S.add_listen(name):
        log.warning('[助理] 无法监听新会话 %s（名字在微信里找不到？）', name)
        return
    if name not in _S.user_names:
        _S.user_names.append(name)
    _S.roles.add_customer(name)
    log.info('[助理] 接入%s：%s', '新好友' if brand_new else '新客户会话', name)
    ensure_forward_target_listened()
    # 触发发现的那条消息在开始监听之前，监听收不到，这里补处理一次
    recent = history.strip().splitlines()[-5:] if history.strip() else []
    # 客户的消息最多在一个扫描间隔前就到了，再加上读记录、加监听花的时间，
    # 都从应答等待里扣掉，保证总时长不超过 CUSTOMER_ACK_DELAY_MAX_SECONDS
    lag = settings.get_float('DISCOVERY_SCAN_INTERVAL') + (time.time() - t0)
    _S.desk.handle(name, recent, is_new_friend=brand_new, history=history, lag=lag)
