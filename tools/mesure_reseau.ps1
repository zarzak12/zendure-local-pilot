<#
.SYNOPSIS
    Enregistre la regulation en conditions reelles, en lecture seule.

.DESCRIPTION
    Releve en parallele, sur une horloge commune :
      - la pince du Shelly (puissance reseau), toutes les 0,25 s ;
      - le rapport de la Zendure (consigne, puissance reelle, temps de
        reponse), toutes les 1,5 s ; une lecture sans reponse est notee -1.
    Rien n'est ecrit sur les appareils. Les lignes sont ecrites au fil de
    l'eau : un releve interrompu reste exploitable.

    Les fichiers vont dans tests\releves\, nommes d'apres l'heure de debut et
    la version du script ; un fichier _reglages.json garde les reglages en
    vigueur. Ajoute ensuite le releve au catalogue tests\releves\releves.json
    pour qu'il soit rejoue par les tests (tests\simulation\rejouer.js).

    Ne descends pas sous 1,5 s pour la batterie : la Zendure sature au-dela
    d'environ 2 requetes par seconde, et le script en fait deja une par seconde.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File tools\mesure_reseau.ps1 -Shelly IP_DU_SHELLY -Zendure IP_DE_LA_ZENDURE -Duree 600
#>
param(
  [Parameter(Mandatory = $true)][string]$Shelly,
  [Parameter(Mandatory = $true)][string]$Zendure,
  [int]   $Duree   = 600,
  [int]   $Canal   = -1,
  [string]$Dossier = "",
  [string]$Nom     = "",
  # Pas de lecture de la batterie (s). A espacer si un autre pilote (HEMS)
  # interroge deja la Zendure : elle sature au-dela d'environ 2 requetes/s.
  [double]$PasBatterie = 1.5
)

$ErrorActionPreference = "Stop"
if ($Dossier -eq "") { $Dossier = Join-Path (Split-Path -Parent $PSScriptRoot) "tests\releves" }
New-Item -ItemType Directory -Force $Dossier | Out-Null
$inv = [Globalization.CultureInfo]::InvariantCulture

# --- Reglages en vigueur (lecture seule) ---
$kvs = @{}
foreach ($i in (Invoke-RestMethod "http://$Shelly/rpc/KVS.GetMany?match=zendure*" -TimeoutSec 5).items) {
  if ($i.key -ne "zendure_sn" -and $i.key -ne "zendure_ip") { $kvs[$i.key] = $i.value }
}
$vcs = @{}
$off = 0
do {
  $r = Invoke-RestMethod "http://$Shelly/rpc/Shelly.GetComponents?include=[`"status`"]&dynamic_only=true&offset=$off" -TimeoutSec 5
  foreach ($c in $r.components) { $vcs[$c.key] = $c.status.value }
  $off += @($r.components).Count
} while ($off -lt $r.total -and @($r.components).Count -gt 0)
if ($Canal -lt 0) { $Canal = [int]$kvs["zendure_em"] }
$version = if ($kvs["zendure_version"]) { $kvs["zendure_version"] } else { "inconnue" }

$debut = Get-Date
$etiquette = if ($Nom -ne "") { $Nom } else { "script-$version" }
$nom = "{0:yyyy-MM-dd_HH}h{0:mm}_{1}" -f $debut, $etiquette
$t0 = [DateTime]::UtcNow.Ticks
$meta = [ordered]@{ debut = $debut.ToString("yyyy-MM-dd HH:mm:ss"); debut_epoch = [DateTimeOffset]::new($t0, [TimeSpan]::Zero).ToUnixTimeMilliseconds() / 1000;
                    script = $version; canal = $Canal; pas_batterie = $PasBatterie; kvs = $kvs; composants = $vcs }
[IO.File]::WriteAllText((Join-Path $Dossier "${nom}_reglages.json"),
                        ($meta | ConvertTo-Json -Depth 5), (New-Object Text.UTF8Encoding $false))
Write-Host "releve $nom : $Duree s, script $version, pince em1:$Canal, batterie toutes les $PasBatterie s"

$pince = Start-Job -ArgumentList $t0, $Duree, (Join-Path $Dossier "${nom}_pince.csv"), $Shelly, $Canal -ScriptBlock {
  param($t0, $duree, $fichier, $ip, $canal)
  $inv = [Globalization.CultureInfo]::InvariantCulture
  $w = New-Object IO.StreamWriter($fichier, $false, (New-Object Text.UTF8Encoding $false))
  $w.NewLine = "`n"; $w.AutoFlush = $true
  $w.WriteLine("t,reseau")
  $fin = [DateTime]::UtcNow.AddSeconds($duree)
  try {
    while ([DateTime]::UtcNow -lt $fin) {
      try {
        $v = (Invoke-RestMethod "http://$ip/rpc/EM1.GetStatus?id=$canal" -TimeoutSec 2).act_power
        $t = ([DateTime]::UtcNow.Ticks - $t0) / 1e7
        $w.WriteLine(("{0},{1}" -f $t.ToString("0.000", $inv), ([double]$v).ToString("0.0", $inv)))
      } catch {}
      Start-Sleep -Milliseconds 250
    }
  } finally { $w.Close() }
}

$batterie = Start-Job -ArgumentList $t0, $Duree, (Join-Path $Dossier "${nom}_batterie.csv"), $Zendure, $PasBatterie -ScriptBlock {
  param($t0, $duree, $fichier, $ip, $pas)
  $inv = [Globalization.CultureInfo]::InvariantCulture
  $w = New-Object IO.StreamWriter($fichier, $false, (New-Object Text.UTF8Encoding $false))
  $w.NewLine = "`n"; $w.AutoFlush = $true
  $w.WriteLine("t,consigne,reelle,reponse_ms")
  $fin = [DateTime]::UtcNow.AddSeconds($duree)
  try {
    while ([DateTime]::UtcNow -lt $fin) {
      $debut = [DateTime]::UtcNow
      $t = (($debut.Ticks - $t0) / 1e7).ToString("0.000", $inv)
      try {
        $p = (Invoke-RestMethod "http://$ip/properties/report" -TimeoutSec 3).properties
        $ms = [int]([DateTime]::UtcNow - $debut).TotalMilliseconds
        $w.WriteLine(("{0},{1},{2},{3}" -f $t, ($p.outputLimit - $p.inputLimit),
                      ($p.outputHomePower - $p.gridInputPower), $ms))
      } catch { $w.WriteLine("$t,,,-1") }
      $reste = $pas * 1000 - ([DateTime]::UtcNow - $debut).TotalMilliseconds
      if ($reste -gt 0) { Start-Sleep -Milliseconds $reste }
    }
  } finally { $w.Close() }
}

Wait-Job $pince, $batterie | Out-Null
Receive-Job $pince, $batterie
Remove-Job $pince, $batterie
Write-Host "termine : $(Join-Path $Dossier $nom)_*.csv"
Write-Host "analyse : python tools\analyser_releve.py $nom"
