"""陪聊的检索式记忆（Virtual Life 记忆库）桥接：bot.py 三处调用，config_editor 的「记忆库」页也用。

v2026.12.4.10 起记忆库代码已经合并在 vl_memory/ 里，不再依赖外部 virtual-life 文件夹。
* 开关 VL_MEMORY_ENABLE（默认关，用户选的）：关着时 render_memories_block 返回空、remember 不记，
  bot.py 照旧用原版「整段塞最近记忆」；机器人运行中也能切换。
* 文本向量（embedding）：VL_EMBED_BASE_URL / VL_EMBED_API_KEY / VL_EMBED_MODEL（配置页「模型服务商 →
  用在哪里 → 陪聊记忆」选）；没配或调用失败就按字面相似度搜。
* 写记忆放在后台一个线程里排队做（要调向量接口），不拖慢回复。
* 每个陪聊对象一个库：workspace/vl_memory/<名字>.db。
"""
from __future__ import annotations

import logging
import queue
import threading
from datetime import datetime
from pathlib import Path

from vl_memory import MemoryStore

log = logging.getLogger('vl_memory')

_STORES: dict[str, MemoryStore] = {}
_LOCK = threading.Lock()
_QUEUE: "queue.Queue" = queue.Queue(maxsize=2000)
_WORKER = None
_EMBED_FAIL_UNTIL = [0.0]      # 向量接口失败后 5 分钟内不再试，免得每条消息都卡在超时上


def _get(key, default=None):
    try:
        from assistant import settings
        return settings.get(key, default)
    except Exception:
        return default


def enabled() -> bool:
    return bool(_get('VL_MEMORY_ENABLE', False))


def data_dir() -> Path:
    try:
        from assistant import settings
        return Path(settings.work_dir('vl_memory'))
    except Exception:
        p = Path(__file__).resolve().parent / 'workspace' / 'vl_memory'
        p.mkdir(parents=True, exist_ok=True)
        return p


def db_key(user_id: str) -> str:
    return "".join(c if c.isalnum() else "_" for c in str(user_id))[:30] or "_"


def _embed(texts):
    """调 OpenAI 兼容 /embeddings；没配置返回 None。"""
    import time
    base = str(_get('VL_EMBED_BASE_URL', '') or '').strip().rstrip('/')
    model = str(_get('VL_EMBED_MODEL', '') or '').strip()
    if not base or not model or time.time() < _EMBED_FAIL_UNTIL[0]:
        return None
    for tail in ('/embeddings', '/chat/completions'):
        if base.endswith(tail):
            base = base[:-len(tail)]
    try:
        import requests
        key = str(_get('VL_EMBED_API_KEY', '') or '').strip()
        resp = requests.post(base + '/embeddings', json={'model': model, 'input': texts},
                             headers={'Authorization': 'Bearer ' + key} if key else {}, timeout=15)
        resp.raise_for_status()
        data = sorted(resp.json()['data'], key=lambda d: d.get('index', 0))
        return [d['embedding'] for d in data]
    except Exception as e:
        _EMBED_FAIL_UNTIL[0] = time.time() + 300
        log.warning('[陪聊记忆] 文本向量接口调用失败，5 分钟内先按字面搜：%s', e)
        return None


def get_store(user_id: str) -> MemoryStore:
    """每个用户一个独立记忆库。"""
    key = db_key(user_id)
    with _LOCK:
        if key not in _STORES:
            _STORES[key] = MemoryStore(db_path=data_dir() / f"{key}.db", embed=_embed)
        return _STORES[key]


def _worker():
    while True:
        user_id, text, kind, importance, key = _QUEUE.get()
        try:
            get_store(user_id).add(kind, text, importance=importance, key=key)
        except Exception as e:
            log.debug('写陪聊记忆失败：%s', e)
        finally:
            _QUEUE.task_done()


def remember(user_id: str, text: str, kind: str = "chat",
             importance: float = 4.0, key: int = 1, force: bool = False) -> None:
    """记一条消息/事件（后台排队写）。key: 0 琐事 1 普通 2 重要 3 终身留痕。
    开关关着时不记（force=True 除外：配置页「上帝之手」手工写入）。失败静默。"""
    global _WORKER
    if not (force or enabled()) or not str(text or '').strip():
        return
    if force:
        try:
            get_store(user_id).add(kind, text, importance=importance, key=key)
        except Exception as e:
            log.warning('写陪聊记忆失败：%s', e)
        return
    with _LOCK:
        if _WORKER is None or not _WORKER.is_alive():
            _WORKER = threading.Thread(target=_worker, name='vl-memory', daemon=True)
            _WORKER.start()
    try:
        _QUEUE.put_nowait((user_id, text, kind, importance, key))
    except queue.Full:
        pass


def recall_scored(user_id: str, query: str, top_k: int = 5) -> list[dict]:
    """检索相关记忆（向量+BM25+RRF + 遗忘曲线加权 + 模糊化），带保留度。"""
    try:
        hits = get_store(user_id).retrieve(query, top_k=top_k)
        return [{"id": n["id"], "text": n["text"], "kind": n["kind"],
                 "when": n["when"].strftime("%Y-%m-%d %H:%M"),
                 "retention": round(n.get("retention", 1.0), 2),
                 "score": round(s, 4)} for n, s in hits]
    except Exception:
        return []


def render_memories_block(user_id: str, query: str, top_k: int = 5) -> str:
    """渲染成原版的记忆片段格式（替换「全量 50 条塞 prompt」）。开关关着返回空串。"""
    if not enabled():
        return ""
    hits = recall_scored(user_id, query, top_k)
    if not hits:
        return ""
    lines = []
    for h in hits:
        blur = "（有点模糊）" if h["retention"] < 0.5 else ""
        day = (h.get('when') or datetime.now().strftime('%Y-%m-%d'))[:10]
        lines.append(f"## 记忆片段 [{day}]\n"
                     f"**保留度**: {h['retention']}\n"
                     f"**摘要**: {blur}{h['text']}\n\n")
    return "".join(lines)
