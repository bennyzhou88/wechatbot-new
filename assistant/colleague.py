# -*- coding: utf-8 -*-
"""工作同事通过微信给 WorkBuddy 专家派任务（2026-12-03 用户要求：微信小秘是同事和 WorkBuddy 智能体之间的桥梁）。

* 名单：WORK_COLLEAGUE_LIST（配置页「WorkBuddy 专家」里加）。名单里的人私聊机器人，说的话直接交给 WorkBuddy 专家。
* 找哪个专家：
    - 开头点名：「找跟单文员：……」「@跟单文员 ……」「跟单文员，……」→ 交给它，之后这位同事的话都默认找它；
    - 没点名：用这位同事上次找的专家，再没有就用默认专家（WORKBUDDY_DEFAULT_EXPERT），都没有用普通 WorkBuddy。
* 记得上下文：每位同事、每个专家一段对话（codebuddy --session-id / --resume），同事说「再改一下」专家知道改什么。
  同事说「新任务」「重新开始」就开一段新对话。
* 同事发来的文件/图片放进他自己的工作目录 workspace/colleagues/<名字>/，下一条任务一起交给专家。
* 做完：专家的文字答复发回给同事，新生成的文件也发过去。
"""
import json
import logging
import os
import random
import re
import shutil
import threading
import uuid

from . import notebook, settings, workbuddy
from . import workbuddy_experts as X
from .customer import strip_timestamp

log = logging.getLogger('assistant.colleague')

_RESET_WORDS = ('新任务', '重新开始', '新对话', '换个话题')
_EXIT_WORDS = ('退出', '退出专家', '不找专家了', '用默认')
_LIST_WORDS = ('专家列表', '有哪些专家', '有什么专家', '专家')
_MAX_CHUNK = 1800
# 附在每条任务后面：答复会原样发到微信，要像同事在微信上聊天，不能露出是机器人（2026-12-03 用户要求）
_TONE = ('（说明：这是同事{who}在微信上发来的，你的答复会原样发到微信里，对方以为是在和真人同事聊天。'
         '要求：像同事之间发微信一样，口气自然、简短、口语化；'
         '不要说自己是 AI、机器人、助手、智能体、WorkBuddy 或专家，回复里绝对不能出现「目录」「文件夹」「路径」「工作区」「工具」「命令」「会话」这些字眼；'
         '缺资料就像同事一样直接问（例如「把订单发我一下」），不要解释你去哪里找过；'
         '不要用 Markdown 表格、# 标题、加粗符号；做好的表格或文件直接保存成文件，会自动发给对方，文字里简单说一句做好了就行。）')


MATERIAL_DIRS = ('群资料', '员工群资料')
SHARED_BOOK = '全公司'           # 和 group_at.SHARED 一样：全公司共用的记事本放在这个人名下
_PASSIVE = ('（你在这个员工群里旁听，上面是群里的新消息。只有当有人在问问题、需要帮忙、'
            '或者有你能做的事时才回复，回复会直接发到群里；只是闲聊、打招呼、附和、通知、发资料就不要出声，'
            '这时只输出「不回复」三个字，别的什么都不要写。群里发的资料都会存进「员工群资料」，以后用得上。）')


def is_silent(text):
    t = re.sub(r'[\s。.!！「」"“”]', '', text or '')
    return not t or t in ('不回复', '无需回复', '不需要回复')


def _is_material(path):
    parts = os.path.normpath(path).split(os.sep)
    return any(d in parts for d in MATERIAL_DIRS)


def is_colleague(who):
    return bool(who) and who in settings.get_list('WORK_COLLEAGUE_LIST')


def _safe(name):
    return re.sub(r'[\\/:*?"<>|\s]+', '_', name).strip('._') or 'colleague'


