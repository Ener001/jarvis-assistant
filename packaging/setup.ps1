# Finishes an installation of Kav: a Python of its own if there's none, a virtual environment, and the packages.
# Run by KavSetup.exe after it copied the files; running it again repairs or updates. Windows PowerShell 5.1.
param(
    [Parameter(Mandatory)][string]$App,          # the folder Kav was copied to
    [string]$Version = "0.0.0",
    [string]$PythonSetup = "",                   # python.org's installer, used only when Python 3.11 / 3.12 is missing
    [switch]$SkipPackages                        # for testing
)
$ErrorActionPreference = "Stop"
$App = $App.TrimEnd("\")

function Find-Python {
    foreach ($v in "3.12", "3.11") {
        foreach ($root in "HKCU:\Software\Python\PythonCore", "HKLM:\Software\Python\PythonCore") {
            $key = "$root\$v\InstallPath"
            if (Test-Path $key) {
                $dir = (Get-Item $key).GetValue("")
                if ($dir -and (Test-Path (Join-Path $dir "python.exe"))) { return (Join-Path $dir "python.exe") }
            }
        }
    }
    return $null
}

function Invoke-Checked([string]$Exe, [string[]]$Arguments, [string]$What) {
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$What failed (code $LASTEXITCODE)." }
}

try {
    $python = Find-Python
    if (-not $python) {
        if (-not $PythonSetup -or -not (Test-Path $PythonSetup)) { throw "Python 3.12 is needed: https://www.python.org/downloads/" }
        $sig = Get-AuthenticodeSignature $PythonSetup
        if ($sig.Status -ne "Valid" -or $sig.SignerCertificate.Subject -notmatch "Python Software Foundation") {
            throw "The Python installer isn't signed by the Python Software Foundation."
        }
        Write-Host "Installing Python 3.12 for this user..."
        $p = Start-Process $PythonSetup -ArgumentList "/quiet", "InstallAllUsers=0", "PrependPath=0", "Include_test=0", "Shortcuts=0" -Wait -PassThru
        if ($p.ExitCode -notin 0, 3010) { throw "Python could not be installed (code $($p.ExitCode))." }
        $python = Find-Python
        if (-not $python) { throw "Python was installed but can't be found." }
    }
    Write-Host "Python: $python"

    $venv = Join-Path $App ".venv"
    $venvPython = Join-Path $venv "Scripts\python.exe"
    $works = $false
    if (Test-Path $venvPython) {
        try { & $venvPython -c "import sys" ; $works = $LASTEXITCODE -eq 0 } catch { $works = $false }
    }
    if (-not $works) {
        Write-Host "Preparing Kav's own environment..."
        Invoke-Checked $python @("-m", "venv", "--clear", $venv) "Creating the environment"
    }
    if (-not $SkipPackages) {
        Write-Host "Downloading what Kav needs (several hundred MB the first time, this can take a while)..."
        Invoke-Checked $venvPython @("-m", "pip", "install", "--disable-pip-version-check", "-r", (Join-Path $App "requirements.txt")) "Installing the packages"
    }
    $envFile = Join-Path $App ".env"
    if (-not (Test-Path $envFile)) { Copy-Item (Join-Path $App ".env.example") $envFile }
    $mark = @{ version = $Version } | ConvertTo-Json
    [IO.File]::WriteAllText((Join-Path $App "installed.json"), $mark)       # UTF-8 without a BOM
    Write-Host "Done."
    exit 0
} catch {
    Write-Host ""
    Write-Host "Kav's setup could not finish: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
