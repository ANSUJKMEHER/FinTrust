"""
Real 4-Way Retrieval & Verification Ablation for FinTrust RAG.

Compares on the actual compliance documents in `demo_samples/` (PDF, DOCX, MD):
  1. Sparse / Lexical BM25-style ranking
  2. Dense neural embeddings (`BAAI/bge-small-en-v1.5`, 384-dim cosine)
  3. Hybrid RRF (`k=60`) combining Sparse + Dense
  4. Hybrid RRF + Cross-Encoder Reranker (`cross-encoder/ms-marco-MiniLM-L-6-v2`)

Also evaluates `CitationVerificationService` in both:
  - Entity + Lexical mode
  - Entity + Hugging Face NLI Cross-Encoder (`cross-encoder/nli-deberta-v3-small`)

All metrics are computed from live execution and saved to
`scripts/results/retrieval_and_nli_ablation.json`.
"""
import json
import math
import os
import re
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Tuple

import fitz
import numpy as np
from docx import Document

# Ensure REAL Hugging Face models are used (never mock embeddings)
os.environ.pop("FINTRUST_USE_MOCK_EMBEDDINGS", None)

from app.services.citation_service import VerifiedCitation
from app.services.citation_verification_service import CitationVerificationService, ClaimStatus
from app.services.context_construction_service import EvidenceItem
from app.services.embedding_service import EmbeddingService
from app.services.reranking_service import RerankingService

DEMO_DIR = Path("demo_samples")
OUT_PATH = Path("scripts/results/retrieval_and_nli_ablation.json")


def load_compliance_chunks() -> List[Dict]:
    """Parse real PDF, DOCX, and Markdown files into section-level chunks."""
    chunks: List[Dict] = []

    # 1. PDF
    pdf_path = DEMO_DIR / "Apex_Financial_Holdings_Q3_2026_Earnings.pdf"
    doc = fitz.open(str(pdf_path))
    for pno, page in enumerate(doc, start=1):
        raw = page.get_text("text")
        # Split by numbered headings like "1. EXECUTIVE..."
        parts = re.split(r"\n(?=\d+\.\s+[A-Z])", raw.strip())
        for part in parts:
            text = re.sub(r"\s+", " ", part).strip()
            if len(text) >= 60:
                chunks.append({"source": pdf_path.name, "page": pno, "content": text})
    doc.close()

    # 2. DOCX
    docx_path = DEMO_DIR / "Global_Banking_Anti_Money_Laundering_Policy_2026.docx"
    ddoc = Document(str(docx_path))
    buf: List[str] = []
    sec_idx = 0
    for p in ddoc.paragraphs:
        t = p.text.strip()
        if not t:
            continue
        if t.startswith("Section ") and buf:
            chunks.append({"source": docx_path.name, "page": sec_idx, "content": " ".join(buf)})
            buf = [t]
            sec_idx += 1
        else:
            buf.append(t)
    if buf:
        chunks.append({"source": docx_path.name, "page": sec_idx, "content": " ".join(buf)})

    # 3. Markdown
    md_path = DEMO_DIR / "Silicon_Valley_Fintech_Risk_Disclosure_2026.md"
    raw_md = md_path.read_text(encoding="utf-8")
    parts = re.split(r"\n(?=###\s+)", raw_md.strip())
    for idx, part in enumerate(parts, start=1):
        text = re.sub(r"\s+", " ", part).strip()
        if len(text) >= 60:
            chunks.append({"source": md_path.name, "page": idx, "content": text})

    for i, ch in enumerate(chunks):
        ch["id"] = f"chunk_{i:02d}"
    return chunks


# Paraphrased / natural compliance evaluation queries matched by gold substring in target chunk
EVAL_QUERIES: List[Tuple[str, str]] = [
    ("What was Apex's quarterly profit and earnings per share?", "$4.25 Billion"),
    ("How strong is the firm's Basel III equity capital buffer?", "CET1"),
    ("What percentage of the loan book is tied to commercial buildings?", "Commercial Real Estate"),
    ("How did the bank perform in the severe recession simulation?", "DFAST"),
    ("What is the minimum equity stake for normal beneficial owners?", "25 percent"),
    ("When does the stricter ten percent ownership rule apply?", "FATF Grey List"),
    ("Which conditions force chief compliance officer sign-off before onboarding?", "Enhanced Due Diligence"),
    ("What is the dollar threshold for including sender info in wire orders?", "$3,000"),
    ("How many years must bank AML records be kept after closing an account?", "seven (7) years"),
    ("What is the expected credit loss rate for the consumer lending portfolio?", "3.12%"),
    ("How much revolving credit liquidity backs the lending platform?", "$600 Million"),
    ("Which law mandates quarterly fairness audits on automated underwriting?", "ECOA"),
    ("When must a human review and co-sign a credit line recommendation?", "$75,000"),
    ("What cryptography protects customer records at rest and over the network?", "AES-256-GCM"),
    ("Did external auditors report any defects in security controls?", "SOC 2 Type II"),
]


