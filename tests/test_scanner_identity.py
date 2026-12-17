"""P1.6: the scanner's host identity is pinned, so a lost/renamed env can never silently re-read
every session from line 0 under a new device name (watermarks are keyed by `source_host`).
"""

from __future__ import annotations

import importlib.util
import os
import stat
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "scan_sessions.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("scan_sessions_identity", SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def mod(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> object:
    m = _load_mod()
    legacy = tmp_path / ".config" / "homebrain"
    new = tmp_path / ".config" / "xbrain"
    legacy.mkdir(parents=True)
    new.mkdir(parents=True)
    monkeypatch.setattr(m, "_LEGACY_CLIENT_ENV", legacy / "client.env")
    monkeypatch.setattr(m, "_DEFAULT_CLIENT_ENV", new / "client.env")
    monkeypatch.setattr(m, "_DEFAULT_HOST_MARKER", new / "host_id")
    for key in ("XBRAIN_HOST_ID", "HOMEBRAIN_HOST_ID", "XBRAIN_URL", "HOMEBRAIN_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(m, "_notify_macos", lambda *_a, **_k: None)
    monkeypatch.setattr(m.platform, "system", lambda: "Linux")  # keep scutil out of the picture
    return m


def _write_env(mod, host: str, url: str = "http://127.0.0.1:18765", legacy: bool = True) -> None:
    path = mod._LEGACY_CLIENT_ENV if legacy else mod._DEFAULT_CLIENT_ENV
    key = "HOMEBRAIN" if legacy else "XBRAIN"
    path.write_text(f"{key}_HOST_ID={host}\n{key}_URL={url}\n", encoding="utf-8")


def _write_marker(mod, host: str) -> None:
    mod._DEFAULT_HOST_MARKER.write_text(host + "\n", encoding="utf-8")


# ---------------------------------------------------------------- priority chain: marker sits between client.env and scutil


def test_marker_outranks_scutil_when_env_is_missing(mod) -> None:
    _write_marker(mod, "pinned-name")
    monkey_scutil = "MacBook"
    mod.platform.system = lambda: "Darwin"
    mod.subprocess.check_output = lambda *a, **k: monkey_scutil + "\n"  # type: ignore[attr-defined]
    assert mod.resolve_host_id(env_cfg=mod.load_client_env()) == "pinned-name"
    _write_env(mod, "from-env")
    assert mod.resolve_host_id(env_cfg=mod.load_client_env()) == "from-env"


def test_first_run_pins_the_identity_it_resolved(mod) -> None:
    _write_env(mod, "MacBook")
    identity, source, _prev = mod.ensure_host_identity(mod.resolve_host_id(env_cfg=mod.load_client_env()))
    assert (identity, source, _prev) == ("MacBook", "marker-created", "")
    marker = mod._DEFAULT_HOST_MARKER
    assert marker.read_text(encoding="utf-8") == "MacBook\n"
    assert stat.S_IMODE(marker.stat().st_mode) == 0o644


def test_matching_env_and_marker_is_a_normal_run(mod) -> None:
    _write_env(mod, "MacBook")
    _write_marker(mod, "MacBook")
    assert mod.ensure_host_identity(mod.resolve_host_id(env_cfg=mod.load_client_env())) == ("MacBook", "match", "MacBook")


def test_marker_survives_a_lost_env_without_becoming_a_new_device(mod) -> None:
    _write_marker(mod, "MacBook")  # client.env deleted by a cleanup tool / reinstall
    identity, source, _prev = mod.ensure_host_identity(mod.resolve_host_id(env_cfg=mod.load_client_env()))
    assert (identity, source, _prev) == ("MacBook", "match", "MacBook")
    assert mod._DEFAULT_HOST_MARKER.read_text(encoding="utf-8") == "MacBook\n"


# ---------------------------------------------------------------- refusal


def test_renamed_env_is_refused_and_the_marker_stays(mod) -> None:
    _write_marker(mod, "MacBook")
    _write_env(mod, "MacBook.local")
    with pytest.raises(mod.HostIdentityRefused) as exc:
        mod.ensure_host_identity(mod.resolve_host_id(env_cfg=mod.load_client_env()))
    assert "resolved=MacBook.local" in str(exc.value) and "marker=MacBook" in str(exc.value)
    assert mod._DEFAULT_HOST_MARKER.read_text(encoding="utf-8") == "MacBook\n"


def test_accept_new_identity_updates_the_marker(mod) -> None:
    _write_marker(mod, "MacBook")
    _write_env(mod, "MacBook.local")
    identity, source, _prev = mod.ensure_host_identity(
        mod.resolve_host_id(env_cfg=mod.load_client_env()), accept_new=True
    )
    assert (identity, source, _prev) == ("MacBook.local", "marker-updated", "MacBook")
    assert mod._DEFAULT_HOST_MARKER.read_text(encoding="utf-8") == "MacBook.local\n"


def test_explicit_override_is_refused_unless_accepted(mod) -> None:
    _write_marker(mod, "MacBook")
    with pytest.raises(mod.HostIdentityRefused):
        mod.ensure_host_identity(mod.resolve_host_id(explicit="mini-2"))
    assert mod.ensure_host_identity(mod.resolve_host_id(explicit="mini-2"), accept_new=True) == ("mini-2", "marker-updated", "MacBook")


# ---------------------------------------------------------------- main(): refusal exits before any scan, no watermarks touched


def _run_main(mod, monkeypatch: pytest.MonkeyPatch, argv: list[str]) -> tuple[int | None, str]:
    import sys

    calls: list[tuple] = []
    monkeypatch.setattr(mod, "scan", lambda **kw: calls.append(kw))
    monkeypatch.setattr(sys, "argv", ["scan_sessions.py", *argv])
    code: int | None = 0
    try:
        mod.main()
    except SystemExit as exc:
        code = exc.code
    assert calls in ([], [])  # the scan must never run for --check-identity or after a refusal
    return code, ""


def test_cli_check_identity_refuses_a_renamed_host(mod, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    _write_marker(mod, "MacBook")
    _write_env(mod, "MacBook.local")
    code, _ = _run_main(mod, monkeypatch, ["--check-identity"])
    assert code == 2
    assert "host_identity_refused: resolved=MacBook.local marker=MacBook" in capsys.readouterr().err


def test_cli_accept_new_identity_pins_and_continues(mod, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    _write_marker(mod, "MacBook")
    _write_env(mod, "MacBook.local")
    code, _ = _run_main(mod, monkeypatch, ["--check-identity", "--accept-new-identity"])
    out = capsys.readouterr()
    assert code == 0 and out.out.strip() == "MacBook.local"
    assert "old=MacBook new=MacBook.local" in out.err
    assert mod._DEFAULT_HOST_MARKER.read_text(encoding="utf-8") == "MacBook.local\n"


def test_cli_live_mode_still_scans_with_the_pinned_identity(mod, monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    _write_marker(mod, "MacBook")
    _write_env(mod, "MacBook")
    calls: list[dict] = []
    monkeypatch.setattr(mod, "scan", lambda **kw: calls.append(kw))
    monkeypatch.setattr(sys, "argv", ["scan_sessions.py", "--mode", "live"])
    mod.main()
    assert calls and calls[0]["host_id"] == "MacBook"


def test_cli_live_mode_never_scans_after_refusal(mod, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_marker(mod, "MacBook")
    _write_env(mod, "MacBook.local")
    code, _ = _run_main(mod, monkeypatch, ["--mode", "live"])
    assert code == 2
