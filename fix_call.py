import os, py_compile

def must_replace(text, old, new, marker, label):
    if marker in text:
        return text
    if old in text:
        return text.replace(old, new, 1)
    raise RuntimeError("Missing anchor: " + label)

def patch_call_js(path="scripts/cmds/call.js"):
    with open(path, "r", encoding="utf-8") as f:
        c = f.read()
    old_fn = (
        "function extractInvokedName(commandName, event) {\n"
        "  if (commandName) return String(commandName).toLowerCase();\n"
        "  const first = String(event?.body || \"\").trim().split(/\\s+/)[0] || \"\";\n"
        "  return first.replace(/^[!./#-]+/, \"\").toLowerCase();\n"
        "}"
    )
    new_fn = (
        "function extractInvokedName(commandName, event) {\n"
        "  const first = String(event?.body || \"\").trim().split(/\\s+/)[0] || \"\";\n"
        "  const clean = first.replace(/^[^a-zA-Z0-9]+/, \"\").toLowerCase();\n"
        "  if ([\"call-0\", \"vol\", \"eco\", \"live\", \"call\", \"vcall\", \"mic\"].includes(clean)) return clean;\n"
        "  if (commandName) return String(commandName).toLowerCase();\n"
        "  return clean || \"call\";\n"
        "}"
    )
    c = must_replace(c, old_fn, new_fn, "const clean = first.replace", "extractInvokedName")
    c = must_replace(
        c,
        "res.error || \"Leave/End button",
        "res.error || res.detail || \"Leave/End button",
        "res.error || res.detail",
        "hangup_detail",
    )
    with open(path, "w", encoding="utf-8") as f:
        f.write(c)
    print("OK:", path)

