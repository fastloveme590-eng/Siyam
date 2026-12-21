#!/usr/bin/env bash
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo "=== 1. Installing system packages (PulseAudio, Xvfb, VNC, ffmpeg, numpy, Bangla font) ==="
sudo apt update
sudo apt install -y pulseaudio pulseaudio-utils xvfb x11vnc ffmpeg python3-pip python3-numpy curl fonts-lohit-beng-bengali

echo "=== 2. Installing Playwright + yt-dlp + Chromium ==="
pip3 install -U playwright yt-dlp --break-system-packages
python3 -m playwright install chromium
sudo python3 -m playwright install-deps chromium

echo "=== 3. Installing Node dependencies (if package.json exists) ==="
if [ -f "package.json" ] && command -v npm >/dev/null 2>&1; then
  npm install
fi

echo "=== 4. Setting up PulseAudio Virtual Mic (48kHz stereo with fallback) ==="
pulseaudio --check >/dev/null 2>&1 || pulseaudio -D --exit-idle-time=-1 >/dev/null 2>&1 || true

if ! pactl list short sinks 2>/dev/null | grep -q "SiyamSink"; then
  pactl load-module module-null-sink sink_name=SiyamSink format=s16le rate=48000 channels=2 sink_properties=device.description=SiyamSink >/dev/null 2>&1 \
    || pactl load-module module-null-sink sink_name=SiyamSink sink_properties=device.description=SiyamSink
fi

if ! pactl list short sources 2>/dev/null | grep -q "SiyamVirtualMic"; then
  pactl load-module module-remap-source master=SiyamSink.monitor source_name=SiyamVirtualMic format=s16le rate=48000 channels=2 source_properties=device.description=SiyamVirtualMic >/dev/null 2>&1 \
    || pactl load-module module-remap-source master=SiyamSink.monitor source_name=SiyamVirtualMic source_properties=device.description=SiyamVirtualMic
fi

pactl set-default-sink SiyamSink || true
pactl set-default-source SiyamVirtualMic || true
pactl set-sink-mute SiyamSink 0 || true
pactl set-sink-volume SiyamSink 100% || true
pactl set-source-mute SiyamVirtualMic 0 || true
pactl set-source-volume SiyamVirtualMic 100% || true

[ -f "start_call.sh" ] && chmod +x start_call.sh
chmod +x setup_virtual_mic.sh 2>/dev/null || true

echo ""
echo "Setup complete! Now run: bash start_call.sh"