class ColleagueDesk:
    def __init__(self, messenger, state_path=None):
        self.m = messenger
        self.state_path = state_path or os.path.join(settings.work_dir(), 'colleague_tasks.json')
        self._lock = threading.Lock()
        self._who_locks = {}
        self._state = self._load()

    # ------------------------------------------------------------ 状态
    def _load(self):
        try:
            with open(self.state_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
        return {}

    def _save(self):
        try:
            os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
            tmp = self.state_path + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(self._state, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.state_path)
        except Exception as e:
            log.warning('[助理] 保存同事任务状态失败：%s', e)

    def _person(self, who):
        return self._state.setdefault(who, {'expert': '', 'sessions': {}, 'pending_files': []})

    def work_dir(self, who):
        return settings.work_dir('colleagues', _safe(who))

    # ------------------------------------------------------------ 文件
    def add_file(self, who, src, name=''):
        """同事发来的文件/图片：复制进他的工作目录，下一条任务一起交给专家。返回放好的路径。"""
        d = self.work_dir(who)
        os.makedirs(d, exist_ok=True)
        dst = os.path.join(d, os.path.basename(name or src))
        if os.path.abspath(src) != os.path.abspath(dst):
            shutil.copyfile(src, dst)
        with self._lock:
            p = self._person(who)
            if dst not in p['pending_files']:
                p['pending_files'].append(dst)
            self._save()
        return dst

    # ------------------------------------------------------------ 选专家
    def _pick(self, text):
        """开头点名了专家 → (专家, 去掉点名后的话)；没点名 → (None, 原话)。"""
        experts = X.enabled_experts()
        keys = []
        for e in experts:
            for k in {e['name'], e['profession'], e['agent']}:
                if k:
                    keys.append((k, e))
        keys.sort(key=lambda x: -len(x[0]))
        for k, e in keys:
            m = re.match(r'^\s*(?:@|找|让|请|叫|给)?\s*' + re.escape(k) + r'(?:[\s:：,，。!！]+|$)(.*)$',
                         text, re.S)
            if m:
                return e, m.group(1).strip()
        return None, text

    def _current_expert(self, who):
        agent = self._person(who).get('expert') or settings.get('WORKBUDDY_DEFAULT_EXPERT') or ''
        return X.find_expert(agent) if agent else None

    def _list_text(self, who):
        experts = X.enabled_experts()
        if not experts:
            return '现在没有可用的专家（配置页「WorkBuddy 专家」里还没勾选）。'
        cur = self._current_expert(who)
        lines = ['可以找这些专家：']
        for e in experts:
            lines.append(f"- {X.label(e)}" + ('（现在找的是它）' if cur and cur['agent'] == e['agent'] else ''))
        lines.append('开头写「找xx：」就交给它，例如「找跟单文员：把今天的订单整理一下」。说「换个话题」或「退出」就不找这位专家了，回到默认。')
        return '\n'.join(lines)

    def names_expert(self, messages):
        """这批话开头点名了专家（「跟单文员，……」）：交给专家，不当定时任务。"""
        text = '\n'.join(t for t in (strip_timestamp(m or '').strip() for m in messages) if t)
        try:
            return self._pick(text)[0] is not None
        except Exception:
            return False

    # ------------------------------------------------------------ 处理
    def handle(self, who, messages, reply=None, speaker=None, context='', files=(), passive=False):
        """who：记对话的人（群里@机器人时是全公司共用的 SHARED）。
        reply(text) / reply_file(path)：回话发到哪里，不传就私聊回给 who（群里传发回群并@人的）。
        speaker：真正说话的人（写进口气说明）；context / files：群里最近的聊天和图片文件，给专家参考。
        passive：员工群旁听——不认「换个话题」「专家列表」这类口令、不回「稍等」，
        专家答「不回复」就什么都不发（2026-12-04 用户要求：有人问问题、有事要做才回）。"""
        with self._lock:
            lock = self._who_locks.setdefault(who, threading.Lock())
        with lock:                       # 同一位同事的任务按顺序做
            self._handle(who, messages, reply, speaker or who, context, list(files or ()), passive)

    def _handle(self, who, messages, reply=None, speaker=None, context='', extra_files=(), passive=False):
        out = reply or _PrivateReply(self.m, who)
        speaker = speaker or who
        # bot.py 会在每条消息前加「[2026-12-03 Thursday 22:52:26] 」，不去掉的话点名专家认不出来
        msgs = [strip_timestamp(m or '').strip() for m in messages]
        text = '\n'.join(m for m in msgs if m).strip()
        p = self._person(who)
        if passive:
            return self._run(who, p, text, out, speaker, context, extra_files, passive=True)
        if text in _LIST_WORDS:
            out.text(self._list_text(who))
            return
        if text in _RESET_WORDS or text in _EXIT_WORDS:
            # 只说「换个话题」「退出专家」：不再找之前点名的专家，回到默认，所有对话从头开始
            # （2026-12-03 用户：没选默认专家，说「换个话题」却还是跟单文员）
            with self._lock:
                p['expert'] = ''
                p['sessions'] = {}
                self._save()
            d = self._current_expert(who)
            out.text('好的，换个新话题。' + (f'接下来交给{d["name"]}。' if d else ''))
            return
        if self._note_command(who, text, out, speaker):
            return
        expert, rest = self._pick(text)
        if expert:
            with self._lock:
                p['expert'] = expert['agent']
                self._save()
        else:
            expert = self._current_expert(who)
        key = expert['agent'] if expert else '_default'
        name = expert['name'] if expert else 'WorkBuddy'
        if expert and rest in _RESET_WORDS:      # 「跟单文员，新任务」：还找它，只是对话从头开始
            with self._lock:
                p['sessions'].pop(key, None)
                self._save()
            out.text(f'好的，和{name}开始新的对话。')
            return
        files = [f for f in p.get('pending_files', []) if os.path.exists(f)]
        if not rest and not files and not extra_files:
            if expert:
                out.text(f'好的，接下来的事交给{name}，请说具体要做什么。')
            return
        return self._run(who, p, rest, out, speaker, context, extra_files, expert=expert)

    # ------------------------------------------------------------ 记事本（2026-12-05 用户要求）
    def _books(self, who):
        """(这个人的记事本, 公司记事本)；本来就是全公司的（群里 @、员工群）时公司那本是 None。"""
        own = notebook.path(self.work_dir(who))
        shared = notebook.path(self.work_dir(SHARED_BOOK))
        return own, (None if os.path.abspath(own) == os.path.abspath(shared) else shared)

    def _note_command(self, who, text, out, speaker):
        cmd = notebook.command(text)
        if not cmd:
            return False
        act, to_shared, arg = cmd
        own, shared = self._books(who)
        book = (shared or own) if to_shared else own
        title = '公司记事本' if (to_shared or shared is None) else '你的记事本'
        if act == 'list':
            msg = notebook.list_text(book, title)
            if not to_shared and shared and notebook.entries(shared):
                msg += f'\n（公司记事本还有 {len(notebook.entries(shared))} 条，发「公司记事本」看）'
            out.text(msg)
        elif act == 'del':
            gone = notebook.remove(book, arg)
            out.text(f'好，{title}第 {arg} 条删掉了：{notebook._content(gone)}' if gone
                     else f'{title}里没有第 {arg} 条，发「{"公司记事本" if title == "公司记事本" else "记事本"}」看看。')
        else:
            by = speaker if book != own or shared is None else ''
            n = notebook.add(book, arg, by=by)
            out.text(f'好，记下了（{title}第 {n} 条）')
        log.info('[助理] %s 记事本：%s %s', speaker, act, (arg if act != 'list' else title))
        return True

    def _save_notes(self, who, notes, speaker):
        own, shared = self._books(who)
        for to_shared, body in notes:
            book = (shared or own) if to_shared else own
            by = speaker if book != own or shared is None else ''
            n = notebook.add(book, body, by=by)
            log.info('[助理] 专家记下（%s 第 %d 条）：%s', '公司' if book != own else who, n, body[:60])

    def _run(self, who, p, rest, out, speaker, context, extra_files, expert=None, passive=False):
        if expert is None:
            expert = self._current_expert(who)
        key = expert['agent'] if expert else '_default'
        name = expert['name'] if expert else 'WorkBuddy'
        files = [] if passive else [f for f in p.get('pending_files', []) if os.path.exists(f)]
        sid = p['sessions'].get(key)
        resume = bool(sid)
        if not sid:
            sid = str(uuid.uuid4())
        prompt = rest or '请看我刚发的文件。'
        if files:
            prompt += '\n\n我刚发来的文件（在你的工作目录里）：\n' + '\n'.join(
                f'- {os.path.basename(f)}' for f in files)
        if context:
            prompt += '\n\n' + context
        own, shared = self._books(who)
        block = notebook.prompt_block(own, shared, copy_to=self.work_dir(who),
                                      own_title='记事本' if shared else '公司记事本')
        if block:
            prompt += '\n\n' + block
        prompt += '\n\n' + notebook.NOTE_HINT.format(shared=notebook.SHARED_HINT if shared else '；')
        prompt += '\n\n' + _TONE.format(who=speaker)
        if passive:
            prompt += '\n\n' + _PASSIVE

        # COLLEAGUE_ACK_AFTER_SECONDS（40）秒内做完就直接回结果；做得久（或要排队）才先回一句「稍等」（2026-12-03 用户要求，不提 WorkBuddy/专家）
        acked = threading.Event()

        def ack():
            if not acked.is_set():
                acked.set()
                # 每次随机挑一句，同一个人不老收到一模一样的话（2026-12-03 用户选的）
                pool = [s.strip() for s in settings.get_list('COLLEAGUE_ACK_MESSAGES') if str(s).strip()]
                if pool:
                    # 群里：「稍等」也 @ 他，但不占掉 @，真正的答复还要再 @ 一次（2026-12-04 用户要求）
                    getattr(out, 'ack', out.text)(random.choice(pool))

        try:
            ack_after = float(settings.get('COLLEAGUE_ACK_AFTER_SECONDS') or 0)
        except (TypeError, ValueError):
            ack_after = 40.0
        timer = threading.Timer(max(0.0, ack_after), ack)
        timer.daemon = True
        if passive or ack_after <= 0:     # 0 = 从不先回「稍等」
            acked.set()                  # 旁听不回「稍等」
        else:
            timer.start()
        log.info('[助理] 同事 %s 的任务交给 %s：%s', who, name, prompt[:60])
        try:
            res = workbuddy.run_task(prompt, self.work_dir(who), on_queued=lambda ahead: ack(),
                                     expert=expert['agent'] if expert else None,
                                     session_id=sid, resume=resume)
        except workbuddy.WorkBuddyError as e:
            log.warning('[助理] 同事 %s 的任务没做成：%s', who, e)
            if not passive:
                out.text(f'这个没弄好，麻烦再发一次试试（{e}）')
            return
        finally:
            timer.cancel()
            acked.set()                  # 已经出结果，晚到的定时器不再说「稍等」
        with self._lock:
            p['sessions'][key] = sid
            p['pending_files'] = []
            self._save()
        reply, notes = notebook.take_notes((res.get('text') or '').strip())
        if notes:
            try:
                self._save_notes(who, notes, speaker)
            except Exception as e:
                log.warning('[助理] 写记事本失败：%s', e)
            if not reply and not passive:
                reply = '好，记下了'
        if passive and is_silent(reply):
            log.info('[助理] %s：专家看过新消息，不用回', speaker)
            return
        for i in range(0, len(reply), _MAX_CHUNK):
            out.text(reply[i:i + _MAX_CHUNK])
        for f in res.get('files') or []:
            # 群聊天的存档（群资料、员工群资料）是机器人自己放的，不是专家做的成品
            if f in files or f in extra_files or _is_material(f) \
                    or os.path.basename(f) in (notebook.NAME, notebook.SHARED_COPY):
                continue
            out.file(f)


class _PrivateReply:
    """默认：私聊回给同事本人。"""
    def __init__(self, m, who):
        self.m, self.who = m, who

    def text(self, t):
        return self.m.send_text(self.who, t)

    def file(self, path):
        return self.m.send_file(self.who, path)
