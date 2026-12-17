from __future__ import annotations

import asyncio
import os
import re
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

import yaml
from pydantic_settings import BaseSettings, SettingsConfigDict

# The pgvector table mem0 creates and every piece of own SQL reads (dedup, search, admin list, migration
# tool). One name, one place: the brand-rename Stage B flips it here and nowhere else.
MEM0_COLLECTION_NAME = "xbrain_mem0"

_ENV_PATTERN = re.compile(r"\$\{([A-Za-z0-9_]+)(?::-([^}]*))?\}")


class Settings(BaseSettings):
    """Application settings loaded from environment variables and `.env`."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "postgresql://xbrain:<set-password>@127.0.0.1:5432/xbrain"  # placeholder only; real values come from .env
    ollama_base_url: str = "http://127.0.0.1:11434"
    embedding_provider: str = "ollama"
    embedding_base_url: str = ""
    embedding_api_key: str = ""
    embedding_model: str = "bge-m3"
    embedding_dims: int = 1024
    embedding_keep_alive: str = "30m"
    nas_brain_root: str = "./data/nas"
    storage_backend: str = "auto"
    nas_smb_share: str = ""
    # The SMB mount point when it is a parent of the data root (the share may hold xBrain's files in a
    # sub-directory, e.g. mount `Backup` while the data lives in `Backup/Brain`). Empty = the data root
    # itself is the mount point (the original layout). "Is the NAS mounted" is asked about this path.
    nas_mount_point: str = ""
    local_data_dir: str = "./data"
    local_mirror_dir: str = ""
    models_config_path: str = "models.yaml"
    reranker_mode: str = "off"
    reranker_base_url: str = ""
    reranker_model: str = ""
    reranker_api_key: str = ""
    server_host: str = "127.0.0.1"
    server_port: int = 8765
    oauth_issuer: str = ""
    oauth_client_id: str = ""
    oauth_client_secret: str = ""
    oauth_admin_password: str = ""
    oauth_allowed_redirect_prefixes: str = "https://oauth-redirect.googleusercontent.com/,https://gemini.google.com/"
    oauth_access_token_ttl: int = 3600
    oauth_refresh_token_ttl: int = 2592000
    external_exclude_tags: str = "work"
    owner_id: str = "default"
    policy_config_path: str = "policy.yaml"
    admin_api_token: str = ""
    stm_default_ttl_hours: int = 72
    stm_gc_retention_days: int = 7
    stm_gc_interval_seconds: int = 3600
    stm_gc_settlement_enabled: bool = True
    stm_gc_settlement_min_chars: int = 150
    stm_gc_settlement_max_per_run: int = 5
    orchestrator_daily_max_calls: int = 120
    orchestrator_min_session_chars: int = 60
    orchestrator_max_artifact_bytes: int = 65536
    orchestrator_input_budget_chars: int = 12000  # §3.1 tail-first excerpt budget
    orchestrator_max_batch_retries: int = 3  # §3.5 abandon a batch after this many router failures

    @property
    def oauth_enabled(self) -> bool:
        """Return True when all required OAuth 2.0 credentials are configured."""
        return bool(self.oauth_issuer and self.oauth_client_id and self.oauth_client_secret and self.oauth_admin_password)

    @property
    def external_excluded_tag_set(self) -> set[str]:
        """Return normalized set of tags excluded from the external MCP endpoint."""
        return {t.strip().lower() for t in self.external_exclude_tags.split(",") if t.strip()}

    @property
    def oauth_redirect_prefixes(self) -> list[str]:
        """Return allowed OAuth redirect URI prefixes."""
        return [p.strip() for p in self.oauth_allowed_redirect_prefixes.split(",") if p.strip()]

    @property
    def mirror_root(self) -> str:
        """Local SSD mirror directory for truth/docs/journal (synced to NAS asynchronously)."""
        if self.local_mirror_dir:
            return self.local_mirror_dir
        return str(Path(self.local_data_dir) / "mirror")


def _expand_env(value: Any) -> Any:
    if isinstance(value, str):
        def _repl(match: re.Match[str]) -> str:
            var_name, default = match.group(1), match.group(2)
            env_val = os.environ.get(var_name)
            if env_val is not None and env_val != "":
                return env_val
            return default if default is not None else ""
        return _ENV_PATTERN.sub(_repl, value)
    if isinstance(value, list):
        return [_expand_env(item) for item in value]
    if isinstance(value, dict):
        return {k: _expand_env(v) for k, v in value.items()}
    return value


def load_models_config(path: Path | str) -> dict[str, Any]:
    """Load `models.yaml` and expand `${VAR:-default}` environment placeholders."""
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return _expand_env(raw or {})


def resolve_xbrain_home(cwd: Path | None = None) -> Path:
    """Resolve the xBrain runtime/config home directory.

    Precedence:
    1. ``XBRAIN_HOME`` environment variable (when non-empty).
    2. Current working directory if it looks like an existing checkout/deployment
       (contains ``.env`` or ``models.yaml``).
    3. ``~/.xbrain`` (developer-friendly default for packaged/local installs).
    """
    env_home = (os.environ.get("XBRAIN_HOME") or "").strip()
    if env_home:
        return Path(env_home).expanduser()
    base = cwd or Path.cwd()
    if (base / ".env").is_file() or (base / "models.yaml").is_file():
        return base
    return Path.home() / ".xbrain"


def default_resource_root() -> Path:
    """Return the root directory containing bundled `sql/`, `models.yaml`, and `policy.yaml`."""
    repo_root = Path(__file__).resolve().parents[2]
    if (repo_root / "sql").is_dir():
        return repo_root
    share_root = Path(sys.prefix) / "share" / "xbrain"
    if (share_root / "sql").is_dir() or (share_root / "models.yaml").is_file():
        return share_root
    return repo_root


def resolve_config_path(
    configured: str,
    filename: str | None = None,
    *,
    xbrain_home: Path | None = None,
    cwd: Path | None = None,
) -> Path:
    """Resolve a config file path against ``configured``, ``XBRAIN_HOME``, and package templates."""
    raw = Path(configured).expanduser()
    if raw.is_absolute():
        return raw
    base_cwd = cwd or Path.cwd()
    cwd_candidate = base_cwd / raw
    if cwd_candidate.exists():
        return cwd_candidate
    target_name = filename or raw.name
    home = xbrain_home or resolve_xbrain_home(cwd=base_cwd)
    home_candidate = home / target_name
    if home_candidate.exists():
        return home_candidate
    pkg_candidate = default_resource_root() / target_name
    if pkg_candidate.exists():
        return pkg_candidate
    return home_candidate


def ensure_xbrain_home(home: Path | None = None) -> Path:
    """Ensure ``home`` (default ``~/.xbrain``) exists with standard subdirs and default configs."""
    target = (home or resolve_xbrain_home()).expanduser()
    for sub in ("data", "logs", "run"):
        (target / sub).mkdir(parents=True, exist_ok=True)
    pkg_root = default_resource_root()
    for cfg_name in ("models.yaml", "policy.yaml"):
        dest = target / cfg_name
        src = pkg_root / cfg_name
        if not dest.exists() and src.is_file():
            dest.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    return target


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached singleton Settings instance."""
    return Settings()


