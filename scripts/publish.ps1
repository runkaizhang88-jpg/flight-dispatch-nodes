# 一键发布脚本：将历史合并为单一提交并强制推送到 GitHub。
# 仓库约定：始终只保留最新版本（单一提交历史）。
#
# 用法:  .\scripts\publish.ps1 "v1.2.0: 本次升级描述"
param([Parameter(Mandatory = $true)][string]$Message)
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

# 中性提交身份：仓库内不透露个人/账号信息
git config user.name "FlightDispatch Nodes"
git config user.email "dispatch-nodes@users.noreply.github.com"

git add -A
$branch = "release-" + (Get-Date -Format "yyyyMMddHHmmss")
git checkout --orphan $branch | Out-Null
git commit -m $Message | Out-Null
git branch -D main 2>$null
git branch -m main
git push --force origin main | Out-Null

Write-Host "已发布: $Message"
git log --format="%h | %an | %s" -n 1