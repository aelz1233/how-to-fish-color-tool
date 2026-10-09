param(
    [Parameter(Mandatory = $true)]
    [string]$GameManagedDir
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$project = Join-Path $projectRoot 'src\HtfColorAgent.csproj'
$agent = Join-Path $projectRoot 'src\bin\Release\netstandard2.1\HtfColorAgent9.dll'

if (-not (Test-Path -LiteralPath (Join-Path $GameManagedDir 'Assembly-CSharp.dll'))) {
    throw 'GameManagedDir must point to How to Fish_Data\Managed.'
}

dotnet build $project -c Release -p:GameManagedDir="$GameManagedDir"
if ($LASTEXITCODE -ne 0) { throw 'C# build failed.' }

python -m pip install -r (Join-Path $projectRoot 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'Python dependency installation failed.' }

Push-Location $projectRoot
try {
    python -m PyInstaller --noconfirm --clean --onefile --windowed --name HTF-Color-v5 --add-data "$agent;." src\color_app.py
    if ($LASTEXITCODE -ne 0) { throw 'EXE build failed.' }
}
finally {
    Pop-Location
}

Write-Host "Built: $(Join-Path $projectRoot 'dist\HTF-Color-v5.exe')"
