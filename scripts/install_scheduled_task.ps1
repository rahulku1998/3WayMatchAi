<#
.SYNOPSIS
    Registers the daily SAP DPR submission as a Windows scheduled task.

.DESCRIPTION
    Creates a task that runs `sap-dpr submit` once each morning in the current
    user's interactive session. SAP GUI scripting needs a real desktop session,
    so the task deliberately does NOT use "run whether user is logged on or not".

.PARAMETER Time
    Local time to run, HH:mm. Default 09:45 -- after the 09:30 mail, with slack.

.PARAMETER ConfigPath
    Full path to config.yaml.

.PARAMETER Submit
    Actually post to SAP. Without it the task runs in dry-run mode, which is the
    right way to start.

.PARAMETER WeekdaysOnly
    Run Monday to Friday instead of every day.

.EXAMPLE
    .\install_scheduled_task.ps1 -ConfigPath C:\dpr\config\config.yaml
    .\install_scheduled_task.ps1 -ConfigPath C:\dpr\config\config.yaml -Submit -WeekdaysOnly
#>

[CmdletBinding()]
param(
    [string]$Time = "09:45",
    [Parameter(Mandatory = $true)][string]$ConfigPath,
    [string]$TaskName = "SAP DPR Submission",
    [switch]$Submit,
    [switch]$WeekdaysOnly
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path $ConfigPath)) {
    throw "Config file not found: $ConfigPath"
}
$ConfigPath = (Resolve-Path $ConfigPath).Path

$python = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $python) { throw "python was not found on PATH." }

$workDir = Split-Path (Split-Path $ConfigPath -Parent) -Parent
$arguments = "-m sap_dpr_agent submit --config `"$ConfigPath`""
if ($Submit) {
    $arguments += " --submit"
} else {
    $arguments += " --dry-run"
    Write-Warning "Registering in DRY-RUN mode. Re-run with -Submit once you have verified a dry run."
}

$action = New-ScheduledTaskAction -Execute $python -Argument $arguments -WorkingDirectory $workDir

$trigger = if ($WeekdaysOnly) {
    New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday -At $Time
} else {
    New-ScheduledTaskTrigger -Daily -At $Time
}

# Interactive token: the task shares the desktop session that owns Outlook and
# SAP GUI. Without this, SAP GUI scripting cannot attach.
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 30) `
    -RestartCount 2 `
    -RestartInterval (New-TimeSpan -Minutes 5) `
    -MultipleInstances IgnoreNew

if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Write-Host "Removing the existing task '$TaskName'..."
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
}

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Principal $principal `
    -Settings $settings `
    -Description "Reads the daily production report from Outlook and submits it in SAP." | Out-Null

Write-Host ""
Write-Host "Registered '$TaskName'" -ForegroundColor Green
Write-Host "  runs at   : $Time$(if ($WeekdaysOnly) { ' (weekdays)' } else { ' (daily)' })"
Write-Host "  command   : $python $arguments"
Write-Host "  working in: $workDir"
Write-Host "  mode      : $(if ($Submit) { 'SUBMIT -- will post to SAP' } else { 'dry run -- will not post' })"
Write-Host ""
Write-Host "Test it now with:  Start-ScheduledTask -TaskName '$TaskName'"
Write-Host "Then check:        sap-dpr history --config `"$ConfigPath`""
Write-Host ""
Write-Host "Note: the desktop session must be alive at $Time. SAP GUI scripting" -ForegroundColor Yellow
Write-Host "cannot run in a logged-off session." -ForegroundColor Yellow
