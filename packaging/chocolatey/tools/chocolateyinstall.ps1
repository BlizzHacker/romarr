$ErrorActionPreference = 'Stop'
if (-not [Environment]::Is64BitOperatingSystem -or ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64') -or
    ($env:PROCESSOR_ARCHITEW6432 -eq 'ARM64')) {
    throw 'This ROMarr package requires x64 Windows.'
}

$toolsDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$packageArgs = @{
    PackageName = $env:ChocolateyPackageName
    Url64bit = 'https://github.com/BlizzHacker/romarr/releases/download/v1.30.5/ROMarr-1.30.5-win-x64.zip'
    Checksum64 = '4afff6c5bd78487c0deef7900ffb1ff56df9486981f37afca52c18bd2ba61c53'
    ChecksumType64 = 'sha256'
    UnzipLocation = $toolsDir
}
Install-ChocolateyZipPackage @packageArgs

$app = Join-Path $toolsDir 'ROMarr-1.30.5-win-x64\ROMarr.exe'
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
