# -*- coding: utf-8 -*-
"""看懂客户发来的图片、表情、文件，变成一句文字给应答 AI 用（2026-12-03 用户要求）。

* 表情：客户发「Hello」表情是在打招呼，要按意思回，不要回「收到你的表情」。
* 图片：识图模型说出内容；快递单、物流面单、快递单号截图 → 标成「[快递单…]」。
* PDF 文件 → 标成「[PDF文件 …]」。
  快递单 / PDF 机器人只回 CUSTOMER_RECEIPT_REPLY（默认「收到，谢谢」），见 is_receipt()。

识图用配置页「图片/表情包识别配置」里的地址、Key、模型（MOONSHOT_*），OpenAI 兼容接口。
识不出来（没配、出错、超时、表情加密取不到图）就退回原来的「[表情]」「[图片]」。
"""
import base64
import io
import logging
import os
import re

from . import settings

log = logging.getLogger('assistant.media')

RECEIPT_MARKS = ('[快递单', '[PDF文件')

_VISION_PROMPT = (
    '这是微信聊天里客户发来的{kind}。请用一句话（不超过 30 个字）说出它的内容或想表达的意思。\n'
    '规则：\n'
    '1. 表情包/动图：图上有字就照抄那几个字（比如「Hello」「谢谢老板」）；没有字就说出它想表达的意思，'
    '比如「打招呼」「表示感谢」「开心」「疑问」「好的/OK」。\n'
    '2. 如果是快递单、物流面单、快递单号或物流信息的截图，只输出：快递单\n'
    '3. 其它图片：简单说出图里是什么（比如「一罐奶粉的照片」「商品价格截图」）。\n'
    '只输出那一句话，不要解释。'
)


_LANG_TAGS = re.compile(r'^(default|zh(_[a-z]{2})?|en(_[a-z]{2})?|[a-z]{2}(_[a-z]{2})?)$', re.I)


def _pb_strings(data, depth=0):
    """极简 protobuf 解析：把所有能按 UTF-8 解开的字符串按出现顺序取出来（嵌套的也取）。"""
    out = []
    i, n = 0, len(data)
    try:
        while i < n:
            key = 0
            shift = 0
            while True:
                b = data[i]; i += 1
                key |= (b & 0x7f) << shift; shift += 7
                if b < 0x80:
                    break
            wt = key & 7
            if wt == 0:
                while data[i] & 0x80:
                    i += 1
                i += 1
            elif wt == 2:
                ln = 0
                shift = 0
                while True:
                    b = data[i]; i += 1
                    ln |= (b & 0x7f) << shift; shift += 7
                    if b < 0x80:
                        break
                chunk = data[i:i + ln]
                i += ln
                if len(chunk) != ln:
                    return out
                inner = _pb_strings(chunk, depth + 1) if depth < 4 else []
                if inner:
                    out += inner
                else:
                    try:
                        s = chunk.decode('utf-8')
                        if s.strip() and s.isprintable():
                            out.append(s.strip())
                    except UnicodeDecodeError:
                        pass
            elif wt == 1:
                i += 8
            elif wt == 5:
                i += 4
            else:
                return out
    except IndexError:
        pass
    return out


def emoji_caption(xml):
    """表情自带的文字。微信把它放在 <emoji> 的 emojiattr 或 desc 属性里（base64 的 protobuf），
    比如「早」「恭喜发财」「这就叫做专业」。没有返回 ''。"""
    xml = xml.decode('utf-8', 'ignore') if isinstance(xml, bytes) else str(xml or '')
    for attr in ('emojiattr', 'desc'):
        m = re.search(attr + r'\s*=\s*"([^"]+)"', xml)
        if not m:
            continue
        try:
            raw = base64.b64decode(m.group(1) + '=' * (-len(m.group(1)) % 4))
        except Exception:
            continue
        texts = [s for s in _pb_strings(raw) if not _LANG_TAGS.match(s)]
        if texts:
            return texts[0][:40]
    return ''


def _emoji_xml(msg):
    for getter in (lambda: msg._full_row(), lambda: getattr(msg, '_row', None)):
        try:
            row = getter()
        except Exception:
            row = None
        if isinstance(row, dict):
            c = row.get('content') or row.get('message_content') or ''
            if c:
                return c
    return ''


def api_base(url):
    """接口地址可能填成了完整的 …/chat/completions，去掉，只留到 /v1 这一级。"""
    base = str(url or '').strip().rstrip('/')
    return re.sub(r'/chat/completions$', '', base).rstrip('/')


def is_receipt(text):
    """这条是快递单 / PDF：只需回「收到，谢谢」。"""
    t = (text or '').strip()
    return any(t.startswith(m) for m in RECEIPT_MARKS)


