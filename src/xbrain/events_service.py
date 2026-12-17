from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Any

from xbrain.config import MEM0_COLLECTION_NAME
from xbrain.entity_path import resolve_entity_path

logger = logging.getLogger(__name__)


def _iso_utc(value: Any) -> str:
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return str(value or "").strip()


def _fallback_event_text(tags: list[str], reasons: list[str]) -> str:
    title = " · ".join(f"#{t}" for t in tags[:3]) if tags else "日常会话"
    lines = [f"**{title}**"] + [f"- {r}" for r in reasons[:4]]
    return "\n".join(lines).strip()


class EventsService:
    """Activity log TTL GC and N:1 incremental `events` timeline in C3 (design §4.2)."""

    def __init__(
        self,
        db: Any,
        mem_service: Any,
        backlog_service: Any | None = None,
        llm_router: Any | None = None,
    ) -> None:
        self.db = db
        self.mem_service = mem_service
        self.backlog_service = backlog_service
        self.llm_router = llm_router

    async def cleanup_old_activity_logs(self, retention_days: int = 90) -> int:
        """Enforce 90-day physical TTL on `router_activity_log`."""
        try:
            rows = await self.db.fetchall(
                """
                DELETE FROM router_activity_log
                WHERE created_at < NOW() - (%s || ' days')::interval
                RETURNING id
                """,
                (max(1, int(retention_days)),),
            )
            return len(rows or [])
        except Exception as exc:
            logger.debug("router_activity_log cleanup skipped: %s", exc)
            return 0

    async def list_events(
        self,
        days: int = 30,
        scope: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        owner_id = str(getattr(self.mem_service, "owner_id", "default") or "default")
        resolved_scope = await resolve_entity_path(self.db, scope, allow_empty=True) if scope else None
        scope_prefix = f"{resolved_scope}/" if resolved_scope else None
        try:
            rows = await self.db.fetchall(
                f"""
                SELECT id::text AS id, payload->>'data' AS content,
                       COALESCE(payload->>'entity_path', '') AS entity_path,
                       COALESCE(payload->>'kind', 'events') AS kind,
                       payload
                FROM {MEM0_COLLECTION_NAME}
                WHERE payload->>'user_id' = %s
                  AND COALESCE(payload->>'archived', 'false') <> 'true'
                  AND COALESCE(payload->>'kind', 'cases') = 'events'
                  AND (%s::text IS NULL OR COALESCE(payload->>'entity_path', '') = %s OR starts_with(COALESCE(payload->>'entity_path', ''), %s))
                ORDER BY COALESCE(NULLIF(payload->>'updated_at', ''), payload->>'created_at', '') DESC
                LIMIT %s
                """,
                (owner_id, resolved_scope, resolved_scope, scope_prefix, max(1, min(int(limit), 200))),
            )
        except Exception:
            return []
        out: list[dict[str, Any]] = []
        for r in rows or []:
            payload = r.get("payload") if isinstance(r.get("payload"), dict) else {}
            out.append(
                {
                    "id": str(r.get("id") or ""),
                    "content": str(r.get("content") or ""),
                    "kind": str(r.get("kind") or "events"),
                    "entity_path": str(r.get("entity_path") or ""),
                    "tags": [str(t).strip().lower() for t in (payload.get("tags") or []) if str(t).strip()],
                    "visibility": str(payload.get("visibility") or "private"),
                    "source": str(payload.get("source") or ""),
                    "created_at": str(payload.get("created_at") or ""),
                    "updated_at": str(payload.get("updated_at") or ""),
                }
            )
        return out

    async def _plan_event_merges(
        self,
        existing_events: list[dict[str, Any]],
        pending_sessions: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Plan N:1 session-to-event merges/creations in a single lightweight LLM call."""
        pending_by_sid = {s["session_id"]: s for s in pending_sessions}
        existing_by_id = {e["id"]: e for e in existing_events}
        existing_by_sid: dict[str, str] = {}
        for ev in existing_events:
            for sid in ev.get("sids") or []:
                existing_by_sid[sid] = ev["id"]

        planned: list[dict[str, Any]] = []
        covered_sids: set[str] = set()

        if self.llm_router is not None and pending_sessions:
            try:
                resp = await self.llm_router.chat_completions(
                    {
                        "messages": [
                            {
                                "role": "system",
                                "content": (
                                    "你是个人工作动态时间轴整理助手。请把有实质进展或明确产出的会话活动按“同一事项/主题”智能归并到已有 Event，或聚合成新的 Event（支持 N:1 合并，不做拆分）。\n"
                                    "输出严格 JSON：{\"operations\": [{\"action\": \"merge\" | \"create\", \"target_event_id\": \"已有event的id，create时留空\", \"session_ids\": [\"...\"], \"content\": \"...\"}], \"ignored_session_ids\": [\"...\"]}\n"
                                    "要求：\n"
                                    "1. 无意义的日常闲聊、一次性简单问答、琐碎查询或没有明确成果/进展的会话，必须放入 ignored_session_ids，不要生成 Event。\n"
                                    "2. 每个待处理 session_id 必须且只能出现在 operations 或 ignored_session_ids 其中之一；同一主题的多个会话请合并到同一条 operation。\n"
                                    "3. action=\"merge\" 时，content 必须结合已有 Event 原文与新会话活动重新润色。\n"
                                    "4. content 必须直白易懂、精炼（中文为主，<= 140 字）：第一行用 **加粗短标题** 概括核心事情，可附 1~3 条简短 `- ` 要点；禁止出现 UUID、JSON 或内部术语。"
                                ),
                            },
                            {
                                "role": "user",
                                "content": json.dumps(
                                    {
                                        "existing_events": [
                                            {"id": e["id"], "content": e["content"], "tags": e["tags"]}
                                            for e in existing_events[:15]
                                        ],
                                        "pending_sessions": [
                                            {
                                                "session_id": s["session_id"],
                                                "worth_saving": s["worth_saving"],
                                                "batches": s["batches"],
                                                "tags": s["tags"][:6],
                                                "activities": s["reasons"][:8],
                                            }
                                            for s in pending_sessions
                                        ],
                                    },
                                    ensure_ascii=False,
                                ),
                            },
                        ],
                        "response_format": {"type": "json_object"},
                        "temperature": 0.1,
                    },
                    task_type="bulk_ingest",
                )
                raw = str(((resp.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
                if raw.startswith("```"):
                    raw = raw.strip("`").strip()
                    if raw.lower().startswith("json"):
                        raw = raw[4:].strip()
                data = json.loads(raw) if raw else {}
                for ig in data.get("ignored_session_ids") or []:
                    ig_id = str(ig)
                    if ig_id in pending_by_sid:
                        covered_sids.add(ig_id)
                for op in data.get("operations") or []:
                    if not isinstance(op, dict):
                        continue
                    sids = [
                        str(sid)
                        for sid in (op.get("session_ids") or [])
                        if str(sid) in pending_by_sid and str(sid) not in covered_sids
                    ]
                    if not sids:
                        continue
                    content = str(op.get("content") or "").strip()
                    if not content:
                        continue
                    action = str(op.get("action") or "create").strip().lower()
                    target_id = str(op.get("target_event_id") or "").strip()
                    if action == "merge" and target_id in existing_by_id:
                        planned.append({"action": "merge", "target_event_id": target_id, "session_ids": sids, "content": content})
                    else:
                        planned.append({"action": "create", "target_event_id": "", "session_ids": sids, "content": content})
                    covered_sids.update(sids)
            except Exception as exc:
                logger.debug("Event N:1 merge LLM failed, using fallback: %s", exc)

        for sid, sess in pending_by_sid.items():
            if sid in covered_sids:
                continue
            if not sess.get("worth_saving") or not sess.get("tags"):
                continue
            target_id = existing_by_sid.get(sid, "")
            planned.append(
                {
                    "action": "merge" if target_id in existing_by_id else "create",
                    "target_event_id": target_id if target_id in existing_by_id else "",
                    "session_ids": [sid],
                    "content": _fallback_event_text(sess["tags"], sess["reasons"]),
                }
            )
        return planned

    async def generate_period_summary(
        self,
        days: int = 7,
        *,
        dry_run: bool = False,
        max_events_per_run: int = 15,
    ) -> dict[str, Any]:
        """Incrementally sync N:1 `events` from `router_activity_log`: merge related sessions or create new."""
        safe_days = max(1, min(int(days), 90))
        act_rows = await self.db.fetchall(
            """
            SELECT session_id, source_host, worth_saving, tags, reason, created_at
            FROM router_activity_log
            WHERE created_at >= NOW() - (%s || ' days')::interval
            ORDER BY created_at ASC
            """,
            (safe_days,),
        )
        by_session: dict[str, dict[str, Any]] = {}
        for r in act_rows or []:
            sid = str(r.get("session_id") or "").strip()
            if not sid:
                continue
            bucket = by_session.setdefault(
                sid,
                {"tags": set(), "reasons": [], "batches": 0, "worth_saving": False, "first_at": "", "last_at": ""},
            )
            bucket["batches"] += 1
            if r.get("worth_saving"):
                bucket["worth_saving"] = True
            ts_iso = _iso_utc(r.get("created_at"))
            if ts_iso:
                if not bucket["first_at"] or ts_iso < bucket["first_at"]:
                    bucket["first_at"] = ts_iso
                if not bucket["last_at"] or ts_iso > bucket["last_at"]:
                    bucket["last_at"] = ts_iso
            for t in r.get("tags") or []:
                clean_t = str(t).strip().lower()
                if clean_t:
                    bucket["tags"].add(clean_t)
            reason = str(r.get("reason") or "").strip()
            if reason and reason not in bucket["reasons"]:
                bucket["reasons"].append(reason)

        candidates: list[dict[str, Any]] = []
        ignored_count = 0
        for sid, info in by_session.items():
            if not info["reasons"] and not info["tags"]:
                ignored_count += 1
                continue
            if not info["worth_saving"] and (not info["tags"] or info["batches"] < 2):
                ignored_count += 1
                continue
            sorted_tags = sorted(info["tags"])
            fp_src = json.dumps({"tags": sorted_tags, "reasons": info["reasons"]}, sort_keys=True, ensure_ascii=False)
            fp = hashlib.sha256(fp_src.encode("utf-8")).hexdigest()[:16]
            candidates.append(
                {
                    "session_id": sid,
                    "tags": sorted_tags,
                    "reasons": info["reasons"],
                    "batches": info["batches"],
                    "worth_saving": info["worth_saving"],
                    "first_at": info["first_at"],
                    "last_at": info["last_at"],
                    "fp": fp,
                }
            )
        candidates.sort(key=lambda item: item["last_at"], reverse=True)
        candidates = candidates[: max(1, int(max_events_per_run))]

        owner_id = str(getattr(self.mem_service, "owner_id", "default") or "default")
        existing_events: list[dict[str, Any]] = []
        known_fps: dict[str, str] = {}
        if candidates:
            try:
                existing_rows = await self.db.fetchall(
                    f"""
                    SELECT id::text AS id, payload->>'data' AS content, payload
                    FROM {MEM0_COLLECTION_NAME}
                    WHERE payload->>'user_id' = %s
                      AND COALESCE(payload->>'archived', 'false') <> 'true'
                      AND COALESCE(payload->>'kind', 'cases') = 'events'
                    ORDER BY COALESCE(NULLIF(payload->>'updated_at', ''), payload->>'created_at', '') DESC
                    LIMIT 20
                    """,
                    (owner_id,),
                )
                for row in existing_rows or []:
                    payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
                    sids = [str(x) for x in (payload.get("event_session_ids") or []) if str(x)]
                    legacy_sid = str(payload.get("event_session_id") or "")
                    if legacy_sid and legacy_sid not in sids:
                        sids.append(legacy_sid)
                    fps = {str(k): str(v) for k, v in (payload.get("event_fingerprints") or {}).items()}
                    legacy_fp = str(payload.get("event_fingerprint") or "")
                    if legacy_sid and legacy_fp and legacy_sid not in fps:
                        fps[legacy_sid] = legacy_fp
                    known_fps.update(fps)
                    existing_events.append(
                        {
                            "id": str(row.get("id") or ""),
                            "content": str(row.get("content") or ""),
                            "tags": [str(t).strip().lower() for t in (payload.get("tags") or []) if str(t).strip()],
                            "created_at": str(payload.get("created_at") or ""),
                            "updated_at": str(payload.get("updated_at") or ""),
                            "sids": sids,
                            "fps": fps,
                        }
                    )
            except Exception as exc:
                logger.debug("existing events lookup skipped: %s", exc)

        pending_sessions: list[dict[str, Any]] = []
        skipped = 0
        for c in candidates:
            if known_fps.get(c["session_id"]) == c["fp"]:
                skipped += 1
            else:
                pending_sessions.append(c)

        if not pending_sessions:
            return {
                "days": safe_days,
                "sessions_count": len(by_session),
                "written": 0,
                "added": 0,
                "updated": 0,
                "skipped": skipped,
                "ignored": ignored_count,
            }

        operations = await self._plan_event_merges(existing_events, pending_sessions)
        covered_in_ops = {sid for op in operations for sid in op["session_ids"]}
        ignored_count += sum(1 for s in pending_sessions if s["session_id"] not in covered_in_ops)
        pending_by_sid = {s["session_id"]: s for s in pending_sessions}
        existing_by_id = {e["id"]: e for e in existing_events}
        now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

        added = 0
        updated = 0
        for op in operations:
            sids = op["session_ids"]
            event_text = op["content"]
            target_ev = existing_by_id.get(op["target_event_id"]) if op["action"] == "merge" else None

            merged_sids = list(dict.fromkeys((target_ev["sids"] if target_ev else []) + sids))
            merged_fps = dict(target_ev["fps"] if target_ev else {})
            merged_tags_set: set[str] = set(target_ev["tags"] if target_ev else [])
            first_times = [target_ev["created_at"]] if target_ev and target_ev["created_at"] else []
            last_times = [target_ev["updated_at"]] if target_ev and target_ev["updated_at"] else []

            for sid in sids:
                sess = pending_by_sid[sid]
                merged_fps[sid] = sess["fp"]
                merged_tags_set.update(sess["tags"])
                if sess["first_at"]:
                    first_times.append(sess["first_at"])
                if sess["last_at"]:
                    last_times.append(sess["last_at"])

            first_at = min(first_times) if first_times else now_iso
            last_at = max(last_times) if last_times else first_at
            event_tags = list(dict.fromkeys(["events"] + sorted(t for t in merged_tags_set if t != "events")[:5]))

            if not dry_run:
                if target_ev and target_ev["id"]:
                    await self.db.execute(
                        f"DELETE FROM {MEM0_COLLECTION_NAME} WHERE id::text = %s",
                        (target_ev["id"],),
                    )
                await self.mem_service.add_episodic_facts(
                    [{"fact": event_text, "entity_path": "me/events", "kind": "events"}],
                    tags=event_tags,
                    visibility="private",
                    source="events_rollup",
                    kind="events",
                )
                await self.db.execute(
                    f"""
                    UPDATE {MEM0_COLLECTION_NAME}
                    SET payload = COALESCE(payload, '{{}}'::jsonb) || jsonb_build_object(
                        'event_session_ids', %s::jsonb,
                        'event_fingerprints', %s::jsonb,
                        'created_at', %s::text,
                        'updated_at', %s::text
                    )
                    WHERE id = (
                        SELECT id FROM {MEM0_COLLECTION_NAME}
                        WHERE payload->>'user_id' = %s
                          AND COALESCE(payload->>'kind', 'cases') = 'events'
                          AND payload->>'data' = %s
                        ORDER BY COALESCE(payload->>'created_at', '') DESC
                        LIMIT 1
                    )
                    """,
                    (
                        json.dumps(merged_sids),
                        json.dumps(merged_fps),
                        first_at,
                        last_at,
                        owner_id,
                        event_text,
                    ),
                )
            if target_ev:
                updated += 1
            else:
                added += 1

        return {
            "days": safe_days,
            "sessions_count": len(by_session),
            "written": added + updated,
            "added": added,
            "updated": updated,
            "skipped": skipped,
            "ignored": ignored_count,
        }
