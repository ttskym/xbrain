from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

import httpx

logger = logging.getLogger(__name__)

BEIJING_TZ = timezone(timedelta(hours=8))
DEFAULT_CNY_PER_USD = 7.2


def is_beijing_peak(dt: datetime | None = None) -> bool:
    """Return True if `dt` (defaulting to now) falls in Beijing peak hours (Mon-Fri 09-12, 14-18)."""
    now = (dt or datetime.now(BEIJING_TZ)).astimezone(BEIJING_TZ)
    if now.weekday() >= 5:
        return False
    return (9 <= now.hour < 12) or (14 <= now.hour < 18)


def compute_cost(
    provider_cfg: dict[str, Any],
    usage: dict[str, Any],
    now: datetime | None = None,
    cny_per_usd: float = DEFAULT_CNY_PER_USD,
) -> tuple[float, float, str]:
    """Compute request cost in provider native currency and USD: (cost_local, cost_usd, currency)."""
    currency = str(provider_cfg.get("currency") or "USD").strip().upper() or "USD"
    pricing = provider_cfg.get("pricing_per_1m") or provider_cfg.get("pricing_per_1m_usd") or {}
    if "peak" in pricing and "off_peak" in pricing:
        tier = pricing["peak"] if is_beijing_peak(now) else pricing["off_peak"]
    else:
        tier = pricing

    prompt_tokens = int(usage.get("prompt_tokens") or 0)
    cached_tokens = int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
    uncached_tokens = max(0, prompt_tokens - cached_tokens)
    completion_tokens = int(usage.get("completion_tokens") or 0)

    in_rate = float(tier.get("input", 0.0))
    cached_rate = float(tier.get("cached_input", in_rate))
    out_rate = float(tier.get("output", 0.0))
    cost_local = (uncached_tokens * in_rate + cached_tokens * cached_rate + completion_tokens * out_rate) / 1_000_000.0
    if currency == "CNY" and cny_per_usd > 0:
        cost_usd = cost_local / cny_per_usd
    else:
        cost_usd = cost_local
    return cost_local, cost_usd, currency


def compute_cost_usd(
    provider_cfg: dict[str, Any],
    usage: dict[str, Any],
    now: datetime | None = None,
    cny_per_usd: float = DEFAULT_CNY_PER_USD,
) -> float:
    """Compute request cost in USD using flat or Beijing peak/off-peak per-1M token rates."""
    return compute_cost(provider_cfg, usage, now=now, cny_per_usd=cny_per_usd)[1]


