#!/usr/bin/env bash
set -euo pipefail

model_id="${HF_MODEL:-NJURuizeMa/LiveDeck-27B-SFT}"
exec vllm serve "$model_id" \
  --served-model-name livedeck-27b-sft \
  --enable-auto-tool-choice \
  --tool-call-parser qwen3_coder \
  --tensor-parallel-size "${TENSOR_PARALLEL_SIZE:-4}" \
  --max-model-len "${MAX_MODEL_LEN:-163840}" \
  --host "${HOST:-127.0.0.1}" \
  --port "${PORT:-8000}" \
  "$@"