def receipt_reply():
    return str(settings.get('CUSTOMER_RECEIPT_REPLY') or '').strip()


def _to_png_bytes(path):
    """动图取第一帧、webp 等转成 PNG；没装 PIL 就原样读。返回 (bytes, mime)。"""
    with open(path, 'rb') as f:
        data = f.read()
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        im.seek(0)
        im = im.convert('RGB')
        im.thumbnail((768, 768))
        buf = io.BytesIO()
        im.save(buf, format='PNG')
        return buf.getvalue(), 'image/png'
    except Exception:
        if data[:2] == b'\xff\xd8':
            return data, 'image/jpeg'
        return data, 'image/png'


def describe_image(path, kind='图片'):
    """调识图模型说出图片意思。返回一句话；不可用/出错返回 ''。"""
    if not settings.get('CUSTOMER_MEDIA_VISION'):
        return ''
    base = api_base(settings.get('MOONSHOT_BASE_URL'))
    key = str(settings.get('MOONSHOT_API_KEY') or '').strip()
    model = str(settings.get('MOONSHOT_MODEL') or '').strip()
    if not (base and model and path and os.path.exists(path)):
        return ''
    try:
        import requests
        data, mime = _to_png_bytes(path)
        img = f'data:{mime};base64,' + base64.b64encode(data).decode()
        payload = {'model': model, 'temperature': 0.2, 'max_tokens': 80, 'stream': False,
                   'messages': [{'role': 'user', 'content': [
                       {'type': 'text', 'text': _VISION_PROMPT.format(kind=kind)},
                       {'type': 'image_url', 'image_url': {'url': img}}]}]}
        headers = {'Content-Type': 'application/json'}
        if key:
            headers['Authorization'] = f'Bearer {key}'
        timeout = max(3.0, settings.get_float('CUSTOMER_MEDIA_VISION_TIMEOUT_SECONDS'))
        resp = requests.post(base + '/chat/completions', json=payload, headers=headers, timeout=timeout)
        if resp.status_code != 200:
            log.warning('[助理] 识图失败 HTTP %s：%s', resp.status_code, (resp.text or '')[:150])
            return ''
        msg = resp.json()['choices'][0]['message']
        text = (msg.get('content') or '').strip()
    except Exception as e:
        log.warning('[助理] 识图失败：%s', e)
        return ''
    if '</think>' in text:
        text = text.split('</think>', 1)[1].strip()
    text = text.splitlines()[0].strip().strip('"“”「」。') if text else ''
    return text[:60]


def read_message(msg, save_dir=None):
    """把一条图片/表情/文件消息变成文字。返回 None 表示不是这几类（调用方用原内容）。"""
    return read_media(msg, save_dir)[0]


def read_media(msg, save_dir=None):
    """返回 (文字, 本地文件路径)。文字 None = 不是图片/表情/文件；路径 None = 取不到原件。

    路径用来把原件转给值班同事（群里的图片以前只转了文字「[图片]」）。
    """
    kind = getattr(msg, 'type', '')
    if kind == 'file':
        name = ''
        path = None
        try:
            name = msg.file_name() or ''
        except Exception:
            pass
        try:
            path = msg.local_file_path()
        except Exception:
            path = None
        if name.lower().endswith('.pdf'):
            return f'[PDF文件 {name}]', path
        return (f'[文件 {name}]' if name else '[文件]'), path
    if kind not in ('image', 'emotion'):
        return None, None
    label = '表情' if kind == 'emotion' else '图片'
    if kind == 'emotion':
        # 先用表情自带的文字（会话列表里「[动画表情] 在吗」的「在吗」），不用识图
        caption = emoji_caption(_emoji_xml(msg))
        if caption:
            log.info('[助理] 表情自带文字：%s', caption)
            return f'[表情：{caption}]', None
    path = None
    try:
        if kind == 'image':
            path = msg.download()
        else:
            from wxbot import _download_emoji
            path = _download_emoji(msg._full_row(), save_dir or settings.work_dir('customer_media'),
                                   getattr(msg, 'local_id', 'x'))
    except Exception as e:
        log.warning('[助理] 取%s原图失败：%s', label, e)
    if not path:
        return f'[{label}]', None
    desc = describe_image(path, '表情包' if kind == 'emotion' else '图片')
    if not desc:
        return f'[{label}]', path
    if re.fullmatch(r'[\[【(（]?快递单[\]】)）]?.*', desc) or desc.startswith('快递单'):
        log.info('[助理] 识图：这是快递单')
        return '[快递单图片]', path
    log.info('[助理] 识图：%s → %s', label, desc)
    return f'[{label}：{desc}]', path

