from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from xbrain.doc_service import DocService
from xbrain.truth_service import TruthService, parse_truth_markdown, render_truth_markdown


def _make_fake_conn_db(execute_results: list[dict[str, Any] | None]) -> tuple[MagicMock, list[tuple[str, Any]]]:
    """Build a mock Database whose `.connection()` yields a transactional conn recording SQL calls."""
    recorded: list[tuple[str, Any]] = []
    results_iter = iter(execute_results)

    class _FakeCursor:
        def __init__(self, row: dict[str, Any] | None) -> None:
            self._row = row

        async def fetchone(self) -> dict[str, Any] | None:
            return self._row

    class _FakeConn:
        async def execute(self, query: str, params: Any = ()) -> _FakeCursor:
            recorded.append((query, params))
            try:
                row = next(results_iter)
            except StopIteration:
                row = None
            return _FakeCursor(row)

        @asynccontextmanager
        async def transaction(self):
            yield

    fake_conn = _FakeConn()
    fake_db = MagicMock()

    @asynccontextmanager
    async def _connection():
        yield fake_conn

    fake_db.connection = _connection
    return fake_db, recorded


def test_truth_markdown_roundtrip() -> None:
    md = render_truth_markdown(
        key="home.network.topology",
        title="全屋网络拓扑",
        content="主路由 BE3600 Pro (.1)，旁路由 Mac mini (.10)",
        tags=["network", "home"],
        visibility="family",
        version=2,
        updated_at="2026-11-26T02:00:00+00:00",
    )
    parsed = parse_truth_markdown(md)
    assert parsed["key"] == "home.network.topology"
    assert parsed["title"] == "全屋网络拓扑"
    assert parsed["tags"] == ["network", "home"]
    assert parsed["visibility"] == "family"
    assert parsed["version"] == 2
    assert "BE3600 Pro" in parsed["content"]


def test_parse_truth_markdown_rejects_missing_frontmatter() -> None:
    with pytest.raises(ValueError, match="frontmatter"):
        parse_truth_markdown("# Plain markdown without frontmatter")


async def test_sync_from_nas_skips_unchanged_and_updates_modified(tmp_path: Path) -> None:
    truth_dir = tmp_path / "truth"
    truth_dir.mkdir(parents=True)
    (truth_dir / "home.test.md").write_text(
        render_truth_markdown("home.test", "Test", "new content", ["t1"], "private", 1, "2026-11-26T00:00:00Z"),
        encoding="utf-8",
    )
    (truth_dir / "home.same.md").write_text(
        render_truth_markdown("home.same", "Same", "same content", [], "private", 1, "2026-11-26T00:00:00Z"),
        encoding="utf-8",
    )
    (truth_dir / ".home.ignored.md").write_text("not-valid-frontmatter", encoding="utf-8")

    fake_db = MagicMock()
    fake_db.fetchall = AsyncMock(
        return_value=[
            {"key": "home.test", "content": "old content", "title": "Test", "tags": ["t1"], "visibility": "private"},
            {"key": "home.same", "content": "same content", "title": "Same", "tags": [], "visibility": "private"},
        ]
    )
    fake_embedder = MagicMock()
    fake_embedder.embed_passages = AsyncMock(return_value=[[0.1] * 1024])

    svc = TruthService(fake_db, fake_embedder, str(tmp_path))
    svc.upsert = AsyncMock(return_value={"key": "home.test", "version": 2})

    updated = await svc.sync_from_nas()
    assert len(updated) == 1
    assert updated[0]["key"] == "home.test"
    svc.upsert.assert_awaited_once_with(
        key="home.test",
        title="Test",
        content="new content",
        tags=["t1"],
        visibility="private",
        reason="nas_sync",
        source="",
        write_nas=False,
    )


def test_truth_markdown_source_roundtrip() -> None:
    from xbrain.truth_service import parse_truth_markdown, render_truth_markdown

    rendered = render_truth_markdown(
        key="home/test",
        title="Test",
        content="body",
        tags=["t1"],
        visibility="private",
        version=2,
        updated_at="2026-12-17T00:00:00Z",
        source="claude_code",
    )
    parsed = parse_truth_markdown(rendered)
    assert parsed["source"] == "claude_code"


