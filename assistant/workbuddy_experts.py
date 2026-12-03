# -*- coding: utf-8 -*-
"""WorkBuddy 里「召唤」出来的专家（2026-12-03 用户要求：配置页可以选专家，任务交给选中的专家做）。

WorkBuddy 桌面版把召唤过的专家记在
    ~/.workbuddy/storage/<用户>/global/expert.json   （{"recents": [...]}）
每个专家其实是一个 CodeBuddy 插件目录（localPath，里面有 agents/<agentName>.md）。
命令行调用：codebuddy -p --plugin-dir <localPath> --agent <agentName>
（2026-12-03 本机实测「会议纪要整理」可用；agent 名写错时 codebuddy 不报错，会悄悄用默认身份，
所以这里先核对插件目录里确实有这个 agent 再用。）

纯读文件，不改 WorkBuddy 的任何东西。
"""
import glob
import json
import logging
import os

from . import settings

log = logging.getLogger('assistant.workbuddy')


def workbuddy_home():
    custom = str(settings.get('WORKBUDDY_HOME') or '').strip()
    return custom or os.path.join(os.path.expanduser('~'), '.workbuddy')


def _expert_files(home):
    pattern = os.path.join(home, 'storage', '*', 'global', 'expert.json')
    files = glob.glob(pattern)
    files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return files


def _agent_file(path, agent):
    p = os.path.join(path or '', 'agents', f'{agent}.md')
    return p if os.path.isfile(p) else ''


def list_experts(home=None):
    """召唤过的专家，按最近使用排序。

    每项：{'agent': 英文名（唯一标识）, 'name': 显示名, 'profession': 职业, 'path': 插件目录,
          'type': 'agent' / 'team', 'usable': 本机能不能直接调用, 'note': 不能用的原因}
    """
    home = home or workbuddy_home()
    out, seen = [], set()
    for f in _expert_files(home):
        try:
            with open(f, 'r', encoding='utf-8') as fh:
                data = json.load(fh)
        except Exception as e:
            log.warning('[助理] 读 WorkBuddy 专家列表失败（%s）：%s', f, e)
            continue
        recents = data.get('recents') if isinstance(data, dict) else data
        for x in recents or []:
            if not isinstance(x, dict):
                continue
            agent = str(x.get('agentName') or '').strip()
            if not agent or agent in seen:
                continue
            seen.add(agent)
            path = str(x.get('localPath') or '').strip()
            etype = str(x.get('expertType') or 'agent')
            note = ''
            if not _agent_file(path, agent):
                note = '本机找不到这个专家的文件（先在 WorkBuddy 里打开一次这个专家）'
            elif etype == 'team':
                note = '专家团（多个专家协作），还没测试过'
            name = str(x.get('assistantDisplayName') or x.get('name') or agent).strip()
            out.append({'agent': agent, 'name': name,
                        'profession': str(x.get('profession') or x.get('assistantProfession') or '').strip(),
                        'path': path, 'type': etype,
                        'usable': bool(_agent_file(path, agent)), 'note': note})
    return out


def enabled_experts(home=None):
    """配置页勾选了的、本机能用的专家。"""
    chosen = settings.get_list('WORKBUDDY_EXPERTS')
    return [e for e in list_experts(home) if e['agent'] in chosen and e['usable']]


def find_expert(key, home=None):
    """按英文名、显示名或职业找一个已勾选的专家；找不到返回 None。"""
    key = str(key or '').strip()
    if not key:
        return None
    experts = enabled_experts(home)
    for field in ('agent', 'name', 'profession'):
        for e in experts:
            if e[field] == key:
                return e
    for e in experts:
        if key in e['name'] or key in e['profession']:
            return e
    return None


def label(e):
    if e['profession'] and e['profession'] != e['name']:
        return f"{e['name']}（{e['profession']}）"
    return e['name']
