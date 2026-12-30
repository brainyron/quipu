#!/bin/bash
H=$HOME/.cache/qb/dl/hind; mkdir -p $H/run; cd $H/run
export HF_HOME=$H/hf HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HINDSIGHT_API_DATABASE_URL=postgresql://hindsight:hindsight@127.0.0.1:38950/hindsight
export HINDSIGHT_API_LLM_PROVIDER=claude-code HINDSIGHT_API_HOST=127.0.0.1 HINDSIGHT_API_PORT=38951 HINDSIGHT_API_LLM_MAX_CONCURRENT=4 HINDSIGHT_API_SESSION_IDLE_MS=5000
exec $H/venv/bin/hindsight-api
