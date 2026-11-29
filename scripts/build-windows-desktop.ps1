#Requires -Version 7.2
<#
.SYNOPSIS
Build the self-contained ROMarr Windows desktop ZIP and unsigned MSIX.
.DESCRIPTION
Developer/CI build only. End users extract the ZIP and open ROMarr.exe.
Python, ROM Hub, MinGit, .NET and a fixed WebView2 runtime ship in the package.
#>
[CmdletBinding()]
param(
    [string]$OutputDirectory,
    [string]$Version = '1.18.0',
    [string]$PythonPath = 'python',
    [string]$StoreIdentityName = 'MoveWeight.ROMarr.Desktop',
    [string]$StorePublisher = 'CN=MoveWeight',
    [string]$StorePublisherDisplayName = 'MoveWeight',
    [string]$StoreVersion,
    [switch]$SkipMsix
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'desktop-version.ps1')
$packageVersion = Get-ROMarrDesktopPackageVersion -Version $Version
if (-not $IsWindows) { throw 'Build the desktop package on Windows with .NET 10 SDK and Python 3.13.' }
$repo = Split-Path -Parent $PSScriptRoot
if (-not $OutputDirectory) { $OutputDirectory = Join-Path $repo 'artifacts\windows' }
$OutputDirectory = [IO.Path]::GetFullPath($OutputDirectory)
[IO.Directory]::CreateDirectory($OutputDirectory) | Out-Null
if (-not $StoreVersion) { $StoreVersion = $packageVersion.StoreVersion }
if ($StoreVersion -notmatch '^\d+\.\d+\.\d+\.\d+$') { throw 'StoreVersion must have four numeric components.' }
if ($StoreIdentityName -notmatch '^[A-Za-z0-9.-]+$') { throw 'StoreIdentityName must be the package identity from Partner Center.' }

$bundleName = "ROMarr-$Version-win-x64"
$bundle = Join-Path $OutputDirectory $bundleName
if (Test-Path -LiteralPath $bundle) { throw "Package folder already exists: $bundle. Choose a fresh output directory." }
$work = Join-Path $OutputDirectory ('.work-' + [guid]::NewGuid().ToString('N'))
$downloads = Join-Path $work 'downloads'
[IO.Directory]::CreateDirectory($downloads) | Out-Null
[IO.Directory]::CreateDirectory($bundle) | Out-Null
$backend = Join-Path $bundle 'backend'
$site = Join-Path $backend 'Lib\site-packages'
$backendApp = Join-Path $backend 'app'
foreach ($directory in @($backend, $site, $backendApp)) {
    [IO.Directory]::CreateDirectory($directory) | Out-Null
}

$pythonVersion = '3.13.17'
$pythonUrl = "https://www.python.org/ftp/python/$pythonVersion/python-$pythonVersion-embed-amd64.zip"
$pythonSha = '9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38'
$hubCommit = '2936ffa8861b7768d7888670587ba6e15c8c3929'
$hubUrl = "https://github.com/BlizzHacker/rom-hub/archive/$hubCommit.tar.gz"
$gitVersion = '2.56.0.3'
$gitUrl = 'https://github.com/git-for-windows/git/releases/download/v2.56.0.windows.3/MinGit-2.56.0.3-64-bit.zip'
$gitSha = '2e5619966e588fde5f8122c5557cad50c0fbafcaed736689f40ec1dfb1d78ea7'
$webVersion = '156.0.4314.42'
$webUrl = 'https://msedge.sf.dl.delivery.mp.microsoft.com/filestreamingservice/files/074c0930-36ad-4756-9d04-dfe0e503bd94/Microsoft.WebView2.FixedVersionRuntime.156.0.4314.42.x64.cab'
$webSha = 'cb4612ce79a62a0be094301a72f73cf91bb250f5e83dc51886f66a083fc0694f'
$webApiUrl = 'https://developer.microsoft.com/microsoft-edge/api/webview2'

function Get-VerifiedDownload([string]$Url, [string]$Destination, [string]$Sha256) {
    Write-Host "Downloading $Url"
    Invoke-WebRequest -Uri $Url -OutFile $Destination -MaximumRetryCount 3 -RetryIntervalSec 2
    $actual = (Get-FileHash -LiteralPath $Destination -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $Sha256) { throw "SHA256 did not match for $Url" }
}

