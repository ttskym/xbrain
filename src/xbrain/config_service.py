from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import yaml

from xbrain import API_VERSION, __version__
from xbrain.config import load_models_config
from xbrain.text_utils import scrub_secrets


def _clean_secret(val: str | None) -> str:
    """Strip whitespace and accidental newlines from pasted API keys."""
    return "".join((val or "").split())


def mask_secret(val: str) -> str:
    """Mask an API key or token for safe UI display and diagnostics export."""
    clean = (val or "").strip()
    if not clean:
        return ""
    if len(clean) <= 8:
        return "***"
    return f"{clean[:3]}***{clean[-4:]}"


def upsert_env_vars(env_path: Path, updates: dict[str, str]) -> None:
    """Update or append key=value pairs in `.env` while preserving comments and other keys."""
    env_path.parent.mkdir(parents=True, exist_ok=True)
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.is_file() else []
    remaining = {str(k): str(v) for k, v in updates.items()}
    new_lines: list[str] = []

    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            new_lines.append(line)
            continue
        key_part = line.split("=", 1)[0].strip()
        if key_part in remaining:
            val = remaining.pop(key_part)
            new_lines.append(f"{key_part}={val}")
            os.environ[key_part] = val
        else:
            new_lines.append(line)

    for key, val in remaining.items():
        new_lines.append(f"{key}={val}")
        os.environ[key] = val

    content = "\n".join(new_lines) + ("\n" if new_lines else "")
    env_path.write_text(content, encoding="utf-8")
    try:
        os.chmod(env_path, 0o600)
    except OSError:
        pass


def _resolve_routes_list(router: Any, raw_routes: dict[str, Any], route_name: str) -> list[dict[str, str]]:
    items = getattr(router, "routes", {}).get(route_name) if router is not None else None
    if not items:
        items = raw_routes.get(route_name) or []
    out: list[dict[str, str]] = []
    for item in items:
        if isinstance(item, dict):
            prov = str(item.get("provider") or item.get("name") or "").strip()
            model = str(item.get("model") or "").strip()
            if prov and model:
                out.append({"provider": prov, "model": model})
        elif isinstance(item, str) and "/" in item:
            prov, model = item.split("/", 1)
            out.append({"provider": prov.strip(), "model": model.strip()})
    return out


def get_llm_config_summary(router: Any, models_path: Path) -> dict[str, Any]:
    """Return masked provider pool and active routes for UI and diagnostics."""
    raw: dict[str, Any] = {}
    if models_path.is_file():
        try:
            raw = load_models_config(models_path)
        except Exception:
            raw = {}
    router_cfg = raw.get("llm_router") if isinstance(raw, dict) else {}
    if not isinstance(router_cfg, dict):
        router_cfg = {}

    providers_map: dict[str, dict[str, Any]] = {}
    if router is not None and getattr(router, "providers_by_name", None):
        providers_map = dict(router.providers_by_name)
    elif isinstance(router_cfg.get("providers"), dict):
        providers_map = dict(router_cfg["providers"])

    providers_out: list[dict[str, Any]] = []
    for name, cfg in providers_map.items():
        if not isinstance(cfg, dict):
            continue
        env_name = str(cfg.get("api_key_env") or f"{name.upper()}_API_KEY").strip()
        raw_key = os.environ.get(env_name, "")
        has_key = bool(raw_key.strip()) or name == "ollama"
        providers_out.append(
            {
                "name": name,
                "base_url": str(cfg.get("base_url") or ""),
                "api_key_env": env_name,
                "has_key": has_key,
                "masked_key": mask_secret(raw_key) if raw_key else "",
                "currency": str(cfg.get("currency") or "USD"),
            }
        )

    raw_routes = router_cfg.get("routes") if isinstance(router_cfg.get("routes"), dict) else {}
    default_routes = _resolve_routes_list(router, raw_routes, "default")
    ingest_routes = _resolve_routes_list(router, raw_routes, "bulk_ingest")

    provider_key_ready = {p["name"]: p["has_key"] for p in providers_out}
    configured = any(provider_key_ready.get(r["provider"], False) for r in default_routes)

    return {
        "configured": configured,
        "providers": providers_out,
        "routes": {
            "default": default_routes,
            "bulk_ingest": ingest_routes,
        },
    }


