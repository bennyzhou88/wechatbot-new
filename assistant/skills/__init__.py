# -*- coding: utf-8 -*-
"""技能库：每个子目录一个技能，随业务逐步补充。

一个技能目录长这样：

    skills/excel_template/
        SKILL.md   —— 开头是 frontmatter（name / description），正文是做事的步骤与注意事项，
                      智能体需要时调用 load_skill 读正文（不常用的技能不占上下文）
        tools.py   —— 可选。定义 TOOLS 列表，每项是一个可被模型调用的函数：
                      {"name", "description", "parameters"(JSON Schema), "handler"}
                      handler(ctx, **参数) -> str（返回给模型看的结果）

新增技能：复制一个目录改名，改 SKILL.md 和 tools.py 即可，不用动框架代码。
很多技能只需要 SKILL.md（纯流程/话术），复用内置工具就能完成。
"""
import importlib.util
import logging
import os
import re

log = logging.getLogger('assistant.skills')

SKILLS_DIR = os.path.dirname(os.path.abspath(__file__))
_FRONT = re.compile(r'^---\s*\n(.*?)\n---\s*\n?(.*)$', re.S)


class Skill:
    def __init__(self, name, description, instructions, tools, path):
        self.name = name
        self.description = description
        self.instructions = instructions
        self.tools = tools          # [{"name","description","parameters","handler"}]
        self.path = path


def _parse_skill_md(text, fallback_name):
    meta, body = {}, text
    m = _FRONT.match(text)
    if m:
        body = m.group(2)
        for line in m.group(1).splitlines():
            if ':' in line:
                k, v = line.split(':', 1)
                meta[k.strip()] = v.strip()
    return meta.get('name') or fallback_name, meta.get('description', ''), body.strip()


def _load_tools(skill_dir, skill_name):
    path = os.path.join(skill_dir, 'tools.py')
    if not os.path.exists(path):
        return []
    spec = importlib.util.spec_from_file_location(f'assistant_skill_{skill_name}_tools', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    tools = list(getattr(mod, 'TOOLS', []) or [])
    for t in tools:
        for key in ('name', 'description', 'parameters', 'handler'):
            if key not in t:
                raise ValueError(f'技能 {skill_name} 的工具缺少字段 {key}')
    return tools


def load_skills(base_dir=SKILLS_DIR):
    skills = []
    for entry in sorted(os.listdir(base_dir)):
        d = os.path.join(base_dir, entry)
        md = os.path.join(d, 'SKILL.md')
        if not os.path.isdir(d) or not os.path.exists(md) or entry.startswith(('_', '.')):
            continue
        try:
            with open(md, 'r', encoding='utf-8') as f:
                name, desc, body = _parse_skill_md(f.read(), entry)
            skills.append(Skill(name, desc, body, _load_tools(d, entry), d))
        except Exception as e:
            log.error('加载技能 %s 失败（已跳过）: %s', entry, e)
    return skills
