param(
    [string] $Python = ".venv\Scripts\python.exe",
    [string] $IconPath = "ios\AgentX\Assets.xcassets\AppIcon.appiconset\AppIcon.png"
)
$ErrorActionPreference = "Stop"
$originalCache = $env:PYINSTALLER_CONFIG_DIR
Push-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
try {
    $version = & $Python -c "from agentx import __version__; from agentx.windows import _version; _version(__version__); print(__version__)"
    if ($LASTEXITCODE -ne 0) { throw "Failed to read Windows service version" }
    $name = "AgentX-Windows-$version"
    $build = New-Item -ItemType Directory -Force -Path "build\windows"
    $env:PYINSTALLER_CONFIG_DIR = Join-Path $build.FullName "cache"
    $metadata = Join-Path $build.FullName "version.txt"
    $quad = ($version.Replace(".", ",") + ",0")
    $versionInfo = @"
VSVersionInfo(
 ffi=FixedFileInfo(filevers=($quad), prodvers=($quad), mask=0x3f, flags=0,
                   OS=0x40004, fileType=1, subtype=0, date=(0, 0)),
 kids=[
    StringFileInfo([StringTable('040904B0', [
        StringStruct('CompanyName', 'AgentX'),
        StringStruct('FileDescription', 'AgentX Windows Service'),
        StringStruct('FileVersion', '$version'),
        StringStruct('InternalName', 'AgentX'),
        StringStruct('OriginalFilename', '$name.exe'),
        StringStruct('ProductName', 'AgentX'),
        StringStruct('ProductVersion', '$version')
    ])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
 ])
"@
    [System.IO.File]::WriteAllText($metadata, $versionInfo)
    $options = @(
        "--noconfirm", "--clean", "--onefile", "--windowed", "--noupx",
        "--name", $name, "--version-file", $metadata, "--paths", $PWD.Path,
        "--specpath", $build.FullName, "--workpath", $build.FullName,
        "--distpath", (Join-Path $PWD.Path "dist"),
        "--collect-submodules", "zeroconf", "--exclude-module", "pytest"
    )
    if ($IconPath -and (Test-Path -LiteralPath $IconPath -PathType Leaf)) {
        $options += @("--icon", (Resolve-Path -LiteralPath $IconPath).Path)
    }
    # Windows PowerShell 5 turns redirected stderr logs into NativeCommandError.
    # Judge PyInstaller by its exit code even when CI redirects its log.
    $ErrorActionPreference = "Continue"
    & $Python -m PyInstaller @options "agentx\windows_entry.py"
    $ErrorActionPreference = "Stop"
    if ($LASTEXITCODE -ne 0) { throw "Windows build failed" }
    $file = Get-Item -LiteralPath "dist\$name.exe"
    if ($file.VersionInfo.FileVersion -ne $version) { throw "EXE version mismatch" }
    $test = Start-Process -FilePath $file.FullName -ArgumentList "--self-test" -Wait -PassThru -WindowStyle Hidden
    if ($test.ExitCode -ne 0) { throw "Packaged self-test failed ($($test.ExitCode))" }
    $hash = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
    [System.IO.File]::WriteAllText("$($file.FullName).sha256", "$hash  $($file.Name)`n")
    Write-Output "$($file.FullName) $hash"
} finally {
    $env:PYINSTALLER_CONFIG_DIR = $originalCache
    Pop-Location
}
