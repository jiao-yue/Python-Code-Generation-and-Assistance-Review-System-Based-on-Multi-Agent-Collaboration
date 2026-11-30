# 续跑主实验：110 题 × G1–G4 × 3 采样（DeepSeek）
# 用法：充值后在本机执行  powershell -ExecutionPolicy Bypass -File scripts/resume_main_experiment.ps1
# 说明：只重跑 partial 中缺失或 FAILED 的 (task, group, sample)，不会重复已完成项。

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
$py = ".venv\Scripts\python.exe"

# 1. 检查余额，避免又跑一半全部 402
$balance = & $py -c @"
import os, requests
from dotenv import load_dotenv
load_dotenv(r'$root\.env')
key = os.getenv('DEEPSEEK_API_KEY', '')
r = requests.get('https://api.deepseek.com/user/balance', headers={'Authorization': f'Bearer {key}'}, timeout=30)
data = r.json()
print(data['balance_infos'][0]['total_balance'])
"@
Write-Host "DeepSeek 余额：$balance CNY"
if ([double]$balance -le 0) {
    Write-Host "余额不足，请先充值后再运行。" -ForegroundColor Red
    exit 1
}

# 2. 环境变量：子进程继承
$env:LLM_PROVIDER = "deepseek"
$env:LLM_MODEL = "deepseek-chat"
$env:LLM_TEMPERATURE = "0.7"
$env:FORCE_MOCK = "0"
$env:PYTHONUNBUFFERED = "1"

$baseArgs = @(
    "-m", "evaluation.run_ablation",
    "--groups", "G1,G2,G3,G4",
    "--samples", "3",
    "--no-db",
    "--resume"
)
$shards = @(
    @{ name = "he_0"; source = "humaneval"; offset = 0; limit = 17 },
    @{ name = "he_1"; source = "humaneval"; offset = 17; limit = 17 },
    @{ name = "he_2"; source = "humaneval"; offset = 34; limit = 16 },
    @{ name = "mb_0"; source = "mbpp"; offset = 0; limit = 17 },
    @{ name = "mb_1"; source = "mbpp"; offset = 17; limit = 17 },
    @{ name = "mb_2"; source = "mbpp"; offset = 34; limit = 16 },
    @{ name = "self"; source = "self"; offset = 0; limit = 10 }
)

$processes = @()
foreach ($shard in $shards) {
    $dir = "storage\results\main_v2\$($shard.name)"
    $runArgs = $baseArgs + @(
        "--source", $shard.source,
        "--offset", $shard.offset,
        "--limit", $shard.limit,
        "--output-dir", $dir
    )
    $proc = Start-Process -FilePath $py -ArgumentList $runArgs `
        -WorkingDirectory $root `
        -RedirectStandardOutput "$dir\resume.log" `
        -RedirectStandardError "$dir\resume.log.err" `
        -NoNewWindow -PassThru
    $processes += $proc
    Write-Host "启动 $($shard.name) PID=$($proc.Id)"
}

# 3. 等待全部结束
$processes | Wait-Process
Write-Host "全部分片结束，开始合并。"

$inputs = $shards | ForEach-Object {
    "storage/results/main_v2/$($_.name)/ablation_runs.jsonl"
}
& $py -m evaluation.merge_results `
    --inputs $inputs `
    --output-dir storage/results/main_v2_merged `
    --title "主实验：110 题 × G1–G4 × 3 采样（DeepSeek）"

Write-Host "完成：storage/results/main_v2_merged" -ForegroundColor Green
