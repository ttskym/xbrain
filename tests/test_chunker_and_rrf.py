from xbrain.text_utils import chunk_markdown, rrf_fuse, tokenize_for_fts


def test_tokenize_for_fts_preserves_ip_and_model_tokens() -> None:
    tokens = tokenize_for_fts("客厅腾达TEG2205D交换机IP是192.0.2.10端口2224")
    assert "192.0.2.10" in tokens
    assert "TEG2205D" in tokens
    assert "2224" in tokens
    assert "交换机" in tokens


def test_chunk_markdown_preserves_heading_paths_and_respects_size() -> None:
    md = (
        "# 网络拓扑\n\n"
        "## 弱电箱\n\n"
        + ("光猫连接腾达交换机端口1。\n" * 60)
        + "\n## 客厅\n\nBE3600 Pro 在客厅做主路由。"
    )
    chunks = chunk_markdown("家庭网络", md, max_chars=300, overlap=50)
    assert len(chunks) >= 3
    assert chunks[0]["heading_path"] == "家庭网络 > 网络拓扑 > 弱电箱"
    assert chunks[0]["content"].startswith("[家庭网络 > 网络拓扑 > 弱电箱]")
    assert any("BE3600 Pro" in c["content"] and c["heading_path"] == "家庭网络 > 网络拓扑 > 客厅" for c in chunks)


def test_rrf_fuse_ranks_dual_hit_item_highest() -> None:
    vec_list = [{"id": "docC", "score": 0.9}, {"id": "docA", "score": 0.8}, {"id": "docB", "score": 0.5}]
    fts_list = [{"id": "docA", "score": 18.0}, {"id": "docB", "score": 12.0}]
    fused = rrf_fuse([vec_list, fts_list], k=60)
    assert fused[0]["id"] == "docA"
    assert [x["id"] for x in fused] == ["docA", "docB", "docC"]