def save_llm_config(
    models_path: Path,
    env_path: Path,
    router: Any,
    *,
    provider: str,
    base_url: str,
    api_key: str | None,
    default_model: str,
    ingest_model: str | None = None,
    api_key_env: str | None = None,
    as_fallback: bool = False,
) -> dict[str, Any]:
    """Persist LLM provider + primary or fallback route to `models.yaml` and `.env`, then hot-reload router."""
    clean_provider = (provider or "").strip()
    clean_base = (base_url or "").strip()
    clean_default_model = (default_model or "").strip()
    clean_ingest_model = (ingest_model or clean_default_model).strip()
    if not clean_provider or not clean_base or not clean_default_model:
        raise ValueError("provider, base_url, and default_model are required")

    raw_doc: dict[str, Any] = {}
    if models_path.is_file():
        loaded = yaml.safe_load(models_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            raw_doc = loaded
    router_cfg = raw_doc.setdefault("llm_router", {})
    router_cfg.setdefault("timeout_seconds", 60)
    router_cfg.setdefault("cny_per_usd", 7.2)
    providers = router_cfg.setdefault("providers", {})
    existing_prov = providers.get(clean_provider) if isinstance(providers.get(clean_provider), dict) else {}
    resolved_env = (api_key_env or existing_prov.get("api_key_env") or f"{clean_provider.upper()}_API_KEY").strip()

    updated_prov = dict(existing_prov)
    updated_prov["base_url"] = clean_base
    updated_prov["api_key_env"] = resolved_env
    updated_prov.setdefault("proxy", None)
    updated_prov.setdefault("currency", "USD")
    providers[clean_provider] = updated_prov

    clean_key = _clean_secret(api_key)
    if clean_key:
        upsert_env_vars(env_path, {resolved_env: clean_key})

    routes = router_cfg.setdefault("routes", {})
    for route_key, target_model in (("default", clean_default_model), ("bulk_ingest", clean_ingest_model)):
        existing_list = routes.get(route_key) if isinstance(routes.get(route_key), list) else []
        rest = [
            item for item in existing_list
            if not (isinstance(item, dict) and str(item.get("provider") or "").strip() == clean_provider)
        ]
        entry = {"provider": clean_provider, "model": target_model}
        routes[route_key] = [*rest, entry] if as_fallback else [entry, *rest]

    models_path.parent.mkdir(parents=True, exist_ok=True)
    models_path.write_text(yaml.safe_dump(raw_doc, sort_keys=False, allow_unicode=True), encoding="utf-8")

    reloaded = load_models_config(models_path)
    if router is not None and hasattr(router, "reload"):
        router.reload(reloaded)
    return get_llm_config_summary(router, models_path)


def upsert_llm_provider(
    models_path: Path,
    env_path: Path,
    router: Any,
    *,
    name: str,
    base_url: str,
    api_key: str | None = None,
    api_key_env: str | None = None,
    currency: str = "USD",
    proxy: str | None = None,
) -> dict[str, Any]:
    """Create or update a preset/custom LLM provider in `models.yaml` + `.env` and hot-reload."""
    clean_name = (name or "").strip()
    clean_base = (base_url or "").strip()
    if not clean_name or not clean_base:
        raise ValueError("provider name and base_url are required")

    raw_doc: dict[str, Any] = {}
    if models_path.is_file():
        loaded = yaml.safe_load(models_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            raw_doc = loaded
    router_cfg = raw_doc.setdefault("llm_router", {})
    router_cfg.setdefault("timeout_seconds", 60)
    router_cfg.setdefault("cny_per_usd", 7.2)
    providers = router_cfg.setdefault("providers", {})
    existing_prov = providers.get(clean_name) if isinstance(providers.get(clean_name), dict) else {}
    resolved_env = (api_key_env or existing_prov.get("api_key_env") or f"{clean_name.upper().replace('-', '_')}_API_KEY").strip()

    updated_prov = dict(existing_prov)
    updated_prov["base_url"] = clean_base
    updated_prov["api_key_env"] = resolved_env
    updated_prov["proxy"] = proxy.strip() if isinstance(proxy, str) and proxy.strip() else None
    updated_prov["currency"] = (currency or "USD").strip().upper() or "USD"
    providers[clean_name] = updated_prov

    clean_key = _clean_secret(api_key)
    if clean_key:
        upsert_env_vars(env_path, {resolved_env: clean_key})

    models_path.parent.mkdir(parents=True, exist_ok=True)
    models_path.write_text(yaml.safe_dump(raw_doc, sort_keys=False, allow_unicode=True), encoding="utf-8")

    reloaded = load_models_config(models_path)
    if router is not None and hasattr(router, "reload"):
        router.reload(reloaded)
    return get_llm_config_summary(router, models_path)


def delete_llm_provider(
    models_path: Path,
    router: Any,
    *,
    name: str,
) -> dict[str, Any]:
    """Remove an LLM provider from `models.yaml` and prune its routes if safe."""
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError("provider name is required")
    raw_doc: dict[str, Any] = {}
    if models_path.is_file():
        loaded = yaml.safe_load(models_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            raw_doc = loaded
    router_cfg = raw_doc.setdefault("llm_router", {})
    providers = router_cfg.setdefault("providers", {})
    if clean_name not in providers:
        raise ValueError(f"provider '{clean_name}' not found")

    routes = router_cfg.setdefault("routes", {})
    default_list = routes.get("default") if isinstance(routes.get("default"), list) else []
    remaining_default = [
        item for item in default_list
        if not (isinstance(item, dict) and str(item.get("provider") or "").strip() == clean_name)
    ]
    if default_list and not remaining_default:
        raise ValueError("cannot delete the only active provider in default route")

    providers.pop(clean_name, None)
    for route_key in ("default", "bulk_ingest"):
        lst = routes.get(route_key) if isinstance(routes.get(route_key), list) else []
        routes[route_key] = [
            item for item in lst
            if not (isinstance(item, dict) and str(item.get("provider") or "").strip() == clean_name)
        ]

    models_path.parent.mkdir(parents=True, exist_ok=True)
    models_path.write_text(yaml.safe_dump(raw_doc, sort_keys=False, allow_unicode=True), encoding="utf-8")

    reloaded = load_models_config(models_path)
    if router is not None and hasattr(router, "reload"):
        router.reload(reloaded)
    return get_llm_config_summary(router, models_path)


async def fetch_provider_models(
    *,
    base_url: str,
    api_key: str = "",
    timeout: float = 12.0,
) -> list[str]:
    """Query an OpenAI-compatible `GET /models` endpoint and return sorted model IDs."""
    clean_base = (base_url or "").strip().rstrip("/")
    if clean_base.endswith("/chat/completions"):
        clean_base = clean_base[: -len("/chat/completions")].rstrip("/")
    if not clean_base:
        raise ValueError("base_url is required")
    endpoint = clean_base if clean_base.endswith("/models") else f"{clean_base}/models"
    headers: dict[str, str] = {}
    clean_key = _clean_secret(api_key)
    if clean_key:
        headers["Authorization"] = f"Bearer {clean_key}"
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.get(endpoint, headers=headers)
        resp.raise_for_status()
        payload = resp.json()
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        return []
    ids = {
        str(item.get("id") or "").strip()
        for item in data
        if isinstance(item, dict) and str(item.get("id") or "").strip()
    }
    return sorted(ids)


def save_llm_routes(
    models_path: Path,
    router: Any,
    *,
    default_routes: list[dict[str, str]],
    ingest_routes: list[dict[str, str]] | None = None,
    sync_bulk_ingest: bool = False,
) -> dict[str, Any]:
    """Persist reordered/trimmed LLM fallback route chains to `models.yaml` and hot-reload router."""
    cleaned_default = [
        {"provider": str(r.get("provider") or "").strip(), "model": str(r.get("model") or "").strip()}
        for r in default_routes
        if isinstance(r, dict) and str(r.get("provider") or "").strip() and str(r.get("model") or "").strip()
    ]
    if not cleaned_default:
        raise ValueError("at least one default route is required")

    raw_doc: dict[str, Any] = {}
    if models_path.is_file():
        loaded = yaml.safe_load(models_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            raw_doc = loaded
    router_cfg = raw_doc.setdefault("llm_router", {})
    routes = router_cfg.setdefault("routes", {})
    routes["default"] = cleaned_default
    if ingest_routes is not None:
        cleaned_ingest = [
            {"provider": str(r.get("provider") or "").strip(), "model": str(r.get("model") or "").strip()}
            for r in ingest_routes
            if isinstance(r, dict) and str(r.get("provider") or "").strip() and str(r.get("model") or "").strip()
        ]
        if cleaned_ingest:
            routes["bulk_ingest"] = cleaned_ingest
    elif sync_bulk_ingest or not routes.get("bulk_ingest"):
        routes["bulk_ingest"] = list(cleaned_default)

    models_path.parent.mkdir(parents=True, exist_ok=True)
    models_path.write_text(yaml.safe_dump(raw_doc, sort_keys=False, allow_unicode=True), encoding="utf-8")

    reloaded = load_models_config(models_path)
    if router is not None and hasattr(router, "reload"):
        router.reload(reloaded)
    return get_llm_config_summary(router, models_path)


async def test_llm_provider(
    *,
    base_url: str,
    api_key: str,
    model: str,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Probe an OpenAI-compatible chat completions endpoint."""
    clean_base = (base_url or "").strip().rstrip("/")
    clean_model = (model or "").strip()
    if not clean_base or not clean_model:
        raise ValueError("base_url and model are required")
    endpoint = clean_base if clean_base.endswith("/chat/completions") else f"{clean_base}/chat/completions"
    headers = {"Content-Type": "application/json"}
    clean_key = _clean_secret(api_key)
    if clean_key:
        headers["Authorization"] = f"Bearer {clean_key}"
    payload = {
        "model": clean_model,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 8,
        "temperature": 0,
    }
    t0 = time.monotonic()
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(endpoint, json=payload, headers=headers)
        resp.raise_for_status()
        _ = resp.json()
    return {
        "ok": True,
        "model": clean_model,
        "latency_ms": round((time.monotonic() - t0) * 1000, 1),
    }


def save_embedding_env(
    env_path: Path,
    cfg: Any,
    *,
    provider: str,
    model: str,
    base_url: str = "",
    api_key: str = "",
    dims: int = 1024,
) -> None:
    """Persist embedding configuration to `.env` and update runtime Settings in-place."""
    norm_prov = (provider or "ollama").strip().lower()
    if norm_prov == "openai":
        norm_prov = "openai_compatible"
    updates: dict[str, str] = {
        "EMBEDDING_PROVIDER": norm_prov,
        "EMBEDDING_MODEL": (model or "").strip(),
        "EMBEDDING_BASE_URL": (base_url or "").strip(),
        "EMBEDDING_DIMS": str(int(dims)),
    }
    clean_key = _clean_secret(api_key)
    if clean_key:
        updates["EMBEDDING_API_KEY"] = clean_key
    upsert_env_vars(env_path, updates)

    if cfg is not None:
        cfg.embedding_provider = norm_prov
        cfg.embedding_model = updates["EMBEDDING_MODEL"]
        cfg.embedding_base_url = updates["EMBEDDING_BASE_URL"]
        cfg.embedding_dims = int(dims)
        if clean_key:
            cfg.embedding_api_key = clean_key


def build_sanitized_diagnostics(
    overview: dict[str, Any],
    llm_summary: dict[str, Any],
    embedding_status: dict[str, Any],
) -> dict[str, Any]:
    """Build a secret-scrubbed JSON diagnostics bundle for user bug reports."""
    bundle = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "server_version": __version__,
        "api_version": API_VERSION,
        "overview": overview,
        "llm_config": llm_summary,
        "embedding_status": embedding_status,
    }
    # Scrub any accidental secret strings in detail/error fields
    def _scrub_obj(obj: Any) -> Any:
        if isinstance(obj, str):
            return scrub_secrets(obj)
        if isinstance(obj, list):
            return [_scrub_obj(x) for x in obj]
        if isinstance(obj, dict):
            return {k: _scrub_obj(v) for k, v in obj.items()}
        return obj

    return _scrub_obj(bundle)
