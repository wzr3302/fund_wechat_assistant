param(
  [string]$ConfigPath = "$PSScriptRoot\config.json",
  [string]$PythonPath = ""
)

$ErrorActionPreference = "Stop"
$ScriptPath = Join-Path $PSScriptRoot "fund_assistant.py"

if (-not (Test-Path $ConfigPath)) {
  Copy-Item (Join-Path $PSScriptRoot "config.example.json") $ConfigPath
  Write-Host "已创建 config.json，请先填写持仓路径和微信推送 token：$ConfigPath"
}

if ([string]::IsNullOrWhiteSpace($PythonPath)) {
  $PythonPath = (Get-Command python -ErrorAction Stop).Source
}

$tasks = @(
  @{ Name = "FundWechatAssistant-Noon"; Slot = "noon"; Time = "11:35" },
  @{ Name = "FundWechatAssistant-Tail"; Slot = "tail"; Time = "14:20" },
  @{ Name = "FundWechatAssistant-Night"; Slot = "night"; Time = "22:00" }
)

foreach ($task in $tasks) {
  $args = "`"$ScriptPath`" run --config `"$ConfigPath`" --slot $($task.Slot)"
  $action = New-ScheduledTaskAction -Execute $PythonPath -Argument $args -WorkingDirectory $PSScriptRoot
  $trigger = New-ScheduledTaskTrigger -Daily -At $task.Time
  Register-ScheduledTask -TaskName $task.Name -Action $action -Trigger $trigger -Description "基金投研助手微信自动推送 $($task.Slot)" -Force | Out-Null
  Write-Host "已注册任务: $($task.Name) $($task.Time)"
}

Write-Host "完成。可以在 Windows 任务计划程序里查看 FundWechatAssistant-*。"
