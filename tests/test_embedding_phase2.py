from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from xbrain.embedder import (
    QUERY_INSTRUCTION_PREFIX,
    EmbeddingBlockedError,
    HotSwappableEmbedder,
    OllamaEmbedder,
    OpenAICompatibleEmbedder,
    build_embedder,
)
from xbrain.reembed_service import ReembedService, verify_or_init_fingerprint
from xbrain.server import create_app


@pytest.mark.asyncio
@respx.mock
async def test_ollama_query_prefix_only_for_qwen3() -> None:
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"embeddings": [[1.0] * 1024]})

    respx.post("http://127.0.0.1:11434/api/embed").mock(side_effect=handler)

    qwen = OllamaEmbedder(model="qwen3-embedding:4b")
    await qwen.embed_query("hello")
    assert captured[0]["input"].startswith(QUERY_INSTRUCTION_PREFIX)

    bge = OllamaEmbedder(model="bge-m3")
    await bge.embed_query("hello")
    assert captured[1]["input"] == "hello"


@pytest.mark.asyncio
@respx.mock
async def test_openai_compatible_embedder_sorts_normalizes_and_falls_back_dimensions() -> None:
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append(body)
        if "dimensions" in body:
            return httpx.Response(400, json={"error": "dimensions not supported"})
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 1, "embedding": [0.0, 3.0] + [0.0] * 1500},
                    {"index": 0, "embedding": [4.0, 0.0] + [0.0] * 1500},
                ]
            },
        )

    respx.post("https://api.example.com/v1/embeddings").mock(side_effect=handler)

    emb = OpenAICompatibleEmbedder(
        base_url="https://api.example.com/v1",
        model="text-embedding-3-small",
        api_key="sk-test",
        dims=1024,
    )
    vecs = await emb.embed_passages(["first", "second"])
    assert len(calls) == 2
    assert "dimensions" in calls[0]
    assert "dimensions" not in calls[1]
    assert len(vecs) == 2
    assert len(vecs[0]) == 1024
    assert math.isclose(vecs[0][0], 1.0, rel_tol=1e-6)
    assert math.isclose(vecs[1][1], 1.0, rel_tol=1e-6)


@pytest.mark.asyncio
async def test_hot_swappable_embedder_write_lock_and_swap() -> None:
    class _StubEmbedder(OllamaEmbedder):
        async def embed_passages(self, texts: list[str], batch_size: int = 16) -> list[list[float]]:
            return [[1.0] * self.dims for _ in texts]

    e1 = _StubEmbedder(model="bge-m3")
    e2 = _StubEmbedder(model="nomic-embed-text")
    proxy = HotSwappableEmbedder(e1)

    proxy.set_write_blocked("locked")
    with pytest.raises(EmbeddingBlockedError, match="locked"):
        await proxy.embed_passages(["abc"])

    proxy.swap(e2)
    proxy.set_write_blocked(None)
    assert proxy.model == "nomic-embed-text"
    assert len(await proxy.embed_passages(["abc"])) == 1


@pytest.mark.asyncio
async def test_verify_or_init_fingerprint_init_match_and_mismatch() -> None:
    stored: dict[str, Any] = {}

    class _FakeDB:
        async def fetchone(self, sql: str, params: Any = ()) -> dict[str, Any] | None:
            if "system_meta" in sql:
                return stored.get("row")
            return None

        async def execute(self, sql: str, params: Any = ()) -> None:
            if "INSERT INTO system_meta" in sql:
                stored["row"] = {"value": json.loads(params[1])}

    db = _FakeDB()
    proxy = HotSwappableEmbedder(build_embedder("ollama", model="bge-m3"))

    # First run initializes system_meta
    res1 = await verify_or_init_fingerprint(db, proxy)
    assert res1["status"] == "initialized"
    assert res1["matched"] is True
    assert proxy.write_blocked_reason is None

    # Matching config stays unlocked
    res2 = await verify_or_init_fingerprint(db, proxy)
    assert res2["status"] == "matched"
    assert res2["matched"] is True
    assert proxy.write_blocked_reason is None

    # Mismatched config locks writes
    proxy_other = HotSwappableEmbedder(build_embedder("openai_compatible", model="text-embedding-3-small", base_url="https://api.example.com/v1"))
    res3 = await verify_or_init_fingerprint(db, proxy_other)
    assert res3["status"] == "mismatch"
    assert res3["matched"] is False
    assert proxy_other.write_blocked_reason is not None


