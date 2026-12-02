# Registers Windows Task Scheduler jobs for SMARTSTREET+ analytics using clean .cmd entry points.
# Credentials: set BLYNK_TOKEN in User environment variables (or keep secrets.h locally).
# Never put tokens inside this script or Task Scheduler arguments.

$AnalyticDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$LogDir = Join-Path $AnalyticDir "logs"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

$CollectBat = Join-Path $AnalyticDir "run_collect.cmd"
$PredictBat = Join-Path $AnalyticDir "run_predict.cmd"
$TrainBat   = Join-Path $AnalyticDir "run_train.cmd"

schtasks /Create /TN "SmartStreet_Collect_10m" /SC MINUTE /MO 10 /TR "`"$CollectBat`"" /F
schtasks /Create /TN "SmartStreet_Predict_1h"  /SC HOURLY       /TR "`"$PredictBat`"" /F
schtasks /Create /TN "SmartStreet_Train_Daily" /SC DAILY /ST 02:00 /TR "`"$TrainBat`"" /F

Write-Host "Scheduled SmartStreet_Collect_10m, SmartStreet_Predict_1h, and SmartStreet_Train_Daily."
Write-Host "Logs: $LogDir"