def patch_py(path="messenger_call_audio.py"):
    with open(path, "r", encoding="utf-8") as f:
        p = f.read()
    p = must_replace(
        p,
        '    \'[aria-label="Hang up"]\',\n',
        '    \'[aria-label="Hang up"]\',\n    \'[aria-label="Leave"]\',\n    \'[aria-label="End"]\',\n    \'[role="button"][aria-label*="Leave" i]\',\n    \'[role="button"][aria-label*="End call" i]\',\n    \'[role="button"][aria-label*="Hang up" i]\',\n    \'[title*="Leave call" i]\',\n    \'[title*="End call" i]\',\n    \'[aria-label*="কল কাট" i]\',\n',
        '[aria-label="Leave"]',
        "LEAVE_CALL_SELECTORS",
    )
    old_js = "    return orig(constraints);\n  };\n})();"
    new_js = (
        "    return orig(constraints);\n  };\n"
        "  if (typeof MediaStreamTrack !== \"undefined\" && MediaStreamTrack.prototype.applyConstraints) {\n"
        "    const origApply = MediaStreamTrack.prototype.applyConstraints;\n"
        "    MediaStreamTrack.prototype.applyConstraints = function (c) {\n"
        "      if (this.kind === \"audio\" && c && typeof c === \"object\") {\n"
        "        return origApply.call(this, { ...c, ...rawAudio });\n"
        "      }\n"
        "      return origApply.call(this, c);\n"
        "    };\n"
        "  }\n})();"
    )
    p = must_replace(p, old_js, new_js, "MediaStreamTrack.prototype.applyConstraints", "applyConstraints")
    old_lk = '    _run_quiet(["pactl", "set-source-volume", SOURCE_NAME, "100%"])'
    new_lk = (
        old_lk + "\n"
        '    for kind, cm, cv in (("sink-inputs", "set-sink-input-mute", "set-sink-input-volume"), ("source-outputs", "set-source-output-mute", "set-source-output-volume")):\n'
        '        out = subprocess.getoutput(f"pactl list short {kind} 2>/dev/null")\n'
        '        for ln in out.splitlines():\n'
        '            ps = ln.split()\n'
        '            if ps and ps[0].isdigit():\n'
        '                _run_quiet(["pactl", cm, ps[0], "0"])\n'
        '                _run_quiet(["pactl", cv, ps[0], "100%"])'
    )
    p = must_replace(p, old_lk, new_lk, "set-source-output-mute", "lock_pa_volumes")
    p = must_replace(p, "* 3.5\n    return 4.5 + ((v - 200.0) / 200.0) * 23.5", "* 5.0\n    return 6.0 + ((v - 200.0) / 200.0) * 39.0", "* 39.0", "vol_to_gain")
    old_init = "            self.silence_bytes = np.zeros((BLOCK, CHANNELS), dtype=np.int16).tobytes()"
    p = must_replace(p, old_init, old_init + "\n            self.hp_prev_in = np.zeros((CHANNELS,), dtype=np.float32)", "self.hp_prev_in =", "hp_prev_in")
    old_ac = (
        "        def apply_vol_curve(self, x, v_start: float, v_end: float):\n"
        "            g_start = vol_to_gain(v_start)\n"
        "            g_end = vol_to_gain(v_end)\n"
        "            g = np.linspace(g_start, g_end, BLOCK, dtype=np.float32)[:, None]\n"
        "            u = x * g\n"
        "            eff_v = max(v_start, v_end)"
    )
    new_ac = (
        "        def apply_vol_curve(self, x, v_start: float, v_end: float):\n"
        "            eff_v = max(v_start, v_end)\n"
        "            sig = x\n"
        "            if eff_v > 100.0:\n"
        "                amt = min(1.0, (eff_v - 100.0) / 300.0)\n"
        "                hp = np.empty_like(x)\n"
        "                hp[0] = x[0] - self.hp_prev_in\n"
        "                hp[1:] = x[1:] - x[:-1]\n"
        "                self.hp_prev_in = x[-1].copy()\n"
        "                sig = (1.0 - 0.12 * amt) * x + (1.35 * amt) * hp\n"
        "            g_start = vol_to_gain(v_start)\n"
        "            g_end = vol_to_gain(v_end)\n"
        "            g = np.linspace(g_start, g_end, BLOCK, dtype=np.float32)[:, None]\n"
        "            u = sig * g"
    )
    p = must_replace(p, old_ac, new_ac, "self.hp_prev_in = x[-1].copy()", "apply_vol_curve")
    p = must_replace(p, "            self.tap_prev.fill(0.0)", "            self.tap_prev.fill(0.0)\n            self.hp_prev_in.fill(0.0)", "self.hp_prev_in.fill(0.0)", "_reset_echo")
    p = must_replace(p, "1.0 / (1.0 + 0.12 * (eco - 1))", "1.0 / math.sqrt(1.0 + 0.25 * (eco - 1))", "math.sqrt(1.0 + 0.25", "eco_scale")
    p = must_replace(p, '"--autoplay-policy=no-user-gesture-required",', '"--autoplay-policy=no-user-gesture-required",\n                "--disable-features=WebRtcAllowInputVolumeAdjustment",', "WebRtcAllowInputVolumeAdjustment", "chromium_flag")
    old_loop = "            # 1. Check main page DOM and any child iframes for Leave/End Call button"
    wake = (
        "            try:\n"
        "                p.mouse.move(640, 360)\n"
        "                time.sleep(0.15)\n"
        "                p.mouse.move(640, 620)\n"
        "                time.sleep(0.35)\n"
        "            except Exception:\n"
        "                pass\n"
        + old_loop
    )
    p = must_replace(p, old_loop, wake, "p.mouse.move(640, 620)", "wake_controls")
    old_fb = "            # 2. Fallback: close dedicated call popup tab (never close the last tab!)\n            if is_call_page(p) and (not hung_up or force):"
    js_expr = (
        "() => {"
        " const bs = Array.from(document.querySelectorAll('[role=button], button'));"
        " for (const b of bs) {"
        "  const l = (b.getAttribute('aria-label') || b.getAttribute('title') || '').trim();"
        "  if (/leave|end call|hang ?up|disconnect|কল (কেটে|শেষ|থেকে বের|কাট)/i.test(l)) {"
        "   const r = b.getBoundingClientRect();"
        "   if (r.width > 16 && r.height > 16) { b.click(); return 'label:' + l; }"
        "  }"
        " }"
        " const vh = window.innerHeight || 720;"
        " for (const b of bs) {"
        "  const r = b.getBoundingClientRect();"
        "  if (r.width < 32 || r.width > 96 || r.height < 32 || r.height > 96 || r.top < vh * 0.45) continue;"
        "  const m = (getComputedStyle(b).backgroundColor || '').match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)/);"
        "  if (m && +m[1] > 180 && +m[2] < 95 && +m[3] < 95) { b.click(); return 'red_btn'; }"
        " }"
        " return '';"
        "}"
    )
    new_fb = (
        "            if not hung_up:\n"
        "                try:\n"
        "                    jh = p.evaluate(" + repr(js_expr) + ")\n"
        "                    if jh:\n"
        "                        hung_up = True\n"
        '                        method = "js_click"\n'
        "                        detail = str(jh)\n"
        "                        time.sleep(0.5)\n"
        "                except Exception:\n"
        "                    pass\n"
        "            if (is_call_page(p) or force) and (not hung_up or force):"
    )
    p = must_replace(p, old_fb, new_fb, 'method = "js_click"', "hangup_fallback")
    old_ret = '    return {\n        "ok": hung_up,'
    new_ret = '    if not hung_up and not detail:\n        detail = "tabs=" + str([str(getattr(x, "url", ""))[:60] for x in pages])\n' + old_ret
    p = must_replace(p, old_ret, new_ret, 'detail = "tabs="', "hangup_debug")
    with open(path, "w", encoding="utf-8") as f:
        f.write(p)
    py_compile.compile(path, doraise=True)
    print("OK:", path)

if __name__ == "__main__":
    patch_call_js()
    patch_py()