def _strip_json_fences(content: str) -> str:
    cleaned = content.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`").strip()
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:].strip()
    return cleaned


class LedgerRepo(Protocol):
    """Protocol for recording LLM usage and querying monthly/daily provider spend."""

    async def get_spend(self, provider: str, billing_cycle_day: int) -> tuple[float, float]: ...

    async def record(self, entry: dict[str, Any]) -> None: ...


class PgLedgerRepo:
    """PostgreSQL-backed usage ledger repository querying `llm_usage_ledger`."""

    def __init__(self, db: Any) -> None:
        self.db = db

    async def get_spend(self, provider: str, billing_cycle_day: int) -> tuple[float, float]:
        now = datetime.now(timezone.utc)
        cycle_day = max(1, int(billing_cycle_day))
        if now.day >= cycle_day:
            cycle_start = now.replace(day=cycle_day, hour=0, minute=0, second=0, microsecond=0)
        else:
            prev_month = now.replace(day=1) - timedelta(days=1)
            day = min(cycle_day, prev_month.day)
            cycle_start = prev_month.replace(day=day, hour=0, minute=0, second=0, microsecond=0)
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

        row = await self.db.fetchone(
            """
            SELECT
                COALESCE(SUM(CASE WHEN created_at >= %s THEN cost_usd ELSE 0 END), 0) AS monthly,
                COALESCE(SUM(CASE WHEN created_at >= %s THEN cost_usd ELSE 0 END), 0) AS daily
            FROM llm_usage_ledger
            WHERE provider = %s AND status = 'ok'
            """,
            (cycle_start, day_start, provider),
        )
        if not row:
            return 0.0, 0.0
        return float(row["monthly"]), float(row["daily"])

    async def record(self, entry: dict[str, Any]) -> None:
        cost_usd = float(entry.get("cost_usd", 0.0))
        cost_local = float(entry.get("cost_local", cost_usd))
        currency = str(entry.get("currency") or "USD").strip().upper() or "USD"
        await self.db.execute(
            """
            INSERT INTO llm_usage_ledger (
                provider, model, task_type, prompt_tokens, cached_tokens,
                completion_tokens, cost_usd, cost_local, currency, latency_ms, status, fallback_from, error_message
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                entry["provider"],
                entry["model"],
                entry["task_type"],
                entry.get("prompt_tokens", 0),
                entry.get("cached_tokens", 0),
                entry.get("completion_tokens", 0),
                cost_usd,
                cost_local,
                currency,
                entry.get("latency_ms", 0),
                entry["status"],
                entry.get("fallback_from"),
                str(entry.get("error_message") or "")[:500],
            ),
        )


UsageLedgerRepo = PgLedgerRepo


_ROUTE_FALLBACK_ALIASES: dict[str, str] = {
    "cognitive_orchestrator": "bulk_ingest",
    "stm_gc_settlement": "bulk_ingest",
}


class LLMRouter:
    """Multi-model OpenAI-compatible router with budget circuit-breaker and fallback chain."""

    def __init__(self, config: dict[str, Any], ledger: LedgerRepo, alert_manager: Any | None = None) -> None:
        self.ledger = ledger
        self.alert_manager = alert_manager
        self._apply_config(config)

    def _apply_config(self, config: dict[str, Any]) -> None:
        router_cfg = config.get("llm_router", {})
        self.timeout_seconds = float(router_cfg.get("timeout_seconds", 25))
        self.cny_per_usd = float(os.environ.get("CNY_PER_USD") or router_cfg.get("cny_per_usd") or DEFAULT_CNY_PER_USD)
        providers_by_name: dict[str, dict[str, Any]] = {}
        for p in router_cfg.get("default_chain", []):
            providers_by_name[p["name"]] = dict(p)
        for p_name, p_cfg in (router_cfg.get("providers") or {}).items():
            merged = dict(p_cfg or {})
            merged["name"] = p_name
            providers_by_name[p_name] = merged
        self.providers_by_name = providers_by_name
        self.default_order = [p["name"] for p in router_cfg.get("default_chain", [])]
        self.task_routes = router_cfg.get("task_routes", {})
        self.routes = router_cfg.get("routes", {})

    def reload(self, config: dict[str, Any]) -> None:
        """Hot-reload providers and routes from a freshly loaded models config dict."""
        self._apply_config(config)

    def _build_route_entry(self, item: str | dict[str, Any]) -> dict[str, Any] | None:
        if isinstance(item, str):
            raw = item.strip()
            if not raw:
                return None
            if "/" in raw:
                prov_name, model = raw.split("/", 1)
                prov_name, model = prov_name.strip(), model.strip()
            else:
                prov_name, model = raw, ""
            spec: dict[str, Any] = {"provider": prov_name}
            if model:
                spec["model"] = model
        elif isinstance(item, dict):
            spec = dict(item)
            prov_name = str(spec.get("provider") or spec.get("name") or "").strip()
        else:
            return None

        base = self.providers_by_name.get(prov_name)
        if base is None:
            return None

        entry = dict(base)
        entry["name"] = prov_name
        if spec.get("model"):
            entry["model"] = spec["model"]
        if not entry.get("model"):
            return None

        merged_extra = dict(base.get("extra_body") or {})
        if isinstance(spec.get("extra_body"), dict):
            merged_extra.update(spec["extra_body"])
        if merged_extra:
            entry["extra_body"] = merged_extra
        for override_key in ("budget", "currency", "pricing_per_1m", "pricing_per_1m_usd", "proxy"):
            if override_key in spec:
                entry[override_key] = spec[override_key]
        return entry

    def _resolve_chain(self, task_type: str) -> list[dict[str, Any]]:
        env_key = f"HB_ROUTE_{task_type.upper()}"
        env_override = os.environ.get(env_key, "").strip()
        if env_override:
            resolved = [self._build_route_entry(part) for part in env_override.split(",")]
            chain = [e for e in resolved if e is not None]
            if chain:
                return chain

        if self.routes:
            alias_task = _ROUTE_FALLBACK_ALIASES.get(task_type)
            route_items = (
                self.routes.get(task_type)
                or (self.routes.get(alias_task) if alias_task else None)
                or self.routes.get("default")
                or []
            )
            resolved = [self._build_route_entry(item) for item in route_items]
            return [e for e in resolved if e is not None]

        names = self.task_routes.get(task_type, self.default_order)
        return [self.providers_by_name[n] for n in names if n in self.providers_by_name]

    def active_route_hops(self) -> list[tuple[str, str]]:
        """Return deduplicated (provider, model) pairs across active routes in order."""
        route_names = list(self.routes.keys()) or ["default", "bulk_ingest"]
        hops: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for rname in route_names:
            for e in self._resolve_chain(rname):
                pair = (str(e["name"]), str(e["model"]))
                if pair[0] and pair[1] and pair not in seen:
                    seen.add(pair)
                    hops.append(pair)
        return hops

    async def probe_model(self, provider: str, model: str, timeout_seconds: float = 12.0) -> dict[str, Any]:
        """Send a minimal non-fallback probe to a single provider/model and record its live status."""
        entry = self._build_route_entry({"provider": provider.strip(), "model": model.strip()})
        if entry is None:
            raise ValueError(f"Unknown provider or invalid model: {provider}/{model}")

        name = entry["name"]
        mdl = entry["model"]
        api_key = os.environ.get(entry.get("api_key_env", ""), "")
        if not api_key and name != "local_ollama":
            err_msg = f"{name} missing API key ({entry.get('api_key_env', '')})"
            await self._record_attempt(
                entry,
                "health_probe",
                "fallback_error",
                None,
                latency_ms=0,
                error_message=err_msg,
            )
            return {
                "provider": name,
                "model": mdl,
                "ok": False,
                "status": "degraded",
                "latency_ms": 0,
                "error_message": err_msg,
            }

        req_body: dict[str, Any] = {
            "model": mdl,
            "messages": [{"role": "user", "content": "ping"}],
            "max_tokens": 1,
            "temperature": 0,
        }
        for k, v in (entry.get("extra_body") or {}).items():
            req_body.setdefault(k, v)

        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        t0 = time.monotonic()
        try:
            proxy = entry.get("proxy")
            async with httpx.AsyncClient(timeout=timeout_seconds, proxy=proxy) as client:
                resp = await client.post(
                    f"{entry['base_url'].rstrip('/')}/chat/completions",
                    json=req_body,
                    headers=headers,
                )
            latency_ms = int((time.monotonic() - t0) * 1000)

            if resp.status_code >= 400:
                err_msg = f"{name} HTTP {resp.status_code}: {resp.text[:300]}"
                await self._record_attempt(
                    entry,
                    "health_probe",
                    "fallback_error",
                    None,
                    latency_ms=latency_ms,
                    error_message=err_msg,
                )
                return {
                    "provider": name,
                    "model": mdl,
                    "ok": False,
                    "status": "degraded",
                    "latency_ms": latency_ms,
                    "error_message": err_msg,
                }

            data = resp.json()
            usage = data.get("usage") or {}
            cost_local, cost_usd, currency = compute_cost(entry, usage, cny_per_usd=self.cny_per_usd)
            await self._record_attempt(
                entry,
                "health_probe",
                "ok",
                None,
                latency_ms=latency_ms,
                usage=usage,
                cost_usd=cost_usd,
                cost_local=cost_local,
                currency=currency,
            )
            if self.alert_manager is not None:
                self.alert_manager.resolve(f"provider_degraded:{name}", f"Probe recovered {name} ({mdl})")
                self.alert_manager.resolve("llm_all_failed", f"Probe recovered via {name} ({mdl})")
            return {
                "provider": name,
                "model": mdl,
                "ok": True,
                "status": "ok",
                "latency_ms": latency_ms,
                "error_message": "",
            }
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            latency_ms = int((time.monotonic() - t0) * 1000)
            exc_name = type(exc).__name__
            exc_msg = str(exc)
            err_msg = f"{name} {exc_name}: {exc_msg}" if exc_msg else f"{name} {exc_name}"
            await self._record_attempt(
                entry,
                "health_probe",
                "fallback_error",
                None,
                latency_ms=latency_ms,
                error_message=err_msg,
            )
            return {
                "provider": name,
                "model": mdl,
                "ok": False,
                "status": "degraded",
                "latency_ms": latency_ms,
                "error_message": err_msg,
            }

    async def _is_over_budget(self, p_cfg: dict[str, Any]) -> bool:
        budget = p_cfg.get("budget")
        if not budget:
            return False
        monthly, daily = await self.ledger.get_spend(p_cfg["name"], int(budget.get("billing_cycle_day", 1)))
        return monthly >= float(budget.get("monthly_limit_usd", 1e9)) or daily >= float(
            budget.get("daily_limit_usd", 1e9)
        )

    async def _record_attempt(
        self,
        p_cfg: dict[str, Any],
        task_type: str,
        status: str,
        fallback_from: str | None,
        latency_ms: int = 0,
        usage: dict[str, Any] | None = None,
        cost_usd: float = 0.0,
        cost_local: float | None = None,
        currency: str | None = None,
        error_message: str = "",
    ) -> None:
        resolved_currency = str(currency or p_cfg.get("currency") or "USD").strip().upper() or "USD"
        resolved_local = cost_usd if cost_local is None else cost_local
        entry: dict[str, Any] = {
            "provider": p_cfg["name"],
            "model": p_cfg["model"],
            "task_type": task_type,
            "status": status,
            "fallback_from": fallback_from,
            "cost_usd": cost_usd,
            "cost_local": resolved_local,
            "currency": resolved_currency,
            "error_message": str(error_message or "")[:500],
        }
        if latency_ms:
            entry["latency_ms"] = latency_ms
        if usage is not None:
            entry["prompt_tokens"] = int(usage.get("prompt_tokens") or 0)
            entry["cached_tokens"] = int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
            entry["completion_tokens"] = int(usage.get("completion_tokens") or 0)
            entry["latency_ms"] = latency_ms
        await self.ledger.record(entry)

    async def chat_completions(self, payload: dict[str, Any], task_type: str = "default") -> dict[str, Any]:
        """Dispatch an OpenAI-compatible chat completion across the task route with circuit-breaking."""
        chain = self._resolve_chain(task_type)
        require_json = (payload.get("response_format") or {}).get("type") == "json_object"
        fallback_from: str | None = None
        last_error = "No available providers in chain"
        degraded_events: list[tuple[str, str]] = []

        for p_cfg in chain:
            name = p_cfg["name"]
            api_key = os.environ.get(p_cfg.get("api_key_env", ""), "")
            if not api_key and name != "local_ollama":
                fallback_from = fallback_from or name
                continue

            if await self._is_over_budget(p_cfg):
                budget_msg = f"{name} ({p_cfg['model']}) budget limit exceeded (skipped)"
                await self._record_attempt(p_cfg, task_type, "budget_skipped", fallback_from, error_message=budget_msg)
                degraded_events.append((name, budget_msg))
                fallback_from = fallback_from or name
                continue

            req_body = dict(payload)
            req_body["model"] = p_cfg["model"]
            for k, v in (p_cfg.get("extra_body") or {}).items():
                req_body.setdefault(k, v)

            headers = {"Content-Type": "application/json"}
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"

            t0 = time.monotonic()
            try:
                proxy = p_cfg.get("proxy")
                async with httpx.AsyncClient(timeout=self.timeout_seconds, proxy=proxy) as client:
                    resp = await client.post(
                        f"{p_cfg['base_url'].rstrip('/')}/chat/completions",
                        json=req_body,
                        headers=headers,
                    )
                latency_ms = int((time.monotonic() - t0) * 1000)

                if resp.status_code >= 400:
                    last_error = f"{name} HTTP {resp.status_code}: {resp.text[:300]}"
                    logger.warning("LLM provider %s (%s) failed in %dms: %s", name, p_cfg["model"], latency_ms, last_error)
                    await self._record_attempt(
                        p_cfg,
                        task_type,
                        "fallback_error",
                        fallback_from,
                        latency_ms=latency_ms,
                        error_message=last_error,
                    )
                    degraded_events.append((name, last_error))
                    fallback_from = fallback_from or name
                    continue

                data = resp.json()
                choice0 = (data.get("choices") or [{}])[0]
                content = (choice0.get("message") or {}).get("content", "")
                if require_json:
                    finish_reason = choice0.get("finish_reason")
                    try:
                        json.loads(_strip_json_fences(content))
                    except ValueError as json_exc:
                        raise ValueError(
                            f"invalid JSON (finish_reason={finish_reason}, chars={len(content)}): {json_exc}"
                        ) from json_exc

                usage = data.get("usage") or {}
                cost_local, cost_usd, currency = compute_cost(p_cfg, usage, cny_per_usd=self.cny_per_usd)
                await self._record_attempt(
                    p_cfg,
                    task_type,
                    "ok",
                    fallback_from,
                    latency_ms=latency_ms,
                    usage=usage,
                    cost_usd=cost_usd,
                    cost_local=cost_local,
                    currency=currency,
                )
                if self.alert_manager is not None:
                    for deg_name, deg_reason in degraded_events:
                        self.alert_manager.trigger(
                            f"provider_degraded:{deg_name}",
                            f"{deg_reason} -> fallback to {name} ({p_cfg['model']})",
                        )
                    self.alert_manager.resolve(f"provider_degraded:{name}", f"Recovered {name} ({p_cfg['model']})")
                    self.alert_manager.resolve("llm_all_failed", f"Recovered via {name} ({p_cfg['model']})")
                return data
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                latency_ms = int((time.monotonic() - t0) * 1000)
                exc_name = type(exc).__name__
                exc_msg = str(exc)
                last_error = f"{name} {exc_name}: {exc_msg}" if exc_msg else f"{name} {exc_name}"
                logger.warning("LLM provider %s (%s) failed in %dms: %s", name, p_cfg["model"], latency_ms, last_error)
                await self._record_attempt(
                    p_cfg,
                    task_type,
                    "fallback_error",
                    fallback_from,
                    latency_ms=latency_ms,
                    error_message=last_error,
                )
                degraded_events.append((name, last_error))
                fallback_from = fallback_from or name
                continue

        if degraded_events:
            summary = " | ".join(reason for _, reason in degraded_events)
            full_err = f"All LLM providers failed: {summary}"
        else:
            full_err = f"All LLM providers failed: {last_error}"
        if self.alert_manager is not None:
            self.alert_manager.trigger("llm_all_failed", full_err)
        raise RuntimeError(full_err)
