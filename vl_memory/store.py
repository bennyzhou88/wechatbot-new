# -*- coding: utf-8 -*-
"""跨会话持久记忆库：SQLite 单文件 + 向量检索 + BM25 + 遗忘曲线。

来自 Virtual Life memory/store.py（MIT，Copyright (c) 2026 Virtual Life Contributors，见 LICENSE），
微信小秘改动：
* 不 import virtual-life 的 config；文本向量用构造参数 embed(texts) -> [[float]] | None 传进来，
  没给或调用失败时退回字符 n-gram 相似度（检索照样能用，只是「换个说法」的话不容易搜到）；
* 换了向量模型（维度不同）时，旧向量不再参与余弦，改用 n-gram，不会算出乱的分数；
* 去掉 reflect（虚拟人生主角「小澄」的反思）和修改 NO_PROXY 环境变量的代码；
* BM25 的词频原来算完又除以 2，只出现一次的词会变成 0 分（等于没搜到），改成直接数出现次数；
* 排序改成相关度优先：只有沾边的记忆进榜，RRF 常数 60→5，重要度/被想起次数只做加成（见 retrieve）。
检索公式：向量/BM25 两路 RRF 融合 × 新近度 × 重要度 × 保留度；旧的普通记忆检索时模糊化。
"""
from __future__ import annotations

import sqlite3
import struct
import time
from datetime import datetime

from .forgetting import blur_text as _blur
from .forgetting import retention as _retention


# ---------- 相似度 ----------

def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5 or 1.0
    nb = sum(y * y for y in b) ** 0.5 or 1.0
    return dot / (na * nb)


def _ngram_sim(a: str, b: str, n: int = 2) -> float:
    """降级用：字符 bigram Jaccard。"""
    sa = {a[i:i + n] for i in range(max(0, len(a) - n + 1))}
    sb = {b[i:i + n] for i in range(max(0, len(b) - n + 1))}
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def _bm25_scores(query: str, docs: list[str], k1: float = 1.5, b: float = 0.75) -> list[float]:
    """中文 bigram BM25：无需分词器，够用。"""
    q_terms = {query[i:i + 2] for i in range(max(0, len(query) - 1))} or {query}
    doc_terms = [{d[i:i + 2] for i in range(max(0, len(d) - 1))} for d in docs]
    avgdl = sum(len(d) for d in docs) / max(1, len(docs))
    n_docs = len(docs)
    scores = []
    for terms, d in zip(doc_terms, docs):
        score = 0.0
        for qt in q_terms:
            tf = d.count(qt)
            if tf == 0:
                continue
            df = sum(1 for t2 in doc_terms if qt in t2)
            idf = ((n_docs - df + 0.5) / (df + 0.5) + 1.0)
            score += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * len(d) / avgdl))
        scores.append(score)
    return scores


def _rrf(vector_ranked: list[int], bm25_ranked: list[int], k: int = 60) -> dict[int, float]:
    """Reciprocal Rank Fusion：两路检索结果融合。"""
    fused = {}
    for rank, idx in enumerate(vector_ranked):
        fused[idx] = fused.get(idx, 0) + 1 / (k + rank + 1)
    for rank, idx in enumerate(bm25_ranked):
        fused[idx] = fused.get(idx, 0) + 1 / (k + rank + 1)
    return fused


def _pack(vec: list[float]) -> bytes:
    return struct.pack(f"{len(vec)}f", *vec)


def _unpack(blob: bytes) -> list[float]:
    return list(struct.unpack(f"{len(blob) // 4}f", blob))


# ---------- 记忆库 ----------