def bm25_rank(query: str, chunks: List[Dict], k1: float = 1.5, b: float = 0.75) -> List[int]:
    docs_tokens = [re.findall(r"[a-z0-9]+", c["content"].lower()) for c in chunks]
    q_tokens = re.findall(r"[a-z0-9]+", query.lower())
    n_docs = len(docs_tokens)
    avgdl = sum(len(d) for d in docs_tokens) / max(1, n_docs)
    df: Counter = Counter()
    for d in docs_tokens:
        for tok in set(d):
            df[tok] += 1

    scores = []
    for i, d in enumerate(docs_tokens):
        tf = Counter(d)
        dl = len(d)
        s = 0.0
        for qt in q_tokens:
            if tf[qt] == 0:
                continue
            idf = math.log((n_docs - df[qt] + 0.5) / (df[qt] + 0.5) + 1.0)
            denom = tf[qt] + k1 * (1 - b + b * dl / max(1e-9, avgdl))
            s += idf * (tf[qt] * (k1 + 1)) / denom
        scores.append((i, s))
    scores.sort(key=lambda x: x[1], reverse=True)
    return [i for i, _ in scores]


def rrf_fuse(sparse_order: List[int], dense_order: List[int], k: int = 60) -> List[Tuple[int, float]]:
    fused: Dict[int, float] = {}
    for rank, idx in enumerate(sparse_order, start=1):
        fused[idx] = fused.get(idx, 0.0) + 1.0 / (k + rank)
    for rank, idx in enumerate(dense_order, start=1):
        fused[idx] = fused.get(idx, 0.0) + 1.0 / (k + rank)
    return sorted(fused.items(), key=lambda x: x[1], reverse=True)


def evaluate_ranking(ranked_indices: List[int], gold_idx: int) -> Tuple[float, float, float]:
    """Returns (hit@1, hit@3, mrr@5)."""
    top5 = ranked_indices[:5]
    hit1 = 1.0 if (top5 and top5[0] == gold_idx) else 0.0
    hit3 = 1.0 if gold_idx in top5[:3] else 0.0
    mrr5 = 0.0
    for r, idx in enumerate(top5, start=1):
        if idx == gold_idx:
            mrr5 = 1.0 / r
            break
    return hit1, hit3, mrr5


