#!/bin/bash
# One-time setup on a new Mac: tools, Python environment, models, and the menu bar app.
set -euo pipefail
cd "$(dirname "$0")"

brew install whisper-cpp llama.cpp

/opt/homebrew/bin/python3 -m venv .venv
.venv/bin/pip install -q -r requirements.txt

download() {   # repo file dest
  if [ ! -f "$3" ]; then
    echo "Downloading $(basename "$3")…"
    mkdir -p "$(dirname "$3")"
    curl -L --fail -o "$3.download" "https://huggingface.co/$1/resolve/main/$2" && mv "$3.download" "$3"
  fi
}
# Speech-to-text (default; see README for the others)
download ggerganov/whisper.cpp ggml-large-v3-turbo-q5_0.bin models/ggml-large-v3-turbo-q5_0.bin
# AI clean-up (default)
download unsloth/Qwen3-4B-Instruct-2507-GGUF Qwen3-4B-Instruct-2507-Q8_0.gguf models/llm/Qwen3-4B-Instruct-2507-Q8_0.gguf

./make_signing_cert.sh
./make_app.sh