async def test_truth_upsert_inserts_new_updates_existing_and_skips_noop(tmp_path: Path) -> None:
    fake_embedder = MagicMock()
    fake_embedder.embed_passages = AsyncMock(return_value=[[0.25] * 1024])

    # 1) Insert new truth fact and verify NAS file is written
    saved_v1 = {
        "id": "uuid-1",
        "key": "home.nas.ip",
        "title": "NAS IP",
        "content": "192.0.2.2",
        "tags": ["nas"],
        "visibility": "family",
        "version": 1,
        "source": "mcp",
        "updated_at": "2026-11-26T01:00:00+00:00",
    }
    db_insert, calls_insert = _make_fake_conn_db([None, saved_v1])
    svc_insert = TruthService(db_insert, fake_embedder, str(tmp_path))
    res_insert = await svc_insert.upsert(
        key="home.nas.ip",
        title="NAS IP",
        content="192.0.2.2",
        tags=["nas"],
        visibility="family",
    )
    assert res_insert["version"] == 1
    assert "INSERT INTO truth_facts" in calls_insert[1][0]
    nas_file = tmp_path / "truth" / "home.nas.ip.md"
    assert nas_file.is_file()
    parsed = parse_truth_markdown(nas_file.read_text(encoding="utf-8"))
    assert parsed["content"] == "192.0.2.2"
    assert parsed["version"] == 1

    # 2) Identical content returns existing without history insert or update
    db_noop, calls_noop = _make_fake_conn_db([saved_v1])
    svc_noop = TruthService(db_noop, fake_embedder, str(tmp_path))
    res_noop = await svc_noop.upsert(
        key="home.nas.ip",
        title="NAS IP",
        content="192.0.2.2",
        tags=["nas"],
        visibility="family",
    )
    assert res_noop["version"] == 1
    assert len(calls_noop) == 1  # Only SELECT ... FOR UPDATE

    # 3) Modified content archives previous version to truth_history and bumps version
    saved_v2 = {**saved_v1, "content": "192.0.2.20", "version": 2}
    db_update, calls_update = _make_fake_conn_db([saved_v1, None, saved_v2])
    svc_update = TruthService(db_update, fake_embedder, str(tmp_path))
    res_update = await svc_update.upsert(
        key="home.nas.ip",
        title="NAS IP",
        content="192.0.2.20",
        tags=["nas"],
        visibility="family",
        reason="ip changed",
    )
    assert res_update["version"] == 2
    assert "INSERT INTO truth_history" in calls_update[1][0]
    assert "UPDATE truth_facts" in calls_update[2][0]
    assert parse_truth_markdown(nas_file.read_text(encoding="utf-8"))["version"] == 2


async def test_truth_get_queries_exact_and_prefix(tmp_path: Path) -> None:
    fake_db = MagicMock()
    fake_db.fetchall = AsyncMock(return_value=[{"key": "home.net.1"}, {"key": "home.net.2"}])
    svc = TruthService(fake_db, MagicMock(), str(tmp_path))

    rows = await svc.get("home.net")
    assert [r["key"] for r in rows] == ["home.net.1", "home.net.2"]
    _, params = fake_db.fetchall.call_args.args
    assert params == ("home.net", "home.net/", "home.net", "home.net%")


async def test_doc_service_ingest_and_unchanged_skip(tmp_path: Path) -> None:
    content = "# 交换机配置\n\nTEG2205D 连接到 192.0.2.1。\n"
    fake_embedder = MagicMock()
    fake_embedder.embed_passages = AsyncMock(return_value=[[0.05] * 1024])

    db_ingest, calls_ingest = _make_fake_conn_db([{"id": "doc-uuid-1"}, None, None])
    db_ingest.fetchone = AsyncMock(return_value=None)

    doc_svc = DocService(db_ingest, fake_embedder, str(tmp_path))
    res = await doc_svc.ingest(
        title="家庭交换机笔记",
        content=content,
        source_path="network/switch.md",
        tags=["network", "switch"],
        visibility="family",
    )

    assert res["status"] == "ingested"
    assert res["document_id"] == "doc-uuid-1"
    assert res["source_path"] == "network/switch.md"
    assert res["chunk_count"] == 1
    assert (tmp_path / "docs" / "network" / "switch.md").read_text(encoding="utf-8") == content
    assert "INSERT INTO documents" in calls_ingest[0][0]
    assert "DELETE FROM doc_chunks" in calls_ingest[1][0]
    assert "INSERT INTO doc_chunks" in calls_ingest[2][0]
    fake_embedder.embed_passages.assert_awaited_once()

    # Unchanged SHA256 short-circuits before chunking/embedding
    import hashlib

    sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
    fake_embedder_skip = MagicMock()
    fake_embedder_skip.embed_passages = AsyncMock()
    db_skip = MagicMock()
    db_skip.fetchone = AsyncMock(return_value={"id": "doc-uuid-1", "sha256": sha, "chunk_count": 1})

    doc_svc_skip = DocService(db_skip, fake_embedder_skip, str(tmp_path))
    res_skip = await doc_svc_skip.ingest(
        title="家庭交换机笔记",
        content=content,
        source_path="network/switch.md",
    )
    assert res_skip == {
        "status": "unchanged",
        "document_id": "doc-uuid-1",
        "source_path": "network/switch.md",
        "chunk_count": 1,
        "kind": "resources",
        "entity_path": "",
    }
    fake_embedder_skip.embed_passages.assert_not_awaited()


