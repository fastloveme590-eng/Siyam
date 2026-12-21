"""
Siyam Virus — Messenger Web Cloud Virtual-Mic Audio Controller
---------------------------------------------------------------
Runs Chromium (via Playwright) on an Ubuntu VPS inside Xvfb,
uses a PulseAudio virtual microphone (SiyamVirtualMic), and streams
any audio/video file (looped, 0-300% gain) straight into an active
Messenger Web call!

Commands inside terminal:
  python3 messenger_call_audio.py login
      -> Opens visible VNC browser so you can log in once (save session).

  python3 messenger_call_audio.py play <audio_file_or_ogg> [volume_0_to_300]
      -> Loops audio directly into SiyamVirtualMic (Messenger call hears it!).

  python3 messenger_call_audio.py stop
      -> Stops the active ffmpeg audio stream.
"""

import os
import subprocess
import sys
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROFILE_DIR = os.path.join(BASE_DIR, "messenger_browser_profile")
FFMPEG_PID_FILE = os.path.join(BASE_DIR, ".msg_ffmpeg.pid")
SINK_NAME = "SiyamSink"
SOURCE_NAME = "SiyamVirtualMic"


def ensure_virtual_mic():
    """Ensure PulseAudio virtual sink & mic exist."""
    subprocess.run("pulseaudio --check || pulseaudio -D --exit-idle-time=-1", shell=True)
    sinks = subprocess.getoutput("pactl list short sinks")
    if SINK_NAME not in sinks:
        subprocess.run(
            f"pactl load-module module-null-sink sink_name={SINK_NAME} sink_properties=device.description={SINK_NAME}",
            shell=True,
            check=True,
        )
    sources = subprocess.getoutput("pactl list short sources")
    if SOURCE_NAME not in sources:
        subprocess.run(
            f"pactl load-module module-remap-source master={SINK_NAME}.monitor source_name={SOURCE_NAME} source_properties=device.description={SOURCE_NAME}",
            shell=True,
            check=True,
        )
    subprocess.run(f"pactl set-default-sink {SINK_NAME}", shell=True)
    subprocess.run(f"pactl set-default-source {SOURCE_NAME}", shell=True)


def stop_audio():
    if os.path.exists(FFMPEG_PID_FILE):
        try:
            pid = int(open(FFMPEG_PID_FILE).read().strip())
            os.kill(pid, 15)
        except Exception:
            pass
        try:
            os.remove(FFMPEG_PID_FILE)
        except Exception:
            pass
    subprocess.run("pkill -f 'pulse.*" + SINK_NAME + "'", shell=True)
    print("🛑 Messenger virtual-mic audio stopped.")


def play_audio(audio_path: str, vol_pct: int = 200):
    if not os.path.exists(audio_path):
        raise SystemExit(f"❌ File not found: {audio_path}")

    ensure_virtual_mic()
    stop_audio()

    vol_pct = max(0, min(300, int(vol_pct)))
    gain = round((vol_pct / 100.0) * 1.5, 3)
    af = f"volume={gain}" if vol_pct > 200 else f"volume={gain},alimiter=limit=0.98:attack=2:release=25"

    cmd = [
        "ffmpeg",
        "-re",
        "-stream_loop", "-1",
        "-i", audio_path,
        "-vn",
        "-af", af,
        "-f", "pulse",
        SINK_NAME,
    ]
    env = os.environ.copy()
    env["PULSE_SINK"] = SINK_NAME
    env["PULSE_SOURCE"] = SOURCE_NAME

    proc = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with open(FFMPEG_PID_FILE, "w") as f:
        f.write(str(proc.pid))
    print(f"🔊 Playing '{audio_path}' into Messenger call virtual mic ({vol_pct}% | gain={gain}x | PID={proc.pid})")
    print("   Stop anytime with: python3 messenger_call_audio.py stop")


def open_messenger_browser(display=":99"):
    """Opens persistent Playwright Chromium bound to SiyamVirtualMic."""
    from playwright.sync_api import sync_playwright

    ensure_virtual_mic()
    os.makedirs(PROFILE_DIR, exist_ok=True)
    env = os.environ.copy()
    env["DISPLAY"] = display
    env["PULSE_SINK"] = SINK_NAME
    env["PULSE_SOURCE"] = SOURCE_NAME

    print(f"🌐 Launching Messenger Web Chromium on DISPLAY={display} with PULSE_SOURCE={SOURCE_NAME} ...")
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=PROFILE_DIR,
            headless=False,
            env=env,
            args=[
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--use-fake-ui-for-media-stream",
                "--autoplay-policy=no-user-gesture-required",
                "--disable-blink-features=AutomationControlled",
                "--window-size=1280,720",
            ],
            permissions=["microphone"],
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://www.messenger.com/", wait_until="domcontentloaded", timeout=60000)
        print("✅ Messenger Web opened! Log in via VNC (port 5900), join a call, and run:")
        print("   python3 messenger_call_audio.py play active_call_audio.ogg 200")
        print("   (Press Ctrl+C in this terminal to close browser.)")
        try:
            while True:
                time.sleep(2)
        except KeyboardInterrupt:
            pass
        finally:
            ctx.close()


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(0)
    action = sys.argv[1].lower()
    if action == "login":
        open_messenger_browser(os.environ.get("DISPLAY", ":99"))
    elif action == "play":
        if len(sys.argv) < 3:
            raise SystemExit("Usage: python3 messenger_call_audio.py play <audio_file> [volume_0_to_300]")
        vol = int(sys.argv[3]) if len(sys.argv) >= 4 else 200
        play_audio(sys.argv[2], vol)
    elif action == "stop":
        stop_audio()
    else:
        print(__doc__)