def main() -> None:
    chunks = load_compliance_chunks()
    print(f"Loaded {len(chunks)} real chunks from PDF/DOCX/MD compliance documents.")

    # Load real Hugging Face models
    emb_svc = EmbeddingService()
    rerank_svc = RerankingService()
    has_real_emb = bool(emb_svc.get_model(emb_svc.model_name))
    has_real_rerank = bool(rerank_svc.get_model(rerank_svc.model_name))
    print(f"Real Dense Model ({emb_svc.model_name}): {has_real_emb}")
    print(f"Real CrossEncoder ({rerank_svc.model_name}): {has_real_rerank}")

    doc_vecs = np.array(emb_svc.embed_documents([c["content"] for c in chunks]), dtype=np.float32)

    methods = ["bm25_sparse", "dense_bge_small", "hybrid_rrf_k60", "hybrid_rrf_plus_reranker"]
    stats = {m: {"hit1": [], "hit3": [], "mrr5": [], "lat_ms": []} for m in methods}

    matched_queries = 0
    for q_text, gold_marker in EVAL_QUERIES:
        gold_indices = [i for i, c in enumerate(chunks) if gold_marker.lower() in c["content"].lower()]
        if not gold_indices:
            print(f"  [WARN] Gold marker '{gold_marker}' not found in chunks!")
            continue
        gold_idx = gold_indices[0]
        matched_queries += 1

        # 1. BM25
        t0 = time.perf_counter()
        sp_order = bm25_rank(q_text, chunks)
        t_bm25 = (time.perf_counter() - t0) * 1000.0
        h1, h3, mrr = evaluate_ranking(sp_order, gold_idx)
        stats["bm25_sparse"]["hit1"].append(h1)
        stats["bm25_sparse"]["hit3"].append(h3)
        stats["bm25_sparse"]["mrr5"].append(mrr)
        stats["bm25_sparse"]["lat_ms"].append(t_bm25)

        # 2. Dense
        t0 = time.perf_counter()
        qv = np.array(emb_svc.embed_query(q_text), dtype=np.float32)
        sims = doc_vecs @ qv
        dn_order = [int(i) for i in np.argsort(-sims)]
        t_dense = (time.perf_counter() - t0) * 1000.0
        h1, h3, mrr = evaluate_ranking(dn_order, gold_idx)
        stats["dense_bge_small"]["hit1"].append(h1)
        stats["dense_bge_small"]["hit3"].append(h3)
        stats["dense_bge_small"]["mrr5"].append(mrr)
        stats["dense_bge_small"]["lat_ms"].append(t_dense)

        # 3. Hybrid RRF
        t0 = time.perf_counter()
        fused = rrf_fuse(sp_order, dn_order, k=60)
        rrf_order = [i for i, _ in fused]
        t_rrf = t_bm25 + t_dense + (time.perf_counter() - t0) * 1000.0
        h1, h3, mrr = evaluate_ranking(rrf_order, gold_idx)
        stats["hybrid_rrf_k60"]["hit1"].append(h1)
        stats["hybrid_rrf_k60"]["hit3"].append(h3)
        stats["hybrid_rrf_k60"]["mrr5"].append(mrr)
        stats["hybrid_rrf_k60"]["lat_ms"].append(t_rrf)

        # 4. Hybrid RRF + Cross-Encoder Reranker
        t0 = time.perf_counter()
        cand_dicts = [
            {"idx": idx, "content": chunks[idx]["content"], "rrf_score": score}
            for idx, score in fused[:min(8, len(fused))]
        ]
        reranked = rerank_svc.rerank(q_text, cand_dicts, top_k=5)
        rk_order = [c["idx"] for c in reranked]
        t_rk = t_rrf + (time.perf_counter() - t0) * 1000.0
        h1, h3, mrr = evaluate_ranking(rk_order, gold_idx)
        stats["hybrid_rrf_plus_reranker"]["hit1"].append(h1)
        stats["hybrid_rrf_plus_reranker"]["hit3"].append(h3)
        stats["hybrid_rrf_plus_reranker"]["mrr5"].append(mrr)
        stats["hybrid_rrf_plus_reranker"]["lat_ms"].append(t_rk)

    retrieval_summary = {
        m: {
            "recall_at_1": round(float(np.mean(v["hit1"])), 4),
            "recall_at_3": round(float(np.mean(v["hit3"])), 4),
            "mrr_at_5": round(float(np.mean(v["mrr5"])), 4),
            "avg_latency_ms": round(float(np.mean(v["lat_ms"])), 2),
        }
        for m, v in stats.items()
    }

    # Verify Claim Verification (Entity+Lexical vs Entity+NLI Cross-Encoder)
    claim_cases = [
        ("Apex Financial reported third-quarter net income of $4.25 Billion.", "$4.25 Billion", True),
        ("Apex Financial reported third-quarter net income of $9.99 Billion.", "$4.25 Billion", False),
        ("The standard beneficial ownership threshold is 25 percent of equity interests.", "25 percent", True),
        ("AML records must be retained for only 2 years after account termination.", "seven (7) years", False),
        ("Credit line recommendations exceeding $75,000 require dual human authorization.", "$75,000", True),
        ("Credit line recommendations exceeding $10,000 are automatically approved by AI.", "$75,000", False),
    ]
    nli_results = {}
    for use_nli in (False, True):
        verifier = CitationVerificationService(use_nli=use_nli)
        correct = 0
        for idx, (claim, marker, expected_supported) in enumerate(claim_cases, start=1):
            ev_chunk = next(c for c in chunks if marker.lower() in c["content"].lower())
            eid = ev_chunk["id"]
            import uuid as _uuid
            ev_reg = {
                eid: EvidenceItem(
                    evidence_id=eid,
                    chunk_id=_uuid.uuid4(),
                    document_id=_uuid.uuid4(),
                    document_version_id=_uuid.uuid4(),
                    document_title=ev_chunk["source"],
                    document_classification="INTERNAL",
                    page_number=ev_chunk["page"],
                    section_heading=None,
                    heading_breadcrumb=None,
                    content=ev_chunk["content"],
                    token_count=len(ev_chunk["content"].split()),
                    relevance_score=1.0,
                )
            }
            cits = [VerifiedCitation(
                citation_id=_uuid.uuid4(),
                raw_citation_text=f"[{eid}]",
                is_valid=True,
                evidence_id=eid,
                document_id=ev_reg[eid].document_id,
                document_version_id=ev_reg[eid].document_version_id,
                chunk_id=ev_reg[eid].chunk_id,
                document_title=ev_chunk["source"],
                section_heading=None,
                page_number=ev_chunk["page"],
                supporting_text_span=ev_chunk["content"][:200],
            )]
            vc = verifier.verify_claim(claim, idx, cits, ev_reg)
            pred_supported = vc.status in (ClaimStatus.SUPPORTED, ClaimStatus.PARTIALLY_SUPPORTED)
            if pred_supported == expected_supported:
                correct += 1
        key = "entity_plus_nli" if use_nli else "entity_lexical"
        nli_results[key] = {
            "mode_used": verifier.last_verification_mode,
            "accuracy": round(correct / len(claim_cases), 4),
            "correct": correct,
            "total": len(claim_cases),
        }

    report = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "corpus": {
            "num_documents": 3,
            "num_chunks": len(chunks),
            "num_queries": matched_queries,
        },
        "models_loaded": {
            "dense_embedding_model": emb_svc.model_name if has_real_emb else "hash_fallback",
            "reranker_model": rerank_svc.model_name if has_real_rerank else "lexical_fallback",
            "nli_model": nli_results["entity_plus_nli"]["mode_used"],
        },
        "retrieval_ablation": retrieval_summary,
        "claim_verification_ablation": nli_results,
    }
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
