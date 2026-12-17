# tests/test_integration_e2e.py
import os
from pathlib import Path

import httpx
import pytest

from xbrain.config import get_settings
from xbrain.db import Database

pytestmark = pytest.mark.skipif(
    os.environ.get("HOMEBRAIN_LIVE_E2E") != "1",
    reason="Set HOMEBRAIN_LIVE_E2E=1 on prod-node to run live PG+Ollama E2E tests",
)


async def _cleanup_e2e_artifacts(source_path: str | None) -> None:
    cfg = get_settings()
    db = Database(cfg.database_url)
    await db.open()
    try:
        await db.execute("DELETE FROM truth_history WHERE fact_key = %s", ("e2e.test.router",))
        await db.execute("DELETE FROM truth_facts WHERE key = %s", ("e2e.test.router",))
        await db.execute("DELETE FROM documents WHERE title = %s", ("E2E网络排查",))
    finally:
        await db.close()

    nas_root = Path(cfg.nas_brain_root)
    truth_md = nas_root / "truth" / "e2e.test.router.md"
    if truth_md.exists():
        truth_md.unlink()
    if source_path:
        doc_md = nas_root / "docs" / source_path
        if doc_md.exists():
            doc_md.unlink()


async def test_live_truth_doc_and_hybrid_search() -> None:
    doc_source_path: str | None = None
    try:
        async with httpx.AsyncClient(base_url="http://127.0.0.1:8765", timeout=60.0, trust_env=False) as client:
            h = await client.get("/health")
            assert h.status_code == 200
            assert h.json()["postgres"] == "ok"

            t1 = await client.post(
                "/api/v1/truth",
                json={"key": "e2e.test.router", "title": "E2E测试路由", "content": "旧路由器 AX3000"},
            )
            assert t1.status_code == 200
            assert t1.json()["version"] == 1

            t2 = await client.post(
                "/api/v1/truth",
                json={"key": "e2e.test.router", "title": "E2E测试路由", "content": "新路由器 BE3600 Pro (.1)"},
            )
            assert t2.status_code == 200
            assert t2.json()["version"] == 2

            d1 = await client.post(
                "/api/v1/ingest/doc",
                json={"title": "E2E网络排查", "content": "客厅腾达TEG2205D接索尼电视百兆网口上限10MB/s"},
            )
            assert d1.status_code == 200
            doc_source_path = d1.json().get("source_path")

            s1 = await client.post("/api/v1/search", json={"query": "TEG2205D"})
            assert any("TEG2205D" in r["content"] for r in s1.json()["results"])

            s2 = await client.post("/api/v1/search", json={"query": "客厅看电影为什么慢"})
            assert len(s2.json()["results"]) >= 1
    finally:
        await _cleanup_e2e_artifacts(doc_source_path)
