#!/bin/bash
# One-time setup on a new Mac: checks, tools, Python environment, models, and the menu bar app.
#
#   ./setup.sh                  # everything; skips the AI clean-up model on Macs under 16 GB
#   ./setup.sh --with-cleanup   # download the AI clean-up model whatever the memory
#   ./setup.sh --no-cleanup     # never download it (dictation still works, unpolished)
#
# Safe to run again: finished steps are skipped.
set -euo pipefail
cd "$(dirname "$0")"

CLEANUP=auto
for arg in "$@"; do
  case "$arg" in
    --with-cleanup) CLEANUP=yes ;;
    --no-cleanup)   CLEANUP=no ;;
    -h|--help)      sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $arg (try --help)"; exit 1 ;;
  esac
done

fail() { printf '\n✗ %s\n' "$1" >&2; shift; for line in "$@"; do printf '  %s\n' "$line" >&2; done; exit 1; }
note() { printf '• %s\n' "$1"; }

# --- Checks ---------------------------------------------------------------------------------

[ "$(uname -s)" = "Darwin" ] || fail "PTT Dictate only runs on macOS."

# hw.optional.arm64 is 1 on Apple Silicon even inside a Rosetta (Intel-emulated) terminal.
if [ "$(sysctl -n hw.optional.arm64 2>/dev/null || echo 0)" != "1" ]; then
  fail "This Mac has an Intel processor. PTT Dictate needs Apple Silicon (M1 or later)." \
       "It relies on the Apple GPU to transcribe and clean up text in well under a second."
fi
if [ "$(uname -m)" != "arm64" ]; then
  fail "This terminal is running under Rosetta (as Intel)." \
       "Open a native terminal (Terminal → Get Info → untick \"Open using Rosetta\") and run ./setup.sh again."
fi

if ! command -v brew >/dev/null 2>&1; then
  [ -x /opt/homebrew/bin/brew ] && eval "$(/opt/homebrew/bin/brew shellenv)"
fi
command -v brew >/dev/null 2>&1 || fail "Homebrew is not installed." \
  "Install it from https://brew.sh (one command), then run ./setup.sh again."
BREW="$(brew --prefix)"
[ "$BREW" = "/opt/homebrew" ] || fail "Homebrew is at $BREW; PTT Dictate expects the Apple Silicon location, /opt/homebrew."

RAM_GB=$(( $(sysctl -n hw.memsize) / 1073741824 ))
if [ "$CLEANUP" = auto ]; then
  if [ "$RAM_GB" -ge 16 ]; then
    CLEANUP=yes
  else
    CLEANUP=no
    note "This Mac has ${RAM_GB} GB of memory. The AI clean-up model needs about 5 GB while the app is on,"
    note "so it's skipped: dictation works, without the clean-up (punctuation, numbers, \"scratch that\")."
    note "To add it anyway: ./setup.sh --with-cleanup"
  fi
elif [ "$CLEANUP" = yes ] && [ "$RAM_GB" -lt 16 ]; then
  note "This Mac has ${RAM_GB} GB of memory; with AI clean-up on, other apps may slow down. Turn it off in the menu if so."
fi
if [ "$RAM_GB" -lt 8 ]; then
  note "With ${RAM_GB} GB of memory, transcription itself may be slow."
fi

NEED_GB=2; [ "$CLEANUP" = yes ] && NEED_GB=7
FREE_GB=$(( $(df -k . | awk 'NR==2 {print $4}') / 1048576 ))
[ "$FREE_GB" -ge "$NEED_GB" ] || fail "Only ${FREE_GB} GB of disk space is free; setup needs about ${NEED_GB} GB."

# --- Tools and Python -----------------------------------------------------------------------

note "Installing whisper.cpp, llama.cpp and Python 3.14 with Homebrew…"
brew install --quiet python@3.14 whisper.cpp llama.cpp

if [ ! -x .venv/bin/python ]; then
  "$BREW/opt/python@3.14/bin/python3.14" -m venv .venv   # the version this is tested on
fi
.venv/bin/pip install -q --disable-pip-version-check -r requirements.txt

# --- Models ---------------------------------------------------------------------------------

download() {   # repo file dest
  if [ ! -f "$3" ]; then
    note "Downloading $(basename "$3")…"
    mkdir -p "$(dirname "$3")"
    curl -L --fail --progress-bar -C - --retry 5 -o "$3.download" "https://huggingface.co/$1/resolve/main/$2"
    mv "$3.download" "$3"
  fi
}
# Speech-to-text (0.5 GB)
download ggerganov/whisper.cpp ggml-large-v3-turbo-q5_0.bin models/ggml-large-v3-turbo-q5_0.bin
# AI clean-up (4 GB)
if [ "$CLEANUP" = yes ]; then
  download unsloth/Qwen3-4B-Instruct-2507-GGUF Qwen3-4B-Instruct-2507-Q8_0.gguf models/llm/Qwen3-4B-Instruct-2507-Q8_0.gguf
fi

# --- App ------------------------------------------------------------------------------------

./make_signing_cert.sh
./make_app.sh

cat <<'DONE'

Done. Next:
  1. Open PTT Dictate (Spotlight, or ~/Applications). It appears in the menu bar, not the Dock.
  2. Allow Accessibility and Input Monitoring for PTT Dictate in
     System Settings → Privacy & Security, then choose Turn On from its menu.
  3. Click into any text field, hold fn+` and speak; allow the microphone the first time.
DONE
