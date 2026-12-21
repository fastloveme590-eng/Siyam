#!/usr/bin/env bash
set -e

echo "=== 1. Installing PulseAudio, Xvfb, ffmpeg, Python venv tools ==="
sudo apt update
sudo apt install -y pulseaudio pulseaudio-utils xvfb x11vnc ffmpeg python3-pip

echo "=== 2. Installing Playwright + Chromium ==="
pip3 install -U playwright --break-system-packages
python3 -m playwright install chromium
sudo python3 -m playwright install-deps chromium

echo "=== 3. Starting PulseAudio Virtual Mic (SiyamSink -> SiyamVirtualMic) ==="
pulseaudio --check || pulseaudio -D --exit-idle-time=-1

if ! pactl list short sinks | grep -q "SiyamSink"; then
  pactl load-module module-null-sink sink_name=SiyamSink sink_properties=device.description=SiyamSink
fi

if ! pactl list short sources | grep -q "SiyamVirtualMic"; then
  pactl load-module module-remap-source master=SiyamSink.monitor source_name=SiyamVirtualMic source_properties=device.description=SiyamVirtualMic
fi

pactl set-default-sink SiyamSink
pactl set-default-source SiyamVirtualMic

echo ""
echo "✅ Virtual Mic Ready!"
echo "Sink   : SiyamSink"
echo "Source : SiyamVirtualMic"
echo ""
pactl list short sinks | grep SiyamSink || true
pactl list short sources | grep SiyamVirtualMic || true
