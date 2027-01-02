#!/usr/bin/env python3
"""Update packaged PvPSolver.json, repository pluginmaster.json, and translations.json metadata."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path


def update_manifests(
    packaged_manifest_path: Path,
    pluginmaster_path: Path,
    dist_base_url: str,
    version: str,
    api_level: int,
) -> None:
    packaged = json.loads(packaged_manifest_path.read_text(encoding="utf-8"))
    now_ts = int(time.time())
    icon_url = f"{dist_base_url}/icon.png"
    zip_url = f"{dist_base_url}/latest.zip?v={version}&t={now_ts}"

    packaged["Name"] = "PvP Solver (汉化版)"
    packaged["InternalName"] = "PvPSolver"
    packaged["AssemblyVersion"] = version
    packaged["DalamudApiLevel"] = api_level
    packaged["IconUrl"] = icon_url
    packaged["Punchline"] = "仅限 PvP 的自动战斗循环（简体中文汉化版）"
    packaged["Description"] = (
        "FFXIV 的 PvP 专用自动战斗循环（简体中文汉化版，自动同步上游 dajoey/lalalazy 构建），仅在 PvP 区域启用。"
    )
    packaged_manifest_path.write_text(
        json.dumps(packaged, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    entries = json.loads(pluginmaster_path.read_text(encoding="utf-8"))
    new_entry = {
        "Author": packaged.get("Author", "dajoey"),
        "Name": packaged["Name"],
        "InternalName": "PvPSolver",
        "AssemblyVersion": version,
        "Description": packaged["Description"],
        "ApplicableVersion": packaged.get("ApplicableVersion", "any"),
        "RepoUrl": packaged.get("RepoUrl", "https://github.com/dajoey/lalalazy/tree/main/src/PvPSolver"),
        "IconUrl": icon_url,
        "Tags": ["pvp", "rotation", "combat", "cn"],
        "DalamudApiLevel": api_level,
        "LoadRequiredState": packaged.get("LoadRequiredState", 0),
        "LoadSync": packaged.get("LoadSync", False),
        "CanUnloadAsync": packaged.get("CanUnloadAsync", False),
        "LoadPriority": packaged.get("LoadPriority", 0),
        "Punchline": packaged["Punchline"],
        "AcceptsFeedback": packaged.get("AcceptsFeedback", True),
        "IsHide": False,
        "IsTestingExclusive": False,
        "DownloadCount": 0,
        "LastUpdate": now_ts,
        "DownloadLinkInstall": zip_url,
        "DownloadLinkTesting": zip_url,
        "DownloadLinkUpdate": zip_url,
    }

    updated = False
    for idx, entry in enumerate(entries):
        if entry.get("InternalName") == "PvPSolver":
            entries[idx] = new_entry
            updated = True
            break
    if not updated:
        entries.append(new_entry)

    pluginmaster_path.write_text(
        json.dumps(entries, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def update_translations_meta(translations_path: Path, version: str) -> None:
    data = json.loads(translations_path.read_text(encoding="utf-8"))
    meta = data.setdefault("meta", {})
    if meta.get("base_version") != version:
        meta["base_version"] = version
        translations_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--packaged-manifest")
    parser.add_argument("--pluginmaster")
    parser.add_argument("--dist-base-url")
    parser.add_argument("--version", required=True)
    parser.add_argument("--api-level", type=int)
    parser.add_argument("--translations-meta")
    args = parser.parse_args()

    if args.translations_meta:
        update_translations_meta(Path(args.translations_meta), args.version)
    else:
        if not (args.packaged_manifest and args.pluginmaster and args.dist_base_url and args.api_level):
            parser.error("Manifest update requires --packaged-manifest, --pluginmaster, --dist-base-url, and --api-level.")
        update_manifests(
            Path(args.packaged_manifest),
            Path(args.pluginmaster),
            args.dist_base_url,
            args.version,
            args.api_level,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
