# Dalamud Plugins

Subscription URL:

`https://raw.githubusercontent.com/zhui-zi/DalamudPlugins/main/pluginmaster.json`

## Plugins

- [**TigerACT**](https://github.com/zhui-zi/TigerACT) - In-game combat meter, ACT log recording and replay, Cactbot alerts, custom overlays, FF Logs uploads and ACT extensions. Open with `/tigeract`. See the [license notices](https://github.com/zhui-zi/TigerACT/blob/main/NOTICE.md).
- **Keita Toolbox** - Provides AEAssist startup management, duty and recruitment automation, the full Occult Crescent Magic Pot Assistant, plugin and map gearset switching, trade protection, IME cleanup, portrait synchronization, local flight, sprint, and advanced movement and combat utilities.
- [**PvP Solver (CN)**](https://github.com/dajoey/lalalazy/tree/main/src/PvPSolver) - Simplified Chinese localized build of upstream `PvPSolver` (PvP-only auto-rotation for FFXIV, based on RotationSolverReborn). Automatically synced, localized, built, and published from `dajoey/lalalazy` via GitHub Actions. Open with `/pvpsolver` or `/pvs`.

Magic Pot automation uses DailyRoutines for travel and duty commands, BOCCHI for combat, and the existing AEAssist, vnavmesh, Lifestream, and EdgeTTS integrations.

## PvP Solver CN Automation

The pipeline under `tools/pvpsolver-cn/` automates upstream tracking and Simplified Chinese localization:

- `glossary.json`: Official FFXIV CN Lumina terminology (jobs, PvP actions, statuses, zones, and UI conventions).
- `translations.json`: Verified deterministic translation dictionary (`strings`, `file_overrides`, `interpolated`).
- `localize.py`: Applies structural C# localization patches (CJK line wrapping, job display labels, enum descriptions, Chinese sentence splitting) and deterministic string replacements. Any new user-facing strings introduced by upstream updates are auto-translated via the DeepSeek API (`DEEPSEEK_API_KEY` repository secret) with full glossary, surrounding C# code context, and same-file examples, validated for placeholder/command integrity, and persisted back to `translations.json`.
- `sync_and_build.ps1`: Checks upstream version, performs a sparse shallow clone of `dajoey/lalalazy`, runs `localize.py`, resolves Dalamud reference libraries, builds `PvPSolver.sln`, packages `plugins/PvPSolver/latest.zip`, and updates `pluginmaster.json`.
- `.github/workflows/sync-pvpsolver.yml`: Runs every 6 hours and on manual `workflow_dispatch`.

## Development

KeitaToolbox source and development instructions are maintained in the [KeitaToolbox repository](https://github.com/zhui-zi/KeitaToolbox).

Run `pwsh -NoProfile -File .\scripts\verify.ps1` to validate repository manifests, release packages, the unlock Worker, and Git diffs.

To rebuild PvP Solver CN locally:

```powershell
powershell -NoProfile -File .\tools\pvpsolver-cn\sync_and_build.ps1 -Force
```

## License

Project source is licensed under the [MIT License](LICENSE). Bundled third-party components remain subject to their respective licenses (`PvPSolver` ships its upstream GPL/LGPL license files inside `plugins/PvPSolver/latest.zip`).
