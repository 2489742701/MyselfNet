$ErrorActionPreference = "Continue"
$log = "C:\Users\li\Downloads\freevpn计划\diag_install_out.txt"
"=== start $(Get-Date -Format 'HH:mm:ss') ===" | Out-File $log -Encoding utf8

$inst = "$env:LOCALAPPDATA\Programs\windoworld"
$exe  = "C:\Users\li\Downloads\freevpn计划\dist\windoworld\windoworld.exe"

# clear previous logs so we can see fresh ones
Remove-Item "$inst\runtime\installer.log","$inst\runtime\app_error.log" -ErrorAction SilentlyContinue
$beforeExe = (Get-Item "$inst\windoworld.exe" -ErrorAction SilentlyContinue).LastWriteTime
"installed exe mtime before: $beforeExe" | Out-File $log -Append -Encoding utf8

$p = Start-Process -FilePath $exe -ArgumentList "--install" -PassThru -WorkingDirectory "C:\Users\li\Downloads\freevpn计划\dist\windoworld"
"pid=$($p.Id)" | Out-File $log -Append -Encoding utf8

for ($i = 0; $i -lt 20; $i++) {
    Start-Sleep -Seconds 3
    $proc = Get-Process -Id $p.Id -ErrorAction SilentlyContinue
    if (-not $proc) { "t=$((($i+1)*3))s PROCESS GONE" | Out-File $log -Append -Encoding utf8; break }
    $childs = Get-CimInstance Win32_Process | Where-Object { $_.ParentProcessId -eq $p.Id } |
              ForEach-Object { "$($_.Name)|$($_.CommandLine)" }
    $wait = ($proc.Threads | Group-Object { $_.WaitReason } | ForEach-Object { "$($_.Name)=$($_.Count)" }) -join ","
    $il = (Get-Item "$inst\runtime\installer.log" -ErrorAction SilentlyContinue)
    $ae = (Get-Item "$inst\runtime\app_error.log" -ErrorAction SilentlyContinue)
    $exem = (Get-Item "$inst\windoworld.exe" -ErrorAction SilentlyContinue).LastWriteTime
    "t=$((($i+1)*3))s cpu=$([math]::Round($proc.CPU,2)) thr=$($proc.Threads.Count) wait=[$wait] children=[$($childs -join ' ;; ')] exe_mtime=$exem installerlog=$($il.Length) apperr=$($ae.Length)" |
        Out-File $log -Append -Encoding utf8
}

"--- final ---" | Out-File $log -Append -Encoding utf8
if (-not $p.HasExited) { "STILL RUNNING -> killing" | Out-File $log -Append -Encoding utf8; Stop-Process -Id $p.Id -Force }
else { "exited code=$($p.ExitCode)" | Out-File $log -Append -Encoding utf8 }
"--- installer.log ---" | Out-File $log -Append -Encoding utf8
Get-Content "$inst\runtime\installer.log" -ErrorAction SilentlyContinue | Out-File $log -Append -Encoding utf8
"--- app_error.log ---" | Out-File $log -Append -Encoding utf8
Get-Content "$inst\runtime\app_error.log" -ErrorAction SilentlyContinue | Out-File $log -Append -Encoding utf8
"=== end $(Get-Date -Format 'HH:mm:ss') ===" | Out-File $log -Append -Encoding utf8
