#!/usr/bin/env python3
"""Generate a Sparkle 2 compliant `appcast.xml` for a macOS DMG release."""

from __future__ import annotations

import argparse
from email.utils import formatdate
from html import escape
from pathlib import Path


def detect_channel(version: str) -> str | None:
    low = version.lower()
    if "-alpha" in low:
        return "alpha"
    if "-beta" in low:
        return "beta"
    return None


def build_appcast_xml(
    *,
    version: str,
    build: str,
    dmg_path: Path,
    download_url: str,
    ed_signature: str = "",
    notes: str = "",
    min_os: str = "14.0",
) -> str:
    length = dmg_path.stat().st_size if dmg_path.is_file() else 0
    pub_date = formatdate(usegmt=True)
    channel = detect_channel(version)

    channel_xml = f"\n      <sparkle:channel>{escape(channel)}</sparkle:channel>" if channel else ""
    notes_xml = f"\n      <description><![CDATA[{notes}]]></description>" if notes else ""
    sig_attr = f' sparkle:edSignature="{escape(ed_signature)}"' if ed_signature.strip() else ""

    return f"""<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle" xmlns:dc="http://purl.org/dc/elements/1.1/">
  <channel>
    <title>xBrain Changelog</title>
    <link>https://github.com/ttskym/xbrain/releases</link>
    <description>xBrain macOS updates</description>
    <language>en</language>
    <item>
      <title>xBrain {escape(version)}</title>
      <pubDate>{escape(pub_date)}</pubDate>
      <sparkle:version>{escape(build)}</sparkle:version>
      <sparkle:shortVersionString>{escape(version)}</sparkle:shortVersionString>
      <sparkle:minimumSystemVersion>{escape(min_os)}</sparkle:minimumSystemVersion>{channel_xml}{notes_xml}
      <enclosure url="{escape(download_url)}" length="{length}" type="application/octet-stream"{sig_attr} />
    </item>
  </channel>
</rss>
"""


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate Sparkle 2 appcast.xml")
    parser.add_argument("--version", required=True)
    parser.add_argument("--build", default="1")
    parser.add_argument("--dmg-path", required=True)
    parser.add_argument("--download-url", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--ed-signature", default="")
    parser.add_argument("--notes", default="")
    parser.add_argument("--min-os", default="14.0")
    args = parser.parse_args()

    xml = build_appcast_xml(
        version=args.version,
        build=args.build,
        dmg_path=Path(args.dmg_path),
        download_url=args.download_url,
        ed_signature=args.ed_signature,
        notes=args.notes,
        min_os=args.min_os,
    )
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(xml, encoding="utf-8")


if __name__ == "__main__":
    main()
