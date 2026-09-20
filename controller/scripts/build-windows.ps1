$ErrorActionPreference = 'Stop'
$env:DOTNET_CLI_TELEMETRY_OPTOUT = '1'
$env:AVALONIA_TELEMETRY_OPTOUT = '1'
$Controller = Split-Path $PSScriptRoot -Parent
$Root = Split-Path $Controller -Parent
$Output = Join-Path $Root 'releases/windows-x64'
& dotnet run --project (Join-Path $Controller 'Printer.Tests')
if ($LASTEXITCODE -ne 0) { throw 'Protocol tests failed.' }
& dotnet publish (Join-Path $Controller 'Printer.Desktop/Printer.Desktop.csproj') -c Release -r win-x64 --self-contained true -p:PublishSingleFile=true -p:IncludeNativeLibrariesForSelfExtract=true -p:EnableCompressionInSingleFile=true -o $Output
if ($LASTEXITCODE -ne 0) { throw 'Publish failed.' }
Copy-Item (Join-Path $Controller 'README.zh-TW.md') $Output
Copy-Item (Join-Path $Controller 'THIRD-PARTY-NOTICES.txt') $Output
Copy-Item (Join-Path $Controller 'samples') $Output -Recurse -Force
Compress-Archive -Path (Join-Path $Output '*') -DestinationPath (Join-Path $Root 'releases/QuencyPrinter-0.1.0-win-x64.zip') -Force
Write-Host "Built $Output"
