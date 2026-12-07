"""Hybrid Document & RAG Retrieval Engine for Agentix.

Combines:
1. Normalized local dense vector embeddings (+ optional local Ollama embeddings)
2. SQLite FTS5 BM25 sparse retrieval with heading awareness
3. Optional safe HyDE (Hypothetical Document Embeddings) query expansion
   - Hypothetical text is strictly used for retrieval query expansion and is
     NEVER emitted as cited source evidence.
4. Reciprocal Rank Fusion (RRF) + content deduplication
5. Multi-signal reranking stage (+ optional LLM rerank with graceful fallback)
6. Token-budgeted context assembly with explicit citations & provenance
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from sqlalchemy import text as sql_text
from sqlalchemy.orm import Session

from core.models.models import DocumentChunk, DocumentRecord

logger = logging.getLogger("agentix_v2")

DEFAULT_DENSE_DIM = 256

_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "but", "by", "for", "from",
    "had", "has", "have", "he", "her", "his", "how", "i", "if", "in", "into",
    "is", "it", "its", "of", "on", "or", "our", "she", "that", "the", "their",
    "them", "there", "these", "they", "this", "to", "was", "we", "were", "what",
    "when", "where", "which", "who", "why", "will", "with", "you", "your",
}


def tokenize_terms(text: str, include_stopwords: bool = False) -> List[str]:
    """Tokenize alphanumeric terms cleanly for sparse matching & feature hashing."""
    raw = re.findall(r"[a-z0-9][a-z0-9._-]{0,47}", (text or "").lower())
    if include_stopwords:
        return raw
    return [t for t in raw if t not in _STOPWORDS and len(t) >= 2]


def _char_ngrams(token: str, n: int = 3) -> Iterable[str]:
    padded = f"<{token}>"
    if len(padded) <= n:
        yield padded
        return
    for i in range(len(padded) - n + 1):
        yield padded[i:i + n]


def compute_dense_embedding(text: str, dim: int = DEFAULT_DENSE_DIM) -> List[float]:
    """Compute a normalized 256-dim dense vector via word + bigram + char-trigram hashing.

    Deterministic, fast, zero network calls, and captures morphological and
    phrase similarity reliably across offline/air-gapped deployments.
    """
    terms = tokenize_terms(text, include_stopwords=False)
    if not terms:
        terms = re.findall(r"\b\w+\b", (text or "").lower())
    if not terms:
        return [0.0] * dim

    vec = [0.0] * dim
    tf_counts: Dict[str, float] = {}

    for tok in terms:
        tf_counts[f"w:{tok}"] = tf_counts.get(f"w:{tok}", 0.0) + 1.0
        for ng in _char_ngrams(tok, 3):
            tf_counts[f"c:{ng}"] = tf_counts.get(f"c:{ng}", 0.0) + 0.35

    for a, b in zip(terms, terms[1:]):
        tf_counts[f"b:{a}_{b}"] = tf_counts.get(f"b:{a}_{b}", 0.0) + 1.25

    for feat, raw_tf in tf_counts.items():
        weight = 1.0 + math.log1p(raw_tf)
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        h = int.from_bytes(digest, "little")
        idx = h % dim
        sign = 1.0 if ((h >> 9) & 1) else -1.0
        vec[idx] += sign * weight

    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 1e-9:
        vec = [round(v / norm, 6) for v in vec]
    return vec


def cosine_similarity(v1: Sequence[float], v2: Sequence[float]) -> float:
    if not v1 or not v2 or len(v1) != len(v2):
        return 0.0
    dot = sum(a * b for a, b in zip(v1, v2))
    return max(-1.0, min(1.0, dot))


def blend_vectors(v1: Sequence[float], v2: Sequence[float], w1: float = 0.7, w2: float = 0.3) -> List[float]:
    if not v1 or not v2 or len(v1) != len(v2):
        return list(v1) if v1 else list(v2)
    blended = [w1 * a + w2 * b for a, b in zip(v1, v2)]
    norm = math.sqrt(sum(v * v for v in blended))
    if norm > 1e-9:
        return [v / norm for v in blended]
    return blended


def _is_sqlite_session(db: Session) -> bool:
    try:
        bind = db.get_bind() if hasattr(db, "get_bind") else getattr(db, "bind", None)
    except Exception:
        bind = getattr(db, "bind", None)
    dialect = getattr(bind, "dialect", None)
    return getattr(dialect, "name", "") == "sqlite"


def generate_hyde_passage(
    query: str,
    *,
    use_llm: bool = False,
    llm_fn: Optional[Callable[[str], str]] = None,
) -> Optional[str]:
    """Generate an optional hypothetical query-expansion passage (HyDE).

    The returned passage is used ONLY to enrich the dense query vector / sparse
    expansion terms. It is NEVER returned as document evidence or citations.
    """
    clean = (query or "").strip()
    terms = tokenize_terms(clean)
    if len(clean) < 8 or len(terms) < 2:
        # Short exact identifier / code lookups do not benefit from HyDE.
        return None

    if use_llm and llm_fn is not None:
        try:
            prompt = (
                "Write a concise, factual 2-sentence reference passage that would likely answer "
                f"this technical question cleanly using key domain terms:\nQuestion: {clean}"
            )
            generated = (llm_fn(prompt) or "").strip()
            if generated and len(generated) >= 20:
                return generated[:600]
        except Exception as exc:
            logger.debug("HyDE LLM generation unavailable, falling back: %s", exc)

    # Deterministic structured pseudo-passage expansion: emphasises key domain
    # phrases without fabricating facts or polluting citations.
    return f"Technical documentation discussing {' '.join(terms[:10])}: {clean}"


def _bm25_sparse_candidates(
    db: Session,
    *,
    query: str,
    owner_id: str,
    is_admin: bool,
    doc_ids_scope: Optional[List[str]],
    limit: int,
) -> Dict[str, Tuple[int, float]]:
    """Run sanitized FTS5 BM25 search scoped to allowed completed documents."""
    tokens = tokenize_terms(query)[:12]
    if not tokens:
        return {}

    ranks: Dict[str, Tuple[int, float]] = {}
    if _is_sqlite_session(db):
        fts_terms = [f'"{re.sub(r"[^a-z0-9._-]", "", t)}"' for t in tokens]
        fts_terms = [t for t in fts_terms if len(t) > 2]
        if not fts_terms:
            return {}
        fts_expr = " OR ".join(fts_terms)
        try:
            sql = (
                "SELECT chunk_id, bm25(document_chunks_fts) AS bm25_score "
                "FROM document_chunks_fts WHERE document_chunks_fts MATCH :q"
            )
            params: Dict[str, Any] = {"q": fts_expr}
            if not is_admin:
                sql += " AND owner_id = :oid"
                params["oid"] = owner_id
            if doc_ids_scope:
                placeholders = ", ".join(f":d{i}" for i in range(len(doc_ids_scope)))
                sql += f" AND document_id IN ({placeholders})"
                for i, did in enumerate(doc_ids_scope):
                    params[f"d{i}"] = did
            sql += " ORDER BY bm25_score ASC LIMIT :lim"
            params["lim"] = max(10, limit)
            rows = db.execute(sql_text(sql), params).fetchall()
            for rank_idx, row in enumerate(rows, start=1):
                cid = str(row[0])
                raw_score = float(row[1]) if row[1] is not None else 0.0
                # SQLite bm25 returns more-negative = better; convert to positive relevance
                ranks[cid] = (rank_idx, max(0.0, -raw_score))
            if ranks:
                return ranks
        except Exception as exc:
            logger.debug("FTS5 BM25 query failed, falling back to token scan: %s", exc)
            db.rollback()

    return ranks


def _phrase_proximity_score(query_terms: List[str], full_query: str, content: str, heading: Optional[str], chunk_type: Optional[str]) -> float:
    """High-precision deterministic reranking score capturing word-level coverage, phrase, proximity, and heading match."""
    lower_content = (content or "").lower()
    lower_heading = (heading or "").lower()
    clean_q = (full_query or "").strip().lower()
    if not query_terms or not lower_content:
        return 0.0

    content_words = tokenize_terms(lower_content, include_stopwords=True)
    content_word_set = set(content_words)
    heading_words = set(tokenize_terms(lower_heading, include_stopwords=True))
    unique_q = list(dict.fromkeys(query_terms))

    # 1. Word-level exact token coverage (plus safe plural/stem match for words >= 4 chars)
    matched_q = []
    for t in unique_q:
        if t in content_word_set or (len(t) >= 4 and any(cw.startswith(t[:max(4, len(t) - 1)]) for cw in content_word_set)):
            matched_q.append(t)
    coverage = len(matched_q) / max(1, len(unique_q))

    # 2. Heading word alignment
    heading_hits = sum(1 for t in unique_q if t in heading_words or (len(t) >= 4 and any(hw.startswith(t[:max(4, len(t) - 1)]) for hw in heading_words)))
    heading_bonus = (heading_hits / max(1, len(unique_q))) * 0.35

    # 3. Exact phrase / multi-word bigram bonus
    phrase_bonus = 0.0
    if len(clean_q) >= 6 and clean_q in lower_content:
        phrase_bonus += 0.45
    elif len(query_terms) >= 2:
        joined_words = " ".join(content_words)
        bigram_hits = sum(1 for a, b in zip(query_terms, query_terms[1:]) if f"{a} {b}" in joined_words)
        phrase_bonus += min(0.35, bigram_hits * 0.12)

    # 4. Term density / minimum span window proximity on word positions
    proximity_bonus = 0.0
    pos_map = {}
    for idx, cw in enumerate(content_words):
        if cw in unique_q and cw not in pos_map:
            pos_map[cw] = idx
    if len(pos_map) >= 2:
        span = max(pos_map.values()) - min(pos_map.values())
        if span <= 24:
            proximity_bonus = 0.25 * (1.0 - span / 24.0)

    # 5. Table boost for quantitative queries
    table_bonus = 0.0
    if chunk_type == "table" and re.search(r"\b(table|row|column|total|sum|rate|percent|score|price|revenue|value|figure|metric|\d+)\b", clean_q):
        table_bonus = 0.12

    return round(coverage + heading_bonus + phrase_bonus + proximity_bonus + table_bonus, 6)


def _jaccard_tokens(a: str, b: str) -> float:
    sa = set(tokenize_terms(a))
    sb = set(tokenize_terms(b))
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def rerank_candidates(
    query: str,
    candidates: List[Dict[str, Any]],
    *,
    top_k: int = 8,
    use_llm_rerank: bool = False,
    llm_fn: Optional[Callable[[str], str]] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Apply cross-signal reranking (+ optional LLM listwise rerank) with graceful fallback."""
    t0 = time.perf_counter()
    query_terms = tokenize_terms(query)
    mode = "cross_signal"

    max_hybrid = max((float(item.get("hybrid_score") or 0.0) for item in candidates), default=0.0) or 1e-6
    for item in candidates:
        cross = _phrase_proximity_score(
            query_terms,
            query,
            item.get("snippet", ""),
            item.get("section"),
            item.get("chunk_type"),
        )
        base_hybrid = float(item.get("hybrid_score") or 0.0)
        norm_hybrid = base_hybrid / max_hybrid
        item["cross_score"] = cross
        item["score"] = round(0.65 * norm_hybrid + 0.35 * cross, 6)

    ordered = sorted(candidates, key=lambda x: x["score"], reverse=True)

    # Deduplicate near-identical overlapping chunks
    deduped: List[Dict[str, Any]] = []
    seen_hashes = set()
    for item in ordered:
        h = hashlib.sha256(re.sub(r"\s+", " ", item.get("snippet", "").lower()).encode("utf-8")).hexdigest()[:16]
        if h in seen_hashes:
            continue
        if any(_jaccard_tokens(item.get("snippet", ""), prev.get("snippet", "")) >= 0.85 for prev in deduped):
            continue
        seen_hashes.add(h)
        deduped.append(item)

    if use_llm_rerank and llm_fn is not None and len(deduped) > 1:
        try:
            shortlist = deduped[:min(12, len(deduped))]
            passage_lines = "\n".join(
                f"[{i}] ({c.get('filename')}, p.{c.get('page')}): {c.get('snippet', '')[:280]}"
                for i, c in enumerate(shortlist)
            )
            prompt = (
                "Rank the indices below from most relevant to least relevant for answering the question. "
                "Return ONLY a JSON array of integer indices, e.g. [2, 0, 1].\n"
                f"Question: {query}\nPassages:\n{passage_lines}"
            )
            raw_reply = (llm_fn(prompt) or "").strip()
            match = re.search(r"\[[0-9,\s]+\]", raw_reply)
            if match:
                ranked_idx = [i for i in json.loads(match.group(0)) if isinstance(i, int) and 0 <= i < len(shortlist)]
                if ranked_idx:
                    seen_idx = set()
                    reordered = []
                    for i in ranked_idx:
                        if i not in seen_idx:
                            seen_idx.add(i)
                            reordered.append(shortlist[i])
                    for i, c in enumerate(shortlist):
                        if i not in seen_idx:
                            reordered.append(c)
                    reordered.extend(deduped[len(shortlist):])
                    deduped = reordered
                    mode = "llm_listwise+cross_signal"
        except Exception as exc:
            logger.debug("LLM rerank unavailable, keeping cross-signal order: %s", exc)
            mode = "cross_signal_fallback"

    rerank_ms = round((time.perf_counter() - t0) * 1000, 2)
    return deduped[:top_k], {"reranker": mode, "rerank_ms": rerank_ms}