class MemoryStore:
    CANDIDATE_CAP = 400          # 候选集上限：SQL 预过滤后的行数（浮点计算只跑这些）
    RRF_K = 5                    # 名次融合常数（上游 60，改小让相关度说了算）
    VEC_MIN = 0.0                # 向量/字面相似度高于这个才算沾边（n-gram 为 0 = 一个字都不沾）

    def __init__(self, db_path, embed=None):
        """embed(texts) -> [[float]] 或 None（失败/没配置）。"""
        self.db_path = str(db_path)
        self.embed = embed
        self._init_db()

    def _init_db(self) -> None:
        con = self._con()
        con.execute("""CREATE TABLE IF NOT EXISTS nodes(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL,            -- event/thought/chat
            text TEXT NOT NULL,
            ts REAL NOT NULL,              -- unix ts
            importance REAL DEFAULT 3.0,   -- 1-10
            poignancy REAL DEFAULT 0,      -- 0-150
            access_count INTEGER DEFAULT 0,
            last_access REAL DEFAULT 0,
            mem_key INTEGER DEFAULT 0,     -- 关键性 0-3（遗忘曲线分级）
            vec BLOB)""")
        con.execute("CREATE INDEX IF NOT EXISTS idx_nodes_ts ON nodes(ts)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_nodes_key ON nodes(mem_key)")
        con.commit()
        con.close()

    def _con(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path, timeout=10)
        con.execute("PRAGMA journal_mode=WAL")
        return con

    def _embed(self, texts: list[str]):
        if self.embed is None:
            return None
        try:
            vecs = self.embed(texts)
            return vecs if vecs and len(vecs) == len(texts) else None
        except Exception:
            return None

    # ---- 写 ----

    def add(self, kind: str, text: str, when: datetime | None = None,
            importance: float = 3.0, poignancy: float = 0.0, key: int = 0) -> int:
        when = when or datetime.now()
        vecs = self._embed([text])
        con = self._con()
        cur = con.execute(
            "INSERT INTO nodes(kind,text,ts,importance,poignancy,mem_key,vec) VALUES(?,?,?,?,?,?,?)",
            (kind, text, when.timestamp(), importance, poignancy, key,
             _pack(vecs[0]) if vecs else None))
        con.commit()
        nid = cur.lastrowid
        con.close()
        return nid

    # ---- 读 ----

    def _candidate_sql(self) -> str:
        """候选集：热记忆（90 天内）全收 + 关键记忆不限时 + 随机采样冷记忆。"""
        return (
            "SELECT id,kind,text,ts,importance,poignancy,access_count,mem_key,vec FROM nodes "
            "WHERE ts >= :hot_cut "
            "   OR mem_key >= 2 "
            "   OR id IN (SELECT id FROM nodes WHERE mem_key <= 1 AND ts < :hot_cut "
            "             ORDER BY RANDOM() LIMIT :cold_sample) "
            " LIMIT :cap"
        )

    def retrieve(self, query: str, top_k: int = 8, now_ts: float | None = None):
        """返回 [(node_dict, score)]。"""
        now_ts = now_ts or time.time()
        hot_cut = now_ts - 90 * 86400
        con = self._con()
        rows = con.execute(self._candidate_sql(), {
            "hot_cut": hot_cut, "cold_sample": 60, "cap": self.CANDIDATE_CAP}).fetchall()
        con.close()
        if not rows:
            return []
        qvec = self._embed([query])
        qvec = qvec[0] if qvec else None

        vec_scores = []
        for (nid, kind, text, when, imp, poig, acc, mkey, vec_blob) in rows:
            v = _unpack(vec_blob) if (qvec and vec_blob) else None
            if v is not None and len(v) == len(qvec):
                vec_scores.append(_cosine(qvec, v))
            else:                          # 没向量，或换过向量模型（维度不同）
                vec_scores.append(_ngram_sim(query, text))
        bm25_scores = _bm25_scores(query, [r[2] for r in rows])
        # 只给「沾边」的记忆排名次（字面/关键词完全不沾、向量也不像的不进榜），k 取小一些，
        # 让相关度拉得开——上游 k=60、全部入榜时，名次第 1 和第 10 只差一成多，
        # 「重要度」「被想起次数」反而压过相关度（实测搜「悉尼」排第一的是女儿的名字）。
        vec_order = sorted((i for i in range(len(rows)) if vec_scores[i] > self.VEC_MIN),
                           key=lambda i: vec_scores[i], reverse=True)
        bm25_order = sorted((i for i in range(len(rows)) if bm25_scores[i] > 0),
                            key=lambda i: bm25_scores[i], reverse=True)
        fused = _rrf(vec_order, bm25_order, k=self.RRF_K)

        scored = []
        for idx, (nid, kind, text, when, imp, poig, acc, mkey, vec_blob) in enumerate(rows):
            if not fused.get(idx):
                continue
            age_days = max(0.0, (now_ts - when) / 86400)
            recency = 0.995 ** age_days
            importance = 0.5 + (imp / 10.0) * (1.0 + 0.05 * min(acc or 0, 10))
            ret = _retention(age_days, mkey or 0)
            score = fused.get(idx, 0) * recency * importance * (0.2 + 0.8 * ret)
            if ret < 0.35 and mkey is not None and mkey <= 1:
                text = _blur(text, max(0.25, ret / 0.7))
            scored.append(({"id": nid, "kind": kind, "text": text,
                            "when": datetime.fromtimestamp(when),
                            "importance": imp, "poignancy": poig,
                            "retention": ret}, score))
        scored.sort(key=lambda x: x[1], reverse=True)
        top = [(n, sc) for (n, sc) in scored[:top_k] if n["retention"] >= 0.1]

        con = self._con()
        for node, _ in top:
            con.execute("UPDATE nodes SET access_count=access_count+1, last_access=? WHERE id=?",
                        (now_ts, node["id"]))
        con.commit()
        con.close()
        return top

    def recent(self, days: float = 1.0, until_ts: float | None = None) -> list[dict]:
        """最近 N 天的记忆。"""
        if until_ts is None:
            until_ts = time.time()
        cutoff = until_ts - days * 86400
        con = self._con()
        rows = con.execute(
            "SELECT id,kind,text,ts,importance,poignancy FROM nodes WHERE ts>=? AND ts<=? ORDER BY ts",
            (cutoff, until_ts)).fetchall()
        con.close()
        return [{"id": r[0], "kind": r[1], "text": r[2],
                 "when": datetime.fromtimestamp(r[3]), "importance": r[4],
                 "poignancy": r[5]} for r in rows]