def _is_writable_or_creatable(target: Path) -> bool:
    """Return True if `target` or its nearest existing parent directory is writable."""
    cur = target.resolve()
    while not cur.exists() and cur.parent != cur:
        cur = cur.parent
    return cur.exists() and os.access(cur, os.W_OK)


async def probe_storage_health(
    cfg: Settings | None,
    nas_root: str | Path | None,
    ismount_fn: Callable[[Path], bool] | None = None,
) -> dict[str, Any]:
    """Probe storage backend health without falsely marking non-NAS setups degraded."""
    check_ismount = ismount_fn or os.path.ismount
    nas_root_str = str(nas_root or getattr(cfg, "nas_brain_root", "") or "").strip()
    nas_root_path = Path(nas_root_str) if nas_root_str else Path("./data/nas")
    # ask "mounted?" about the mount point, which may be the data root's parent; an empty local folder
    # left behind by a renamed share must never pass as "mounted"
    mount_point_str = str(getattr(cfg, "nas_mount_point", "") or "").strip() or nas_root_str
    mount_point_path = Path(mount_point_str) if mount_point_str else nas_root_path

    nas_mounted = False
    try:
        nas_mounted = await asyncio.wait_for(
            asyncio.to_thread(lambda: bool(check_ismount(mount_point_path)) if mount_point_path.exists() else False),
            timeout=1.5,
        )
    except Exception:
        nas_mounted = False

    raw_mode = (getattr(cfg, "storage_backend", "auto") or "auto").strip().lower()
    if raw_mode in {"local", "nas", "object_storage"}:
        effective_backend = raw_mode
    elif nas_mounted or bool((getattr(cfg, "nas_smb_share", "") or "").strip()):
        effective_backend = "nas"
    elif not nas_root_str or nas_root_str in ("./data/nas", "data/nas"):
        effective_backend = "local"
    else:
        local_p = Path(getattr(cfg, "local_data_dir", "./data") or "./data").resolve()
        nas_p = nas_root_path.resolve()
        effective_backend = "local" if (nas_p == local_p or nas_p.is_relative_to(local_p)) else "nas"

    if effective_backend == "local":
        mirror_p = Path(cfg.mirror_root) if cfg is not None else Path("./data/mirror")
        local_ok = await asyncio.to_thread(_is_writable_or_creatable, mirror_p)
        storage_ok = bool(local_ok)
        label = "Local Mirror Storage"
        detail = "Local mirror active" if storage_ok else "Local mirror unavailable"
    elif effective_backend == "nas":
        storage_ok = bool(nas_mounted)
        label = "NAS Archive Storage"
        detail = "External NAS mounted" if storage_ok else "External NAS unmounted"
    else:
        storage_ok = True
        label = "Object Storage"
        detail = "Object storage active"

    return {
        "storage_backend": effective_backend,
        "storage_ok": storage_ok,
        "nas_mounted": nas_mounted,
        "label": label,
        "detail": detail,
    }