& $PythonPath -c 'import sys; assert sys.version_info[:2] == (3,13), "Build with Python 3.13 to match the bundled interpreter"'
if ($LASTEXITCODE -ne 0) { throw 'Python 3.13 build environment is required.' }
# Ask which SDKs are installed rather than parsing `dotnet --version`, whose
# output intermittently failed the check on CI runners with the .NET 10 SDK
# present. On failure, print what dotnet said so the next one is diagnosable.
$env:DOTNET_NOLOGO = '1'
$env:DOTNET_SKIP_FIRST_TIME_EXPERIENCE = '1'
$dotnetSdks = @(& dotnet --list-sdks 2>&1 | ForEach-Object { "$_" })
$dotnetExit = $LASTEXITCODE
if ($dotnetExit -ne 0 -or -not ($dotnetSdks | Where-Object { $_ -match '^10\.' })) {
    Write-Host "dotnet --list-sdks exited $dotnetExit with:"
    $dotnetSdks | ForEach-Object { Write-Host "  $_" }
    Write-Host ("dotnet --version: " + ((& dotnet --version 2>&1 | ForEach-Object { "$_" }) -join ' | '))
    throw '.NET 10 SDK is required.'
}

# Read the official fixed-runtime API, then retain the verified pinned runtime.
# Older fixed builds may age out of the API while their official URL remains.
$webApi = Invoke-RestMethod -Uri $webApiUrl
$webEntry = @($webApi | Where-Object version -eq $webVersion)
if ($webEntry.Count) {
    $advertised = @($webEntry[0].builds | Where-Object architecture -eq 'x64')[0].url
    if ($advertised -ne $webUrl) { throw 'The official WebView2 API URL changed. Review and update the pinned runtime deliberately.' }
} else {
    Write-Host "Using archived pinned WebView2 $webVersion from its verified Microsoft download URL."
}
[IO.File]::WriteAllText((Join-Path $work 'webview2-api.json'), ($webApi | ConvertTo-Json -Depth 8))

$pythonArchive = Join-Path $downloads 'python.zip'
$gitArchive = Join-Path $downloads 'mingit.zip'
$webArchive = Join-Path $downloads 'webview2.cab'
Get-VerifiedDownload $pythonUrl $pythonArchive $pythonSha
Get-VerifiedDownload $gitUrl $gitArchive $gitSha
Get-VerifiedDownload $webUrl $webArchive $webSha
Expand-Archive -LiteralPath $pythonArchive -DestinationPath $backend
Expand-Archive -LiteralPath $gitArchive -DestinationPath (Join-Path $bundle 'git')

$webExpanded = Join-Path $work 'webview2'
[IO.Directory]::CreateDirectory($webExpanded) | Out-Null
& "$env:SystemRoot\System32\expand.exe" '-F:*' $webArchive $webExpanded
if ($LASTEXITCODE -ne 0) { throw 'Could not extract the fixed WebView2 runtime.' }
$webExe = @(Get-ChildItem -LiteralPath $webExpanded -Filter 'msedgewebview2.exe' -File -Recurse)
if ($webExe.Count -ne 1) { throw 'The fixed WebView2 archive did not contain exactly one runtime.' }
$signature = Get-AuthenticodeSignature -LiteralPath $webExe[0].FullName
if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notlike '*Microsoft Corporation*') {
    throw 'The fixed WebView2 executable does not have a valid Microsoft signature.'
}
Copy-Item -LiteralPath $webExe[0].Directory.FullName -Destination (Join-Path $bundle 'browser') -Recurse

# Build-only pip installs all Windows wheels into the embedded interpreter.
# The final package does not need pip, an external Python, or an external Git.
& $PythonPath -m pip install --disable-pip-version-check --no-cache-dir --target $site -r (Join-Path $repo 'requirements.txt') -r (Join-Path $repo 'requirements-discord.txt') "rom-hub @ $hubUrl"
if ($LASTEXITCODE -ne 0) { throw 'Could not bundle the Python dependencies and pinned ROM Hub.' }
Copy-Item -LiteralPath (Join-Path $repo 'romarr') -Destination (Join-Path $backendApp 'romarr') -Recurse
[IO.File]::WriteAllText((Join-Path $backendApp 'romarr\_version.py'), "__version__ = '$Version'`n")
# _pth is relative to python.exe and is also honored by ROM Hub child processes.
$pythonPaths = @('python313.zip', '.', 'Lib/site-packages', 'app', 'import site')
[IO.File]::WriteAllLines((Join-Path $backend 'python313._pth'), $pythonPaths)
$packagedPython = Join-Path $backend 'python.exe'
& $packagedPython -c 'import sys, requests, romarr.app, rom_hub; from rom_hub.cli import main; from rom_hub.ia_session import archive_transport; assert sys.version_info[:3] == (3,13,17); print("Bundled Python, ROMarr and ROM Hub imports passed")'
if ($LASTEXITCODE -ne 0) { throw 'The embedded Python package is incomplete.' }
& (Join-Path $bundle 'git\cmd\git.exe') --version
if ($LASTEXITCODE -ne 0) { throw 'Bundled MinGit did not run.' }

