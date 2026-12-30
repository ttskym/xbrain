"""P2-4: the launchd job for the daily consolidation pass — preview, schedule, secret hygiene and an
idempotent install.

The script runs against a fake `launchctl` on PATH and a fake HOME, so nothing here touches the real
launchd of the machine running the tests (and `--install` is never run for real: enabling the daily
job is the user's decision, design D3).
"""

from __future__ import annotations

import importlib.util
import os
import plistlib
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "install_consolidation_launchd.sh"
GUARD = ROOT / "scripts" / "check_product_templates.py"
LABEL = "dev.xbrain.consolidation"
PASSWORD = "S3cret-pw"

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="launchd + plutil are macOS")

FAKE_LAUNCHCTL = """#!/usr/bin/env bash
echo "$*" >> "$LAUNCHCTL_LOG"
case "$1" in
  print)     [ -f "$LAUNCHCTL_STATE" ] && exit 0 || exit 113 ;;
  bootstrap) touch "$LAUNCHCTL_STATE" ;;
  bootout)   rm -f "$LAUNCHCTL_STATE" ;;
esac
exit 0
"""


def _inputs(tmp_path: Path, daily_at: str = "04:17", env_text: str | None = None) -> tuple[Path, Path]:
    env = tmp_path / ".env"
    env.write_text(env_text if env_text is not None else f"DATABASE_URL=postgresql://xbrain:{PASSWORD}@127.0.0.1:5432/xbrain\n", encoding="utf-8")
    policy = tmp_path / "policy.yaml"
    policy.write_text(f'consolidation:\n  daily_at: "{daily_at}"\n', encoding="utf-8")
    return env, policy


def _env(tmp_path: Path, *, fake_launchctl: bool) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in ("XBRAIN_LAUNCHD_LABEL", "XBRAIN_CONSOLIDATION_LOG")}
    (tmp_path / "home").mkdir(exist_ok=True)
    env["HOME"] = str(tmp_path / "home")
    if fake_launchctl:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir(exist_ok=True)
        (bin_dir / "launchctl").write_text(FAKE_LAUNCHCTL, encoding="utf-8")
        (bin_dir / "launchctl").chmod(0o755)
        env["PATH"] = f"{bin_dir}:{env['PATH']}"
        env["LAUNCHCTL_LOG"] = str(tmp_path / "launchctl.log")
        env["LAUNCHCTL_STATE"] = str(tmp_path / "launchctl.state")
    return env


def _run(args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, env=env, check=False)


def _print(tmp_path: Path, daily_at: str = "04:17", env_text: str | None = None) -> tuple[str, dict]:
    env, policy = _inputs(tmp_path, daily_at, env_text)
    r = _run(["--print", "--env", str(env), "--policy", str(policy)], _env(tmp_path, fake_launchctl=False))
    assert r.returncode == 0, r.stderr
    return r.stdout, plistlib.loads(r.stdout.encode("utf-8"))


def _calls(tmp_path: Path) -> list[str]:
    return (tmp_path / "launchctl.log").read_text(encoding="utf-8").splitlines() if (tmp_path / "launchctl.log").exists() else []


# ---------------------------------------------------------------- preview


def test_bash_syntax_and_default_action_is_print(tmp_path: Path) -> None:
    assert subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True).returncode == 0
    env, policy = _inputs(tmp_path)
    e = _env(tmp_path, fake_launchctl=False)
    out = _run(["--env", str(env), "--policy", str(policy)], e)  # no action given: preview, install nothing
    assert out.returncode == 0 and plistlib.loads(out.stdout.encode("utf-8"))["Label"] == LABEL
    assert not (tmp_path / "home" / "Library" / "LaunchAgents").exists()
    assert _run(["--help"], e).returncode == 0
    assert _run(["--nope"], e).returncode == 2


def test_print_renders_the_daily_schedule_the_db_name_and_no_secret(tmp_path: Path) -> None:
    out, pl = _print(tmp_path)
    assert pl["Label"] == LABEL
    assert pl["StartCalendarInterval"] == {"Hour": 4, "Minute": 17}  # policy default 04:17, as integers
    assert pl["ProgramArguments"] == [
        str(ROOT / ".venv" / "bin" / "python"), str(ROOT / "scripts" / "consolidate_c3.py"),
        "--mode", "auto", "--apply", "--db-name", "xbrain",
    ]
    assert pl["WorkingDirectory"] == str(ROOT)
    assert pl["StandardOutPath"] == pl["StandardErrorPath"] == "/tmp/xbrain-consolidation.log"
    assert pl["EnvironmentVariables"]["MEM0_TELEMETRY"] == "false"
    assert "RunAtLoad" not in pl and "KeepAlive" not in pl  # loading the job must never start a run or keep a process alive
    assert PASSWORD not in out and PASSWORD not in str(pl) and "postgresql://" not in out  # the name, never the DSN
    assert pl["ProgramArguments"][-1] == "xbrain"


def test_schedule_follows_policy_daily_at(tmp_path: Path) -> None:
    _, pl = _print(tmp_path, daily_at="03:05")
    assert pl["StartCalendarInterval"] == {"Hour": 3, "Minute": 5}
    _, pl = _print(tmp_path, daily_at="23:59")
    assert pl["StartCalendarInterval"] == {"Hour": 23, "Minute": 59}
    _, pl = _print(tmp_path, daily_at="00:07")
    assert pl["StartCalendarInterval"] == {"Hour": 0, "Minute": 7}


