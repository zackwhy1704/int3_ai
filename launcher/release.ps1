param(
  [Parameter(Mandatory)][string]$OutDir,
  # Where the installer will be downloadable from; latest.json points there.
  [string]$BaseUrl = '',
  [string]$Notes = 'int3 launcher update.',
  [string]$KeyDir = "$env:USERPROFILE\.int3-release",
  # The sign-in server built into the installer (INT3_DEFAULT_SERVER, M6): where email sign-in goes on a PC
  # that has never signed in. EMPTY until the company's PERMANENT sign-in hostname exists; until then the
  # first sign-in on a new PC uses an invite link. Never a temporary or IP-derived hostname: a public build
  # would point every new PC there for as long as that installer is around.
  [string]$BuiltInServer = ''
)
# The built-in server comes only from -BuiltInServer, never from a stray environment variable on the
# release PC (cargo would silently bake it in through option_env!). Checked before anything is built.
if ($env:INT3_DEFAULT_SERVER) {
  throw 'INT3_DEFAULT_SERVER is set in this shell; unset it. A built-in server is given only with -BuiltInServer (docs: launcher/README.md "Built-in server").'
}
if ($BuiltInServer) {
  $u = $null
  if (-not [Uri]::TryCreate($BuiltInServer, 'Absolute', [ref]$u) -or $u.Scheme -ne 'https' -or $u.AbsolutePath -ne '/' -or $u.Query -or $u.Fragment) {
    throw '-BuiltInServer must be https://<host> with no path'
  }
  if ($u.HostNameType -ne 'Dns' -or $u.Host -match '(^|\.)(sslip\.io|nip\.io|xip\.io|trycloudflare\.com|ngrok(-free)?\.(app|io|dev)|loca\.lt|localhost)$' -or $u.Host -notmatch '\.') {
    throw '-BuiltInServer must be the company''s permanent DNS name, not an IP, a wildcard-DNS or tunnel name, or localhost'
  }
}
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
if ($BuiltInServer) { $env:INT3_DEFAULT_SERVER = $BuiltInServer.TrimEnd('/') }
try {
  Push-Location $here
  # through cmd: Windows PowerShell 5.1 turns a native tool's stderr progress lines into errors
  cmd /c ".\node_modules\.bin\tauri.cmd build 2>&1" | Where-Object { $_ -match 'Finished|Signature|bundle|error|warning' }
  if ($LASTEXITCODE -ne 0) { throw "tauri build failed ($LASTEXITCODE)" }
} finally {
  Pop-Location
  Remove-Item Env:TAURI_SIGNING_PRIVATE_KEY, Env:TAURI_SIGNING_PRIVATE_KEY_PASSWORD, Env:INT3_DEFAULT_SERVER -ErrorAction SilentlyContinue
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
"built $name ($version), sha256 $hash, built-in sign-in server: $(if ($BuiltInServer) { 'set' } else { 'none (first sign-in on a new PC: invite link)' })"
