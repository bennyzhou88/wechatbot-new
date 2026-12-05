# -*- coding: utf-8 -*-
"""模型服务商库（配置页「模型服务商」，2026-12-04 用户要求，v2026.12.4.7）。

* 服务商（名字、接口地址、Key、模型列表）存在 config.py 的 MODEL_PROVIDERS。
* 「从 Cherry Studio 导入」：读本机 Cherry Studio 的数据库（%APPDATA%\\CherryStudio\\Data\\cherrystudio.sqlite，
  复制一份再读，不动原文件），把填了 Key 的服务商、它们的模型一次搬进来。
* 「刷新模型」：调 GET {地址}/models 抓最新列表；抓不到保留原来的。
* 「用在哪里」：把选好的服务商 + 模型写进原来那几组配置（Chat 模型、图片识别、辅助模型、联网搜索），
  机器人的代码不用改，重启生效。
所有接口都是 OpenAI 兼容格式（/chat/completions、/models）。
"""
import json
import os
import re
import shutil
import sqlite3
import tempfile

# Cherry Studio 内置服务商 → OpenAI 兼容地址（来自 Cherry Studio 2.2.6 安装包里写的地址）
PRESET_URLS = {
    'silicon': 'https://api.siliconflow.cn/v1',
    'zhipu': 'https://open.bigmodel.cn/api/paas/v4',
    'doubao': 'https://ark.cn-beijing.volces.com/api/v3',
    'modelscope': 'https://api-inference.modelscope.cn/v1',
    'cherryin': 'https://open.cherryin.net/v1',
    'deepseek': 'https://api.deepseek.com',
    'moonshot': 'https://api.moonshot.cn/v1',
    'openai': 'https://api.openai.com/v1',
    'dashscope': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
    'openrouter': 'https://openrouter.ai/api/v1',
    'gemini': 'https://generativelanguage.googleapis.com/v1beta/openai',
    'google': 'https://generativelanguage.googleapis.com/v1beta/openai',
}

PRESET_NAMES = {
    'silicon': '硅基流动', 'zhipu': '智谱开放平台', 'doubao': '豆包（火山引擎 Ark）',
    'modelscope': 'ModelScope 魔搭', 'cherryin': 'CherryIN', 'deepseek': 'DeepSeek',
    'moonshot': '月之暗面 Kimi', 'openai': 'OpenAI', 'dashscope': '阿里云百炼',
    'openrouter': 'OpenRouter', 'gemini': 'Google', 'google': 'Google',
}

# 手动添加时可以直接选的常用服务商
SUGGESTIONS = [
    {'name': 'AMD Radeon', 'base_url': 'https://developer.amd.com.cn/radeon/api/v1'},
    {'name': 'WeAPIs（联网搜索）', 'base_url': 'https://vg.v1api.cc/v1'},
    {'name': '硅基流动', 'base_url': PRESET_URLS['silicon']},
    {'name': '智谱开放平台', 'base_url': PRESET_URLS['zhipu']},
    {'name': '豆包（火山引擎 Ark）', 'base_url': PRESET_URLS['doubao']},
    {'name': 'ModelScope 魔搭', 'base_url': PRESET_URLS['modelscope']},
    {'name': 'CherryIN', 'base_url': PRESET_URLS['cherryin']},
    {'name': 'Google', 'base_url': PRESET_URLS['google']},
    {'name': 'DeepSeek', 'base_url': PRESET_URLS['deepseek']},
    {'name': '月之暗面 Kimi', 'base_url': PRESET_URLS['moonshot']},
    {'name': '阿里云百炼', 'base_url': PRESET_URLS['dashscope']},
    {'name': 'OpenRouter', 'base_url': PRESET_URLS['openrouter']},
]

# 配置页里原来那几组模型配置：用途 → (地址键, Key 键, 模型键, 给人看的名字)
SLOTS = {
    'chat': ('DEEPSEEK_BASE_URL', 'DEEPSEEK_API_KEY', 'MODEL', 'Chat 模型（AI 应答、领导助理、定时解析）'),
    'vision': ('MOONSHOT_BASE_URL', 'MOONSHOT_API_KEY', 'MOONSHOT_MODEL', '图片/表情识别（要选能看图的模型）'),
    'ack': ('CUSTOMER_ACK_BASE_URL', 'CUSTOMER_ACK_API_KEY', 'CUSTOMER_ACK_MODEL', '客服应答模型（客户私聊、客户群里机器人回的那一句）'),
    'memory': ('GROUP_MEMORY_BASE_URL', 'GROUP_MEMORY_API_KEY', 'GROUP_MEMORY_MODEL', '档案整理模型（客户群记忆）'),
    'assistant': ('ASSISTANT_BASE_URL', 'ASSISTANT_API_KEY', 'ASSISTANT_MODEL', '辅助模型'),
    'online': ('ONLINE_BASE_URL', 'ONLINE_API_KEY', 'ONLINE_MODEL', '联网搜索'),
    'embed': ('VL_EMBED_BASE_URL', 'VL_EMBED_API_KEY', 'VL_EMBED_MODEL',
              '陪聊记忆（文本向量，选 embedding 模型，如 BAAI/bge-m3）'),
}

