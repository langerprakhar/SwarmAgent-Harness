# Windows: runs everything inside WSL, because worktree isolation and test sandboxing use Linux features.
$ErrorActionPreference = "Stop"
if (-not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) {
  Write-Error "WSL is not installed. Run 'wsl --install' in an administrator window, restart, then run this again."
}
$repo = (Resolve-Path "$PSScriptRoot\..").Path -replace "\\", "/"
$inside = (wsl.exe wslpath -a "$repo").Trim()
wsl.exe --cd "$inside" bash scripts/install.sh
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Host "Start the demonstration with: wsl --cd `"$inside`" bash scripts/demo.sh"
