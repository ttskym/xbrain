"""Client rules block has one source: `scripts/xbrain_rules_block.md`, served by the server.

The macOS app used to embed its own copy (v2) and write it back into every AI client on
"one-click connect"; this endpoint lets the client fetch the canonical block at runtime.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from xbrain.server import create_app

ROOT = Path(__file__).resolve().parents[1]


def _client(tmp_path) -> TestClient:
    app = create_app(
        override_deps={
            "db": MagicMock(), "embedder": MagicMock(), "router": MagicMock(), "search": MagicMock(),
            "truth": MagicMock(), "doc": MagicMock(), "mem": MagicMock(), "nas_root": str(tmp_path),
        },
        manage_lifespan=False,
    )
    return TestClient(app)


def test_rules_block_endpoint_serves_the_repo_file_with_its_sha256(tmp_path) -> None:
    r = _client(tmp_path).get("/api/v1/admin/rules-block")
    assert r.status_code == 200, r.text
    body = r.json()
    expected = (ROOT / "scripts" / "xbrain_rules_block.md").read_text(encoding="utf-8")
    assert body["content"] == expected
    assert body["sha256"] == hashlib.sha256(expected.encode("utf-8")).hexdigest()
    # the block the server hands out is the current contract, not the pre-refinement v2
    assert "channels=[" in body["content"]
    assert "Admission (what never enters xBrain)" in body["content"]
    assert body["content"].startswith("<!-- XBRAIN:START -->") and body["content"].rstrip().endswith("<!-- XBRAIN:END -->")
