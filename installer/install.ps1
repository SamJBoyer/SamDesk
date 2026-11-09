<#
.SYNOPSIS
    Install SamDesk and the programs it needs on a Windows computer.

.DESCRIPTION
    Idempotent. Installs only what is missing, so running it again is safe.
    It runs in two stages.

    Stage 1 is Docker Desktop. When that program is already installed, the
    script moves on. When it is not, the script installs it through winget
    and stops. Finish Docker Desktop's own setup (it is large and often needs
    a restart, then a first launch to accept the terms), then run this script
    again.

    Stage 2 runs on that later pass:

      Git, Python 3.13, ngrok, 1Password CLI                  (winget)
      SamDesk checkout                                         (git clone)
      .venv with source/requirements-host.txt                  (host launcher deps)
      Desktop shortcut that runs tools/scripts/launch.py

    It does not enter secrets. After stage 2 it prints the steps only you
    can do: the 1Password service account token and the ngrok authtoken.
    If Docker Desktop is installed but not running, it says so too.

    Needs Windows PowerShell 5.1 or newer and winget (App Installer). It does
    not need an elevated shell; winget raises a prompt for the packages that
    want one, Docker Desktop in particular.

.PARAMETER InstallDir
    Where to clone SamDesk. Ignored when this script already sits inside a
    checkout (installer/install.ps1), which is then used in place.

.PARAMETER Repo
    Git URL to clone.

.PARAMETER Branch
    Branch to clone. Empty means the repository default.

.PARAMETER Check
    Change nothing. Report what is present and what is missing. Exit code 1
    when anything is missing.

.PARAMETER VerifyPackages
    Change nothing. Ask winget whether every package id below still resolves.
    Exit code 1 when one does not. This is the pipeline's guard against a
    package being renamed or pulled.

.PARAMETER SkipDocker
    Skip stage 1. Leave Docker Desktop out. For machines that cannot run it,
    and for CI, whose Windows runners cannot run Linux containers.

.PARAMETER SkipClone
    Require an existing checkout; never clone.

.PARAMETER SkipShortcut
    Do not create the desktop shortcut.

.PARAMETER Dev
    Also install source/requirements.txt and requirements-dev.txt into .venv,
    so the test suite runs from it.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File installer\install.ps1

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File installer\install.ps1 -Check
#>
[CmdletBinding()]
param(
    [string]$InstallDir = (Join-Path $env:USERPROFILE 'SamDesk'),
    [string]$Repo = 'https://github.com/SamJBoyer/SamDesk.git',
    [string]$Branch = '',
    [switch]$Check,
    [switch]$VerifyPackages,
    [switch]$SkipDocker,
    [switch]$SkipClone,
    [switch]$SkipShortcut,
    [switch]$Dev
)

$ErrorActionPreference = 'Stop'
$global:LASTEXITCODE = 0

# winget exits 3010 when the program is in but Windows must restart to finish.
$RebootRequired = 3010

# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

function Write-Step([string]$Text) {
    Write-Host ''
    Write-Host "==> $Text" -ForegroundColor Cyan
}

function New-Result([string]$Name, [string]$Status, [string]$Detail) {
    [pscustomobject]@{ Name = $Name; Status = $Status; Detail = $Detail }
}

function Write-Summary($Results) {
    Write-Host ''
    Write-Host 'Summary' -ForegroundColor Cyan
    foreach ($r in $Results) {
        $color = switch ($r.Status) {
            'ok'        { 'Green' }
            'installed' { 'Green' }
            'skipped'   { 'DarkGray' }
            default     { 'Red' }
        }
        Write-Host ('  {0,-22} {1,-10} {2}' -f $r.Name, $r.Status, $r.Detail) -ForegroundColor $color
    }
}

function Test-Failed($Results) {
    @($Results | Where-Object { $_.Status -eq 'missing' -or $_.Status -eq 'failed' }).Count -gt 0
}

# ---------------------------------------------------------------------------
# Finding programs
# ---------------------------------------------------------------------------

# Windows PowerShell 5.1 turns anything a native program writes to stderr into a
# terminating error under $ErrorActionPreference = 'Stop'. git, pip, and python
# tracebacks all write there, so every native call goes through one of these two.
function Invoke-Native([string]$Exe, [string[]]$Arguments = @()) {
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & $Exe @Arguments
        return $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $old
    }
}