# Every Windows icon size is scaled from the official brand icon (docs/img/brand).
Add-Type -AssemblyName System.Drawing
$brandIconPath = Join-Path $repo 'docs\img\brand\romarr-icon-512.png'
if (-not (Test-Path -LiteralPath $brandIconPath -PathType Leaf)) { throw "Brand icon not found: $brandIconPath" }
$brandIcon = [Drawing.Image]::FromFile($brandIconPath)
function New-ROMarrBrandBitmap([int]$Size) {
    $bitmap = [Drawing.Bitmap]::new($Size,$Size,[Drawing.Imaging.PixelFormat]::Format32bppArgb)
    $graphics = [Drawing.Graphics]::FromImage($bitmap)
    try {
        $graphics.Clear([Drawing.Color]::Transparent)
        $graphics.InterpolationMode = [Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
        $graphics.SmoothingMode = [Drawing.Drawing2D.SmoothingMode]::HighQuality
        $graphics.PixelOffsetMode = [Drawing.Drawing2D.PixelOffsetMode]::HighQuality
        $graphics.DrawImage($brandIcon,[Drawing.Rectangle]::new(0,0,$Size,$Size))
    } finally { $graphics.Dispose() }
    return $bitmap
}
$iconPath = Join-Path $work 'ROMarr.ico'
$iconImages = [Collections.Generic.List[byte[]]]::new()
$iconSizes = @(16,24,32,48,64,128,256)
foreach ($size in $iconSizes) {
    $bitmap = New-ROMarrBrandBitmap $size
    $stream = [IO.MemoryStream]::new()
    try {
        $bitmap.Save($stream,[Drawing.Imaging.ImageFormat]::Png)
        $iconImages.Add($stream.ToArray())
    } finally { $stream.Dispose(); $bitmap.Dispose() }
}
$iconStream = [IO.File]::Create($iconPath)
$writer = [IO.BinaryWriter]::new($iconStream)
try {
    $writer.Write([uint16]0); $writer.Write([uint16]1); $writer.Write([uint16]$iconSizes.Count)
    [uint32]$offset = 6 + 16 * $iconSizes.Count
    for ($n=0; $n -lt $iconSizes.Count; $n++) {
        $dimension = if ($iconSizes[$n] -eq 256) { 0 } else { $iconSizes[$n] }
        $writer.Write([byte]$dimension); $writer.Write([byte]$dimension)
        $writer.Write([byte]0); $writer.Write([byte]0)
        $writer.Write([uint16]1); $writer.Write([uint16]32)
        $writer.Write([uint32]$iconImages[$n].Length); $writer.Write($offset)
        $offset += $iconImages[$n].Length
    }
    foreach ($image in $iconImages) { $writer.Write($image) }
} finally { $writer.Dispose(); $iconStream.Dispose() }

Push-Location $repo
try {
    # Resolve the SDK and publish from the same directory so global.json, when
    # present, selects the same SDK for both commands.
    $dotnetVersion = (@(& dotnet --version 2>&1 | ForEach-Object { "$_" }) -join '').Trim()
    $dotnetVersionExit = $LASTEXITCODE
    if ($dotnetVersionExit -ne 0 -or $dotnetVersion -notmatch '^10\.') {
        throw "Could not identify the .NET 10 SDK selected for publish (exit $dotnetVersionExit; output '$dotnetVersion')."
    }
    & dotnet publish (Join-Path $repo 'desktop\windows\ROMarr.Desktop.csproj') --configuration Release --runtime win-x64 --self-contained true --output $bundle "-p:Version=$Version" "-p:InformationalVersion=$Version" '-p:DebugType=None' '-p:DebugSymbols=false' "-p:ApplicationIcon=$iconPath"
    if ($LASTEXITCODE -ne 0) { throw 'The native desktop application did not publish.' }
} finally {
    Pop-Location
}
if (-not (Test-Path -LiteralPath (Join-Path $bundle 'ROMarr.exe'))) { throw 'ROMarr.exe is missing.' }
Copy-Item -LiteralPath (Join-Path $repo 'LICENSE') -Destination (Join-Path $bundle 'LICENSE.txt')
Copy-Item -LiteralPath (Join-Path $repo 'README.md') -Destination (Join-Path $bundle 'README.md')
$instructions = @'
ROMarr for Windows

Extract this entire folder to a location you choose, then open ROMarr.exe.
Keep backend, browser and git next to the EXE. No Python, Docker, PowerShell
or separate browser installation is needed to run the desktop app.

Choose your data folder and ROM library folder on first launch. Your settings
and logs stay in your data folder, outside the program folder. ROMarr listens
only on this PC. Stop or close the app to stop its own backend.

The ZIP works without a signing certificate. The separate unsigned MSIX is a
development/Partner Center submission package; it is not a certified Store
release and Windows requires signing before it can be installed directly.

Third-party licenses ship with the bundled Python, MinGit, WebView2 and Python
packages. ROMarr is MIT licensed. Support: https://github.com/BlizzHacker/romarr
'@
[IO.File]::WriteAllText((Join-Path $bundle 'START-HERE.txt'), $instructions)
$installedPackages = (& $PythonPath -m pip list --path $site --format=json) -join [Environment]::NewLine
if ($LASTEXITCODE -ne 0) { throw 'Could not record bundled Python packages.' }
$sourceRevision = (& git -C $repo rev-parse HEAD) -join ''
$buildInfo = [ordered]@{
    applicationVersion = $Version; sourceRevision = $sourceRevision; architecture = 'x64'
    minimumWindows = '10.0.19041.0'; dotnetSdk = $dotnetVersion
    python = @{ version = $pythonVersion; url = $pythonUrl; sha256 = $pythonSha }
    romHub = @{ commit = $hubCommit; source = $hubUrl }
    minGit = @{ version = $gitVersion; url = $gitUrl; sha256 = $gitSha }
    webView2 = @{ version = $webVersion; url = $webUrl; sha256 = $webSha; api = $webApiUrl }
    pythonPackages = ($installedPackages | ConvertFrom-Json)
}
[IO.File]::WriteAllText((Join-Path $bundle 'BUILD-INFO.json'), ($buildInfo | ConvertTo-Json -Depth 8))

if (-not $SkipMsix) {
    Add-Type -AssemblyName System.Drawing
    $assets = Join-Path $bundle 'Assets'
    [IO.Directory]::CreateDirectory($assets) | Out-Null
    foreach ($asset in @(@('Square44x44Logo.png',44),@('Square150x150Logo.png',150),@('StoreLogo.png',50))) {
        $bitmap = New-ROMarrBrandBitmap ([int]$asset[1])
        try { $bitmap.Save((Join-Path $assets $asset[0]),[Drawing.Imaging.ImageFormat]::Png) }
        finally { $bitmap.Dispose() }
    }
    $template = Get-Content -LiteralPath (Join-Path $repo 'desktop\windows\Package.appxmanifest') -Raw
    foreach ($entry in @{
        '@IDENTITY_NAME@' = $StoreIdentityName
        '@PUBLISHER@' = $StorePublisher
        '@PUBLISHER_DISPLAY_NAME@' = $StorePublisherDisplayName
        '@VERSION@' = $StoreVersion
    }.GetEnumerator()) {
        $template = $template.Replace($entry.Key,[Security.SecurityElement]::Escape([string]$entry.Value))
    }
    [IO.File]::WriteAllText((Join-Path $bundle 'AppxManifest.xml'),$template)
    $kits = Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'Windows Kits\10\bin'
    $makeAppx = @(Get-ChildItem -Path (Join-Path $kits '*\x64\makeappx.exe') -File |
        Sort-Object { [version]$_.Directory.Parent.Name } -Descending)[0].FullName
    if (-not $makeAppx) { throw 'Windows SDK MakeAppx.exe is required for MSIX. Install the SDK or use -SkipMsix for ZIP-only development.' }
    & $makeAppx pack /o /d $bundle /p (Join-Path $OutputDirectory "$bundleName-unsigned.msix")
    if ($LASTEXITCODE -ne 0) { throw 'MSIX packaging failed.' }
}
$zip = Join-Path $OutputDirectory "$bundleName.zip"
Compress-Archive -LiteralPath $bundle -DestinationPath $zip -CompressionLevel Optimal
$packages = @(Get-ChildItem -LiteralPath $OutputDirectory -File | Where-Object Extension -in '.zip','.msix')
$checksums = $packages | ForEach-Object {
    (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant() + '  ' + $_.Name
}
[IO.File]::WriteAllLines((Join-Path $OutputDirectory 'SHA256SUMS.txt'),$checksums)
Write-Host "Built native desktop package: $zip"
Write-Host 'The MSIX is unsigned and requires the real Partner Center identity and Store signing for public Store distribution.'
