from __future__ import annotations

import math
from abc import ABC, abstractmethod
from typing import Any

import httpx

QUERY_INSTRUCTION_PREFIX = (
    "Instruct: Given a search query, retrieve relevant personal knowledge, "
    "technical notes, or memory passages that answer the query\nQuery: "
)


class EmbeddingBlockedError(RuntimeError):
    """Raised when embedding writes are blocked by fingerprint mismatch or active migration."""


def mrl_truncate_and_normalize(vec: list[float], dims: int = 1024) -> list[float]:
    """Truncate/pad a Matryoshka embedding to `dims` and L2-normalize it."""
    sliced = [float(x) for x in vec[:dims]]
    if len(sliced) < dims:
        sliced.extend([0.0] * (dims - len(sliced)))
    norm = math.sqrt(sum(x * x for x in sliced))
    if norm < 1e-12:
        return [0.0] * dims
    return [x / norm for x in sliced]


class BaseEmbedder(ABC):
    """Abstract async embedding provider interface with 1024-dim MRL normalization."""

    provider: str
    base_url: str
    model: str
    dims: int

    def fingerprint(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "dims": int(self.dims),
        }

    @abstractmethod
    async def embed_query(self, query: str) -> list[float]:
        """Embed a single search query."""

    @abstractmethod
    async def embed_passages(self, texts: list[str], batch_size: int = 16) -> list[list[float]]:
        """Embed passage texts in batches."""


