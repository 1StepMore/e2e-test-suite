# Tests for scripts/setup_dev.ps1 auto-clone (Initialize-SubRepos, issue #462).
# Mirrors Test 4 of scripts/test_setup_dev_layout.sh, which covers the same
# logic on the setup_dev.sh side. Scenarios:
#   A. fresh room  -> clones all 3 sub-repos from OMNI_*_URL overrides
#   B. re-run      -> idempotent ("already cloned", no re-clone)
#   C. delete one  -> re-clone just the missing one, others untouched
#   D. bad URL     -> actionable error, non-zero exit
#   E. dir without .git -> actionable error, non-zero exit
#
# Windows-only (exercises the native PowerShell path); skips elsewhere.
# Run: powershell -ExecutionPolicy Bypass -File scripts\test_setup_dev_clone.ps1
#      (or pwsh -File ...; the runner child uses the same engine as this test)

$ErrorActionPreference = 'Stop'
$script:PASS = 0
$script:FAIL = 0

function Test-Pass { param([string]$Message) Write-Host "  [PASS] $Message"; $script:PASS++ }
function Test-Fail { param([string]$Message) Write-Host "  [FAIL] $Message"; $script:FAIL++ }

# ── Host guards ──────────────────────────────────────────────────────────────
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
    Write-Host "SKIP: non-Windows host - setup_dev.ps1 auto-clone is Windows-only."
    exit 0
}
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Write-Host "  [FAIL] git not found - cannot exercise auto-clone"
    exit 1
}
$SetupPs1 = Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) 'setup_dev.ps1'
if (-not (Test-Path -LiteralPath $SetupPs1)) {
    Write-Host "  [FAIL] setup_dev.ps1 not found next to this test"
    exit 1
}

# Same engine as this test, for the child runner process.
$Engine = (Get-Process -Id $PID).Path