_EMBED_HINT = re.compile(r'(embed|bge|m3e|gte-|e5-|text2vec|jina-emb)', re.I)


def is_embedding(model_id):
    """模型名看起来是文本向量模型吗。"""
    s = str(model_id or '')
    return bool(_EMBED_HINT.search(s)) and 'rerank' not in s.lower()

_VISION_HINT = re.compile(r'(vl\b|vl-|-vl|vision|4v|4\.1v|4\.5v|omni|gemini|gpt-4o|gpt-4\.1|gpt-5|qvq|'
                          r'kimi-latest|moonshot-v1-[0-9]+k-vision|doubao-seed|doubao-1[-.]5-vision|'
                          r'glm-4\.[0-9]+v|ui-tars|llava|internvl|minicpm-v|step-1v|claude)', re.I)


def guess_vision(model_id):
    """模型名看起来能看图吗（接口不告诉我们，只能按名字猜；Cherry Studio 里标过的以它为准）。"""
    return bool(_VISION_HINT.search(str(model_id or '')))


def norm_url(url):
    url = str(url or '').strip().rstrip('/')
    for tail in ('/chat/completions', '/models'):
        if url.endswith(tail):
            url = url[:-len(tail)].rstrip('/')
    return url


def mask_key(key):
    key = str(key or '')
    if not key:
        return ''
    if len(key) <= 10:
        return '*' * len(key)
    return key[:4] + '*' * 8 + key[-4:]


def slug(text):
    s = re.sub(r'[^0-9A-Za-z]+', '-', str(text or '')).strip('-').lower()
    return s or 'p'


# ------------------------------------------------------------------ Cherry Studio
def cherry_db_path():
    base = os.environ.get('APPDATA') or os.path.expanduser('~')
    return os.path.join(base, 'CherryStudio', 'Data', 'cherrystudio.sqlite')


def _endpoint_url(endpoints, preset, pid):
    """Cherry Studio 的 endpoint_configs → OpenAI 兼容地址；认不出返回 ''。"""
    try:
        ep = json.loads(endpoints or '{}')
    except Exception:
        ep = {}
    urls = {}
    for k, v in (ep.items() if isinstance(ep, dict) else []):
        if isinstance(v, dict):
            v = v.get('baseUrl') or v.get('apiHost') or v.get('url') or ''
        if isinstance(v, str) and v.startswith('http'):
            urls[k] = v.strip().rstrip('/')
    for k in ('openai-chat-completions', 'openai-responses', 'openai'):
        if urls.get(k):
            u = urls[k]
            if not u.split('://', 1)[1].partition('/')[2]:
                u += '/v1'                       # Cherry 存的是域名，自己补 /v1
            return u
    for k, u in urls.items():
        if 'generativelanguage.googleapis.com' in u:
            return PRESET_URLS['google']
    return PRESET_URLS.get(preset or '') or PRESET_URLS.get(pid or '') or ''


def read_cherry(path=None):
    """读 Cherry Studio 里填了 Key 的服务商。返回 (服务商列表, 说明)。"""
    path = path or cherry_db_path()
    if not os.path.exists(path):
        return [], '这台电脑上没找到 Cherry Studio 的数据（%s）。' % path
    tmp = tempfile.mkdtemp(prefix='cherry_')
    try:
        for ext in ('', '-wal', '-shm'):
            if os.path.exists(path + ext):
                shutil.copyfile(path + ext, os.path.join(tmp, 'c.sqlite' + ext))
        con = sqlite3.connect(os.path.join(tmp, 'c.sqlite'))
        try:
            rows = con.execute('select provider_id, preset_provider_id, name, endpoint_configs, api_keys, '
                               'is_enabled from user_provider order by order_key').fetchall()
            out, skipped = [], []
            for pid, preset, name, endpoints, keys, enabled in rows:
                try:
                    keys = json.loads(keys or '[]')
                except Exception:
                    keys = []
                key = ''
                for k in keys if isinstance(keys, list) else []:
                    if isinstance(k, dict) and k.get('key') and k.get('isEnabled', True):
                        key = str(k['key']).strip()
                        break
                    if isinstance(k, str) and k.strip():
                        key = k.strip()
                        break
                if not key:
                    continue
                base = _endpoint_url(endpoints, preset, pid)
                nice = PRESET_NAMES.get(preset or '') or PRESET_NAMES.get(pid or '') or name or pid
                if not base:
                    skipped.append(nice)
                    continue
                models = []
                for mid, mname, caps, inputs, en in con.execute(
                        'select model_id, name, capabilities, input_modalities, is_enabled from user_model '
                        'where provider_id=? order by order_key', (pid,)):
                    if not mid or en == 0:
                        continue
                    text = '%s %s' % (caps or '', inputs or '')
                    vision = ('vision' in text or 'image' in text) or guess_vision(mid)
                    models.append({'id': str(mid), 'vision': bool(vision)})
                out.append({'id': 'cherry-' + slug(pid), 'name': nice, 'base_url': base, 'api_key': key,
                            'models': models, 'source': 'cherry'})
        finally:
            con.close()
    except Exception as e:
        return [], '读 Cherry Studio 的数据失败：%s' % e
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    note = ''
    if skipped:
        note = '这几个认不出接口地址，没导入：' + '、'.join(skipped)
    return out, note


