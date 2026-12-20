"""Offline evaluation for the RAG pipeline.

Retrieval quality (Recall@k, Precision@k, MRR, nDCG@k, Hit@k), out-of-scope
rejection and grounded-answer faithfulness, measured on a fixed knowledge base
with LLM-judged graded relevance labels. See modules/rag/eval/README.md.
"""
