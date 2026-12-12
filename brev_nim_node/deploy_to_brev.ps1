param(
    [string]$InstanceName = "btp-nim-v3",
    [ValidateSet("L4", "L40S", "H100", "H200", "B200")]
    [string]$GpuType = "L40S",
    [switch]$ConfirmLaunch
)

$ErrorActionPreference = "Stop"
$NodeDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoDir = Split-Path -Parent $NodeDir

$TierSpecs = @{
    "L4"   = "24GB Ada    | Qwen3-14B-FP8 (SGLang Radix + FP8 KV)           | ~`$0.62/hr (~1,610 hrs on `$1,000)"
    "L40S" = "48GB Ada    | Qwen3-30B-A3B-FP8 MoE (3B active, xgrammar)     | ~`$1.35/hr (~740 hrs on `$1,000) [RECOMMENDED]"
    "H100" = "80GB Hopper | Qwen3-30B-A3B-FP8 + EAGLE-3 Speculative Decode  | ~`$2.65/hr (~375 hrs on `$1,000)"
    "H200" = "141GB HBM3e | Nemotron-3.5 / DeepSeek MoE FP8 + EAGLE-3       | ~`$3.20/hr (~310 hrs on `$1,000)"
    "B200" = "Blackwell   | NVIDIA Dynamo + Nemotron-3-Super-120B NVFP4     | ~`$3.90/hr (~255 hrs on `$1,000)"
}

Write-Host "==========================================================================" -ForegroundColor Cyan
Write-Host " Bartholomew & PromptSmith v3.0 // Next-Gen NVIDIA Brev Inference Launcher" -ForegroundColor Yellow
Write-Host " Selected Tier : $GpuType -> $($TierSpecs[$GpuType])" -ForegroundColor Green
Write-Host " APIs Included : /v1/promptsmith/compile(/stream), /v1/responses, /v1/messages, /v1/chat/completions" -ForegroundColor Gray
Write-Host "==========================================================================" -ForegroundColor Cyan

if (-not $ConfirmLaunch) {
    Write-Host "`n[SAFE DRY-RUN MODE] Zero Brev credits spent." -ForegroundColor Cyan
    Write-Host "Available Hardware Profiles:"
    foreach ($k in @("L4", "L40S", "H100", "H200", "B200")) {
        Write-Host ("  - {0,-4} : {1}" -f $k, $TierSpecs[$k])
    }
    Write-Host "`nTo spin up live on NVIDIA Brev:"
    Write-Host "  1. brev login"
    Write-Host "  2. .\deploy_to_brev.ps1 -ConfirmLaunch -GpuType L40S`n"
    exit 0
}

if (-not (Get-Command brev -ErrorAction SilentlyContinue)) {
    throw "NVIDIA Brev CLI ('brev') is not installed yet. Install from https://brev.nvidia.com and run 'brev login'."
}

Write-Host "[1/3] Provisioning NVIDIA $GpuType instance '$InstanceName' on Brev..." -ForegroundColor Cyan
brev create $InstanceName --gpu $GpuType

Write-Host "[2/3] Syncing btp_guard & brev_nim_node v3.0 stack to '$InstanceName'..." -ForegroundColor Cyan
brev copy "$RepoDir\btp_guard" "${InstanceName}:~/bartholomew/btp_guard"
brev copy "$NodeDir" "${InstanceName}:~/bartholomew/brev_nim_node"

Write-Host "[3/3] Auto-tuning GPU precision (FP8/NVFP4/EAGLE-3) & starting SGLang/Dynamo + Gateway..." -ForegroundColor Cyan
brev shell $InstanceName -- "chmod +x ~/bartholomew/brev_nim_node/brev_setup.sh && ~/bartholomew/brev_nim_node/brev_setup.sh"

Write-Host "`n[LIVE] Next-Gen Brev Inference Node deployed on port 8090!" -ForegroundColor Green
