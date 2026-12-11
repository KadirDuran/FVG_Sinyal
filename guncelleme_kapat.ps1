# Yonetici olarak calistirilir. Windows'un KENDILIGINDEN guncelleme kurmasini ve bilgisayari yeniden baslatmasini durdurur.
#   Kapat (varsayilan):  powershell -ExecutionPolicy Bypass -File guncelleme_kapat.ps1
#   Geri ac:             powershell -ExecutionPolicy Bypass -File guncelleme_kapat.ps1 -Geri
# Guncellemeleri elle kurmak icin: Ayarlar > Windows Update > "Guncelleştirmeleri denetle" (calisir, politika bunu engellemez).
param([switch]$Geri)
$ErrorActionPreference = 'Stop'
$wu = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate'; $au = "$wu\AU"
try {
  if ($Geri) {
    foreach ($n in 'NoAutoUpdate','AUOptions','NoAutoRebootWithLoggedOnUsers') { Remove-ItemProperty -Path $au -Name $n -ErrorAction SilentlyContinue }
    Remove-ItemProperty -Path $wu -Name 'ExcludeWUDriversInQualityUpdate' -ErrorAction SilentlyContinue
    Write-Host 'TAMAM: Otomatik guncelleme politikalari kaldirildi (Windows varsayilanina dondu).' -ForegroundColor Green
  } else {
    New-Item -Path $au -Force | Out-Null
    Set-ItemProperty -Path $au -Name 'NoAutoUpdate' -Value 1 -Type DWord                       # otomatik guncelleme yok
    Set-ItemProperty -Path $au -Name 'AUOptions' -Value 2 -Type DWord                          # (yedek) yalnizca haber ver
    Set-ItemProperty -Path $au -Name 'NoAutoRebootWithLoggedOnUsers' -Value 1 -Type DWord      # oturum aciksa asla otomatik yeniden baslatma
    Set-ItemProperty -Path $wu -Name 'ExcludeWUDriversInQualityUpdate' -Value 1 -Type DWord    # surucu guncellemeleri Windows Update'ten gelmesin
    Write-Host 'TAMAM: Windows artik kendiliginden guncelleme kurmayacak ve yeniden baslatmayacak.' -ForegroundColor Green
    Write-Host 'Not: Guvenlik yamalari da otomatik gelmez; ayda bir elle "Guncelleştirmeleri denetle" yap (acik islem yokken).' -ForegroundColor Yellow
  }
  gpupdate /force | Out-Null
} catch { Write-Host "HATA: $($_.Exception.Message)" -ForegroundColor Red }
Read-Host 'Kapatmak icin Enter'
