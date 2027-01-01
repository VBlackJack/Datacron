# Copyright 2026 Julien Bombled
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

<#
.SYNOPSIS
    Build the standalone Datacron program (Windows) with PyInstaller.
.DESCRIPTION
    Produces a `datacron` folder holding `datacron.exe` and, beside it, the
    `_internal-<version>` folder with the Python runtime and the packaged data
    files (reliability evidence and contradiction data). A one-file program
    would unpack itself into the temporary folder at each start and leave that
    copy behind when it is killed. Run from an environment where the `[build]` optional
    dependency (PyInstaller) is installed, e.g. `pip install -e ".[build]"`.
.PARAMETER Python
    Path to the Python interpreter to build with. Defaults to the repository
    virtual environment.
.PARAMETER OutputDir
    Directory that receives the `datacron` folder. Defaults to `dist`.
.PARAMETER Clean
    Remove the previous build work folder and built program before building.
    Other files in the output directory stay.
.EXAMPLE
    ./scripts/build_installer.ps1 -Clean
#>

[CmdletBinding(SupportsShouldProcess = $true)]
param(
    # Python interpreter used to run PyInstaller.
    [Parameter(Mandatory = $false)]
    [string]$Python = "",

    # Output directory for the built program.
    [Parameter(Mandatory = $false)]
    [string]$OutputDir = "dist",

    # Whether to remove prior build artifacts first.
    [Parameter(Mandatory = $false)]
    [switch]$Clean
)

$ErrorActionPreference = "Stop"

# Resolve paths relative to the repository root (this script lives in scripts/).
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
$Entry = Join-Path $RepoRoot "packaging\datacron_launcher.py"
$IconPath = Join-Path $RepoRoot "packaging\windows\datacron.ico"
$WorkPath = Join-Path $RepoRoot "build\pyinstaller"
$DistPath = if ([System.IO.Path]::IsPathRooted($OutputDir)) {
    $OutputDir
} else {
    Join-Path $RepoRoot $OutputDir
}
$ExeName = "datacron"

try {
    if ([string]::IsNullOrWhiteSpace($Python)) {
        $Python = Join-Path $RepoRoot ".venv\Scripts\python.exe"
    }
    if (-not (Test-Path $Python)) {
        Write-Warning "Interpreter '$Python' not found; falling back to 'python' on PATH."
        $Python = "python"
    }

    if (-not (Test-Path $Entry)) {
        throw "Entry script not found: $Entry"
    }

    Write-Verbose "Verifying PyInstaller is available."
    $previousErrorAction = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Python -c "import PyInstaller" 2>$null
        $probeExitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousErrorAction
    }
    if ($probeExitCode -ne 0) {
        throw "PyInstaller is not installed. Run: $Python -m pip install -e `".[build]`""
    }

    $previousErrorAction = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $version = "$(& $Python -c "import datacron; print(datacron.__version__)" 2>$null)".Trim()
    }
    finally {
        $ErrorActionPreference = $previousErrorAction
    }
    if ($version -notmatch '^\d{4}\.\d{4}\.\d{2}$') {
        throw "Could not read the Datacron version with $Python (got '$version')."
    }

    # PyInstaller deletes its whole output folder, and the output directory is
    # whatever the caller named: refuse a folder this script did not build.
    $bundlePath = Join-Path $DistPath $ExeName
    $exePath = Join-Path $bundlePath "$ExeName.exe"
    if ((Test-Path -LiteralPath $bundlePath) -and -not (Test-Path -LiteralPath $exePath -PathType Leaf)) {
        throw "$bundlePath exists without $ExeName.exe inside: move or remove it, then build again."
    }

    if ($Clean) {
        # Only what this script builds: the output folder is whatever the caller named.
        # The single file is what earlier versions of this script built.
        foreach ($path in @($WorkPath, $bundlePath, (Join-Path $DistPath "$ExeName.exe"))) {
            if ((Test-Path -LiteralPath $path) -and $PSCmdlet.ShouldProcess($path, "Remove")) {
                Write-Verbose "Removing $path"
                Remove-Item -LiteralPath $path -Recurse -Force
            }
        }
    }

    $arguments = @(
        "-m", "PyInstaller",
        "--noconfirm",
        "--onedir",
        "--contents-directory", "_internal-$version",
        "--name", $ExeName,
        # Absolute: PyInstaller resolves a relative icon against --specpath.
        "--icon", $IconPath,
        "--collect-data", "datacron",
        "--collect-submodules", "datacron",
        "--collect-submodules", "pydantic",
        "--hidden-import", "pydantic_settings",
        "--hidden-import", "truststore",
        "--distpath", $DistPath,
        "--workpath", $WorkPath,
        "--specpath", $WorkPath,
        $Entry
    )

    if ($PSCmdlet.ShouldProcess($Entry, "Build datacron.exe")) {
        Write-Verbose "Running PyInstaller."
        & $Python @arguments
        if ($LASTEXITCODE -ne 0) {
            throw "PyInstaller build failed with exit code $LASTEXITCODE."
        }

        if (Test-Path $exePath) {
            Write-Output "Built standalone program: $exePath"
        } else {
            throw "Build reported success but $exePath is missing."
        }
    }
}
catch {
    [Console]::Error.WriteLine("Build failed: $($_.Exception.Message)")
    exit 1
}