@pytest.mark.asyncio
async def test_reembed_service_success_and_failure_rollback() -> None:
    updates: list[tuple[str, Any]] = []
    meta: dict[str, Any] = {"value": {"provider": "ollama", "model": "bge-m3", "dims": 1024}}

    class _FakeDB:
        async def fetchone(self, sql: str, params: Any = ()) -> dict[str, Any] | None:
            if "COUNT(*)" in sql:
                return {"cnt": 1}
            if "system_meta" in sql:
                return meta
            return None

        async def fetchall(self, sql: str, params: Any = ()) -> list[dict[str, Any]]:
            if "FROM truth_facts" in sql:
                return [{"id": "00000000-0000-0000-0000-000000000001", "title": "T", "content": "C"}]
            if "FROM doc_chunks" in sql:
                return [{"id": "00000000-0000-0000-0000-000000000002", "content": "Chunk"}]
            if "FROM short_term_memories" in sql:
                return [{"id": "00000000-0000-0000-0000-000000000003", "title": "S", "summary": "Sum", "anchors": ["a1"], "next_actions": ["n1"]}]
            if "FROM backlog_items" in sql:
                return [{"id": "00000000-0000-0000-0000-000000000004", "title": "B", "summary": "BSum"}]
            if "FROM xbrain_mem0" in sql:
                return [{"id": "00000000-0000-0000-0000-000000000005", "data": "Mem"}]
            return []

        async def execute(self, sql: str, params: Any = ()) -> None:
            updates.append((sql.strip(), params))
            if "INSERT INTO system_meta" in sql:
                meta["value"] = json.loads(params[1])

    class _GoodEmbedder(OllamaEmbedder):
        async def embed_passages(self, texts: list[str], batch_size: int = 16) -> list[list[float]]:
            return [[0.5] * self.dims for _ in texts]

    class _FailingEmbedder(OllamaEmbedder):
        def __init__(self) -> None:
            super().__init__(model="broken-model")
            self.calls = 0

        async def embed_passages(self, texts: list[str], batch_size: int = 16) -> list[list[float]]:
            self.calls += 1
            if self.calls == 1:
                return [[0.5] * self.dims for _ in texts]
            raise RuntimeError("upstream 500")

    proxy = HotSwappableEmbedder(_GoodEmbedder(model="bge-m3"))
    svc = ReembedService(_FakeDB(), proxy, batch_size=2)

    # Failure during migration leaves old fingerprint & proxy intact
    with pytest.raises(RuntimeError, match="upstream 500"):
        await svc.run_reembed(_FailingEmbedder())
    assert svc.get_status()["status"] == "failed"
    assert meta["value"]["model"] == "bge-m3"
    assert proxy.model == "bge-m3"

    # Success updates all 5 tables, swaps proxy, updates system_meta, and clears write lock
    target = _GoodEmbedder(model="nomic-embed-text")
    res = await svc.run_reembed(target)
    assert res["status"] == "completed"
    assert res["processed"] == 5
    assert meta["value"]["model"] == "nomic-embed-text"
    assert proxy.model == "nomic-embed-text"
    assert proxy.write_blocked_reason is None


@respx.mock
def test_admin_embedding_endpoints(tmp_path: Path) -> None:
    respx.post("http://127.0.0.1:11434/api/embed").mock(
        return_value=httpx.Response(200, json={"embeddings": [[1.0] * 1024]})
    )

    fake_db = MagicMock()
    fake_db.fetchone = AsyncMock(return_value={"value": {"provider": "ollama", "model": "bge-m3", "dims": 1024}, "cnt": 2})
    fake_db.fetchall = AsyncMock(return_value=[])
    fake_db.execute = AsyncMock()
    fake_alerts = MagicMock()
    fake_alerts.status.return_value = {"active": False, "active_alerts": []}
    fake_orch = MagicMock()
    fake_orch.get_metrics.return_value = {"daily_calls": 0, "daily_max_calls": 120, "channel_hits": {}}

    proxy = HotSwappableEmbedder(build_embedder("ollama", model="bge-m3"))
    reembed_svc = ReembedService(fake_db, proxy)

    app = create_app(
        override_deps={
            "db": fake_db,
            "embedder": proxy,
            "reembed": reembed_svc,
            "embedding_fingerprint_status": {"matched": True},
            "alerts": fake_alerts,
            "orchestrator": fake_orch,
            "nas_root": str(tmp_path),
        },
        manage_lifespan=False,
    )
    client = TestClient(app)

    st = client.get("/api/v1/admin/embedding/status")
    assert st.status_code == 200
    assert st.json()["matched"] is True
    assert st.json()["configured_fingerprint"]["model"] == "bge-m3"

    probe = client.post("/api/v1/admin/embedding/test", json={"provider": "ollama", "model": "bge-m3"})
    assert probe.status_code == 200
    assert probe.json()["ok"] is True
    assert probe.json()["dims"] == 1024

    reembed_status = client.get("/api/v1/admin/embedding/reembed/status")
    assert reembed_status.status_code == 200
    assert reembed_status.json()["status"] == "idle"
