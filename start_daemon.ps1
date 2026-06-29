$ErrorActionPreference = "Stop"
$ConfigPath = Join-Path $PSScriptRoot "config.json"
if (-not (Test-Path $ConfigPath)) {
  Copy-Item (Join-Path $PSScriptRoot "config.example.json") $ConfigPath
  Write-Host "已创建 config.json，请先填写微信推送 token 和真实持仓。"
}
python (Join-Path $PSScriptRoot "fund_assistant.py") daemon --config $ConfigPath