# ── Temp room + local fixture repos (clone sources) ─────────────────────────
$Tmp = Join-Path ([System.IO.Path]::GetTempPath()) ("omni_clone_test_" + [Guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $Tmp | Out-Null

# Child runner: AST-extracts Initialize-SubRepos from setup_dev.ps1 (the file
# is UTF-8 with BOM and must not be round-tripped through string rewriting),
# re-declares the three Write-* helpers the function expects, points
# $ProjectRoot/$SubRepos at the test room, and exits with the function's rc.
$RunnerPath = Join-Path $Tmp 'runner.ps1'
@'
param([string]$Room)
$ErrorActionPreference = 'Stop'
$tokens = $null
$errs = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile((Join-Path $Room 'scripts\setup_dev.ps1'), [ref]$tokens, [ref]$errs)
if ($errs -and $errs.Count -gt 0) { Write-Host '[ERR] setup_dev.ps1 has parse errors'; exit 2 }
$fn = $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Initialize-SubRepos' }, $true) | Select-Object -First 1
if (-not $fn) { Write-Host '[ERR] Initialize-SubRepos not found in setup_dev.ps1'; exit 2 }
. ([scriptblock]::Create($fn.Extent.Text))
function Write-Info { param([string]$Message) Write-Host "[INFO]  $Message" }
function Write-Ok   { param([string]$Message) Write-Host "[OK]    $Message" }
function Write-Warn2 { param([string]$Message) Write-Host "[WARN]  $Message" }
function Write-Err  { param([string]$Message) Write-Host "[ERR]   $Message" }
$ProjectRoot = $Room
$SubRepos = @('Omni_Pre_Processor', 'Omni_Localizer', 'Omni_Re_Formatter')
Initialize-SubRepos
exit 0
'@ | Set-Content -LiteralPath $RunnerPath

function New-FixtureRepo {
    param([string]$Name)
    $src = Join-Path $Tmp (Join-Path 'src' $Name)
    New-Item -ItemType Directory -Path $src -Force | Out-Null
    git -C $src init -q 2>$null
    git -C $src config user.email "test@test.com"
    git -C $src config user.name "Test"
    Set-Content -LiteralPath (Join-Path $src 'README.md') -Value "# $Name"
    git -C $src add README.md 2>$null
    git -C $src commit -q -m "init" 2>$null
    return $src
}

function New-Room {
    # Unique room per scenario: D and E need a fresh room, and reusing one
    # path would silently inherit earlier scenarios' clones.
    param([string]$Name)
    $room = Join-Path $Tmp ("room_" + $Name)
    New-Item -ItemType Directory -Path (Join-Path $room 'scripts') -Force | Out-Null
    Copy-Item -LiteralPath $SetupPs1 (Join-Path $room 'scripts\setup_dev.ps1')
    return $room
}

function Invoke-Runner {
    param([string]$Room)
    # No 2>&1 merge: under PS5.1 + ErrorActionPreference=Stop it turns the
    # child's first stderr line into a terminating NativeCommandError.
    $out = & $Engine -NoProfile -ExecutionPolicy Bypass -File $RunnerPath $Room
    return @{ Exit = $LASTEXITCODE; Out = ($out | Out-String) }
}

function Set-OverrideUrls {
    param([string]$Opp, [string]$Ol, [string]$Orf)
    $env:OMNI_OPP_URL = $Opp
    $env:OMNI_OL_URL  = $Ol
    $env:OMNI_ORF_URL = $Orf
}

function Clear-OverrideUrls {
    Remove-Item Env:OMNI_OPP_URL -ErrorAction SilentlyContinue
    Remove-Item Env:OMNI_OL_URL  -ErrorAction SilentlyContinue
    Remove-Item Env:OMNI_ORF_URL -ErrorAction SilentlyContinue
}

function Assert-Cloned {
    param([string]$Room, [string]$Mod)
    (Test-Path -LiteralPath (Join-Path (Join-Path $Room $Mod) '.git'))
}

$SrcOpp = New-FixtureRepo -Name 'Omni_Pre_Processor'
$SrcOl  = New-FixtureRepo -Name 'Omni_Localizer'
$SrcOrf = New-FixtureRepo -Name 'Omni_Re_Formatter'

try {
    Write-Host ""
    Write-Host "=== #462: setup_dev.ps1 auto-clone (Initialize-SubRepos) ==="

    # ── A. fresh room: clones all 3 from local fixtures ─────────────────────
    Write-Host ""
    Write-Host "--- A: fresh room clones all 3 ---"
    $roomA = New-Room -Name 'A'
    Set-OverrideUrls $SrcOpp $SrcOl $SrcOrf
    $rA = Invoke-Runner -Room $roomA
    if ($rA.Exit -eq 0) { Test-Pass "fresh room exit 0" } else { Test-Fail "fresh room exit $($rA.Exit)"; Write-Host $rA.Out }
    $allCloned = $true
    foreach ($mod in @('Omni_Pre_Processor', 'Omni_Localizer', 'Omni_Re_Formatter')) {
        if (Assert-Cloned -Room $roomA -Mod $mod) { Test-Pass "$mod cloned with .git/" }
        else { Test-Fail "$mod missing .git/ after clone"; $allCloned = $false }
    }

    # ── B. idempotent re-run: no re-clone ────────────────────────────────────
    Write-Host ""
    Write-Host "--- B: idempotent re-run ---"
    $rB = Invoke-Runner -Room $roomA
    if ($rB.Exit -eq 0) { Test-Pass "idempotent exit 0" } else { Test-Fail "idempotent exit $($rB.Exit)" }
    $alreadyCount = ([regex]::Matches($rB.Out, 'already cloned')).Count
    if ($alreadyCount -eq 3) { Test-Pass "3x 'already cloned', no re-clone" }
    else { Test-Fail "expected 3x 'already cloned', got $alreadyCount" }
    if ($rB.Out -notmatch 'Cloning ') { Test-Pass "no 'Cloning' line on re-run" }
    else { Test-Fail "re-run attempted a clone" }

    # ── C. delete one -> re-clone just that one ──────────────────────────────
    Write-Host ""
    Write-Host "--- C: delete one sub-repo, re-run ---"
    Remove-Item -LiteralPath (Join-Path $roomA 'Omni_Localizer') -Recurse -Force
    $rC = Invoke-Runner -Room $roomA
    if ($rC.Exit -eq 0) { Test-Pass "re-run after delete exit 0" } else { Test-Fail "re-run after delete exit $($rC.Exit)" }
    if (Assert-Cloned -Room $roomA -Mod 'Omni_Localizer') { Test-Pass "Omni_Localizer re-cloned" }
    else { Test-Fail "Omni_Localizer not re-cloned" }
    $cloneCount = ([regex]::Matches($rC.Out, 'Cloning ')).Count
    if ($cloneCount -eq 1) { Test-Pass "exactly 1 re-clone (others untouched)" }
    else { Test-Fail "expected 1 re-clone, saw $cloneCount" }

    # ── D. bad URL override -> actionable error, non-zero exit ──────────────
    # (goes through the 3-attempt retry loop first, so ~10s of 5s-backoff sleeps)
    Write-Host ""
    Write-Host "--- D: clone failure is actionable ---"
    $roomD = New-Room -Name 'D'
    Set-OverrideUrls (Join-Path $Tmp 'no_such_src') $SrcOl $SrcOrf
    $rD = Invoke-Runner -Room $roomD
    if ($rD.Exit -ne 0) { Test-Pass "bad URL exits non-zero ($($rD.Exit))" }
    else { Test-Fail "bad URL exited 0 - failure was silent" }
    if ($rD.Out -match 'Failed to clone Omni_Pre_Processor') { Test-Pass "error names the repo and manual command" }
    else { Test-Fail "error lacks actionable 'Failed to clone' message" }

    # ── E. dir exists without .git -> actionable error, non-zero exit ───────
    Write-Host ""
    Write-Host "--- E: non-clone dir is actionable ---"
    $roomE = New-Room -Name 'E'
    $junk = Join-Path $roomE 'Omni_Pre_Processor'
    New-Item -ItemType Directory -Path $junk | Out-Null
    Set-Content -LiteralPath (Join-Path $junk 'stray.txt') -Value 'not a repo'
    Set-OverrideUrls $SrcOpp $SrcOl $SrcOrf
    $rE = Invoke-Runner -Room $roomE
    if ($rE.Exit -ne 0) { Test-Pass "dir-without-.git exits non-zero ($($rE.Exit))" }
    else { Test-Fail "dir-without-.git exited 0" }
    # Match the ASCII tail of the message (manual-command line), not the
    # Chinese sentence - child-process stdout decoding is codepage-dependent.
    if ($rE.Out -match 'git clone --depth 1') { Test-Pass "error explains the dir is not a git clone" }
    else { Test-Fail "error lacks not-a-clone explanation" }
}
finally {
    Clear-OverrideUrls
    Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
}

# ── Summary ──────────────────────────────────────────────────────────────────
Write-Host ""
Write-Host "=== Results: $($script:PASS) passed, $($script:FAIL) failed ==="
if ($script:FAIL -gt 0) { exit 1 }
exit 0
