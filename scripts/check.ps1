# CI 대용 전체 검사 (Windows). 커밋 전에 이게 통과해야 한다.
# 사용: powershell -ExecutionPolicy Bypass -File scripts/check.ps1
$ErrorActionPreference = 'Continue'
Set-Location (Join-Path $PSScriptRoot '..')

$failed = $false

function Step($name, [scriptblock]$cmd) {
    Write-Host ''
    Write-Host "=== $name ===" -ForegroundColor Cyan
    & $cmd
    if ($LASTEXITCODE -ne 0) { $script:failed = $true }
}

Step 'ruff (lint)'        { uv run ruff check . }
Step 'ruff (format 확인)' { uv run ruff format --check . }
Step 'mypy'               { uv run mypy src/ }
# pytest 런처(.exe)가 새 워크트리 venv 에서 애플리케이션 제어 정책에 막히는 사례가 있다.
Step 'pytest'             { uv run python -m pytest -m "not slow" -q }

Write-Host ''
if ($failed) {
    Write-Host 'FAILED - 위 항목을 고칠 것' -ForegroundColor Red
    exit 1
}
Write-Host 'ALL PASS' -ForegroundColor Green
exit 0
