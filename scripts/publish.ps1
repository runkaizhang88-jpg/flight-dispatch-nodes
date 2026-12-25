# 一键发布脚本：保留迭代历史地提交并推送到 GitHub。
# 约定：每个版本一个清晰提交，main 分支即最新可用版本，同时保留可追溯历史。
#
# 用法:  .\scripts\publish.ps1 "v1.4.0: 本次升级描述"
param([Parameter(Mandatory = $true)][string]$Message)
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

# 中性提交身份：仓库内不透露个人/账号信息
git config user.name "FlightDispatch Nodes"
git config user.email "dispatch-nodes@users.noreply.github.com"

# 确保在 main 分支（已在 main 时不切换，避免 stderr 触发 Stop）
$cur = (git rev-parse --abbrev-ref HEAD)
if ($cur -ne "main") { git checkout main | Out-Null }

git add -A
# 无变更时不产生空提交
$changed = git status --porcelain
if ($changed) {
    git commit -m $Message | Out-Null
    Write-Host "已提交: $Message"
} else {
    Write-Host "无变更，跳过提交"
}
git push origin main | Out-Null

Write-Host "已发布: $Message"
git log --format="%h | %an | %s" -n 3