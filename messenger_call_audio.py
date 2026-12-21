"""
Siyam Virus — Messenger Web Real-Time Virtual-Mic Audio & Call Controller
-------------------------------------------------------------------------
Features:
  - Live zero-lag master volume (0-400%) with monotonic clean -> overdrive curve
  - Live zero-lag multi-device call echo (eco 1-20) simulating separate IDs/mics
  - Live seamless track swap (main + optional bg layer) without dropping the call
  - Disables Chromium WebRTC AGC/NS/AEC so loudness & echo are never crushed
  - Remote hangup control (`call-0`) supporting popup tabs, embedded UI & iframes

CLI Usage:
  python3 messenger_call_audio.py login
  python3 messenger_call_audio.py daemon
  python3 messenger_call_audio.py play [audio_file] [vol_0_to_400]
  python3 messenger_call_audio.py stop
  python3 messenger_call_audio.py vol <0-400>
  python3 messenger_call_audio.py bgvol <0-400>
  python3 messenger_call_audio.py eco <1-20>
  python3 messenger_call_audio.py reload
  python3 messenger_call_audio.py status
  python3 messenger_call_audio.py hangup [force]
  python3 messenger_call_audio.py daemon-stop
"""

import json
import math
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import wave

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROFILE_DIR = os.path.join(BASE_DIR, "messenger_browser_profile")
MAIN_RAW = os.path.join(BASE_DIR, "call_main_raw.wav")
BG_RAW = os.path.join(BASE_DIR, "call_bg_raw.wav")
STATE_FILE = os.path.join(BASE_DIR, "call_audio_state.json")

AUDIO_SOCK = "/tmp/siyam_audio.sock"
DAEMON_LOG = "/tmp/siyam_audio_daemon.log"
DAEMON_PID_FILE = os.path.join(BASE_DIR, ".msg_audio_daemon.pid")
BROWSER_CMD_FILE = "/tmp/siyam_browser_cmd.json"
BROWSER_RES_FILE = "/tmp/siyam_browser_res.json"

SINK_NAME = "SiyamSink"
SOURCE_NAME = "SiyamVirtualMic"
START_URL = "https://www.facebook.com/messages/"

SR = 48000
CHANNELS = 2
BLOCK = 960  # 20ms WebRTC frame size
RING_LEN = SR * 3  # 3.0s ring buffer (~1.15 MB float32)
MAX_VOL = 400
MAX_ECO = 20

# Only update these selectors if Facebook changes call button labels in the future.
LEAVE_CALL_SELECTORS = [
    '[aria-label="Leave call"]',
    '[aria-label="End call"]',
    '[aria-label="Hang up"]',
    '[aria-label*="Leave call" i]',
    '[aria-label*="End call" i]',
    '[aria-label*="Hang up" i]',
    '[aria-label*="Disconnect" i]',
    '[aria-label*="কল কেটে" i]',
    '[aria-label*="কল শেষ" i]',
    '[aria-label*="কল থেকে বের" i]',
    '[data-testid*="end_call" i]',
    '[data-testid*="leave_call" i]',
]

# 20 realistic virtual device profiles:
# (base_delay_ms, jitter_ms, jitter_hz, phase_rad, gain, pan, mic_tone)
ECO_DEVICES = [
    (0.0,    0.0,  0.00, 0.0, 1.00,  0.00, "clean"),
    (74.0,   8.0,  0.21, 0.7, 0.94, -0.38, "mid"),
    (149.0,  11.0, 0.17, 1.9, 0.90,  0.42, "bright"),
    (237.0,  13.0, 0.29, 3.1, 0.87, -0.58, "warm"),
    (329.0,  10.0, 0.14, 0.4, 0.91,  0.25, "bright"),
    (438.0,  15.0, 0.24, 2.5, 0.85,  0.61, "mid"),
    (552.0,  12.0, 0.19, 4.2, 0.84, -0.27, "warm"),
    (679.0,  16.0, 0.27, 1.3, 0.82, -0.68, "bright"),
    (791.0,  14.0, 0.15, 5.1, 0.86,  0.50, "mid"),
    (926.0,  18.0, 0.23, 2.9, 0.80, -0.14, "warm"),
    (1063.0, 15.0, 0.18, 0.9, 0.81,  0.72, "bright"),
    (1198.0, 19.0, 0.26, 3.7, 0.78, -0.45, "mid"),
    (1347.0, 16.0, 0.13, 5.6, 0.79,  0.33, "warm"),
    (1492.0, 20.0, 0.22, 1.6, 0.77, -0.74, "bright"),
    (1649.0, 17.0, 0.16, 4.0, 0.76,  0.18, "mid"),
    (1794.0, 21.0, 0.25, 0.2, 0.75,  0.64, "warm"),
    (1958.0, 18.0, 0.20, 3.3, 0.74, -0.31, "bright"),
    (2121.0, 22.0, 0.14, 5.2, 0.73,  0.47, "mid"),
    (2287.0, 19.0, 0.28, 2.1, 0.72, -0.62, "warm"),
    (2463.0, 23.0, 0.17, 4.7, 0.72,  0.12, "bright"),
]

