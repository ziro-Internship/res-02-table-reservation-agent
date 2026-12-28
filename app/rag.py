"""Lightweight local RAG pipeline for restaurant knowledge documents (Day 10)."""

import hashlib
import math
import os
import re
from pathlib import Path
from typing import Any

from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_core.vectorstores import VectorStore

KNOWLEDGE_DIR = Path(__file__).resolve().parents[1] / "knowledge"
TOKEN_PATTERN = re.compile(r"[a-z0-9]+")
STOPWORDS = {
    "a", "an", "and", "are", "at", "be", "can", "do", "for", "has", "have",
    "how", "i", "in", "is", "it", "of", "on", "or", "our", "the", "to",
    "was", "we", "were", "what", "when", "with", "you", "your",
}
DEFAULT_MIN_SCORE = 0.08


class LocalHashedEmbeddings(Embeddings):
    """Deterministic local token/bigram hashed embeddings for offline RAG & testing."""

    def __init__(self, dimensions: int = 1024) -> None:
        self.dimensions = dimensions

    def _embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dimensions
        raw_tokens = TOKEN_PATTERN.findall(text.casefold())
        tokens = [t for t in raw_tokens if t not in STOPWORDS]
        if not tokens:
            return vector

        features = list(tokens)
        features.extend(t[:-1] for t in tokens if len(t) > 3 and t.endswith("s"))
        features.extend(f"{a}_{b}" for a, b in zip(tokens, tokens[1:]))
        for token in features:
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            bucket = int.from_bytes(digest[:4], "big") % self.dimensions
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vector[bucket] += sign

        norm = math.sqrt(sum(v * v for v in vector))
        if norm == 0.0:
            return vector
        return [v / norm for v in vector]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)


def get_embeddings() -> Embeddings:
    """Return configured embeddings provider, or LocalHashedEmbeddings when offline."""
    model = os.getenv("EMBEDDING_MODEL", "").strip()
    if not model:
        return LocalHashedEmbeddings()

    provider, sep, model_id = model.partition(":")
    resolved_model = model_id.strip() if sep else model
    provider_key = provider.strip().casefold() if sep else (
        "google_genai" if "gemini" in resolved_model.lower() else "openai"
    )

    if provider_key == "google_genai" and os.getenv("GOOGLE_API_KEY", "").strip():
        from langchain_google_genai import GoogleGenerativeAIEmbeddings

        dim_raw = os.getenv("EMBEDDING_DIMENSIONS", "768").strip()
        kwargs: dict[str, Any] = {"model": resolved_model}
        if dim_raw.isdigit():
            kwargs["output_dimensionality"] = int(dim_raw)
        return GoogleGenerativeAIEmbeddings(**kwargs)

    if provider_key == "openai" and os.getenv("OPENAI_API_KEY", "").strip():
        from langchain_openai import OpenAIEmbeddings

        return OpenAIEmbeddings(model=resolved_model)

    return LocalHashedEmbeddings()


def load_knowledge_documents(knowledge_dir: Path | None = None) -> list[Document]:
    """Load Markdown and text knowledge files from the knowledge directory."""
    directory = knowledge_dir or KNOWLEDGE_DIR
    if not directory.exists() or not directory.is_dir():
        return []

    documents: list[Document] = []
    for file_path in sorted(directory.iterdir()):
        if not file_path.is_file() or file_path.suffix.lower() not in {".md", ".txt"}:
            continue
        text = file_path.read_text(encoding="utf-8").strip()
        if not text:
            continue
        documents.append(
            Document(
                page_content=text,
                metadata={"source": file_path.name},
            )
        )
    return documents


def chunk_documents(
    documents: list[Document],
    *,
    chunk_size: int = 450,
    chunk_overlap: int = 60,
) -> list[Document]:
    """Split documents by Markdown headings and bounded character windows."""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive.")
    if chunk_overlap < 0 or chunk_overlap >= chunk_size:
        raise ValueError("chunk_overlap must be non-negative and smaller than chunk_size.")

    chunks: list[Document] = []
    for doc in documents:
        sections = re.split(r"(?m)^(?=##\s+)", doc.page_content.strip())
        chunk_index = 0
        for section in sections:
            section_text = section.strip()
            if not section_text:
                continue
            if len(section_text) <= chunk_size:
                chunks.append(
                    Document(
                        page_content=section_text,
                        metadata={**doc.metadata, "chunk_index": chunk_index},
                    )
                )
                chunk_index += 1
                continue

            start = 0
            while start < len(section_text):
                end = min(start + chunk_size, len(section_text))
                piece = section_text[start:end].strip()
                if piece:
                    chunks.append(
                        Document(
                            page_content=piece,
                            metadata={**doc.metadata, "chunk_index": chunk_index},
                        )
                    )
                    chunk_index += 1
                if end >= len(section_text):
                    break
                start = end - chunk_overlap
    return chunks


