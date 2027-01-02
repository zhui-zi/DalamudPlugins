# AGENTS.md

Repository guidance for Antigravity and Codex working on `zhui-zi/DalamudPlugins`.

## Repository Layout

- `pluginmaster.json`: Custom Dalamud plugin repository index consumed via GitHub Raw.
- `plugins/<InternalName>/`: Packaged plugin releases (`latest.zip`, `icon.png`).
  - `KeitaToolbox`: Published from `zhui-zi/KeitaToolbox`.
  - `TigerACT`: Published from `zhui-zi/TigerACT`.
  - `PvPSolver`: Automated Simplified Chinese build synced from `dajoey/lalalazy` (`src/PvPSolver`, `src/Shared`).
- `tools/pvpsolver-cn/`: Automated localization, build, and packaging toolchain for `PvPSolver` CN:
  - `glossary.json`: Official FFXIV CN Lumina terminology fed to DeepSeek fallback.
  - `translations.json`: Deterministic verified EN->ZH dictionary (`strings`, `file_overrides`, `interpolated`), updated automatically when new upstream UI strings are translated.
  - `localize.py`: Structural C# patches + brace-aware C# string localizer + context-rich DeepSeek API fallback (`--translate-missing`, reads `DEEPSEEK_API_KEY` env var).
  - `update_manifests.py`: Formats packaged `PvPSolver.json`, repository `pluginmaster.json`, and `translations.json` metadata as clean 2-space UTF-8 JSON.
  - `sync_and_build.ps1`: End-to-end sync, sparse clone, localization, Dalamud library resolution, `dotnet build`, zip packaging, and manifest update.
- `scripts/verify.ps1`: Validates every `pluginmaster.json` entry against its `plugins/<InternalName>/latest.zip` manifest/DLL, runs `workers/dalamud-unlock` checks, and checks `git diff --check`.
- `workers/dalamud-unlock/`: Cloudflare Worker project validated by CI.
- `.github/workflows/check.yml`: Runs `scripts/verify.ps1` on push and pull request (`ubuntu-latest`).
- `.github/workflows/sync-pvpsolver.yml`: Scheduled (every 6h) and manual `workflow_dispatch` sync/build workflow (`windows-latest`, requires `DEEPSEEK_API_KEY` secret for auto-translating newly introduced upstream strings).

## Commands

- Validate repository (PowerShell 5.1 or pwsh):
  - `pwsh -NoProfile -File .\scripts\verify.ps1` (or `-SkipNpmInstall` when `workers/dalamud-unlock/node_modules` is already installed)
- Local PvP Solver CN build (reusing local XIVLauncherCN Dalamud hooks to avoid downloading libraries):
  - `powershell -NoProfile -File .\tools\pvpsolver-cn\sync_and_build.ps1 -Force -DalamudLibPath "$env:APPDATA\XIVLauncherCN\addon\Hooks\15.0.5.0\"`
- Dry-run localizer against an extracted `dajoey/lalalazy` checkout:
  - `python .\tools\pvpsolver-cn\localize.py --repo <path> --translations .\tools\pvpsolver-cn\translations.json --glossary .\tools\pvpsolver-cn\glossary.json --dry-run`

## Conventions & Constraints

- Keep `InternalName` as `PvPSolver` so existing user configs in `pluginConfigs\PvPSolver` remain compatible.
- Always sparse-clone `dajoey/lalalazy` (`--depth 1 --filter=blob:none --sparse`, paths `src/PvPSolver src/Shared`); the full upstream repo exceeds 1.2 GB.
- Build `src\PvPSolver\PvPSolver.sln` (not `PvPSolver.csproj` directly) so `$(SolutionDir)` resolves output paths consistently.
- Never commit API keys or secrets (use GitHub Actions secret `DEEPSEEK_API_KEY`).
- Ensure all JSON and source files are UTF-8 without BOM and pass `git diff --check`.