# Same, but quiet: returns the exit code and trimmed stdout, discards stderr.
function Invoke-Probe([string]$Exe, [string[]]$Arguments = @()) {
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $out = & $Exe @Arguments 2>$null
        return [pscustomobject]@{ Code = $LASTEXITCODE; Output = (($out | Out-String).Trim()) }
    } catch {
        return [pscustomobject]@{ Code = -1; Output = '' }
    } finally {
        $ErrorActionPreference = $old
    }
}
# winget changes PATH in the registry, not in this process. Fold the registry
# entries in so a program installed a moment ago can be found without a new shell.
function Merge-Path {
    $seen = @{}
    $parts = New-Object System.Collections.Generic.List[string]
    $sources = @(
        $env:Path,
        [Environment]::GetEnvironmentVariable('Path', 'Machine'),
        [Environment]::GetEnvironmentVariable('Path', 'User')
    )
    foreach ($source in $sources) {
        if (-not $source) { continue }
        foreach ($piece in $source.Split(';')) {
            $item = $piece.Trim()
            if (-not $item) { continue }
            $key = $item.ToLowerInvariant()
            if ($seen.ContainsKey($key)) { continue }
            $seen[$key] = $true
            $parts.Add($item)
        }
    }
    $env:Path = $parts -join ';'
}

function Find-Exe([string]$Name, [string[]]$Extra = @()) {
    $cmd = Get-Command $Name -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd) { return $cmd.Source }
    foreach ($path in $Extra) {
        if ($path -and (Test-Path -LiteralPath $path -PathType Leaf)) { return $path }
    }
    # A WinGet install that is not on PATH yet. ingress.py looks here for ngrok too.
    if ($env:LOCALAPPDATA) {
        $link = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Links\$Name.exe"
        if (Test-Path -LiteralPath $link -PathType Leaf) { return $link }
    }
    return $null
}

function Get-PythonVersion([string]$Exe) {
    $r = Invoke-Probe $Exe @('-c', "import sys; print('%d.%d' % sys.version_info[:2])")
    if ($r.Code -eq 0 -and $r.Output) { return ($r.Output -split "`r?`n")[0].Trim() }
    return $null
}