class LocalVectorStore(VectorStore):
    """Pure-Python in-memory cosine-similarity VectorStore (no numpy required)."""

    def __init__(self, embedding: Embeddings) -> None:
        self._embedding = embedding
        self._entries: list[tuple[Document, list[float]]] = []

    @property
    def embeddings(self) -> Embeddings:
        return self._embedding

    def add_texts(
        self,
        texts: list[str],
        metadatas: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> list[str]:
        vectors = self._embedding.embed_documents(list(texts))
        ids: list[str] = []
        for idx, (text, vector) in enumerate(zip(texts, vectors)):
            meta = dict(metadatas[idx]) if metadatas and idx < len(metadatas) else {}
            doc = Document(page_content=text, metadata=meta)
            self._entries.append((doc, vector))
            ids.append(str(len(self._entries) - 1))
        return ids

    @classmethod
    def from_texts(
        cls,
        texts: list[str],
        embedding: Embeddings,
        metadatas: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> "LocalVectorStore":
        store = cls(embedding=embedding)
        store.add_texts(texts, metadatas=metadatas, **kwargs)
        return store

    @staticmethod
    def _cosine(a: list[float], b: list[float]) -> float:
        dot = sum(x * y for x, y in zip(a, b))
        norm_a = math.sqrt(sum(x * x for x in a))
        norm_b = math.sqrt(sum(y * y for y in b))
        if norm_a == 0.0 or norm_b == 0.0:
            return 0.0
        return dot / (norm_a * norm_b)

    def similarity_search_with_score(
        self,
        query: str,
        k: int = 4,
        **kwargs: Any,
    ) -> list[tuple[Document, float]]:
        query_vec = self._embedding.embed_query(query)
        scored = [
            (doc, self._cosine(query_vec, vec))
            for doc, vec in self._entries
        ]
        scored.sort(key=lambda item: item[1], reverse=True)
        return scored[:k]

    def similarity_search(
        self,
        query: str,
        k: int = 4,
        **kwargs: Any,
    ) -> list[Document]:
        return [doc for doc, _ in self.similarity_search_with_score(query, k=k, **kwargs)]


def build_vector_store(
    knowledge_dir: Path | None = None,
    embeddings: Embeddings | None = None,
) -> LocalVectorStore | None:
    """Load, chunk, embed, and index knowledge documents into LocalVectorStore."""
    docs = load_knowledge_documents(knowledge_dir)
    if not docs:
        return None
    chunks = chunk_documents(docs)
    if not chunks:
        return None
    embedder = embeddings or get_embeddings()
    store = LocalVectorStore(embedding=embedder)
    store.add_documents(chunks)
    return store


def retrieve_restaurant_context(
    query: str,
    *,
    k: int = 3,
    min_score: float = DEFAULT_MIN_SCORE,
    knowledge_dir: Path | None = None,
    embeddings: Embeddings | None = None,
) -> dict[str, Any]:
    """Retrieve relevant restaurant knowledge chunks with source metadata."""
    if not isinstance(query, str) or not query.strip():
        return {
            "ok": True,
            "found": False,
            "context": "",
            "sources": [],
            "chunks": [],
            "message": "Please provide a question about restaurant policies or facilities.",
        }

    try:
        store = build_vector_store(knowledge_dir=knowledge_dir, embeddings=embeddings)
        if store is None:
            return {
                "ok": True,
                "found": False,
                "context": "",
                "sources": [],
                "chunks": [],
                "message": (
                    "No restaurant knowledge documents are available. "
                    "Please confirm this information with restaurant staff."
                ),
            }
        results = store.similarity_search_with_score(query.strip(), k=k)
    except Exception:
        return {
            "ok": False,
            "found": False,
            "context": "",
            "sources": [],
            "chunks": [],
            "message": (
                "Unable to retrieve restaurant knowledge right now. "
                "Please confirm this information with restaurant staff."
            ),
        }

    filtered = [
        (doc, float(score))
        for doc, score in results
        if float(score) >= min_score
    ]
    if not filtered:
        return {
            "ok": True,
            "found": False,
            "context": "",
            "sources": [],
            "chunks": [],
            "message": (
                "No relevant restaurant policy or facility information was found. "
                "Please confirm this with restaurant staff."
            ),
        }

    sources: list[str] = []
    chunks_out: list[dict[str, Any]] = []
    context_parts: list[str] = []
    for doc, score in filtered:
        source = str(doc.metadata.get("source", "unknown"))
        if source not in sources:
            sources.append(source)
        chunks_out.append(
            {
                "source": source,
                "score": round(score, 4),
                "content": doc.page_content,
            }
        )
        context_parts.append(f"[{source}]\n{doc.page_content}")

    return {
        "ok": True,
        "found": True,
        "context": "\n\n".join(context_parts),
        "sources": sources,
        "chunks": chunks_out,
    }