class OllamaEmbedder(BaseEmbedder):
    """Async client for Ollama `/api/embed` with MRL truncation & L2 normalization."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:11434",
        model: str = "bge-m3",
        keep_alive: str = "30m",
        dims: int = 1024,
        timeout: float = 120.0,
    ) -> None:
        self.provider = "ollama"
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.keep_alive = keep_alive
        self.dims = int(dims)
        self.timeout = timeout

    async def _call_embed(self, inputs: str | list[str]) -> list[list[float]]:
        payload = {
            "model": self.model,
            "input": inputs,
            "keep_alive": self.keep_alive,
        }
        async with httpx.AsyncClient(timeout=self.timeout, trust_env=False) as client:
            resp = await client.post(f"{self.base_url}/api/embed", json=payload)
            resp.raise_for_status()
            data = resp.json()
        raw_vecs = data.get("embeddings") or []
        return [mrl_truncate_and_normalize(v, self.dims) for v in raw_vecs]

    async def embed_query(self, query: str) -> list[float]:
        """Embed a search query (with Qwen3 instruction prefix when using qwen3 models)."""
        text = f"{QUERY_INSTRUCTION_PREFIX}{query}" if "qwen3" in self.model.lower() else query
        vecs = await self._call_embed(text)
        return vecs[0]

    async def embed_passages(self, texts: list[str], batch_size: int = 16) -> list[list[float]]:
        """Embed passage texts without the query instruction prefix."""
        if not texts:
            return []
        vecs: list[list[float]] = []
        for i in range(0, len(texts), batch_size):
            vecs.extend(await self._call_embed(texts[i : i + batch_size]))
        return vecs


class OpenAICompatibleEmbedder(BaseEmbedder):
    """Async client for OpenAI-compatible `/embeddings` endpoints."""

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str = "",
        dims: int = 1024,
        timeout: float = 60.0,
        send_dimensions: bool = True,
    ) -> None:
        self.provider = "openai_compatible"
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = "".join((api_key or "").split())
        self.dims = int(dims)
        self.timeout = timeout
        self._supports_dimensions = send_dimensions

    @property
    def _endpoint(self) -> str:
        if self.base_url.endswith("/embeddings"):
            return self.base_url
        return f"{self.base_url}/embeddings"

    async def _call_embed(self, inputs: list[str]) -> list[list[float]]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        payload: dict[str, Any] = {"model": self.model, "input": inputs}
        if self._supports_dimensions:
            payload["dimensions"] = self.dims

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.post(self._endpoint, json=payload, headers=headers)
            if resp.status_code in (400, 422) and "dimensions" in payload:
                self._supports_dimensions = False
                payload.pop("dimensions", None)
                resp = await client.post(self._endpoint, json=payload, headers=headers)
            resp.raise_for_status()
            data = resp.json()

        items = sorted(data.get("data") or [], key=lambda item: int(item.get("index", 0)))
        return [mrl_truncate_and_normalize(item["embedding"], self.dims) for item in items]

    async def embed_query(self, query: str) -> list[float]:
        """Embed a single search query."""
        vecs = await self.embed_passages([query])
        return vecs[0]

    async def embed_passages(self, texts: list[str], batch_size: int = 16) -> list[list[float]]:
        """Embed passage texts in batches."""
        if not texts:
            return []
        vecs: list[list[float]] = []
        for i in range(0, len(texts), batch_size):
            vecs.extend(await self._call_embed(texts[i : i + batch_size]))
        return vecs


class HotSwappableEmbedder(BaseEmbedder):
    """Thread-safe proxy around a ``BaseEmbedder`` supporting write-lock and atomic swap."""

    def __init__(self, delegate: BaseEmbedder) -> None:
        self._delegate = delegate
        self.write_blocked_reason: str | None = None

    @property
    def provider(self) -> str:
        return self._delegate.provider

    @property
    def base_url(self) -> str:
        return self._delegate.base_url

    @property
    def model(self) -> str:
        return self._delegate.model

    @property
    def dims(self) -> int:
        return self._delegate.dims

    def fingerprint(self) -> dict[str, Any]:
        return self._delegate.fingerprint()

    def swap(self, new_embedder: BaseEmbedder) -> None:
        self._delegate = new_embedder

    def set_write_blocked(self, reason: str | None) -> None:
        self.write_blocked_reason = reason

    async def embed_query(self, query: str) -> list[float]:
        return await self._delegate.embed_query(query)

    async def embed_passages(self, texts: list[str], batch_size: int = 16) -> list[list[float]]:
        if self.write_blocked_reason:
            raise EmbeddingBlockedError(self.write_blocked_reason)
        return await self._delegate.embed_passages(texts, batch_size=batch_size)


def build_embedder(
    provider: str,
    *,
    model: str,
    base_url: str = "",
    api_key: str = "",
    dims: int = 1024,
    keep_alive: str = "30m",
) -> BaseEmbedder:
    """Instantiate a concrete ``BaseEmbedder`` for ``ollama`` or ``openai_compatible``."""
    norm_provider = (provider or "ollama").strip().lower()
    if norm_provider == "openai":
        norm_provider = "openai_compatible"
    clean_model = (model or "").strip()
    if not clean_model:
        raise ValueError("embedding model is required")

    if norm_provider == "ollama":
        resolved_url = (base_url or "http://127.0.0.1:11434").strip()
        return OllamaEmbedder(
            base_url=resolved_url,
            model=clean_model,
            keep_alive=keep_alive,
            dims=int(dims),
        )
    if norm_provider == "openai_compatible":
        resolved_url = (base_url or "").strip()
        if not resolved_url:
            raise ValueError("embedding_base_url is required for openai_compatible provider")
        return OpenAICompatibleEmbedder(
            base_url=resolved_url,
            model=clean_model,
            api_key=api_key,
            dims=int(dims),
        )
    raise ValueError(f"Unsupported embedding provider: {provider}")


def build_embedder_from_settings(cfg: Any) -> BaseEmbedder:
    """Build the configured ``BaseEmbedder`` from a ``Settings`` object."""
    provider = getattr(cfg, "embedding_provider", "ollama") or "ollama"
    base_url = getattr(cfg, "embedding_base_url", "") or ""
    if provider.strip().lower() == "ollama" and not base_url:
        base_url = getattr(cfg, "ollama_base_url", "http://127.0.0.1:11434")
    return build_embedder(
        provider=provider,
        model=getattr(cfg, "embedding_model", "bge-m3"),
        base_url=base_url,
        api_key=getattr(cfg, "embedding_api_key", "") or "",
        dims=int(getattr(cfg, "embedding_dims", 1024) or 1024),
        keep_alive=getattr(cfg, "embedding_keep_alive", "30m") or "30m",
    )


class Reranker:
    """Optional cross-encoder/API reranker with safe fallback to original order."""

    def __init__(
        self,
        mode: str = "off",
        base_url: str = "",
        model: str = "",
        api_key: str = "",
        timeout: float = 8.0,
    ) -> None:
        self.mode = mode
        self.base_url = base_url
        self.model = model
        self.api_key = api_key
        self.timeout = timeout

    async def rerank(self, query: str, items: list[dict[str, Any]], top_k: int) -> list[dict[str, Any]]:
        """Rerank candidate items via configured API, or return `items[:top_k]` on off/error."""
        if self.mode == "off" or not items or not self.base_url:
            return items[:top_k]
        docs = [item.get("content", "") for item in items]
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        payload = {"model": self.model, "query": query, "documents": docs, "top_n": top_k}
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(self.base_url, json=payload, headers=headers)
                resp.raise_for_status()
                results = resp.json().get("results", [])
            ranked: list[dict[str, Any]] = []
            for r in results:
                idx = int(r["index"])
                if 0 <= idx < len(items):
                    entry = dict(items[idx])
                    entry["rerank_score"] = float(r.get("relevance_score", 0.0))
                    ranked.append(entry)
            return ranked[:top_k] if ranked else items[:top_k]
        except (httpx.HTTPError, KeyError, ValueError, TypeError):
            return items[:top_k]