def test_policy_file_follows_policy_config_path_from_env(tmp_path: Path) -> None:
    """Without --policy the installer resolves POLICY_CONFIG_PATH from the env file the same way
    the server does — never silently the repo's template copy."""
    env, _ = _inputs(tmp_path, daily_at="04:17")
    live = tmp_path / "live-policy.yaml"
    live.write_text('consolidation:\n  daily_at: "05:42"\n', encoding="utf-8")
    env.write_text(env.read_text(encoding="utf-8") + f"POLICY_CONFIG_PATH={live}\n", encoding="utf-8")
    r = _run(["--print", "--env", str(env)], _env(tmp_path, fake_launchctl=False))
    assert r.returncode == 0, r.stderr
    pl = plistlib.loads(r.stdout.encode("utf-8"))
    assert pl["StartCalendarInterval"] == {"Hour": 5, "Minute": 42}


def test_print_fails_closed_on_a_bad_schedule_or_a_missing_db_name(tmp_path: Path) -> None:
    env, policy = _inputs(tmp_path, daily_at="25:99")
    r = _run(["--print", "--env", str(env), "--policy", str(policy)], _env(tmp_path, fake_launchctl=False))
    assert r.returncode != 0 and "<plist" not in r.stdout and "daily_at" in r.stderr
    env, policy = _inputs(tmp_path, daily_at="4:17")  # not HH:MM either
    assert _run(["--print", "--env", str(env), "--policy", str(policy)], _env(tmp_path, fake_launchctl=False)).returncode != 0
    env, policy = _inputs(tmp_path, env_text="POSTGRES_PASSWORD=x\n")
    r = _run(["--print", "--env", str(env), "--policy", str(policy)], _env(tmp_path, fake_launchctl=False))
    assert r.returncode != 0 and "<plist" not in r.stdout and "DATABASE_URL" in r.stderr
    env, policy = _inputs(tmp_path, env_text=f"DATABASE_URL='postgresql://xbrain:{PASSWORD}@127.0.0.1:5432/xbrain?sslmode=disable'\n")
    out, pl = _print(tmp_path, env_text=env.read_text(encoding="utf-8"))  # quoted, with a query string
    assert pl["ProgramArguments"][-1] == "xbrain" and PASSWORD not in out


# ---------------------------------------------------------------- install / status / uninstall (fake launchd)


def test_install_is_idempotent_reloads_a_changed_schedule_and_uninstalls(tmp_path: Path) -> None:
    env, policy = _inputs(tmp_path)
    e = _env(tmp_path, fake_launchctl=True)
    agents = tmp_path / "home" / "Library" / "LaunchAgents"
    target = agents / f"{LABEL}.plist"
    uid = str(os.getuid())

    r = _run(["--install", "--env", str(env), "--policy", str(policy)], e)
    assert r.returncode == 0, r.stderr
    assert plistlib.loads(target.read_bytes())["StartCalendarInterval"] == {"Hour": 4, "Minute": 17}
    assert _calls(tmp_path) == [f"print gui/{uid}/{LABEL}", f"bootstrap gui/{uid} {target}"]  # not loaded yet: no bootout
    assert "installed" in r.stdout.lower()

    before = target.stat().st_mtime_ns
    r = _run(["--install", "--env", str(env), "--policy", str(policy)], e)
    assert r.returncode == 0 and "unchanged" in r.stdout.lower()
    assert len([c for c in _calls(tmp_path) if c.startswith("bootstrap")]) == 1 and target.stat().st_mtime_ns == before

    status = _run(["--status", "--env", str(env), "--policy", str(policy)], e)
    assert status.returncode == 0 and "loaded" in status.stdout.lower() and "not loaded" not in status.stdout.lower()

    # the schedule changed in policy.yaml → the job is reloaded, not just rewritten on disk
    policy.write_text('consolidation:\n  daily_at: "05:00"\n', encoding="utf-8")
    r = _run(["--install", "--env", str(env), "--policy", str(policy)], e)
    assert r.returncode == 0 and plistlib.loads(target.read_bytes())["StartCalendarInterval"] == {"Hour": 5, "Minute": 0}
    calls = _calls(tmp_path)
    assert calls[-3:] == [f"print gui/{uid}/{LABEL}", f"bootout gui/{uid}/{LABEL}", f"bootstrap gui/{uid} {target}"]

    r = _run(["--uninstall", "--env", str(env), "--policy", str(policy)], e)
    assert r.returncode == 0 and not target.exists() and _calls(tmp_path)[-1] == f"bootout gui/{uid}/{LABEL}"
    status = _run(["--status", "--env", str(env), "--policy", str(policy)], e)
    assert status.returncode == 0 and "not loaded" in status.stdout.lower()
    assert _run(["--uninstall", "--env", str(env), "--policy", str(policy)], e).returncode == 0  # idempotent too


def test_label_and_log_path_can_be_overridden_without_touching_the_repo(tmp_path: Path) -> None:
    env, policy = _inputs(tmp_path)
    e = _env(tmp_path, fake_launchctl=False)
    e["XBRAIN_LAUNCHD_LABEL"] = "com.example.xbrain-consolidation"
    e["XBRAIN_CONSOLIDATION_LOG"] = "/tmp/other.log"
    r = _run(["--print", "--env", str(env), "--policy", str(policy)], e)
    assert r.returncode == 0, r.stderr
    pl = plistlib.loads(r.stdout.encode("utf-8"))
    assert pl["Label"] == "com.example.xbrain-consolidation" and pl["StandardOutPath"] == "/tmp/other.log"


# ---------------------------------------------------------------- productization guard


def test_launchd_installer_is_a_strict_product_template() -> None:
    spec = importlib.util.spec_from_file_location("check_product_templates_launchd", GUARD)
    guard = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(guard)
    assert "scripts/install_consolidation_launchd.sh" in guard.STRICT_FILES  # a release-relevant ops script, like the backup scripts
    assert guard.scan_repo(ROOT)["violations"] == []