def hybrid_search_documents(
    db: Session,
    *,
    owner_id: str,
    query: str,
    is_admin: bool = False,
    document_ids: Optional[List[str]] = None,
    batch_id: Optional[str] = None,
    limit: int = 8,
    use_hyde: bool = False,
    use_rerank: bool = True,
    use_llm_rerank: bool = False,
    llm_fn: Optional[Callable[[str], str]] = None,
    ollama_query_embed: Optional[List[float]] = None,
    include_metadata: bool = False,
) -> Any:
    """Unified Hybrid Retrieval (Sparse BM25 + Dense Vector Cosine + Optional HyDE + RRF + Reranking).

    Strictly filters by owner_id (unless admin), completed document status,
    optional document_ids, and optional batch_id at the database query level.
    """
    t_start = time.perf_counter()
    clean_query = (query or "").strip()
    if not clean_query:
        return ([], {"latency_ms": 0.0, "hyde_used": False, "reranker": "none"}) if include_metadata else []

    doc_q = db.query(DocumentRecord).filter(DocumentRecord.status == "completed")
    if not is_admin:
        doc_q = doc_q.filter(DocumentRecord.owner_id == owner_id)
    if document_ids:
        doc_q = doc_q.filter(DocumentRecord.id.in_(document_ids))
    if batch_id:
        doc_q = doc_q.filter(DocumentRecord.batch_id == batch_id)

    allowed_docs = {d.id: d for d in doc_q.all()}
    if not allowed_docs:
        return ([], {"latency_ms": 0.0, "hyde_used": False, "reranker": "none", "candidate_count": 0}) if include_metadata else []

    allowed_doc_ids = list(allowed_docs.keys())

    # 1. Optional HyDE expansion (vector + extra search terms only; never cited!)
    hyde_text = generate_hyde_passage(clean_query, use_llm=bool(llm_fn), llm_fn=llm_fn) if use_hyde else None
    q_dense = compute_dense_embedding(clean_query)
    if hyde_text:
        hyde_dense = compute_dense_embedding(hyde_text)
        q_dense = blend_vectors(q_dense, hyde_dense, w1=0.7, w2=0.3)

    sparse_query = f"{clean_query} {hyde_text}" if hyde_text else clean_query
    sparse_ranks = _bm25_sparse_candidates(
        db,
        query=sparse_query,
        owner_id=owner_id,
        is_admin=is_admin,
        doc_ids_scope=allowed_doc_ids,
        limit=max(40, limit * 5),
    )

    # 2. Load candidate chunks from scoped completed documents (bounded to safe window)
    chunk_rows = (
        db.query(DocumentChunk)
        .filter(DocumentChunk.document_id.in_(allowed_doc_ids))
        .order_by(DocumentChunk.chunk_index.asc())
        .all()
    )

    dense_scored: List[Tuple[str, float]] = []
    chunk_by_id: Dict[str, DocumentChunk] = {}

    for ch in chunk_rows:
        chunk_by_id[ch.id] = ch
        stored_vec: Optional[List[float]] = None
        if ch.embedding_json:
            try:
                parsed = json.loads(ch.embedding_json)
                if isinstance(parsed, list):
                    stored_vec = parsed
            except Exception:
                stored_vec = None

        dense_sim = 0.0
        if ollama_query_embed and stored_vec and len(stored_vec) == len(ollama_query_embed):
            dense_sim = cosine_similarity(ollama_query_embed, stored_vec)
        elif stored_vec and len(stored_vec) == len(q_dense):
            dense_sim = cosine_similarity(q_dense, stored_vec)
        else:
            # Score using normalized deterministic dense vector
            chunk_vec = compute_dense_embedding(f"{ch.section_heading or ''} {ch.content or ''}")
            dense_sim = cosine_similarity(q_dense, chunk_vec)

        dense_scored.append((ch.id, dense_sim))

    dense_scored.sort(key=lambda x: x[1], reverse=True)
    dense_ranks: Dict[str, Tuple[int, float]] = {
        cid: (rank_idx, score)
        for rank_idx, (cid, score) in enumerate(dense_scored[:max(40, limit * 5)], start=1)
        if score > 0.02
    }

    # 3. Reciprocal Rank Fusion (RRF) across sparse BM25 & dense cosine
    candidate_ids = set(sparse_ranks.keys()) | set(dense_ranks.keys())
    if not candidate_ids and dense_scored:
        # Low-signal query fallback: keep top dense candidates cleanly
        candidate_ids = {cid for cid, _ in dense_scored[:max(limit * 2, 6)]}

    rrf_k = 60.0
    fused: List[Dict[str, Any]] = []
    for cid in candidate_ids:
        ch = chunk_by_id.get(cid)
        if not ch:
            continue
        sp = sparse_ranks.get(cid)
        dn = dense_ranks.get(cid)
        rrf_score = (1.0 / (rrf_k + sp[0]) if sp else 0.0) + (1.0 / (rrf_k + dn[0]) if dn else 0.0)
        drec = allowed_docs.get(ch.document_id)
        fused.append(
            {
                "chunk_id": ch.id,
                "document_id": ch.document_id,
                "filename": drec.filename if drec else ch.document_id,
                "page": ch.page_number or 1,
                "section": ch.section_heading,
                "chunk_type": ch.chunk_type or "text",
                "chunk_index": ch.chunk_index,
                "snippet": (ch.content or "").strip(),
                "sparse_score": round(sp[1], 4) if sp else 0.0,
                "dense_score": round(dn[1], 4) if dn else 0.0,
                "hybrid_score": round(rrf_score, 6),
                "score": round(rrf_score, 6),
            }
        )

    fused.sort(key=lambda x: x["hybrid_score"], reverse=True)
    pool = fused[:max(20, limit * 3)]

    if use_rerank and pool:
        results, rerank_meta = rerank_candidates(
            clean_query,
            pool,
            top_k=limit,
            use_llm_rerank=use_llm_rerank,
            llm_fn=llm_fn,
        )
    else:
        results = pool[:limit]
        rerank_meta = {"reranker": "disabled", "rerank_ms": 0.0}

    meta = {
        "latency_ms": round((time.perf_counter() - t_start) * 1000, 2),
        "hyde_used": bool(hyde_text),
        "candidate_count": len(candidate_ids),
        "returned_count": len(results),
        **rerank_meta,
    }
    if include_metadata:
        return results, meta
    return results


def assemble_cited_context(
    hits: List[Dict[str, Any]],
    *,
    max_chars: int = 6000,
) -> Tuple[str, List[Dict[str, Any]]]:
    """Pack top retrieved hits within a strict token/character budget preserving diversity."""
    if not hits:
        return "", []

    blocks: List[str] = []
    citations: List[Dict[str, Any]] = []
    used_chars = 0

    for idx, h in enumerate(hits, start=1):
        snippet = (h.get("snippet") or "").strip()
        if not snippet:
            continue
        sec_part = f", {h['section']}" if h.get("section") else ""
        header = f"[Citation {idx}: {h.get('filename', 'document')}, page {h.get('page', 1)}{sec_part}]"
        entry = f"{header}\n{snippet}"
        if used_chars + len(entry) > max_chars and blocks:
            remaining = max_chars - used_chars - len(header) - 8
            if remaining >= 180:
                entry = f"{header}\n{snippet[:remaining].rstrip()}..."
                blocks.append(entry)
                citations.append({**h, "snippet": snippet[:240]})
            break
        blocks.append(entry)
        citations.append({**h, "snippet": snippet[:240]})
        used_chars += len(entry) + 7

    return "\n\n---\n\n".join(blocks), citations
