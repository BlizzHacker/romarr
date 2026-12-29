$ErrorActionPreference = 'Stop'
if (-not [Environment]::Is64BitOperatingSystem -or ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64') -or
    ($env:PROCESSOR_ARCHITEW6432 -eq 'ARM64')) {
    throw 'This ROMarr package requires x64 Windows.'
}

$toolsDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$packageArgs = @{
    PackageName = $env:ChocolateyPackageName
    Url64bit = 'https://github.com/BlizzHacker/romarr/releases/download/v1.32.4/ROMarr-1.32.4-win-x64.zip'
    Checksum64 = '7f75a3ffde6b04254688f043b44289ba8dd60dda821119d391c7b427399b49ed'
    ChecksumType64 = 'sha256'
    UnzipLocation = $toolsDir
}
Install-ChocolateyZipPackage @packageArgs

$app = Join-Path $toolsDir 'ROMarr-1.32.4-win-x64\ROMarr.exe'
if (-not (Test-Path -LiteralPath $app -PathType Leaf)) {
    throw 'The verified ROMarr archive did not contain its desktop executable.'
}
# Do not expose the embedded Python, Git or WebView runtime as global commands.
Get-ChildItem -LiteralPath $toolsDir -Recurse -Filter '*.exe' -File | ForEach-Object {
    if ($_.FullName -eq $app) {
        New-Item -ItemType File -Path "$($_.FullName).gui" -Force | Out-Null
    } else {
        New-Item -ItemType File -Path "$($_.FullName).ignore" -Force | Out-Null
    }
}
