from pathlib import Path
import math
import httpx
import pytest
import respx

from xbrain.config import load_models_config
from xbrain.embedder import (
    QUERY_INSTRUCTION_PREFIX,
    OllamaEmbedder,
    Reranker,
    mrl_truncate_and_normalize,
)


def test_load_models_config_expands_env_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_MODEL", "gemini-4-hydrogen")
    monkeypatch.delenv("MIMO_MODEL", raising=False)
    cfg_file = tmp_path / "models.yaml"
    cfg_file.write_text(
        "llm_router:\n"
        "  default_chain:\n"
        "    - name: gemini\n"
        "      model: ${GEMINI_MODEL:-gemini-3.5-flash-lite}\n"
        "    - name: mimo\n"
        "      model: ${MIMO_MODEL:-mimo-v2-flash}\n",
        encoding="utf-8",
    )
    loaded = load_models_config(cfg_file)
    chain = loaded["llm_router"]["default_chain"]
    assert chain[0]["model"] == "gemini-4-hydrogen"
    assert chain[1]["model"] == "mimo-v2-flash"


def test_mrl_truncate_and_normalize_produces_unit_1024_vector() -> None:
    raw = [float((i % 7) + 1) for i in range(2560)]
    out = mrl_truncate_and_normalize(raw, dims=1024)
    assert len(out) == 1024
    norm = math.sqrt(sum(x * x for x in out))
    assert abs(norm - 1.0) < 1e-6


def test_mrl_truncate_and_normalize_handles_zero_vector() -> None:
    out = mrl_truncate_and_normalize([0.0] * 1200, dims=1024)
    assert len(out) == 1024
    assert all(x == 0.0 for x in out)


@respx.mock
async def test_ollama_embedder_applies_query_prefix_only_on_queries() -> None:
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json
        payload = json.loads(request.content.decode("utf-8"))
        captured.append(payload)
        n = len(payload["input"]) if isinstance(payload["input"], list) else 1
        return httpx.Response(200, json={"embeddings": [[1.0] * 2560 for _ in range(n)]})

    respx.post("http://127.0.0.1:11434/api/embed").mock(side_effect=handler)
    embedder = OllamaEmbedder(base_url="http://127.0.0.1:11434", model="qwen3-embedding:4b")

    q_vec = await embedder.embed_query("BE3600 Pro IP")
    p_vecs = await embedder.embed_passages(["BE3600 Pro is .1"])

    assert len(q_vec) == 1024
    assert len(p_vecs) == 1 and len(p_vecs[0]) == 1024
    assert captured[0]["input"].startswith(QUERY_INSTRUCTION_PREFIX)
    assert captured[1]["input"] == ["BE3600 Pro is .1"]


@respx.mock
async def test_reranker_off_and_error_fallback_preserve_order() -> None:
    items = [{"id": "a", "content": "first"}, {"id": "b", "content": "second"}]
    off_reranker = Reranker(mode="off")
    assert [x["id"] for x in await off_reranker.rerank("q", items, top_k=2)] == ["a", "b"]

    respx.post("https://rerank.example/v1/rerank").mock(return_value=httpx.Response(503))
    cloud_reranker = Reranker(mode="cloud_api", base_url="https://rerank.example/v1/rerank", model="gte-rerank", api_key="k")
    assert [x["id"] for x in await cloud_reranker.rerank("q", items, top_k=2)] == ["a", "b"]
