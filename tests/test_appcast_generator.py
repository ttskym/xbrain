from __future__ import annotations

import importlib.util
import xml.etree.ElementTree as ET
from pathlib import Path


def _load_generator():
    path = Path(__file__).resolve().parents[1] / "apps" / "macos" / "scripts" / "generate_appcast.py"
    spec = importlib.util.spec_from_file_location("generate_appcast", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_generate_appcast_alpha_and_stable(tmp_path: Path) -> None:
    mod = _load_generator()
    dmg = tmp_path / "xBrain-0.1.0-alpha.1-macos-arm64.dmg"
    dmg.write_bytes(b"1234567890")

    alpha_xml = mod.build_appcast_xml(
        version="0.1.0-alpha.1",
        build="1",
        dmg_path=dmg,
        download_url="https://github.com/ttskym/xbrain/releases/download/v0.1.0-alpha.1/xBrain-0.1.0-alpha.1-macos-arm64.dmg",
        ed_signature="sig-abc",
    )
    root = ET.fromstring(alpha_xml)
    ns = {"sparkle": "http://www.andymatuschak.org/xml-namespaces/sparkle"}
    item = root.find("./channel/item")
    assert item is not None
    assert item.findtext("sparkle:shortVersionString", namespaces=ns) == "0.1.0-alpha.1"
    assert item.findtext("sparkle:channel", namespaces=ns) == "alpha"
    enc = item.find("enclosure")
    assert enc is not None
    assert enc.attrib["length"] == "10"
    assert enc.attrib["{http://www.andymatuschak.org/xml-namespaces/sparkle}edSignature"] == "sig-abc"

    stable_xml = mod.build_appcast_xml(
        version="0.1.0",
        build="10",
        dmg_path=dmg,
        download_url="https://github.com/ttskym/xbrain/releases/download/v0.1.0/xBrain-0.1.0-macos-arm64.dmg",
    )
    stable_root = ET.fromstring(stable_xml)
    stable_item = stable_root.find("./channel/item")
    assert stable_item is not None
    assert stable_item.find("sparkle:channel", namespaces=ns) is None
