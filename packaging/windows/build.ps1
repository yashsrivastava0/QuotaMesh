# Build dist\QuotaMesh and its installer. Run on Windows, from anywhere:
#   py -3.13 -m venv .venv; .venv\Scripts\python.exe -m pip install ".[windows]"
#   packaging\windows\build.ps1 -Python .venv\Scripts\python.exe
# It needs Inno Setup 6 (https://jrsoftware.org/isinfo.php).
param([string]$Python = "python")
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..\..")

function Invoke-Step([scriptblock]$Step) {
    & $Step
    if ($LASTEXITCODE) { throw "Failed: $Step" }
}

# Microsoft's WebView2 libraries show the page. This version was checked on 2026-12-24.
$webview = "1.0.4443.33"
$expected = "a570cb0767db31c525040c4f889aa32cedbd71ff92d5fc2e0e98b85f9530d44b"
$package = "build\webview2-$webview.zip"
New-Item -ItemType Directory -Force build | Out-Null
if (-not (Test-Path $package)) {
    $ProgressPreference = "SilentlyContinue"
    $address = "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2"
    Invoke-WebRequest "$address/$webview/microsoft.web.webview2.$webview.nupkg" -OutFile $package
}
if ((Get-FileHash $package -Algorithm SHA256).Hash -ne $expected) {
    throw "$package is not the expected file."
}
Expand-Archive $package "build\webview2" -Force
New-Item -ItemType Directory -Force build\window | Out-Null
Copy-Item build\webview2\lib\net462\Microsoft.Web.WebView2.Core.dll,
    build\webview2\lib\net462\Microsoft.Web.WebView2.WinForms.dll,
    build\webview2\runtimes\win-x64\native\WebView2Loader.dll build\window

Invoke-Step { & $Python -m PyInstaller --noconfirm --distpath dist --workpath build packaging\windows\QuotaMesh.spec }
$version = Invoke-Step { & $Python -c "import quotamesh; print(quotamesh.__version__)" }

$inno = @(
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $inno) { throw "Install Inno Setup 6 first: https://jrsoftware.org/isinfo.php" }
Invoke-Step { & $inno /Qp "/DVersion=$version" packaging\windows\QuotaMesh.iss }
Get-Item "dist\QuotaMesh-$version-setup.exe"
