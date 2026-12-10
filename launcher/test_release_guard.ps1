# The built-in sign-in server guard of release.ps1 (M6 audit of 3314c59, item 4). Runs release.ps1 with an
# empty key folder, so nothing is ever built or signed: each case must stop at the guard, or (when the guard
# lets it through) at the very next check, "no updater key". Synthetic names only (.example, 203.0.113.0/24).
#   powershell -NoProfile -File launcher\test_release_guard.ps1
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$noKeys = Join-Path ([IO.Path]::GetTempPath()) "int3-guard-$([guid]::NewGuid())"
New-Item -ItemType Directory $noKeys | Out-Null
$pass = 0; $fail = 0

function Invoke-Release([string]$server, [string]$envValue) {
  $saved = $env:INT3_DEFAULT_SERVER
  try {
    if ($envValue) { $env:INT3_DEFAULT_SERVER = $envValue } else { Remove-Item Env:INT3_DEFAULT_SERVER -ErrorAction SilentlyContinue }
    & "$here\release.ps1" -OutDir (Join-Path $noKeys out) -KeyDir $noKeys -BuiltInServer $server
    return 'no error'
  } catch {
    return $_.Exception.Message
  } finally {
    if ($saved) { $env:INT3_DEFAULT_SERVER = $saved } else { Remove-Item Env:INT3_DEFAULT_SERVER -ErrorAction SilentlyContinue }
  }
}

function Test-Case([string]$name, [string]$server, [string]$envValue, [string]$expect) {
  $msg = Invoke-Release $server $envValue
  if ($msg -like "*$expect*") { $script:pass++; "ok   $name" } else { $script:fail++; "FAIL $name -> $msg" }
}

$guard = "must be the company's permanent DNS name"
Test-Case 'no built-in server: passes the guard'                ''                                  ''                          'no updater key'
Test-Case 'a stray INT3_DEFAULT_SERVER in the shell is refused'  ''                                  'https://signin.corp.example' 'INT3_DEFAULT_SERVER is set in this shell'
Test-Case 'plain http is refused'                                'http://signin.corp.example'        ''                          'must be https://<host> with no path'
Test-Case 'a path is refused'                                    'https://signin.corp.example/x'     ''                          'must be https://<host> with no path'
Test-Case 'an IP address is refused'                             'https://203.0.113.5'               ''                          $guard
Test-Case 'a wildcard-DNS name is refused'                       'https://203-0-113-5.sslip.io'      ''                          $guard
Test-Case 'a nip.io name is refused'                             'https://app.203.0.113.5.nip.io'    ''                          $guard
Test-Case 'a tunnel name is refused'                             'https://quiet-fox.trycloudflare.com' ''                        $guard
Test-Case 'localhost is refused'                                 'https://localhost'                 ''                          $guard
Test-Case 'a single-label name is refused'                       'https://intranet'                  ''                          $guard
Test-Case 'a permanent company name passes the guard'            'https://signin.corp.example'       ''                          'no updater key'
Test-Case 'a trailing slash is fine'                             'https://signin.corp.example/'      ''                          'no updater key'
if ($env:INT3_DEFAULT_SERVER) { $fail++; 'FAIL the test left INT3_DEFAULT_SERVER set' } else { $pass++; 'ok   the environment is left clean' }

Remove-Item -Recurse -Force $noKeys
"== $pass passed, $fail failed"
if ($fail) { exit 1 }
