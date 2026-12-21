#!/usr/bin/env bash
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

MODE="${1:-start}"
PASS_FILE="$SCRIPT_DIR/.vnc_pass"

if [ "$MODE" = "restart" ]; then
  echo "Restarting call browser & audio daemon..."
  python3 "$SCRIPT_DIR/messenger_call_audio.py" daemon-stop >/dev/null 2>&1 || true
  pkill -f "[m]essenger_call_audio.py login" >/dev/null 2>&1 || true
  pkill -x x11vnc >/dev/null 2>&1 || true
  sleep 1
  if pgrep -f "[m]essenger_browser_profile" >/dev/null 2>&1; then
    pkill -f "[m]essenger_browser_profile" >/dev/null 2>&1 || true
    sleep 1
  fi
fi

if [ ! -f "$PASS_FILE" ]; then
  # VNC DES authentication uses the first 8 characters.
  tr -dc 'A-Za-z0-9' </dev/urandom | head -c 8 > "$PASS_FILE"
  echo "" >> "$PASS_FILE"
  chmod 600 "$PASS_FILE"
fi
VNC_PASS="$(head -n 1 "$PASS_FILE")"

pulseaudio --check >/dev/null 2>&1 || pulseaudio -D --exit-idle-time=-1 >/dev/null 2>&1 || true

if ! pgrep -x Xvfb >/dev/null; then
  nohup Xvfb :99 -screen 0 1280x720x24 >/tmp/xvfb.log 2>&1 &
  sleep 1
fi

if ! pgrep -x x11vnc >/dev/null; then
  # Bound to localhost for security; connect over SSH tunnel from Termux.
  nohup x11vnc -display :99 -localhost -forever -shared -rfbport 5900 -passwdfile "$PASS_FILE" >/tmp/x11vnc.log 2>&1 &
  sleep 1
fi

if ! pgrep -f "[m]essenger_call_audio.py daemon" >/dev/null; then
  nohup python3 -u "$SCRIPT_DIR/messenger_call_audio.py" daemon >/tmp/siyam_audio_daemon.log 2>&1 &
  sleep 1
fi

if ! pgrep -f "[m]essenger_browser_profile" >/dev/null; then
  nohup env DISPLAY=:99 python3 -u "$SCRIPT_DIR/messenger_call_audio.py" login >/tmp/siyam_browser.log 2>&1 &
  sleep 3
fi

VPS_IP="$(curl -s4 --max-time 3 https://ifconfig.me 2>/dev/null || hostname -I 2>/dev/null | awk '{print $1}' || echo 'YOUR_VPS_IP')"
echo ""
echo "Ready!"
echo "Status: $(python3 "$SCRIPT_DIR/messenger_call_audio.py" status)"
echo ""
echo "VNC Connect (Termux SSH Tunnel):"
echo "  ssh -L 5900:127.0.0.1:5900 $(whoami)@${VPS_IP}"
echo "Then VNC Viewer -> 127.0.0.1:5900"
echo "VNC Password: ${VNC_PASS}"