# Inject before page scripts so Messenger Web cannot crush loudness or echo via AGC/NS/AEC.
RAW_AUDIO_INIT_JS = r"""
(() => {
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) return;
  const orig = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
  const rawAudio = {
    echoCancellation: false,
    noiseSuppression: false,
    autoGainControl: false,
    highpassFilter: false,
    typingNoiseDetection: false,
    googEchoCancellation: false,
    googEchoCancellation2: false,
    googDAEchoCancellation: false,
    googAutoGainControl: false,
    googAutoGainControl2: false,
    googNoiseSuppression: false,
    googNoiseSuppression2: false,
    googHighpassFilter: false,
    googTypingNoiseDetection: false,
    googAudioMirroring: false
  };
  navigator.mediaDevices.getUserMedia = async (constraints) => {
    if (constraints && constraints.audio) {
      const base = typeof constraints.audio === "object" ? { ...constraints.audio } : {};
      delete base.optional;
      delete base.mandatory;
      const next = { ...constraints, audio: { ...base, ...rawAudio } };
      if (base.deviceId) next.audio.deviceId = base.deviceId;
      try {
        return await orig(next);
      } catch (_) {
        try {
          return await orig({
            ...constraints,
            audio: {
              ...(base.deviceId ? { deviceId: base.deviceId } : {}),
              echoCancellation: false,
              noiseSuppression: false,
              autoGainControl: false
            }
          });
        } catch (__) {
          return await orig(constraints);
        }
      }
    }
    return orig(constraints);
  };
})();
"""


def _safe_int(val, default: int, lo: int, hi: int) -> int:
    try:
        n = int(val)
    except (TypeError, ValueError):
        n = default
    return max(lo, min(hi, n))


def atomic_write_json(path: str, data: dict):
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def load_state() -> dict:
    default = {
        "mainVol": 200,
        "bgVol": 40,
        "eco": 1,
        "hasBg": os.path.exists(BG_RAW),
        "playing": False,
    }
    try:
        if os.path.exists(STATE_FILE):
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                saved = json.load(f)
            if isinstance(saved, dict):
                default.update(saved)
    except Exception:
        pass
    default["mainVol"] = _safe_int(default.get("mainVol", 200), 200, 0, MAX_VOL)
    default["bgVol"] = _safe_int(default.get("bgVol", 40), 40, 0, MAX_VOL)
    default["eco"] = _safe_int(default.get("eco", 1), 1, 1, MAX_ECO)
    default["hasBg"] = os.path.exists(BG_RAW)
    default["playing"] = bool(default.get("playing", False))
    return default


def save_state(st: dict):
    try:
        atomic_write_json(STATE_FILE, st)
    except Exception:
        pass


def _run_quiet(cmd: list):
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8)
    except Exception:
        pass


def lock_pa_volumes():
    """Keep virtual sink/source unmuted at 100% so Chromium cannot drag gain down."""
    _run_quiet(["pactl", "set-sink-mute", SINK_NAME, "0"])
    _run_quiet(["pactl", "set-sink-volume", SINK_NAME, "100%"])
    _run_quiet(["pactl", "set-source-mute", SOURCE_NAME, "0"])
    _run_quiet(["pactl", "set-source-volume", SOURCE_NAME, "100%"])


