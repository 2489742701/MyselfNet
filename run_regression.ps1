# 一键回归: 全量 pytest (默认), 需要时加 -ExeSmoke 顺带跑装机诊断。
# 用法: .\run_regression.ps1            # 只跑测试
#       .\run_regression.ps1 -ExeSmoke # 测试 + 装机冒烟 (需已安装的副本)
param([switch]$ExeSmoke)

$ErrorActionPreference = "Continue"
Set-Location $PSScriptRoot

python -m pytest tests/ -q --timeout=180
$code = $LASTEXITCODE

if ($ExeSmoke) {
    $inst = "$env:LOCALAPPDATA\Programs\windoworld\windoworld.exe"
    if (Test-Path $inst) {
        Write-Host "`n--- ExeSmoke: 重装并观察 ---"
        & .\diag_install.ps1
        Get-Content .\diag_install_out.txt -Tail 25 -ErrorAction SilentlyContinue
    } else {
        Write-Host "`n[跳过 ExeSmoke] 未发现已安装的 windoworld: $inst"
    }
}

exit $code