async def test_doc_service_register_media(tmp_path: Path) -> None:
    fake_db = MagicMock()
    fake_db.fetchone = AsyncMock(
        return_value={
            "id": "media-1",
            "file_rel_path": "diagrams/vlan.png",
            "media_type": "image",
            "title": "VLAN Diagram",
            "visibility": "family",
        }
    )
    doc_svc = DocService(fake_db, MagicMock(), str(tmp_path))
    row = await doc_svc.register_media(
        file_rel_path="diagrams/vlan.png",
        media_type="image",
        sha256="abc123",
        title="VLAN Diagram",
        ocr_or_transcript="VLAN10 trunk",
        tags=["network"],
        visibility="family",
    )
    assert row["id"] == "media-1"
    assert row["file_rel_path"] == "diagrams/vlan.png"
    fake_db.fetchone.assert_awaited_once()


def test_sql_init_declares_lossless_document_columns() -> None:
    sql_path = Path(__file__).resolve().parents[1] / "sql" / "001_init.sql"
    sql_text = sql_path.read_text(encoding="utf-8")

    # CREATE TABLE documents must declare content and doc_kind
    create_section = sql_text.split("CREATE TABLE IF NOT EXISTS documents")[1].split(");")[0]
    assert "content" in create_section
    assert "doc_kind" in create_section
    assert "CHECK (doc_kind IN ('doc', 'spec', 'roadmap', 'runbook'))" in create_section

    # Idempotent migrations section must also add content and doc_kind
    migrations_section = sql_text.split("-- Idempotent migrations for existing databases")[1]
    assert "ALTER TABLE documents ADD COLUMN IF NOT EXISTS content TEXT NOT NULL DEFAULT ''" in migrations_section
    assert "ALTER TABLE documents ADD COLUMN IF NOT EXISTS doc_kind TEXT NOT NULL DEFAULT 'doc'" in migrations_section
    assert "CHECK (doc_kind IN ('doc', 'spec', 'roadmap', 'runbook'))" in migrations_section


async def test_doc_service_lossless_content_scrubbing_and_doc_kind(tmp_path: Path) -> None:
    import hashlib

    raw_content = (
        "# xBrain 架构规范\n\n"
        "token: sk-secret1234567890abcdef\n"
        "auth: Bearer supersecrettoken1234567890\n"
    )
    expected_scrubbed = (
        "# xBrain 架构规范\n\n"
        "token: [REDACTED]\n"
        "auth: Bearer [REDACTED]\n"
    )
    expected_sha = hashlib.sha256(expected_scrubbed.encode("utf-8")).hexdigest()

    fake_embedder = MagicMock()
    fake_embedder.embed_passages = AsyncMock(return_value=[[0.05] * 1024])

    # 1) Normalization of ./ prefix + secret scrubbing before hash/DB/NAS + spec inference
    db_spec, calls_spec = _make_fake_conn_db([{"id": "doc-spec-1"}, None, None])
    db_spec.fetchone = AsyncMock(return_value=None)
    svc = DocService(db_spec, fake_embedder, str(tmp_path))

    res_spec = await svc.ingest(
        title="xBrain Architecture",
        content=raw_content,
        source_path="./docs/superpowers/specs/2026-12-02-arch.md",
        tags=["tech"],
        visibility="private",
    )
    assert res_spec["status"] == "ingested"
    assert res_spec["source_path"] == "docs/superpowers/specs/2026-12-02-arch.md"
    assert res_spec["doc_kind"] == "spec"

    insert_query, insert_params = calls_spec[0]
    assert "INSERT INTO documents" in insert_query
    assert expected_scrubbed in insert_params
    assert expected_sha in insert_params
    assert "spec" in insert_params
    assert "sk-secret1234567890abcdef" not in str(insert_params)
    archived = (tmp_path / "docs" / "docs" / "superpowers" / "specs" / "2026-12-02-arch.md").read_text(encoding="utf-8")
    assert archived == expected_scrubbed

    # 2) Auto-inference for roadmap, runbook, doc
    for sp, expected_kind in [
        ("docs/superpowers/specs/2026-12-01-roadmap.md", "roadmap"),
        ("ops/nas-runbook.md", "runbook"),
        ("notes/general.md", "doc"),
    ]:
        db_k, _ = _make_fake_conn_db([{"id": f"id-{expected_kind}"}, None, None])
        db_k.fetchone = AsyncMock(return_value=None)
        svc_k = DocService(db_k, fake_embedder, str(tmp_path))
        r = await svc_k.ingest(title="Title", content="Simple body", source_path=sp)
        assert r["doc_kind"] == expected_kind

    # 3) Invalid doc_kind and unsafe source_path raise ValueError
    with pytest.raises(ValueError, match="doc_kind"):
        await svc.ingest(title="Bad", content="body", source_path="notes/a.md", doc_kind="invalid")

    with pytest.raises(ValueError, match="source_path"):
        await svc.ingest(title="Bad", content="body", source_path="../secret.md")