# SamDesk's .venv is Python 3.13. A newer Python on PATH is not a substitute.
function Find-Python313 {
    $candidates = New-Object System.Collections.Generic.List[string]
    $launcher = Get-Command py -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($launcher) {
        $r = Invoke-Probe $launcher.Source @('-3.13', '-c', 'import sys; print(sys.executable)')
        if ($r.Code -eq 0 -and $r.Output) { $candidates.Add(($r.Output -split "`r?`n")[0].Trim()) }
    }
    $onPath = Get-Command python -CommandType Application -All -ErrorAction SilentlyContinue
    foreach ($cmd in @($onPath)) { $candidates.Add($cmd.Source) }
    if ($env:LOCALAPPDATA) { $candidates.Add((Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe')) }
    $candidates.Add((Join-Path $env:ProgramFiles 'Python313\python.exe'))
    foreach ($exe in $candidates) {
        # WindowsApps holds the Store stub, which opens the Store instead of running Python.
        if (-not $exe -or $exe -match '\\WindowsApps\\') { continue }
        if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) { continue }
        if ((Get-PythonVersion $exe) -eq '3.13') { return $exe }
    }
    return $null
}

function Test-DockerEngine([string]$Docker) {
    return ((Invoke-Probe $Docker @('info')).Code -eq 0)
}

# ---------------------------------------------------------------------------
# Dependencies
# ---------------------------------------------------------------------------

$Dependencies = @(
    [pscustomobject]@{
        Name = 'Git'; Id = 'Git.Git'; IsDocker = $false
        Find = { Find-Exe 'git' @((Join-Path $env:ProgramFiles 'Git\cmd\git.exe')) }
    },
    [pscustomobject]@{
        Name = 'Python 3.13'; Id = 'Python.Python.3.13'; IsDocker = $false
        Find = { Find-Python313 }
    },
    [pscustomobject]@{
        Name = 'ngrok'; Id = 'Ngrok.Ngrok'; IsDocker = $false
        Find = { Find-Exe 'ngrok' }
    },
    [pscustomobject]@{
        Name = '1Password CLI'; Id = 'AgileBits.1Password.CLI'; IsDocker = $false
        Find = { Find-Exe 'op' @((Join-Path $env:ProgramFiles '1Password CLI\op.exe')) }
    },
    [pscustomobject]@{
        Name = 'Docker Desktop'; Id = 'Docker.DockerDesktop'; IsDocker = $true
        Find = { Find-Exe 'docker' @((Join-Path $env:ProgramFiles 'Docker\Docker\resources\bin\docker.exe')) }
    }
)

function Assert-Winget {
    if (-not (Get-Command winget -CommandType Application -ErrorAction SilentlyContinue)) {
        throw 'winget was not found. Install "App Installer" from the Microsoft Store, then run this again.'
    }
}

function Install-WithWinget([string]$Id) {
    $code = Invoke-Native winget @('install', '--id', $Id, '--exact', '--source', 'winget', '--silent', '--accept-package-agreements', '--accept-source-agreements')
    Merge-Path
    return $code
}

# winget exit codes that still mean the package landed:
#   0 success, 3010 reboot required,
#   -1978335189 no newer package, -1978335135 already installed.
function Install-DockerDesktop($Dep) {
    Write-Step "Installing $($Dep.Name)"
    $code = Install-WithWinget $Dep.Id
    if ($code -is [System.Array]) { $code = @($code)[-1] }
    $found = & $Dep.Find
    if ($found) {
        $detail = [string]$found
        if ($code -eq $RebootRequired) { $detail += ' (restart Windows to finish)' }
        return New-Result $Dep.Name 'installed' $detail
    }
    $present = @($RebootRequired, 0, -1978335189, -1978335135)
    if ($present -contains $code) {
        return New-Result $Dep.Name 'installed' "winget exit code $code; restart Windows if it asked, then run this installer again"
    }
    return New-Result $Dep.Name 'failed' "winget exit code $code; open a new terminal and run this again"
}

function Resolve-Dependency($Dep, [bool]$AllowInstall) {
    $found = & $Dep.Find
    if (-not $found) {
        if (-not $AllowInstall) {
            return New-Result $Dep.Name 'missing' "winget install --id $($Dep.Id)"
        }
        Write-Step "Installing $($Dep.Name)"
        $code = Install-WithWinget $Dep.Id
        $found = & $Dep.Find
        if (-not $found) {
            return New-Result $Dep.Name 'failed' "winget exit code $code; open a new terminal and run this again"
        }
        $detail = $found
        if ($code -eq $RebootRequired) { $detail += ' (restart Windows to finish)' }
        return New-Result $Dep.Name 'installed' $detail
    }
    $detail = $found
    if ($Dep.IsDocker) {
        if (Test-DockerEngine $found) { $detail += ' (engine running)' } else { $detail += ' (engine not running; launch.py starts it)' }
    }
    return New-Result $Dep.Name 'ok' $detail
}

function Invoke-VerifyPackage {
    Assert-Winget
    $results = @()
    foreach ($dep in $Dependencies) {
        if ($SkipDocker -and $dep.IsDocker) {
            $results += New-Result $dep.Name 'skipped' $dep.Id
            continue
        }
        $shown = Invoke-Probe winget @('show', '--id', $dep.Id, '--exact', '--source', 'winget', '--accept-source-agreements')
        if ($shown.Code -eq 0) {
            $results += New-Result $dep.Name 'ok' $dep.Id
        } else {
            $results += New-Result $dep.Name 'failed' "winget cannot resolve $($dep.Id)"
        }
    }
    Write-Summary $results
    return (-not (Test-Failed $results))
}

# ---------------------------------------------------------------------------
# Checkout, venv, shortcut
# ---------------------------------------------------------------------------

function Find-Checkout {
    if ($PSScriptRoot) {
        $parent = Split-Path -Parent $PSScriptRoot
        if (Test-Path -LiteralPath (Join-Path $parent 'source\docker-compose.yml')) { return $parent }
    }
    return $null
}

function Resolve-Checkout([bool]$AllowClone) {
    $root = Find-Checkout
    if ($root) { return @{ Root = $root; Result = (New-Result 'SamDesk checkout' 'ok' $root) } }

    $target = [System.IO.Path]::GetFullPath($InstallDir)
    if (Test-Path -LiteralPath (Join-Path $target 'source\docker-compose.yml')) {
        return @{ Root = $target; Result = (New-Result 'SamDesk checkout' 'ok' $target) }
    }
    if (-not $AllowClone -or $SkipClone) {
        return @{ Root = $null; Result = (New-Result 'SamDesk checkout' 'missing' "git clone $Repo $target") }
    }
    if (Test-Path -LiteralPath $target) {
        if (@(Get-ChildItem -LiteralPath $target -Force).Count -gt 0) {
            return @{ Root = $null; Result = (New-Result 'SamDesk checkout' 'failed' "$target exists and is not a SamDesk checkout") }
        }
    }
    $git = Find-Exe 'git' @((Join-Path $env:ProgramFiles 'Git\cmd\git.exe'))
    if (-not $git) {
        return @{ Root = $null; Result = (New-Result 'SamDesk checkout' 'failed' 'git is not available') }
    }
    Write-Step "Cloning SamDesk into $target"
    $cloneArgs = @('clone')
    if ($Branch) { $cloneArgs += @('--branch', $Branch) }
    $cloneArgs += @($Repo, $target)
    $code = Invoke-Native $git $cloneArgs
    if ($code -ne 0) {
        return @{ Root = $null; Result = (New-Result 'SamDesk checkout' 'failed' "git clone exit code $code") }
    }
    return @{ Root = $target; Result = (New-Result 'SamDesk checkout' 'installed' $target) }
}

function Resolve-Venv([string]$Root, [string]$Python, [bool]$AllowInstall) {
    $venvPython = Join-Path $Root '.venv\Scripts\python.exe'
    $hostReq = Join-Path $Root 'source\requirements-host.txt'
    $present = (Test-Path -LiteralPath $venvPython) -and ((Get-PythonVersion $venvPython) -eq '3.13')
    $hasKeyring = $false
    if ($present) { $hasKeyring = ((Invoke-Probe $venvPython @('-c', 'import keyring')).Code -eq 0) }
    if ($present -and $hasKeyring -and -not $Dev) { return New-Result '.venv (host deps)' 'ok' $venvPython }
    if (-not $AllowInstall) {
        $why = if ($present) { 'keyring is not installed in .venv' } else { 'python -m venv .venv' }
        return New-Result '.venv (host deps)' 'missing' $why
    }
    if (-not $Python) { return New-Result '.venv (host deps)' 'failed' 'Python 3.13 is not available' }

    if (-not $present) {
        Write-Step 'Creating .venv'
        $code = Invoke-Native $Python @('-m', 'venv', (Join-Path $Root '.venv'))
        if ($code -ne 0) { return New-Result '.venv (host deps)' 'failed' "venv exit code $code" }
    }
    Write-Step 'Installing host requirements'
    $pipArgs = @('-m', 'pip', 'install', '--disable-pip-version-check', '-r', $hostReq)
    if ($Dev) {
        $pipArgs += @('-r', (Join-Path $Root 'source\requirements.txt'), '-r', (Join-Path $Root 'source\requirements-dev.txt'))
    }
    $code = Invoke-Native $venvPython $pipArgs
    if ($code -ne 0) { return New-Result '.venv (host deps)' 'failed' "pip exit code $code" }
    return New-Result '.venv (host deps)' 'installed' $venvPython
}

function New-DesktopShortcut([string]$Root) {
    $venvPython = Join-Path $Root '.venv\Scripts\python.exe'
    $script = Join-Path $Root 'tools\scripts\install_desktop_icon.py'
    if (-not (Test-Path -LiteralPath $venvPython) -or -not (Test-Path -LiteralPath $script)) {
        return New-Result 'Desktop shortcut' 'failed' 'needs .venv and tools\scripts\install_desktop_icon.py'
    }
    Write-Step 'Creating the desktop shortcut'
    # Run with the venv's Python: the shortcut records whichever interpreter made it,
    # and launch.py needs the keyring that only .venv has.
    $code = Invoke-Native $venvPython @($script)
    if ($code -ne 0) { return New-Result 'Desktop shortcut' 'failed' "exit code $code" }
    return New-Result 'Desktop shortcut' 'ok' 'SamDesk.lnk'
}

function Get-InstallerRerunCommand {
    $scriptPath = $PSCommandPath
    if (-not $scriptPath -and $PSScriptRoot) {
        $scriptPath = Join-Path $PSScriptRoot 'install.ps1'
    }
    $line = "powershell -ExecutionPolicy Bypass -File `"$scriptPath`""
    $defaultDir = Join-Path $env:USERPROFILE 'SamDesk'
    if ($InstallDir -and ($InstallDir -ne $defaultDir)) {
        $line += " -InstallDir `"$InstallDir`""
    }
    $defaultRepo = 'https://github.com/SamJBoyer/SamDesk.git'
    if ($Repo -and ($Repo -ne $defaultRepo)) {
        $line += " -Repo `"$Repo`""
    }
    if ($Branch) { $line += " -Branch `"$Branch`"" }
    if ($SkipClone) { $line += ' -SkipClone' }
    if ($SkipShortcut) { $line += ' -SkipShortcut' }
    if ($Dev) { $line += ' -Dev' }
    return $line
}

function Write-DockerSetupPause {
    Write-Host ''
    Write-Host 'Finish setting it up, then run this installer again.' -ForegroundColor Cyan
    Write-Host 'Docker Desktop is large and often needs more than one restart.'
    Write-Host 'The rest of this installer (Git, Python, SamDesk, the shortcut) waits until that is done.'
    Write-Host ''
    Write-Host '  1. Restart Windows if Docker Desktop asked you to.'
    Write-Host '  2. Open Docker Desktop and accept its terms. Restart again if it asks.'
    Write-Host '  3. Wait until Docker Desktop says it is running.'
    Write-Host '  4. Run this installer again:'
    Write-Host "       $(Get-InstallerRerunCommand)"
}

function Write-NextStep([string]$Root, [bool]$DockerSkipped, [bool]$DockerEngineUp) {
    Write-Host ''
    Write-Host 'Next steps (only you can do these)' -ForegroundColor Cyan
    $n = 1
    if (-not $DockerSkipped -and -not $DockerEngineUp) {
        Write-Host "  $n. Start Docker Desktop once and accept its terms. Restart Windows first if it asks."
        $n++
    }
    Write-Host "  $n. Give SamDesk your 1Password service account token:"
    Write-Host "       cd `"$Root`""
    Write-Host '       .venv\Scripts\python tools\scripts\secret_store.py set-token'
    $n++
    Write-Host "  $n. Give ngrok your authtoken, either as NGROK_AUTHTOKEN in the SamDesk 1Password vault"
    Write-Host '       or with:  ngrok config add-authtoken <token>'
    $n++
    Write-Host "  $n. Open SamDesk from the desktop shortcut, or:  .venv\Scripts\python tools\scripts\up.py"
}

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

function Invoke-Main {
    if ($VerifyPackages) {
        return $(if (Invoke-VerifyPackage) { 0 } else { 1 })
    }

    $install = -not $Check
    if ($install) { Assert-Winget }
    Merge-Path

    $results = @()
    $docker = $null
    $rest = New-Object System.Collections.Generic.List[object]
    foreach ($dep in $Dependencies) {
        if ($dep.IsDocker) { $docker = $dep } else { [void]$rest.Add($dep) }
    }

    # Stage 1. Docker Desktop is the heavy install: it often needs its own
    # restarts and a first launch. If this run is the one that puts it on the
    # machine, stop and let the person finish that before stage 2.
    $pauseForDocker = $false
    $dockerEngineUp = $false
    if ($SkipDocker) {
        $results += New-Result 'Docker Desktop' 'skipped' '-SkipDocker'
    } else {
        if ($install) { Write-Step 'Stage 1: Docker Desktop' }
        $found = & $docker.Find
        if ($found) {
            if ($install) { Write-Host 'Docker Desktop is already installed.' }
            $dockerEngineUp = Test-DockerEngine $found
            $detail = [string]$found
            if ($dockerEngineUp) { $detail += ' (engine running)' } else { $detail += ' (engine not running; launch.py starts it)' }
            $results += New-Result $docker.Name 'ok' $detail
        } elseif (-not $install) {
            $results += New-Result $docker.Name 'missing' "winget install --id $($docker.Id)"
        } else {
            $results += Install-DockerDesktop $docker
            $pauseForDocker = $true
        }
    }

    if ($pauseForDocker) {
        Write-Summary $results
        $dockerResult = $null
        foreach ($item in $results) {
            if ($item.Name -eq 'Docker Desktop') { $dockerResult = $item }
        }
        if ($dockerResult -and $dockerResult.Status -eq 'installed') {
            Write-DockerSetupPause
            return 0
        }
        Write-Host ''
        Write-Host 'Docker Desktop did not install. Fix the error above, then run this installer again.' -ForegroundColor Red
        return 1
    }

    if ($install) { Write-Step 'Stage 2: SamDesk' }

    foreach ($dep in $rest) {
        $results += Resolve-Dependency $dep $install
    }

    $checkout = Resolve-Checkout $install
    $results += $checkout.Result

    if ($checkout.Root) {
        $python = Find-Python313
        $results += Resolve-Venv $checkout.Root $python $install
        if ($install -and -not $SkipShortcut) {
            $results += New-DesktopShortcut $checkout.Root
        } elseif ($SkipShortcut) {
            $results += New-Result 'Desktop shortcut' 'skipped' '-SkipShortcut'
        }
    }

    Write-Summary $results
    $failed = Test-Failed $results
    if ($install -and $checkout.Root -and -not $failed) {
        Write-NextStep $checkout.Root ([bool]$SkipDocker) ([bool]$dockerEngineUp)
    }
    return $(if ($failed) { 1 } else { 0 })
}

$exitCode = 1
try {
    $exitCode = Invoke-Main
} catch {
    Write-Host ''
    Write-Host "error: $($_.Exception.Message)" -ForegroundColor Red
}
exit $exitCode
