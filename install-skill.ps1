param(
  [string]$CodexHome = $(if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $HOME '.codex' }),
  [switch]$Force
)
$ErrorActionPreference = 'Stop'
$packageRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$source = Join-Path $packageRoot 'journal-monitor'
$destination = Join-Path (Join-Path $CodexHome 'skills') 'journal-monitor'
if (-not (Test-Path -LiteralPath $source -PathType Container)) { throw '找不到安装包中的 journal-monitor skill 目录。' }
if ((Test-Path -LiteralPath $destination) -and -not $Force) {
  throw "目标 skill 已存在：$destination；如要更新请明确传 -Force。"
}
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $destination) | Out-Null
Copy-Item -LiteralPath $source -Destination $destination -Recurse -Force:$Force
Write-Output "已安装：$destination"
Write-Output '随后请运行：python <安装目录>\scripts\setup.py'
