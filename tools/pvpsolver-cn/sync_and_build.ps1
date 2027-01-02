[CmdletBinding()]
param(
    [switch]$Force,
    [switch]$SkipTranslate,
    [string]$DalamudLibPath = '',
    [string]$DalamudCacheDir = '',
    [string]$WorkDir = '',
    [string]$SummaryPath = ''
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Assert-LastExitCode([string]$Step)
{
    if ($LASTEXITCODE -ne 0)
    {
        throw "$Step failed with exit code $LASTEXITCODE."
    }
}

function Write-Utf8NoBom([string]$Path, [string]$Content)
{
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($Path, $Content, $utf8NoBom)
}

function Resolve-DalamudLibPath([string]$ExplicitPath, [string]$CacheDir)
{
    if (-not [string]::IsNullOrWhiteSpace($ExplicitPath))
    {
        $resolved = (Resolve-Path -LiteralPath $ExplicitPath).Path
        if (-not (Test-Path -LiteralPath (Join-Path $resolved 'Dalamud.dll')))
        {
            throw "Dalamud.dll not found in explicit DalamudLibPath: $resolved"
        }
        return ($resolved.TrimEnd('\', '/') + '\')
    }

    if (-not [string]::IsNullOrWhiteSpace($env:DALAMUD_LIB_PATH) -and
        (Test-Path -LiteralPath (Join-Path $env:DALAMUD_LIB_PATH 'Dalamud.dll')))
    {
        return ($env:DALAMUD_LIB_PATH.TrimEnd('\', '/') + '\')
    }

    $vi = Invoke-RestMethod -Uri 'https://kamori.goats.dev/Dalamud/Release/VersionInfo?track=release' -TimeoutSec 30
    $ver = [string]$vi.assemblyVersion
    $downloadUrl = [string]$vi.downloadUrl
    if ([string]::IsNullOrWhiteSpace($ver) -or [string]::IsNullOrWhiteSpace($downloadUrl))
    {
        throw 'Failed to read assemblyVersion or downloadUrl from kamori.goats.dev.'
    }

    $baseCache = if ([string]::IsNullOrWhiteSpace($CacheDir))
    {
        Join-Path ([System.IO.Path]::GetTempPath()) 'dalamud-libs-cache'
    }
    else
    {
        $CacheDir
    }
    $targetDir = Join-Path $baseCache $ver

    $existingDll = if (Test-Path -LiteralPath $targetDir)
    {
        Get-ChildItem -LiteralPath $targetDir -Filter 'Dalamud.dll' -Recurse -File -ErrorAction SilentlyContinue |
            Select-Object -First 1
    }
    else
    {
        $null
    }

    if ($null -eq $existingDll)
    {
        Write-Host "Downloading Dalamud reference libraries v$ver..."
        New-Item -ItemType Directory -Path $targetDir -Force | Out-Null
        $archivePath = Join-Path $baseCache "dalamud-$ver.pkg"
        Invoke-WebRequest -Uri $downloadUrl -OutFile $archivePath -TimeoutSec 180

        # Detect archive magic bytes (7z vs zip)
        $magic = New-Object byte[] 4
        $fs = [System.IO.File]::OpenRead($archivePath)
        try
        {
            [void]$fs.Read($magic, 0, 4)
        }
        finally
        {
            $fs.Dispose()
        }

        if ($magic[0] -eq 0x50 -and $magic[1] -eq 0x4B)
        {
            Add-Type -AssemblyName System.IO.Compression.FileSystem
            [System.IO.Compression.ZipFile]::ExtractToDirectory($archivePath, $targetDir)
        }
        else
        {
            $sevenZip = Get-Command 7z -ErrorAction SilentlyContinue
            if ($null -eq $sevenZip -and (Test-Path -LiteralPath 'C:\Program Files\7-Zip\7z.exe'))
            {
                $sevenZip = Get-Command 'C:\Program Files\7-Zip\7z.exe'
            }
            if ($null -eq $sevenZip)
            {
                throw '7z is required to extract the Dalamud release archive.'
            }
            & $sevenZip.Source x $archivePath "-o$targetDir" -y | Out-Null
            Assert-LastExitCode 'Extract Dalamud archive'
        }
        Remove-Item -LiteralPath $archivePath -Force -ErrorAction SilentlyContinue

        $existingDll = Get-ChildItem -LiteralPath $targetDir -Filter 'Dalamud.dll' -Recurse -File |
            Select-Object -First 1
        if ($null -eq $existingDll)
        {
            throw "Extracted Dalamud archive into $targetDir, but Dalamud.dll was not found."
        }
    }

    $libDir = $existingDll.Directory.FullName.TrimEnd('\', '/') + '\'
    Write-Host "Using Dalamud reference libraries: $libDir"
    return $libDir
}

$repoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$toolsDir = $PSScriptRoot
$pluginMasterPath = Join-Path $repoRoot 'pluginmaster.json'
$pluginDir = Join-Path $repoRoot 'plugins\PvPSolver'
$zipPath = Join-Path $pluginDir 'latest.zip'
$iconPath = Join-Path $pluginDir 'icon.png'
$translationsPath = Join-Path $toolsDir 'translations.json'
$glossaryPath = Join-Path $toolsDir 'glossary.json'
$localizeScript = Join-Path $toolsDir 'localize.py'

$upstreamRepoUrl = 'https://github.com/dajoey/lalalazy.git'
$upstreamPluginMasterUrl = 'https://raw.githubusercontent.com/dajoey/lalalazy/main/pluginmaster.json'
$upstreamIconUrl = 'https://raw.githubusercontent.com/dajoey/lalalazy/main/LalaImages/pvpsolver-icon.png'
$distBaseUrl = 'https://raw.githubusercontent.com/zhui-zi/DalamudPlugins/main/plugins/PvPSolver'

Write-Host 'Checking upstream PvPSolver version...'
$upstreamManifests = Invoke-RestMethod -Uri $upstreamPluginMasterUrl -TimeoutSec 30
$upstreamEntry = $upstreamManifests | Where-Object { $_.InternalName -eq 'PvPSolver' } | Select-Object -First 1
if ($null -eq $upstreamEntry)
{
    throw 'PvPSolver entry not found in upstream pluginmaster.json.'
}

$upstreamVersion = [string]$upstreamEntry.AssemblyVersion
$upstreamApiLevel = [int]$upstreamEntry.DalamudApiLevel
Write-Host "Upstream PvPSolver: v$upstreamVersion (API $upstreamApiLevel)"

$localManifests = Get-Content -LiteralPath $pluginMasterPath -Raw -Encoding utf8 | ConvertFrom-Json
$localEntry = $localManifests | Where-Object { $_.InternalName -eq 'PvPSolver' } | Select-Object -First 1
$localVersion = if ($null -ne $localEntry) { [string]$localEntry.AssemblyVersion } else { '' }

if (-not $Force -and $localVersion -eq $upstreamVersion -and (Test-Path -LiteralPath $zipPath))
{
    Write-Host "PvPSolver is already up to date (v$upstreamVersion). Use -Force to rebuild."
    if (-not [string]::IsNullOrWhiteSpace($SummaryPath))
    {
        $summary = @(
            '## PvP Solver CN Sync',
            "- Status: **Up to date** (v$upstreamVersion, API $upstreamApiLevel)",
            '- No rebuild required.'
        ) -join "`n"
        Write-Utf8NoBom $SummaryPath ($summary + "`n")
    }
    exit 0
}

$cleanupWorkDir = $false
if ([string]::IsNullOrWhiteSpace($WorkDir))
{
    $WorkDir = Join-Path ([System.IO.Path]::GetTempPath()) ("pvpsolver-cn-build-" + [Guid]::NewGuid().ToString('N').Substring(0, 8))
    $cleanupWorkDir = $true
}
elseif (Test-Path -LiteralPath $WorkDir)
{
    Remove-Item -LiteralPath $WorkDir -Recurse -Force
}

$reportPath = Join-Path ([System.IO.Path]::GetTempPath()) ("pvpsolver-cn-report-" + [Guid]::NewGuid().ToString('N').Substring(0, 8) + '.json')

try
{
    Write-Host "Sparse-cloning upstream repository into $WorkDir..."
    & git clone --depth 1 --filter=blob:none --sparse $upstreamRepoUrl $WorkDir
    Assert-LastExitCode 'Git sparse clone'
    & git -C $WorkDir sparse-checkout set src/PvPSolver src/Shared
    Assert-LastExitCode 'Git sparse-checkout'

    $upstreamCommit = (& git -C $WorkDir rev-parse --short HEAD).Trim()
    $csprojPath = Join-Path $WorkDir 'src\PvPSolver\PvPSolver\PvPSolver.csproj'
    [xml]$csprojXml = Get-Content -LiteralPath $csprojPath -Raw -Encoding utf8
    $builtVersion = [string]($csprojXml.Project.PropertyGroup | Where-Object { $_.Version } | Select-Object -First 1).Version
    $builtApiLevel = [int]($csprojXml.Project.PropertyGroup | Where-Object { $_.DalamudApiLevel } | Select-Object -First 1).DalamudApiLevel
    if ([string]::IsNullOrWhiteSpace($builtVersion))
    {
        $builtVersion = $upstreamVersion
    }
    Write-Host "Checked out upstream commit $upstreamCommit (csproj v$builtVersion, API $builtApiLevel)"

    Write-Host 'Applying Simplified Chinese localization...'
    $pyArgs = @(
        $localizeScript,
        '--repo', $WorkDir,
        '--translations', $translationsPath,
        '--glossary', $glossaryPath,
        '--report', $reportPath
    )
    if (-not $SkipTranslate)
    {
        $pyArgs += '--translate-missing'
    }
    & python @pyArgs
    Assert-LastExitCode 'Localization'

    $report = Get-Content -LiteralPath $reportPath -Raw -Encoding utf8 | ConvertFrom-Json

    $resolvedLibPath = Resolve-DalamudLibPath -ExplicitPath $DalamudLibPath -CacheDir $DalamudCacheDir

    $slnPath = Join-Path $WorkDir 'src\PvPSolver\PvPSolver.sln'
    Write-Host "Building $slnPath..."
    & dotnet build $slnPath -c Release -p:Platform=x64 "-p:DalamudLibPath=$resolvedLibPath" -v:minimal
    Assert-LastExitCode 'Dotnet build'

    $releaseDir = Join-Path $WorkDir 'src\PvPSolver\bin\Release'
    $packagedManifestPath = Join-Path $releaseDir 'PvPSolver\PvPSolver.json'
    if (-not (Test-Path -LiteralPath $packagedManifestPath))
    {
        throw "Packaged manifest not found at $packagedManifestPath"
    }

    New-Item -ItemType Directory -Path $pluginDir -Force | Out-Null
    if (-not (Test-Path -LiteralPath $iconPath))
    {
        Write-Host 'Downloading PvPSolver icon...'
        Invoke-WebRequest -Uri $upstreamIconUrl -OutFile $iconPath -TimeoutSec 30
    }

    # Update packaged PvPSolver.json and repo pluginmaster.json using Python for clean 2-space UTF-8 JSON
    $updateJsonHelper = Join-Path $toolsDir 'update_manifests.py'
    & python $updateJsonHelper `
        --packaged-manifest $packagedManifestPath `
        --pluginmaster $pluginMasterPath `
        --dist-base-url $distBaseUrl `
        --version $builtVersion `
        --api-level $builtApiLevel
    Assert-LastExitCode 'Update manifests'

    # Repack a clean latest.zip (excluding the large XML documentation file)
    $stageDir = Join-Path $WorkDir '_package_stage'
    New-Item -ItemType Directory -Path $stageDir -Force | Out-Null

    $requiredFiles = @(
        (Join-Path $releaseDir 'PvPSolver.dll'),
        (Join-Path $releaseDir 'ECommons.dll'),
        $packagedManifestPath
    )
    foreach ($f in $requiredFiles)
    {
        if (-not (Test-Path -LiteralPath $f))
        {
            throw "Required build artifact missing: $f"
        }
        Copy-Item -LiteralPath $f -Destination $stageDir -Force
    }

    $optionalFiles = @(
        (Join-Path $releaseDir 'PvPSolver.deps.json'),
        (Join-Path $WorkDir 'src\PvPSolver\COPYING'),
        (Join-Path $WorkDir 'src\PvPSolver\COPYING.LESSER')
    )
    foreach ($f in $optionalFiles)
    {
        if (Test-Path -LiteralPath $f)
        {
            Copy-Item -LiteralPath $f -Destination $stageDir -Force
        }
    }

    if (Test-Path -LiteralPath $zipPath)
    {
        Remove-Item -LiteralPath $zipPath -Force
    }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::CreateFromDirectory($stageDir, $zipPath, [System.IO.Compression.CompressionLevel]::Optimal, $false)

    $zipSizeKb = [Math]::Round((Get-Item -LiteralPath $zipPath).Length / 1KB, 1)
    Write-Host "Packaged $zipPath ($zipSizeKb KB)"

    # Update base_version in translations.json metadata
    & python $updateJsonHelper --translations-meta $translationsPath --version $builtVersion
    Assert-LastExitCode 'Update translations metadata'

    $missedCount = @($report.missed_structural_patches).Count
    $aiAddedCount = @($report.ai_translated).Count
    $aiRejectedCount = @($report.ai_rejected).Count
    $remainingCount = @($report.remaining_untranslated).Count

    Write-Host "Sync complete: PvPSolver v$builtVersion (commit $upstreamCommit), AI added=$aiAddedCount, remaining=$remainingCount, missed_patches=$missedCount"

    if (-not [string]::IsNullOrWhiteSpace($SummaryPath))
    {
        $lines = [System.Collections.Generic.List[string]]::new()
        $lines.Add('## PvP Solver CN Sync Summary')
        $lines.Add("- **Version**: v$builtVersion (upstream ``dajoey/lalalazy@$upstreamCommit``, API $builtApiLevel)")
        $lines.Add("- **Package**: ``plugins/PvPSolver/latest.zip`` ($zipSizeKb KB)")
        $lines.Add("- **Strings localized**: $($report.strings_replaced) across $($report.files_scanned) files")
        $lines.Add("- **Structural patches**: $(@($report.structural_patches).Count - $missedCount)/$(@($report.structural_patches).Count) OK")
        $lines.Add("- **DeepSeek auto-translated**: $aiAddedCount accepted, $aiRejectedCount rejected, $remainingCount remaining")
        if ($missedCount -gt 0)
        {
            $missedNames = (@($report.missed_structural_patches) | ForEach-Object { $_.patch }) -join ', '
            $lines.Add("- **Warning (missed structural patches)**: $missedNames")
        }
        if ($aiAddedCount -gt 0)
        {
            $lines.Add('')
            $lines.Add('### Newly Auto-Translated Strings')
            foreach ($item in $report.ai_translated)
            {
                $lines.Add("- ``$($item.file)`` ($($item.site)): ``$($item.source)`` -> ``$($item.translated)``")
            }
        }
        Write-Utf8NoBom $SummaryPath (($lines -join "`n") + "`n")
    }
}
finally
{
    if (Test-Path -LiteralPath $reportPath)
    {
        Remove-Item -LiteralPath $reportPath -Force -ErrorAction SilentlyContinue
    }
    if ($cleanupWorkDir -and (Test-Path -LiteralPath $WorkDir))
    {
        Remove-Item -LiteralPath $WorkDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}
