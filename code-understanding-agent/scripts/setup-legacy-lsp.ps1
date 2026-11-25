param(
    [string]$CodeCli = "code"
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$toolsRoot = Join-Path $repoRoot ".tools"
$javaRoot = Join-Path $toolsRoot "java"
$extensionsRoot = Join-Path $toolsRoot "vscode-extensions"

$java = Get-Command java -ErrorAction SilentlyContinue
if (-not $java -and $env:JAVA_HOME) {
    $javaPath = Join-Path $env:JAVA_HOME "bin\java.exe"
    if (Test-Path -LiteralPath $javaPath) { $java = Get-Command -Name $javaPath }
}
if ($java) {
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $detectedVersion = (& $java.Source -version 2>&1 | Out-String)
    $ErrorActionPreference = $previousPreference
    if ($detectedVersion -match 'version "(?<major>\d+)' -and [int]$Matches.major -lt 21) {
        $java = $null
    }
}
if (-not $java) {
    $bundledJava = Get-ChildItem -LiteralPath $javaRoot -Filter java.exe -File -Recurse -ErrorAction SilentlyContinue |
        Where-Object { $_.Directory.Name -eq "bin" } | Select-Object -First 1
    if (-not $bundledJava) {
        New-Item -ItemType Directory -Path $javaRoot -Force | Out-Null
        $archive = Join-Path $toolsRoot "temurin21-jre.zip"
        Invoke-WebRequest -Uri "https://api.adoptium.net/v3/binary/latest/21/ga/windows/x64/jre/hotspot/normal/eclipse" -OutFile $archive
        Expand-Archive -LiteralPath $archive -DestinationPath $javaRoot -Force
        Remove-Item -LiteralPath $archive
        $bundledJava = Get-ChildItem -LiteralPath $javaRoot -Filter java.exe -File -Recurse |
            Where-Object { $_.Directory.Name -eq "bin" } | Select-Object -First 1
    }
    if ($bundledJava) { $java = Get-Command -Name $bundledJava.FullName }
}
if (-not $java) {
    throw "Could not install the portable Java 21 runtime under $javaRoot."
}

$previousPreference = $ErrorActionPreference
$ErrorActionPreference = "Continue"
$versionText = (& $java.Source -version 2>&1 | Out-String)
$ErrorActionPreference = $previousPreference
if ($versionText -notmatch 'version "(?<major>\d+)') {
    throw "Could not read the Java version from $($java.Source)."
}
if ([int]$Matches.major -lt 21) {
    throw "Java 21 or newer is required; found Java $($Matches.major)."
}
$javaMajor = [int]$Matches.major
$env:JAVA_HOME = Split-Path (Split-Path $java.Source -Parent) -Parent
$env:PATH = (Join-Path $env:JAVA_HOME "bin") + ";" + $env:PATH

$code = Get-Command $CodeCli -ErrorAction SilentlyContinue
if (-not $code) {
    throw "VS Code CLI '$CodeCli' was not found. Install VS Code or pass its CLI path with -CodeCli."
}

New-Item -ItemType Directory -Path $extensionsRoot -Force | Out-Null
& $code.Source --extensions-dir $extensionsRoot --install-extension IBM.zopeneditor --force
if ($LASTEXITCODE -ne 0) {
    throw "VS Code could not install IBM Z Open Editor (IBM.zopeneditor)."
}

$extension = Get-ChildItem -LiteralPath $extensionsRoot -Directory -Filter "ibm.zopeneditor-*" -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
if (-not $extension) {
    throw "IBM Z Open Editor was installed, but its extension folder was not found under $extensionsRoot. Set VSCODE_EXTENSIONS to the folder containing it."
}
$env:VSCODE_EXTENSIONS = $extensionsRoot
Write-Host "Legacy LSP ready: Java $javaMajor, IBM Z Open Editor at $($extension.FullName)"
Write-Host "Set VSCODE_EXTENSIONS to your extension folder only if you use a non-default install location."
