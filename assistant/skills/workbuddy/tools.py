# -*- coding: utf-8 -*-
"""把重型任务交给 WorkBuddy（codebuddy 命令行）执行。"""
from assistant import workbuddy


def workbuddy_task(ctx, task, input_files=None, title=''):
    files = []
    for f in input_files or []:
        files.append(ctx.resolve_file(f))
    task_dir = workbuddy.new_task_dir()

    def on_queued(ahead):
        ctx.messenger.send_text(ctx.leader, f'前面还有 {ahead} 个任务在做，这个已经排上队了，做完马上发您。')

    if not workbuddy.busy():
        ctx.messenger.send_text(ctx.leader, f'收到，{title or "这个任务"}正在处理，可能要几分钟，做好了发您。')
    try:
        res = workbuddy.run_task(task, task_dir, input_files=files, on_queued=on_queued)
    except workbuddy.WorkBuddyError as e:
        return f'WorkBuddy 没做成：{e}'
    out = res['files']      # 只含新生成/改动过的文件，复制进去的输入文件不算
    for p in out:
        ctx.allow_file(p)
    lines = [f'WorkBuddy 的答复：\n{res["text"][:3000]}']
    if out:
        lines.append('生成的文件（可以用 send_file_to_leader 发给领导）：')
        lines += [f'- {p}' for p in out]
    else:
        lines.append('没有生成任何文件。')
    return '\n'.join(lines)


TOOLS = [
    {
        'name': 'workbuddy_task',
        'description': ('把重型任务交给 WorkBuddy 执行：做 PPT、做图、处理复杂文件、写长文档等。'
                        '会先自动告诉领导"正在处理"，可能要几分钟；完成后返回它的说明和生成的文件路径。'),
        'parameters': {'type': 'object', 'properties': {
            'task': {'type': 'string', 'description': '完整、具体的任务说明（要什么成品、格式、内容要点）'},
            'input_files': {'type': 'array', 'items': {'type': 'string'},
                            'description': '需要用到的文件路径（领导发来的附件或工作目录里的文件）'},
            'title': {'type': 'string', 'description': '任务简称，比如"产品介绍 PPT"'}},
            'required': ['task']},
        'handler': workbuddy_task,
    },
]