async def test_doc_service_get_document_three_tier_fallback(tmp_path: Path) -> None:
    from xbrain.text_utils import chunk_markdown

    full_md = (
        "# xBrain 架构设计\n\n"
        "```mermaid\nflowchart TD\n  A --> B\n```\n\n"
        "```python\nprint('hello')\n```\n"
    )

    # Tier 1: db
    db1 = MagicMock()
    db1.fetchone = AsyncMock(
        return_value={
            "id": "d1",
            "source_path": "docs/arch.md",
            "title": "xBrain 架构设计",
            "content": full_md,
            "doc_kind": "spec",
            "sha256": "abc",
            "tags": ["tech"],
            "visibility": "private",
            "chunk_count": 1,
            "updated_at": "2026-12-02T00:00:00Z",
        }
    )
    db1.fetchall = AsyncMock(return_value=[{"chunk_index": 0, "heading_path": "xBrain 架构设计", "content": "chunk0"}])
    svc1 = DocService(db1, MagicMock(), str(tmp_path))
    detail1 = await svc1.get_document("d1")
    assert detail1 is not None
    assert detail1["content"] == full_md
    assert detail1["document"]["content"] == full_md
    assert detail1["content_source"] == "db"

    # Tier 2: archive (DB content empty, disk file exists -> scrubbed)
    archive_file = tmp_path / "docs" / "legacy" / "note.md"
    archive_file.parent.mkdir(parents=True, exist_ok=True)
    archive_file.write_text("# Legacy\n\nsecret sk-legacy1234567890abcd\n", encoding="utf-8")

    db2 = MagicMock()
    db2.fetchone = AsyncMock(
        return_value={
            "id": "d2",
            "source_path": "legacy/note.md",
            "title": "Legacy",
            "content": "",
            "doc_kind": "doc",
            "sha256": "def",
            "tags": [],
            "visibility": "private",
            "chunk_count": 1,
            "updated_at": "2026-12-02T00:00:00Z",
        }
    )
    db2.fetchall = AsyncMock(return_value=[])
    svc2 = DocService(db2, MagicMock(), str(tmp_path))
    detail2 = await svc2.get_document("d2")
    assert detail2 is not None
    assert detail2["content_source"] == "archive"
    assert "[REDACTED]" in detail2["content"]
    assert "sk-legacy1234567890abcd" not in detail2["content"]

    # Tier 3: chunks_fallback (DB content empty, no disk file)
    sentences = [f"第{i}句架构说明，用于测试超过切分阈值后的重叠去重逻辑。" for i in range(1, 9)]
    multi_section_long_md = (
        "# xBrain 架构设计\n\n"
        "## 子系统一\n\n"
        + "".join(sentences)
        + "\n\n```python\ndef demo():\n    return 42\n```\n"
    )
    chunks = chunk_markdown(title="xBrain 架构设计", text=multi_section_long_md, max_chars=240, overlap=60)
    assert len(chunks) >= 2

    db3 = MagicMock()
    db3.fetchone = AsyncMock(
        return_value={
            "id": "d3",
            "source_path": "missing/long.md",
            "title": "xBrain 架构设计",
            "content": "",
            "doc_kind": "spec",
            "sha256": "ghi",
            "tags": [],
            "visibility": "private",
            "chunk_count": len(chunks),
            "updated_at": "2026-12-02T00:00:00Z",
        }
    )
    db3.fetchall = AsyncMock(return_value=chunks)
    svc3 = DocService(db3, MagicMock(), str(tmp_path))
    detail3 = await svc3.get_document("d3")
    assert detail3 is not None
    assert detail3["content_source"] == "chunks_fallback"
    reconstructed = detail3["content"]
    assert "[xBrain 架构设计" not in reconstructed
    assert reconstructed.count("# xBrain 架构设计") == 1
    assert "## 子系统一" in reconstructed
    assert "def demo():" in reconstructed
    # Ensure overlap was deduplicated cleanly and every sentence appears exactly once
    for s in sentences:
        assert reconstructed.count(s) == 1