def ensure_virtual_mic():
    """Ensure PulseAudio/PipeWire virtual sink & mic exist (with fallback flags)."""
    subprocess.run(
        "pulseaudio --check >/dev/null 2>&1 || pulseaudio -D --exit-idle-time=-1 >/dev/null 2>&1 || true",
        shell=True,
    )
    sinks = subprocess.getoutput("pactl list short sinks 2>/dev/null")
    if SINK_NAME not in sinks:
        r = subprocess.run(
            f"pactl load-module module-null-sink sink_name={SINK_NAME} format=s16le rate={SR} channels={CHANNELS} sink_properties=device.description={SINK_NAME}",
            shell=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if r.returncode != 0 or SINK_NAME not in subprocess.getoutput("pactl list short sinks 2>/dev/null"):
            subprocess.run(
                f"pactl load-module module-null-sink sink_name={SINK_NAME} sink_properties=device.description={SINK_NAME}",
                shell=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

    sources = subprocess.getoutput("pactl list short sources 2>/dev/null")
    if SOURCE_NAME not in sources:
        r = subprocess.run(
            f"pactl load-module module-remap-source master={SINK_NAME}.monitor source_name={SOURCE_NAME} format=s16le rate={SR} channels={CHANNELS} source_properties=device.description={SOURCE_NAME}",
            shell=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if r.returncode != 0 or SOURCE_NAME not in subprocess.getoutput("pactl list short sources 2>/dev/null"):
            subprocess.run(
                f"pactl load-module module-remap-source master={SINK_NAME}.monitor source_name={SOURCE_NAME} source_properties=device.description={SOURCE_NAME}",
                shell=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

    _run_quiet(["pactl", "set-default-sink", SINK_NAME])
    _run_quiet(["pactl", "set-default-source", SOURCE_NAME])
    lock_pa_volumes()


def is_browser_running() -> bool:
    try:
        r = subprocess.run(
            ["pgrep", "-f", "[m]essenger_browser_profile"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return r.returncode == 0
    except Exception:
        return False


def send_daemon(req: dict, timeout: float = 3.0) -> dict:
    if not os.path.exists(AUDIO_SOCK):
        return {"ok": False, "error": "Daemon not running"}
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(AUDIO_SOCK)
        s.sendall((json.dumps(req) + "\n").encode("utf-8"))
        buf = b""
        while b"\n" not in buf:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
        lines = buf.decode("utf-8", errors="ignore").strip().splitlines()
        if not lines:
            return {"ok": False, "error": "Empty daemon response"}
        return json.loads(lines[0])
    except Exception as e:
        return {"ok": False, "error": str(e)}
    finally:
        try:
            s.close()
        except Exception:
            pass


def ensure_daemon(timeout: float = 4.0) -> dict:
    if send_daemon({"cmd": "ping"}, timeout=0.6).get("ok"):
        return {"ok": True, "started": False}

    try:
        import numpy  # noqa: F401
    except ImportError:
        return {"ok": False, "error": "python3-numpy missing. Run: bash setup_virtual_mic.sh"}

    ensure_virtual_mic()
    logf = open(DAEMON_LOG, "a", encoding="utf-8")
    subprocess.Popen(
        [sys.executable, "-u", os.path.abspath(__file__), "daemon"],
        cwd=BASE_DIR,
        stdout=logf,
        stderr=logf,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )
    logf.close()

    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(0.12)
        if send_daemon({"cmd": "ping"}, timeout=0.5).get("ok"):
            return {"ok": True, "started": True}
    return {"ok": False, "error": f"Audio daemon failed to start. Check {DAEMON_LOG}"}


def convert_to_wav(src_path: str, dst_wav: str) -> bool:
    tmp_wav = f"{dst_wav}.tmp.{os.getpid()}.wav"
    cmd = [
        "ffmpeg", "-y", "-i", src_path,
        "-vn", "-ar", str(SR), "-ac", str(CHANNELS),
        "-c:a", "pcm_s16le", tmp_wav,
    ]
    r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if r.returncode == 0 and os.path.exists(tmp_wav) and os.path.getsize(tmp_wav) > 1000:
        os.replace(tmp_wav, dst_wav)
        return True
    try:
        if os.path.exists(tmp_wav):
            os.remove(tmp_wav)
    except Exception:
        pass
    return False


def vol_to_gain(v: float) -> float:
    """Monotonic curve: 0=mute, 100=1.0x clean, 200=4.5x loud, 400=28.0x extreme overdrive."""
    if v <= 0.0:
        return 0.0
    if v <= 100.0:
        return v / 100.0
    if v <= 200.0:
        return 1.0 + ((v - 100.0) / 100.0) * 3.5
    return 4.5 + ((v - 200.0) / 200.0) * 23.5


def create_engine_class(np):
    class TrackReader:
        def __init__(self, path: str):
            self.path = path
            self.wf = None
            self.open_file()

        def open_file(self) -> bool:
            self.close()
            if not self.path or not os.path.exists(self.path):
                return False
            try:
                wf = wave.open(self.path, "rb")
                if (
                    wf.getnchannels() != CHANNELS
                    or wf.getframerate() != SR
                    or wf.getsampwidth() != 2
                    or wf.getnframes() <= 0
                ):
                    wf.close()
                    return False
                self.wf = wf
                return True
            except Exception:
                self.close()
                return False

        def rewind(self):
            if self.wf:
                try:
                    self.wf.rewind()
                except Exception:
                    self.open_file()

        def read_block(self, n: int):
            if not self.wf:
                return np.zeros((n, CHANNELS), dtype=np.float32)
            chunks = []
            remain = n
            loops = 0
            while remain > 0 and loops < 4:
                try:
                    raw = self.wf.readframes(remain)
                except Exception:
                    if not self.open_file():
                        break
                    loops += 1
                    continue
                if not raw:
                    self.rewind()
                    loops += 1
                    continue
                got = len(raw) // (CHANNELS * 2)
                if got <= 0:
                    self.rewind()
                    loops += 1
                    continue
                chunks.append(np.frombuffer(raw[: got * CHANNELS * 2], dtype=np.int16))
                remain -= got
            if not chunks:
                return np.zeros((n, CHANNELS), dtype=np.float32)
            flat = np.concatenate(chunks) if len(chunks) > 1 else chunks[0]
            arr = (flat.astype(np.float32) / 32768.0).reshape(-1, CHANNELS)
            if arr.shape[0] < n:
                pad = np.zeros((n - arr.shape[0], CHANNELS), dtype=np.float32)
                arr = np.vstack([arr, pad])
            return arr

        def close(self):
            if self.wf:
                try:
                    self.wf.close()
                except Exception:
                    pass
            self.wf = None

    class AudioEngine:
        def __init__(self):
            st = load_state()
            self.lock = threading.Lock()
            self.running = True
            self.playing = False
            self.fade_mode = "idle"  # idle | fade_in | running | fade_out
            self.main_vol = st["mainVol"]
            self.bg_vol = st["bgVol"]
            self.eco = st["eco"]
            self.last_vol = float(self.main_vol)
            self.sample_time = 0.0

            self.main_reader = TrackReader(MAIN_RAW)
            self.bg_reader = TrackReader(BG_RAW)

            self.ring = np.zeros((RING_LEN, CHANNELS), dtype=np.float32)
            self.write_pos = 0
            self.tap_prev = np.zeros((MAX_ECO, CHANNELS), dtype=np.float32)
            self.tap_last_delay = np.array([d[0] * (SR / 1000.0) for d in ECO_DEVICES], dtype=np.float64)
            self.arange_block = np.arange(BLOCK, dtype=np.float64)
            self.fade_in_ramp = np.linspace(0.0, 1.0, BLOCK, dtype=np.float32)[:, None]
            self.fade_out_ramp = np.linspace(1.0, 0.0, BLOCK, dtype=np.float32)[:, None]
            self.silence_bytes = np.zeros((BLOCK, CHANNELS), dtype=np.int16).tobytes()

            # Precompute constant-power panning weights for mono-compatible spread.
            self.tap_lr = []
            for (_, _, _, _, gain, pan, tone) in ECO_DEVICES:
                ang = (pan + 1.0) * (math.pi * 0.25)
                gl = math.cos(ang) * 1.41421356 * gain
                gr = math.sin(ang) * 1.41421356 * gain
                self.tap_lr.append((np.float32(gl), np.float32(gr), tone))

            self.persist_state()

        def persist_state(self):
            save_state({
                "mainVol": int(self.main_vol),
                "bgVol": int(self.bg_vol),
                "eco": int(self.eco),
                "hasBg": bool(os.path.exists(BG_RAW)),
                "playing": bool(self.playing),
            })

        def get_status(self) -> dict:
            with self.lock:
                return {
                    "ok": True,
                    "running": True,
                    "playing": bool(self.playing),
                    "mainVol": int(self.main_vol),
                    "bgVol": int(self.bg_vol),
                    "eco": int(self.eco),
                    "hasMain": bool(os.path.exists(MAIN_RAW) and self.main_reader.wf is not None),
                    "hasBg": bool(os.path.exists(BG_RAW) and self.bg_reader.wf is not None),
                    "browserRunning": is_browser_running(),
                    "engine": "realtime-numpy-pacat",
                }

        def _reset_echo(self):
            self.ring.fill(0.0)
            self.tap_prev.fill(0.0)
            self.write_pos = 0
            self.tap_last_delay[:] = [d[0] * (SR / 1000.0) for d in ECO_DEVICES]

        def apply_vol_curve(self, x, v_start: float, v_end: float):
            g_start = vol_to_gain(v_start)
            g_end = vol_to_gain(v_end)
            g = np.linspace(g_start, g_end, BLOCK, dtype=np.float32)[:, None]
            u = x * g
            eff_v = max(v_start, v_end)
            if eff_v <= 100.0:
                return np.clip(u, -1.0, 1.0)
            if eff_v <= 200.0:
                # Monotonic soft-knee saturation: clean below 0.7, punchy loud up to 200%.
                au = np.abs(u)
                knee = 0.7
                return np.where(
                    au <= knee,
                    u,
                    np.sign(u) * (knee + (1.0 - knee) * np.tanh((au - knee) / (1.0 - knee))),
                )
            # 201-400%: extreme hard-clipped overdrive ceiling.
            return np.clip(u, -1.0, 1.0)

        def next_pcm_bytes(self) -> bytes:
            with self.lock:
                playing = self.playing
                fade_mode = self.fade_mode
                target_vol = float(self.main_vol)
                bg_vol = float(self.bg_vol)
                eco = int(self.eco)

                if not playing and fade_mode == "idle":
                    self.last_vol = target_vol
                    return self.silence_bytes

                dry = self.main_reader.read_block(BLOCK)
                if self.bg_reader.wf is not None and bg_vol > 0.0:
                    dry = dry + self.bg_reader.read_block(BLOCK) * np.float32(bg_vol / 100.0)

                wpos = self.write_pos
                end_pos = wpos + BLOCK
                if end_pos <= RING_LEN:
                    self.ring[wpos:end_pos] = dry
                else:
                    first = RING_LEN - wpos
                    self.ring[wpos:] = dry[:first]
                    self.ring[: BLOCK - first] = dry[first:]

                if eco <= 1:
                    mixed = dry
                else:
                    mixed = dry.copy()
                    t_now = self.sample_time
                    for i in range(1, eco):
                        base_ms, jit_ms, jit_hz, phase, _, _, _ = ECO_DEVICES[i]
                        gl, gr, tone = self.tap_lr[i]
                        d_start = self.tap_last_delay[i]
                        d_end = (
                            base_ms + jit_ms * math.sin(2.0 * math.pi * jit_hz * t_now + phase)
                        ) * (SR / 1000.0)
                        d_end = max(0.0, min(float(RING_LEN - BLOCK - 2), d_end))
                        self.tap_last_delay[i] = d_end

                        delays = np.linspace(d_start, d_end, BLOCK, dtype=np.float64)
                        pos = (wpos + self.arange_block - delays) % RING_LEN
                        i0 = pos.astype(np.int32)
                        frac = (pos - i0).astype(np.float32)[:, None]
                        i1 = (i0 + 1) % RING_LEN
                        sig = self.ring[i0] * (1.0 - frac) + self.ring[i1] * frac

                        shifted = np.empty_like(sig)
                        shifted[0] = self.tap_prev[i]
                        shifted[1:] = sig[:-1]
                        self.tap_prev[i] = sig[-1]
                        if tone == "warm":
                            sig = 0.65 * sig + 0.35 * shifted
                        elif tone == "bright":
                            sig = 1.18 * sig - 0.18 * shifted
                        elif tone == "mid":
                            sig = 1.00 * sig - 0.12 * shifted

                        sig[:, 0] *= gl
                        sig[:, 1] *= gr
                        mixed += sig

                    # Natural density scaling: more devices feel thicker without collapsing.
                    scale = np.float32(1.0 / (1.0 + 0.12 * (eco - 1)))
                    mixed *= scale

                self.write_pos = end_pos % RING_LEN
                self.sample_time += BLOCK / float(SR)

                out = self.apply_vol_curve(mixed, self.last_vol, target_vol)
                self.last_vol = target_vol

                if fade_mode == "fade_in":
                    out *= self.fade_in_ramp
                    self.fade_mode = "running"
                elif fade_mode == "fade_out":
                    out *= self.fade_out_ramp
                    self.fade_mode = "idle"
                    self.main_reader.rewind()
                    self.bg_reader.rewind()
                    self._reset_echo()

            return (np.clip(out, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()

        def handle_cmd(self, req: dict) -> dict:
            cmd = str(req.get("cmd", "")).lower()
            if cmd == "ping":
                return {"ok": True}
            if cmd == "status":
                return self.get_status()
            if cmd == "play":
                with self.lock:
                    if self.main_reader.wf is None:
                        self.main_reader.open_file()
                    if self.main_reader.wf is None:
                        return {"ok": False, "error": "Main audio not set (use live or call set)"}
                    if self.bg_reader.wf is None and os.path.exists(BG_RAW):
                        self.bg_reader.open_file()
                    if not self.playing:
                        self.playing = True
                        self.fade_mode = "fade_in"
                    self.persist_state()
                return self.get_status()
            if cmd == "stop":
                with self.lock:
                    if self.playing:
                        self.playing = False
                        self.fade_mode = "fade_out"
                    else:
                        self.fade_mode = "idle"
                        self._reset_echo()
                    self.persist_state()
                return self.get_status()
            if cmd == "vol":
                try:
                    val = max(0, min(MAX_VOL, int(req.get("val"))))
                except (TypeError, ValueError):
                    return {"ok": False, "error": "Volume must be a whole number (0-400)"}
                with self.lock:
                    self.main_vol = val
                    self.persist_state()
                return self.get_status()
            if cmd == "bgvol":
                try:
                    val = max(0, min(MAX_VOL, int(req.get("val"))))
                except (TypeError, ValueError):
                    return {"ok": False, "error": "BG volume must be a whole number (0-400)"}
                with self.lock:
                    self.bg_vol = val
                    self.persist_state()
                return self.get_status()
            if cmd == "eco":
                try:
                    val = max(1, min(MAX_ECO, int(req.get("val"))))
                except (TypeError, ValueError):
                    return {"ok": False, "error": "Eco must be a whole number (1-20)"}
                with self.lock:
                    self.eco = val
                    self.persist_state()
                return self.get_status()
            if cmd == "reload":
                with self.lock:
                    self.main_reader.open_file()
                    self.bg_reader.open_file()
                    self._reset_echo()
                    if self.playing and self.main_reader.wf is not None:
                        self.fade_mode = "fade_in"
                    self.persist_state()
                return self.get_status()
            if cmd == "shutdown":
                with self.lock:
                    self.playing = False
                    self.running = False
                    self.persist_state()
                return {"ok": True, "shutdown": True}
            return {"ok": False, "error": f"Unknown command: {cmd}"}

    return AudioEngine


def run_daemon():
    try:
        import numpy as np
    except ImportError:
        print("ERROR: python3-numpy not installed. Run: bash setup_virtual_mic.sh", flush=True)
        sys.exit(1)

    if send_daemon({"cmd": "ping"}, timeout=0.5).get("ok"):
        print("Audio daemon already running.", flush=True)
        return

    if os.path.exists(AUDIO_SOCK):
        try:
            os.remove(AUDIO_SOCK)
        except Exception:
            pass

    ensure_virtual_mic()
    AudioEngine = create_engine_class(np)
    engine = AudioEngine()

    def start_pacat():
        env = os.environ.copy()
        env["PULSE_SINK"] = SINK_NAME
        env["PULSE_SOURCE"] = SOURCE_NAME
        return subprocess.Popen(
            [
                "pacat", "--playback", "--raw",
                f"--device={SINK_NAME}",
                "--format=s16le",
                f"--rate={SR}",
                f"--channels={CHANNELS}",
                "--latency-msec=60",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
        )

    def pa_watchdog():
        while engine.running:
            time.sleep(5.0)
            if not engine.running:
                break
            lock_pa_volumes()

    def audio_loop():
        proc = None
        while engine.running:
            try:
                if proc is None or proc.poll() is not None or proc.stdin is None:
                    lock_pa_volumes()
                    proc = start_pacat()
                pcm = engine.next_pcm_bytes()
                proc.stdin.write(pcm)
                proc.stdin.flush()
            except (BrokenPipeError, OSError):
                try:
                    if proc:
                        proc.terminate()
                except Exception:
                    pass
                proc = None
                time.sleep(0.1)
            except Exception as e:
                print(f"[audio_loop] {e}", flush=True)
                time.sleep(0.1)
        if proc:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    with open(DAEMON_PID_FILE, "w", encoding="utf-8") as f:
        f.write(str(os.getpid()))

    def on_signal(signum, frame):
        engine.running = False

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(AUDIO_SOCK)
    os.chmod(AUDIO_SOCK, 0o600)
    server.listen(16)
    server.settimeout(0.5)

    threading.Thread(target=pa_watchdog, daemon=True).start()
    ath = threading.Thread(target=audio_loop, daemon=True)
    ath.start()

    print(f"Audio daemon started (PID={os.getpid()}, sock={AUDIO_SOCK})", flush=True)
    try:
        while engine.running:
            try:
                conn, _ = server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                conn.settimeout(2.0)
                buf = b""
                while b"\n" not in buf and len(buf) < 16384:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                lines = buf.decode("utf-8", errors="ignore").strip().splitlines()
                if lines:
                    req = json.loads(lines[0])
                    res = engine.handle_cmd(req)
                else:
                    res = {"ok": False, "error": "Empty request"}
                conn.sendall((json.dumps(res) + "\n").encode("utf-8"))
            except Exception as e:
                try:
                    conn.sendall((json.dumps({"ok": False, "error": str(e)}) + "\n").encode("utf-8"))
                except Exception:
                    pass
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
    finally:
        engine.running = False
        try:
            server.close()
        except Exception:
            pass
        for fp in (AUDIO_SOCK, DAEMON_PID_FILE):
            try:
                if os.path.exists(fp):
                    os.remove(fp)
            except Exception:
                pass
        engine.main_reader.close()
        engine.bg_reader.close()
        ath.join(timeout=2.0)
        print("Audio daemon stopped.", flush=True)


def is_call_page(page) -> bool:
    try:
        url = (page.url or "").lower()
        title = (page.title() or "").lower()
    except Exception:
        return False
    if any(k in url for k in ("groupcall", "/call/", "rtc", "videocall")):
        return True
    if "facebook.com/messages" not in url and "call" in title:
        return True
    return False


def _click_leave_button(target) -> str:
    for sel in LEAVE_CALL_SELECTORS:
        try:
            loc = target.locator(sel).first
            if loc.count() > 0 and loc.is_visible(timeout=400):
                loc.click(timeout=1500)
                return sel
        except Exception:
            continue
    return ""


def do_hangup(ctx, force: bool = False) -> dict:
    pages = list(ctx.pages)
    ordered = [p for p in pages if is_call_page(p)] + [p for p in pages if not is_call_page(p)]
    hung_up = False
    method = "none"
    detail = ""

    for p in ordered:
        if hung_up and not force:
            break
        try:
            # 1. Check main page DOM and any child iframes for Leave/End Call button
            clicked = _click_leave_button(p)
            if not clicked:
                for fr in p.frames:
                    if fr == p.main_frame:
                        continue
                    clicked = _click_leave_button(fr)
                    if clicked:
                        break
            if clicked:
                hung_up = True
                method = "button_click"
                detail = clicked
                time.sleep(0.5)

            # 2. Fallback: close dedicated call popup tab (never close the last tab!)
            if is_call_page(p) and (not hung_up or force):
                if len(ctx.pages) > 1:
                    try:
                        p.close()
                        hung_up = True
                        method = "closed_call_tab" if method == "none" else f"{method}+closed_call_tab"
                    except Exception:
                        pass
                elif not hung_up:
                    try:
                        p.goto(START_URL, wait_until="domcontentloaded", timeout=15000)
                        hung_up = True
                        method = "navigated_back"
                    except Exception:
                        pass
        except Exception:
            continue

    return {
        "ok": hung_up,
        "hung_up": hung_up,
        "method": method,
        "detail": detail,
        "tabs_checked": len(pages),
    }


def open_messenger_browser(display: str = ":99"):
    """Opens persistent Playwright Chromium bound to SiyamVirtualMic."""
    from playwright.sync_api import sync_playwright

    ensure_virtual_mic()
    os.makedirs(PROFILE_DIR, exist_ok=True)
    env = os.environ.copy()
    env["DISPLAY"] = display
    env["PULSE_SINK"] = SINK_NAME
    env["PULSE_SOURCE"] = SOURCE_NAME

    last_cmd_id = None
    if os.path.exists(BROWSER_CMD_FILE):
        try:
            with open(BROWSER_CMD_FILE, "r", encoding="utf-8") as f:
                old = json.load(f)
            last_cmd_id = old.get("id")
        except Exception:
            pass

    print(f"Launching Messenger Web Chromium on DISPLAY={display} with PULSE_SOURCE={SOURCE_NAME} ...", flush=True)
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=PROFILE_DIR,
            headless=False,
            env=env,
            args=[
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--disable-dev-shm-usage",
                "--use-fake-ui-for-media-stream",
                "--autoplay-policy=no-user-gesture-required",
                "--disable-blink-features=AutomationControlled",
                "--disable-background-timer-throttling",
                "--disable-renderer-backgrounding",
                "--disable-backgrounding-occluded-windows",
                "--window-size=1280,720",
            ],
            permissions=["microphone"],
        )
        ctx.add_init_script(RAW_AUDIO_INIT_JS)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            page.goto(START_URL, wait_until="domcontentloaded", timeout=60000)
        except Exception as e:
            print(f"Initial navigation warning: {e}", flush=True)
        print(f"Messenger Web opened at {START_URL}! Connect via VNC (127.0.0.1:5900 via SSH tunnel).", flush=True)

        try:
            while True:
                time.sleep(0.4)
                if not os.path.exists(BROWSER_CMD_FILE):
                    continue
                try:
                    with open(BROWSER_CMD_FILE, "r", encoding="utf-8") as f:
                        cmd = json.load(f)
                except Exception:
                    continue
                cid = cmd.get("id")
                if not cid or cid == last_cmd_id:
                    continue
                last_cmd_id = cid
                if cmd.get("action") == "hangup":
                    res = do_hangup(ctx, force=bool(cmd.get("force", False)))
                    res["id"] = cid
                    atomic_write_json(BROWSER_RES_FILE, res)
                    print(f"[browser_cmd] hangup -> {res}", flush=True)
        except KeyboardInterrupt:
            pass
        finally:
            try:
                ctx.close()
            except Exception:
                pass


def cli_hangup(force: bool = False) -> dict:
    if send_daemon({"cmd": "ping"}, timeout=0.5).get("ok"):
        send_daemon({"cmd": "stop"}, timeout=1.5)
    if not is_browser_running():
        return {"ok": False, "hung_up": False, "audio_stopped": True, "error": "Browser is not running"}

    req_id = f"hu_{int(time.time() * 1000)}_{os.getpid()}"
    atomic_write_json(
        BROWSER_CMD_FILE,
        {"id": req_id, "action": "hangup", "force": force, "ts": time.time()},
    )
    deadline = time.time() + 8.0
    while time.time() < deadline:
        time.sleep(0.2)
        if os.path.exists(BROWSER_RES_FILE):
            try:
                with open(BROWSER_RES_FILE, "r", encoding="utf-8") as f:
                    res = json.load(f)
                if res.get("id") == req_id:
                    res["audio_stopped"] = True
                    return res
            except Exception:
                pass
    return {
        "ok": False,
        "hung_up": False,
        "audio_stopped": True,
        "error": "Browser hangup timed out (button not detected)",
    }


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(0)

    action = sys.argv[1].lower()
    if action == "login":
        ensure_daemon()
        open_messenger_browser(os.environ.get("DISPLAY", ":99"))
        return

    if action == "daemon":
        run_daemon()
        return

    if action == "daemon-stop":
        print(json.dumps(send_daemon({"cmd": "shutdown"}, timeout=2.0)))
        return

    if action == "hangup":
        force = len(sys.argv) >= 3 and sys.argv[2].lower() in ("force", "hard", "-f")
        print(json.dumps(cli_hangup(force=force)))
        return

    if action == "status":
        res = send_daemon({"cmd": "status"}, timeout=1.0)
        if not res.get("ok"):
            st = load_state()
            res = {
                "ok": True,
                "running": False,
                "playing": False,
                "mainVol": st["mainVol"],
                "bgVol": st["bgVol"],
                "eco": st["eco"],
                "hasMain": os.path.exists(MAIN_RAW),
                "hasBg": os.path.exists(BG_RAW),
                "browserRunning": is_browser_running(),
                "engine": "stopped",
            }
        print(json.dumps(res))
        return

    if action == "stop":
        if send_daemon({"cmd": "ping"}, timeout=0.5).get("ok"):
            print(json.dumps(send_daemon({"cmd": "stop"}, timeout=2.0)))
        else:
            st = load_state()
            st["playing"] = False
            save_state(st)
            print(json.dumps({"ok": True, "playing": False, "running": False, **st}))
        return

    if action == "play":
        dres = ensure_daemon()
        if not dres.get("ok"):
            print(json.dumps(dres))
            sys.exit(1)
        if len(sys.argv) >= 3 and sys.argv[2] and not sys.argv[2].isdigit():
            src = os.path.abspath(sys.argv[2])
            if not os.path.exists(src):
                print(json.dumps({"ok": False, "error": f"File not found: {src}"}))
                sys.exit(1)
            if src != os.path.abspath(MAIN_RAW):
                if not convert_to_wav(src, MAIN_RAW):
                    print(json.dumps({"ok": False, "error": "ffmpeg failed to convert audio"}))
                    sys.exit(1)
                send_daemon({"cmd": "reload"}, timeout=3.0)
            if len(sys.argv) >= 4:
                try:
                    send_daemon({"cmd": "vol", "val": int(sys.argv[3])}, timeout=2.0)
                except ValueError:
                    pass
        elif len(sys.argv) >= 3 and sys.argv[2].isdigit():
            send_daemon({"cmd": "vol", "val": int(sys.argv[2])}, timeout=2.0)
        res = send_daemon({"cmd": "play"}, timeout=3.0)
        print(json.dumps(res))
        if not res.get("ok"):
            sys.exit(1)
        return

    if action in ("vol", "bgvol", "eco"):
        if len(sys.argv) < 3:
            print(json.dumps({"ok": False, "error": f"Missing value for {action}"}))
            sys.exit(1)
        try:
            val = int(sys.argv[2])
        except ValueError:
            print(json.dumps({"ok": False, "error": "Value must be a whole number"}))
            sys.exit(1)
        if send_daemon({"cmd": "ping"}, timeout=0.5).get("ok"):
            print(json.dumps(send_daemon({"cmd": action, "val": val}, timeout=2.0)))
        else:
            st = load_state()
            if action == "vol":
                st["mainVol"] = max(0, min(MAX_VOL, val))
            elif action == "bgvol":
                st["bgVol"] = max(0, min(MAX_VOL, val))
            else:
                st["eco"] = max(1, min(MAX_ECO, val))
            save_state(st)
            print(json.dumps({"ok": True, "running": False, **st}))
        return

    if action == "reload":
        if send_daemon({"cmd": "ping"}, timeout=0.5).get("ok"):
            print(json.dumps(send_daemon({"cmd": "reload"}, timeout=3.0)))
        else:
            print(json.dumps({"ok": True, "running": False, "reloaded": False}))
        return

    print(__doc__)


if __name__ == "__main__":
    main()
