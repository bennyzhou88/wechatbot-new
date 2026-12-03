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
import re
import shutil
import threading
import uuid

from . import settings, workbuddy
from . import workbuddy_experts as X

log = logging.getLogger('assistant.colleague')

_RESET_WORDS = ('新任务', '重新开始', '新对话', '换个话题')
_LIST_WORDS = ('专家列表', '有哪些专家', '有什么专家', '专家')
_MAX_CHUNK = 1800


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
        lines.append('开头写「找xx：」就交给它，例如「找跟单文员：把今天的订单整理一下」。说「新任务」开始新的对话。')
        return '\n'.join(lines)

    # ------------------------------------------------------------ 处理
    def handle(self, who, messages):
        with self._lock:
            lock = self._who_locks.setdefault(who, threading.Lock())
        with lock:                       # 同一位同事的任务按顺序做
            self._handle(who, messages)

    def _handle(self, who, messages):
        text = '\n'.join(m.strip() for m in messages if m and m.strip()).strip()
        p = self._person(who)
        if text in _LIST_WORDS:
            self.m.send_text(who, self._list_text(who))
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
        if rest in _RESET_WORDS or text in _RESET_WORDS:
            with self._lock:
                p['sessions'].pop(key, None)
                self._save()
            self.m.send_text(who, f'好的，和{name}开始新的对话。')
            return
        files = [f for f in p.get('pending_files', []) if os.path.exists(f)]
        if not rest and not files:
            if expert:
                self.m.send_text(who, f'好的，接下来的事交给{name}，请说具体要做什么。')
            return
        sid = p['sessions'].get(key)
        resume = bool(sid)
        if not sid:
            sid = str(uuid.uuid4())
        prompt = rest or '请看我刚发的文件。'
        if files:
            prompt += '\n\n我刚发来的文件（在你的工作目录里）：\n' + '\n'.join(
                f'- {os.path.basename(f)}' for f in files)
        prompt += ('\n\n（这是同事' + who + '通过微信发来的。你的答复会原样发到微信里：'
                   '用简短的纯文字，不要用 Markdown 表格和 # 标题；成品做成文件放在工作目录里。）')

        def on_queued(ahead):
            self.m.send_text(who, f'前面还有 {ahead} 个任务在做，你的已经排上队了，做完马上发你。')

        if not workbuddy.busy():
            self.m.send_text(who, f'收到，交给{name}处理，做好发你。')
        log.info('[助理] 同事 %s 的任务交给 %s：%s', who, name, prompt[:60])
        try:
            res = workbuddy.run_task(prompt, self.work_dir(who), on_queued=on_queued,
                                     expert=expert['agent'] if expert else None,
                                     session_id=sid, resume=resume)
        except workbuddy.WorkBuddyError as e:
            log.warning('[助理] 同事 %s 的任务没做成：%s', who, e)
            self.m.send_text(who, f'这个没做成：{e}')
            return
        with self._lock:
            p['sessions'][key] = sid
            p['pending_files'] = []
            self._save()
        reply = (res.get('text') or '').strip()
        for i in range(0, len(reply), _MAX_CHUNK):
            self.m.send_text(who, reply[i:i + _MAX_CHUNK])
        for f in res.get('files') or []:
            if f in files:
                continue
            self.m.send_file(who, f)
