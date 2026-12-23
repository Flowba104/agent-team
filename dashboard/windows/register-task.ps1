# Windows에 로그인하면 WSL을 깨우고 dashboard/boot.sh를 실행하는 작업을 등록한다.
# 관리자 PowerShell에서 실행한다. 등록하지 않고 내용만 보려면 -WhatIf를 붙인다.
#   powershell -ExecutionPolicy Bypass -File \\wsl.localhost\Ubuntu\home\<사용자>\...\dashboard\windows\register-task.ps1
# 지우기: Unregister-ScheduledTask -TaskName ControlCenterBoot
[CmdletBinding(SupportsShouldProcess)]
param([string]$TaskName = 'ControlCenterBoot')
$ErrorActionPreference = 'Stop'

# 이 파일의 위치(\\wsl.localhost\<배포판>\...)에서 배포판과 WSL 경로를 알아낸다.
if ($PSScriptRoot -notmatch '^\\\\wsl(?:\.localhost|\$)\\([^\\]+)(\\.+)\\windows$') {
    throw "이 파일을 \\wsl.localhost\<배포판>\... 경로로 실행하세요. 지금 위치: $PSScriptRoot"
}
$distro = $Matches[1]
$boot = $Matches[2].Replace('\', '/') + '/boot.sh'
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name

# conhost --headless: 검은 창을 띄우지 않는다. 창을 실수로 닫아 WSL이 꺼지는 일을 막는다.
$arguments = "--headless `"$env:SystemRoot\System32\wsl.exe`" -d $distro --exec bash `"$boot`" --keep"
$action = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\conhost.exe" -Argument $arguments
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
# 기본값은 3일 뒤 강제 종료이고 배터리에서는 실행하지 않는다. 둘 다 끈다.
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

Write-Output "실행: $($action.Execute) $arguments"
if ($PSCmdlet.ShouldProcess($TaskName, '작업 스케줄러에 등록')) {
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
    Write-Output "등록했습니다. 지금 시험하기: Start-ScheduledTask -TaskName $TaskName"
}
