# Yonetici olarak calistirilir (Start-Process powershell -Verb RunAs ...).
# Bilgisayar ACILINCA, oturum acmayi beklemeden bekciyi (bekci.py) baslatan ek gorev kurar.
# Mevcut "FVG Sinyal Bekci" gorevine dokunmaz; bekci tek kopya calistigi icin ikisi birlikte sorun cikarmaz.
$ErrorActionPreference = 'Stop'
$pyw = 'C:\Users\kadir\AppData\Local\Microsoft\WindowsApps\PythonSoftwareFoundation.Python.3.11_qbz5n2kfra8p0\pythonw.exe'
$ad  = 'FVG Sinyal Bekci (acilista)'
try {
  $a = New-ScheduledTaskAction -Execute $pyw -Argument 'bekci.py' -WorkingDirectory 'C:\Users\kadir\FVG_Sinyal'
  $t = New-ScheduledTaskTrigger -AtStartup
  $p = New-ScheduledTaskPrincipal -UserId "$env:COMPUTERNAME\kadir" -LogonType S4U -RunLevel Limited
  $s = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
  Register-ScheduledTask -TaskName $ad -Action $a -Trigger $t -Principal $p -Settings $s -Force `
        -Description 'Bilgisayar acilinca oturum acilmasini beklemeden bekciyi baslatir' | Out-Null
  Write-Host "TAMAM: '$ad' gorevi kuruldu. Bilgisayar yeniden basladiginda oturum acmasan da bot calisir." -ForegroundColor Green
} catch {
  Write-Host "HATA: $($_.Exception.Message)" -ForegroundColor Red
}
Read-Host 'Kapatmak icin Enter'
