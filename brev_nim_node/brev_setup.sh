#!/usr/bin/env bash
set -euo pipefail

echo "====================================================================="
echo " Bartholomew & PromptSmith v3.0 — Next-Gen Brev GPU Auto-Configurator"
echo " SGLang RadixAttention | NVIDIA Dynamo | FP8 / NVFP4 | EAGLE-3 + xgrammar"
echo "====================================================================="

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

GPU_NAME="UNKNOWN"
VRAM_MB=24000
GPU_COUNT=1

if command -v nvidia-smi >/dev/null 2>&1; then
  GPU_NAME="$(nvidia-smi --query-gpu=name --format=csv,noheader | head -n1)"
  VRAM_MB="$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits | head -n1 | tr -d ' ')"
  GPU_COUNT="$(nvidia-smi --query-gpu=name --format=csv,noheader | wc -l | tr -d ' ')"
  echo "[GPU DETECTED] ${GPU_COUNT}x ${GPU_NAME} (${VRAM_MB} MB VRAM per GPU)"
else
  echo "[WARN] nvidia-smi not found! Ensure a Brev GPU (L40S / H100 / H200 / B200) is attached."
fi

# Auto-select cutting-edge quantization, MoE model, and speculative runtime based on silicon
COMPOSE_PROFILES=""
if echo "$GPU_NAME" | grep -Eqi "B200|GB200|Blackwell|RTX PRO 6000"; then
  RUNTIME="dynamo-nvfp4-eagle3"
  MODEL="nvidia/NVIDIA-Nemotron-3-Super-120B-A12B-NVFP4"
  QUANT="NVFP4"
  SPEC="EAGLE-3"
  HOURLY="3.40"
  UPSTREAM="http://dynamo-eagle3:30000"
  COMPOSE_PROFILES="--profile dynamo"
elif echo "$GPU_NAME" | grep -Eqi "H100|H200"; then
  RUNTIME="sglang-hopper-fp8-eagle3"
  MODEL="Qwen/Qwen3-30B-A3B-FP8"
  QUANT="FP8"
  SPEC="EAGLE-3"
  HOURLY="2.65"
  UPSTREAM="http://sglang-fp8:30000"
elif [ "$VRAM_MB" -ge 42000 ]; then
  # L40S 48GB / RTX 6000 Ada 48GB / A100 80GB Sweet Spot
  RUNTIME="sglang-radix-fp8"
  MODEL="Qwen/Qwen3-30B-A3B-FP8"
  QUANT="FP8"
  SPEC="MTP-RADIX"
  HOURLY="1.35"
  UPSTREAM="http://sglang-fp8:30000"
else
  # L4 24GB Maximum Credit Runway (~1,600 hrs)
  RUNTIME="sglang-radix-fp8"
  MODEL="Qwen/Qwen3-14B-FP8"
  QUANT="FP8"
  SPEC="RADIX-KV-FP8"
  HOURLY="0.62"
  UPSTREAM="http://sglang-fp8:30000"
fi

if [ ! -f ".env.brev" ]; then
  cat > .env.brev <<EOF
BTP_INFERENCE_RUNTIME=${RUNTIME}
NIM_MODEL_ID=${MODEL}
NIM_QUANTIZATION=${QUANT}
NIM_SPECULATIVE_DECODING=${SPEC}
NIM_UPSTREAM_BASE=${UPSTREAM}
NIM_UPSTREAM_URL=${UPSTREAM}/v1/chat/completions
BREV_GPU_COUNT=${GPU_COUNT}
BREV_GPU_HOURLY_USD=${HOURLY}
BREV_INITIAL_CREDITS_USD=1000.0
PSMITH_FREE_DAILY_COMPILES=3
KV_CACHE_DTYPE=fp8_e5m2
STRIPE_SECRET_KEY=
HF_TOKEN=
CLOUDFLARE_TUNNEL_TOKEN=
EOF
  echo "[AUTO-TUNED] Generated .env.brev -> Model=${MODEL} | Runtime=${RUNTIME} (${QUANT})"
fi

# Stop default sglang-fp8 only when running Blackwell Dynamo profile
if [ -n "$COMPOSE_PROFILES" ]; then
  docker compose --env-file .env.brev -f docker-compose.brev.yml $COMPOSE_PROFILES up -d --build dynamo-eagle3 btp-nim-gateway btp-credit-guard
else
  docker compose --env-file .env.brev -f docker-compose.brev.yml up -d --build sglang-fp8 btp-nim-gateway btp-credit-guard
fi

echo "[OK] Next-Gen Brev Inference Node starting on port 8090!"
echo "  - Models Discovery : curl http://127.0.0.1:8090/v1/models"
echo "  - SSE Stream Test  : curl -N http://127.0.0.1:8090/v1/promptsmith/compile/stream"
echo "  - Credit Telemetry : curl http://127.0.0.1:8090/v1/telemetry/credits"