# ------------------------------------------------------------------ 库
def clean(providers):
    """config.py 里读出来的 MODEL_PROVIDERS 整理成统一格式。"""
    out, seen = [], set()
    for p in providers if isinstance(providers, list) else []:
        if not isinstance(p, dict):
            continue
        base = norm_url(p.get('base_url'))
        name = str(p.get('name') or '').strip()[:40]
        if not base or not name:
            continue
        pid = str(p.get('id') or slug(name))[:60]
        while pid in seen:
            pid += '-2'
        seen.add(pid)
        models = []
        for m in p.get('models') or []:
            if isinstance(m, str):
                m = {'id': m, 'vision': guess_vision(m)}
            if isinstance(m, dict) and m.get('id') and m['id'] not in [x['id'] for x in models]:
                models.append({'id': str(m['id'])[:120], 'vision': bool(m.get('vision'))})
        out.append({'id': pid, 'name': name, 'base_url': base, 'api_key': str(p.get('api_key') or '').strip(),
                    'models': models, 'source': p.get('source') or 'manual'})
    return out


def merge(existing, imported):
    """导入的服务商并进库：同一个 id 更新地址/Key，模型列表合并（保留手动刷新来的）；其它原样保留。
    返回 (新库, 新增几个, 更新几个)。"""
    lib = clean(existing)
    by_id = {p['id']: p for p in lib}
    added = updated = 0
    for p in clean(imported):
        old = by_id.get(p['id'])
        if old is None:
            lib.append(p)
            by_id[p['id']] = p
            added += 1
            continue
        old['base_url'], old['api_key'], old['name'] = p['base_url'], p['api_key'], p['name']
        known = {m['id'] for m in old['models']}
        flags = {m['id']: m['vision'] for m in p['models']}
        for m in old['models']:
            if m['id'] in flags:
                m['vision'] = flags[m['id']] or m['vision']
        old['models'] += [m for m in p['models'] if m['id'] not in known]
        updated += 1
    return lib, added, updated


def fetch_models(base, key, timeout=20):
    """GET {地址}/models → 模型名列表。失败抛 RuntimeError（说明给人看）。"""
    import requests
    url = norm_url(base) + '/models'
    try:
        resp = requests.get(url, headers={'Authorization': 'Bearer %s' % key} if key else {}, timeout=timeout)
    except Exception as e:
        raise RuntimeError('连不上 %s：%s' % (url, e))
    if resp.status_code != 200:
        raise RuntimeError('HTTP %s：%s' % (resp.status_code, (resp.text or '')[:200]))
    try:
        body = resp.json()
    except Exception:
        raise RuntimeError('返回的不是 JSON，地址可能不对')
    items = body.get('data') if isinstance(body, dict) else body
    if not isinstance(items, list) and isinstance(body, dict):
        items = body.get('models')
    names = []
    for it in items or []:
        name = (it.get('id') or it.get('name')) if isinstance(it, dict) else it
        name = str(name or '').strip()
        if name.startswith('models/'):
            name = name[len('models/'):]             # Google 的写法
        if name and name not in names:
            names.append(name)
    if not names:
        raise RuntimeError('接口没返回任何模型')
    return names


def refresh(provider, names):
    """用抓到的模型名更新服务商的模型列表（保留原来标的「能看图」）。"""
    flags = {m['id']: m['vision'] for m in provider.get('models') or []}
    provider['models'] = [{'id': n, 'vision': flags.get(n, guess_vision(n))} for n in sorted(names)]
    return provider


def public(providers):
    """给网页看的版本：Key 打码。"""
    out = []
    for p in clean(providers):
        q = dict(p, api_key=mask_key(p['api_key']), has_key=bool(p['api_key']))
        q['models'] = [dict(m, embed=is_embedding(m['id'])) for m in p['models']]
        out.append(q)
    return out


def slot_state(cfg, providers):
    """每个用途现在用的是哪个服务商的哪个模型。"""
    lib = clean(providers)
    out = {}
    for slot, (kb, kk, km, label) in SLOTS.items():
        base = norm_url(cfg.get(kb))
        key = str(cfg.get(kk) or '').strip()
        model = str(cfg.get(km) or '').strip()
        hit = next((p for p in lib if p['base_url'] == base and p['api_key'] == key), None) or \
            next((p for p in lib if p['base_url'] == base), None)
        out[slot] = {'label': label, 'base_url': base, 'model': model,
                     'provider': hit['id'] if hit else '', 'provider_name': hit['name'] if hit else ''}
    return out


def slot_values(slot, provider, model):
    """选好的服务商 + 模型 → 要写进 config.py 的几个键。"""
    kb, kk, km, _ = SLOTS[slot]
    return {kb: provider['base_url'], kk: provider['api_key'], km: model}
