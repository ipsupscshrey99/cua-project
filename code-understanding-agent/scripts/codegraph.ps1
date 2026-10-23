param(
    [ValidateSet('doctor', 'install-native', 'index', 'mcp')]
    [string]$Command = 'doctor',
    [string]$Repository = '..\sample-python-repository',
    [string]$Database = 'ladybugdb'
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
$RepositoryPath = (Resolve-Path (Join-Path $ProjectRoot $Repository)).Path
$NativeDirectory = Join-Path $ProjectRoot 'lib'
$NativeLibrary = Join-Path $NativeDirectory 'lbug_shared.dll'

if (-not (Test-Path $Python)) {
    throw "Project environment not found at $Python. Run .venv\Scripts\python.exe -m pip install -r requirements.txt first."
}

Push-Location $ProjectRoot
try {
    switch ($Command) {
        'doctor' {
            & $Python -m codegraphcontext --db $Database doctor
        }
        'install-native' {
            $ladybugVersion = (& $Python -c "import importlib.metadata; print(importlib.metadata.version('ladybug'))").Trim()
            $release = Invoke-RestMethod "https://api.github.com/repos/LadybugDB/ladybug/releases/tags/v$ladybugVersion"
            $assetName = 'liblbug-windows-x86_64.zip'
            $asset = $release.assets | Where-Object { $_.name -eq $assetName } | Select-Object -First 1
            if (-not $asset) {
                throw "Could not find $assetName in Ladybug release $($release.tag_name)."
            }

            New-Item -ItemType Directory -Force -Path $NativeDirectory | Out-Null
            $archive = Join-Path $env:TEMP $assetName
            Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $archive
            Expand-Archive -Path $archive -DestinationPath $NativeDirectory -Force
            Remove-Item $archive -Force

            if (-not (Test-Path $NativeLibrary)) {
                $discovered = Get-ChildItem -Path $NativeDirectory -Filter 'lbug_shared.dll' -Recurse | Select-Object -First 1
                if ($discovered) {
                    Copy-Item $discovered.FullName $NativeLibrary -Force
                }
            }
            if (-not (Test-Path $NativeLibrary)) {
                throw "Ladybug archive extracted, but $NativeLibrary was not found."
            }

            $pythonDllDirectory = (& $Python -c "import sys; print((__import__('pathlib').Path(sys.base_prefix) / 'DLLs'))").Trim()
            foreach ($openssl in @('libcrypto-3', 'libssl-3')) {
                $source = Join-Path $pythonDllDirectory "$openssl.dll"
                $targetNames = @("$openssl-x64.dll", "$openssl.dll")
                foreach ($targetName in $targetNames) {
                    $target = Join-Path $NativeDirectory $targetName
                    if (-not (Test-Path $target) -and (Test-Path $source)) {
                        Copy-Item $source $target
                    }
                }
                if (-not (Test-Path (Join-Path $NativeDirectory "$openssl-x64.dll"))) {
                    throw "Required OpenSSL runtime was not found: $source"
                }
            }
            Write-Host "Installed $assetName from $($release.tag_name) to $NativeLibrary"
        }
        'index' {
            & $Python -m codegraphcontext --db $Database index $RepositoryPath --force --summarize --no-progress
        }
        'mcp' {
            & $Python -m codegraphcontext --db $Database mcp start
        }
    }
    if ($LASTEXITCODE -ne 0) {
        throw "CodeGraphContext '$Command' failed with exit code $LASTEXITCODE."
    }
}
finally {
    Pop-Location
}
