param(
  [Parameter(Mandatory)][string]$OutDir,
  # Where the installer will be downloadable from; latest.json points there.
  [string]$BaseUrl = '',
  [string]$Notes = 'int3 launcher update.',
  [string]$KeyDir = "$env:USERPROFILE\.int3-release"
)
# Build the launcher installer signed for the self-updater, and write what a release needs into $OutDir:
#   int3_<version>_x64-setup.exe, SHA256SUMS, latest.json (the updater's manifest; tauri.conf.json plugins.updater).
# The updater private key and its DPAPI-protected password live in $KeyDir, outside the repo
# (docs: deploy/gcp/RUNBOOK.md "Installer"). Neither is printed. Run from anywhere on the release PC:
#   powershell -File launcher\release.ps1 -OutDir C:\somewhere\release-v0.2.1
# -BaseUrl defaults to the GitHub release of tag launcher-v<version>.
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$conf = Get-Content "$here\src-tauri\tauri.conf.json" -Raw | ConvertFrom-Json
$version = $conf.version
if (-not $BaseUrl) { $BaseUrl = "https://github.com/zackwhy1704/int3_ai/releases/download/launcher-v$version" }
if (-not (Test-Path "$KeyDir\updater.key")) { throw "no updater key in $KeyDir" }
$pub = (Get-Content "$KeyDir\updater.key.pub" -Raw).Trim()
if ($conf.plugins.updater.pubkey -ne $pub) { throw 'tauri.conf.json pubkey does not match the key in KeyDir' }

$secure = (Get-Content "$KeyDir\updater.key.password.dpapi" -Raw).Trim() | ConvertTo-SecureString
$env:TAURI_SIGNING_PRIVATE_KEY = "$KeyDir\updater.key"
$env:TAURI_SIGNING_PRIVATE_KEY_PASSWORD = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure))
try {
  Push-Location $here
  # through cmd: Windows PowerShell 5.1 turns a native tool's stderr progress lines into errors
  cmd /c ".\node_modules\.bin\tauri.cmd build 2>&1" | Where-Object { $_ -match 'Finished|Signature|bundle|error|warning' }
  if ($LASTEXITCODE -ne 0) { throw "tauri build failed ($LASTEXITCODE)" }
} finally {
  Pop-Location
  Remove-Item Env:TAURI_SIGNING_PRIVATE_KEY, Env:TAURI_SIGNING_PRIVATE_KEY_PASSWORD -ErrorAction SilentlyContinue
}

$name = "int3_${version}_x64-setup.exe"
$bundle = "$here\src-tauri\target\release\bundle\nsis"
New-Item -ItemType Directory -Force $OutDir | Out-Null
Copy-Item "$bundle\$name" $OutDir -Force
$sig = (Get-Content "$bundle\$name.sig" -Raw).Trim()
$hash = (Get-FileHash "$OutDir\$name" -Algorithm SHA256).Hash.ToLower()
[IO.File]::WriteAllText("$OutDir\SHA256SUMS", "$hash  $name`n")
$manifest = [ordered]@{
  version   = $version
  notes     = $Notes
  pub_date  = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
  platforms = [ordered]@{ 'windows-x86_64' = [ordered]@{ signature = $sig; url = "$BaseUrl/$name" } }
}
[IO.File]::WriteAllText("$OutDir\latest.json", ($manifest | ConvertTo-Json -Depth 5))
"built $name ($version), sha256 $hash"
