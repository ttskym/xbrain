"""NAS hotfix (2026-12-06): the SMB share may be a parent of the data root — the mini mounts
`Backup-Share` while xBrain's files live in its `Brain/` sub-directory — so "is the NAS mounted"
must be asked about the mount point, not the data root. `NAS_MOUNT_POINT` is optional: unset, the
data root stays the mount point (the original layout)."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from xbrain.config import Settings, probe_storage_health

ROOT = Path(__file__).resolve().parents[1]


def test_probe_reports_mounted_when_the_mount_point_is_the_data_roots_parent(tmp_path: Path) -> None:
    mount = tmp_path / "Backup"
    data = mount / "Brain"
    (data / "truth").mkdir(parents=True)
    cfg = Settings(nas_mount_point=str(mount), nas_brain_root=str(data), storage_backend="nas", policy_config_path=str(tmp_path / "p.yaml"))
    mounted = {mount}
    info = asyncio.run(probe_storage_health(cfg, str(data), ismount_fn=lambda p: p in mounted))
    assert (info["nas_mounted"], info["storage_ok"], info["storage_backend"]) == (True, True, "nas")
    assert info["detail"] == "External NAS mounted"


def test_probe_without_a_mount_point_keeps_asking_about_the_data_root(tmp_path: Path) -> None:
    data = tmp_path / "Brain"
    data.mkdir()
    cfg = Settings(nas_brain_root=str(data), storage_backend="nas", policy_config_path=str(tmp_path / "p.yaml"))
    assert asyncio.run(probe_storage_health(cfg, str(data), ismount_fn=lambda p: p == data))["nas_mounted"] is True
    # the parent being a mount point does NOT count when no mount point is configured
    assert asyncio.run(probe_storage_health(cfg, str(data), ismount_fn=lambda p: p == tmp_path))["nas_mounted"] is False


def test_probe_is_not_fooled_by_an_empty_local_directory(tmp_path: Path) -> None:
    # the exact failure of 2026-12-06: the old mount point became an empty local folder after the share was renamed
    mount = tmp_path / "Backup"
    data = mount / "Brain"
    data.mkdir(parents=True)
    cfg = Settings(nas_mount_point=str(mount), nas_brain_root=str(data), storage_backend="nas", policy_config_path=str(tmp_path / "p.yaml"))
    info = asyncio.run(probe_storage_health(cfg, str(data), ismount_fn=lambda p: False))
    assert (info["nas_mounted"], info["storage_ok"]) == (False, False)
    assert info["detail"] == "External NAS unmounted"
