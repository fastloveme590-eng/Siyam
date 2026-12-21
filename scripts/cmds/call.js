"use strict";

const fs = require("fs");
const path = require("path");
const axios = require("axios");
const { execFile, spawn } = require("child_process");

const ROOT_DIR = process.cwd();
const MAIN_RAW = path.join(ROOT_DIR, "call_main_raw.wav");
const BG_RAW = path.join(ROOT_DIR, "call_bg_raw.wav");
const MIX_FILE = path.join(ROOT_DIR, "call_active_mix.ogg");
const STATE_FILE = path.join(ROOT_DIR, "call_audio_state.json");
const PY_SCRIPT = path.join(ROOT_DIR, "messenger_call_audio.py");

function loadState() {
  const def = { mainVol: 200, bgVol: 40, hasBg: false, playing: false };
  try {
    if (fs.existsSync(STATE_FILE)) {
      return { ...def, ...JSON.parse(fs.readFileSync(STATE_FILE, "utf8")) };
    }
  } catch (_) {}
  return def;
}

function saveState(st) {
  try {
    fs.writeFileSync(STATE_FILE, JSON.stringify(st, null, 2));
  } catch (_) {}
}

function runBin(bin, args, timeout = 120000) {
  return new Promise((resolve) => {
    execFile(bin, args, { timeout }, (err, stdout, stderr) => {
      resolve({ ok: !err, stdout: String(stdout || ""), stderr: String(stderr || "") });
    });
  });
}

async function downloadFromUrl(url, outBase) {
  if (!/^https?:\/\//i.test(String(url || ""))) return null;
  const yt = await runBin("yt-dlp", ["--no-playlist", "-f", "bestaudio/best", "-o", `${outBase}.%(ext)s`, url], 120000);
  if (yt.ok) {
    const dir = path.dirname(outBase);
    const prefix = path.basename(outBase) + ".";
    const found = fs.readdirSync(dir).find((fn) => fn.startsWith(prefix));
    if (found) return path.join(dir, found);
  }
  try {
    const res = await axios.get(url, { responseType: "arraybuffer", timeout: 60000, maxRedirects: 5 });
    const fp = `${outBase}.bin`;
    fs.writeFileSync(fp, Buffer.from(res.data || []));
    return fs.existsSync(fp) && fs.statSync(fp).size > 1000 ? fp : null;
  } catch (_) {
    return null;
  }
}

async function toCleanWav(inputPath, outWav) {
  const res = await runBin("ffmpeg", ["-y", "-i", inputPath, "-vn", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", outWav], 120000);
  return res.ok && fs.existsSync(outWav) && fs.statSync(outWav).size > 1000;
}

async function buildMix(state) {
  if (!fs.existsSync(MAIN_RAW)) return { ok: false, error: "Main audio not set" };
  const mv = Math.max(0, Math.min(300, Number(state.mainVol ?? 200)));
  const bv = Math.max(0, Math.min(300, Number(state.bgVol ?? 40)));
  const useBg = Boolean(fs.existsSync(BG_RAW) && bv > 0);
  const mGain = ((mv / 100) * 1.5).toFixed(3);
  const bGain = (bv / 100).toFixed(3);
  const mChain = mv > 200 ? `volume=${mGain}` : `volume=${mGain},alimiter=limit=0.98:attack=2:release=25`;
  const tmpOut = path.join(ROOT_DIR, `call_mix_v${Date.now()}.ogg`);
  const args = useBg
    ? [
        "-y", "-i", MAIN_RAW, "-stream_loop", "-1", "-i", BG_RAW,
        "-filter_complex", `[0:a]${mChain}[m];[1:a]volume=${bGain}[b];[m][b]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[out]`,
        "-map", "[out]", "-c:a", "libopus", "-b:a", "96k", "-ar", "48000", "-ac", "2", tmpOut
      ]
    : ["-y", "-i", MAIN_RAW, "-af", mChain, "-c:a", "libopus", "-b:a", "96k", "-ar", "48000", "-ac", "2", tmpOut];

  const res = await runBin("ffmpeg", args, 120000);
  if (!res.ok || !fs.existsSync(tmpOut)) return { ok: false, error: res.stderr.slice(-200) || "ffmpeg failed" };
  try {
    fs.copyFileSync(tmpOut, MIX_FILE);
    fs.unlinkSync(tmpOut);
  } catch (e) {
    return { ok: false, error: e?.message || "copy failed" };
  }
  const next = { mainVol: mv, bgVol: bv, hasBg: fs.existsSync(BG_RAW), playing: Boolean(state.playing) };
  saveState(next);
  return { ok: true, state: next };
}

function startVirtualMicPlay(vol) {
  if (!fs.existsSync(PY_SCRIPT) || !fs.existsSync(MIX_FILE)) return false;
  spawn("python3", [PY_SCRIPT, "play", MIX_FILE, String(Math.max(0, Math.min(300, vol)))], {
    cwd: ROOT_DIR,
    detached: true,
    stdio: "ignore"
  }).unref();
  return true;
}

function stopVirtualMicPlay() {
  if (!fs.existsSync(PY_SCRIPT)) return false;
  spawn("python3", [PY_SCRIPT, "stop"], { cwd: ROOT_DIR, detached: true, stdio: "ignore" }).unref();
  return true;
}

async function getAttachmentPath(event, tmpBase) {
  const atts = event?.messageReply?.attachments || event?.attachments || [];
  const media = atts.find((a) => ["audio", "video", "file"].includes(a?.type) && a?.url);
  if (!media) return null;
  return downloadFromUrl(media.url, tmpBase);
}

module.exports = {
  config: {
    name: "call",
    aliases: ["vcall", "mic"],
    version: "1.0.0",
    author: "Siyamvirus",
    countDown: 2,
    role: 2,
    shortDescription: "Virtual-mic call audio mixer",
    longDescription: "Sets main/bg audio (0-300%) and streams to PulseAudio virtual mic for Messenger Web calls.",
    category: "admin",
    guide: "{pn} set [url] | bg [url|off] | bgvol <0-300> | main <0-300> | play | stop | status"
  },

  onStart: async function ({ args, message, event }) {
    const sub = String(args[0] || "status").toLowerCase();
    const st = loadState();

    if (sub === "set") {
      const tmpBase = path.join(ROOT_DIR, `tmp_call_main_${Date.now()}`);
      const link = /^https?:\/\//i.test(args[1] || "") ? args[1] : "";
      const dl = link ? await downloadFromUrl(link, tmpBase) : await getAttachmentPath(event, tmpBase);
      if (!dl) return message.reply("❌ অডিও/ভিডিওতে রিপ্লাই দিন অথবা লিঙ্ক দিন: call set <url>");
      const wavTmp = `${tmpBase}.wav`;
      const ok = await toCleanWav(dl, wavTmp);
      try { fs.unlinkSync(dl); } catch (_) {}
      if (!ok) return message.reply("❌ ffmpeg দিয়ে অডিও কনভার্ট করা যায়নি।");
      try { if (fs.existsSync(MAIN_RAW)) fs.unlinkSync(MAIN_RAW); } catch (_) {}
      fs.renameSync(wavTmp, MAIN_RAW);
      const mix = await buildMix(st);
      if (!mix.ok) return message.reply(`❌ মিক্স এরর: ${mix.error}`);
      if (mix.state.playing) startVirtualMicPlay(mix.state.mainVol);
      return message.reply(`✅ মেইন অডিও সেট! (Main: ${mix.state.mainVol}% | BG: ${mix.state.hasBg ? mix.state.bgVol + "%" : "Off"})`);
    }

    if (sub === "bg") {
      const arg1 = String(args[1] || "").toLowerCase();
      if (["off", "clear", "stop"].includes(arg1)) {
        try { if (fs.existsSync(BG_RAW)) fs.unlinkSync(BG_RAW); } catch (_) {}
        st.hasBg = false;
        saveState(st);
        if (fs.existsSync(MAIN_RAW)) await buildMix(st);
        if (st.playing && fs.existsSync(MIX_FILE)) startVirtualMicPlay(st.mainVol);
        return message.reply("🔇 ব্যাকগ্রাউন্ড সাউন্ড বন্ধ করা হয়েছে।");
      }
      const tmpBase = path.join(ROOT_DIR, `tmp_call_bg_${Date.now()}`);
      const link = /^https?:\/\//i.test(args[1] || "") ? args[1] : "";
      const dl = link ? await downloadFromUrl(link, tmpBase) : await getAttachmentPath(event, tmpBase);
      if (!dl) return message.reply("❌ অডিও/ভিডিওতে রিপ্লাই দিন অথবা লিঙ্ক দিন: call bg <url>");
      const wavTmp = `${tmpBase}.wav`;
      const ok = await toCleanWav(dl, wavTmp);
      try { fs.unlinkSync(dl); } catch (_) {}
      if (!ok) return message.reply("❌ ffmpeg দিয়ে ব্যাকগ্রাউন্ড কনভার্ট করা যায়নি।");
      try { if (fs.existsSync(BG_RAW)) fs.unlinkSync(BG_RAW); } catch (_) {}
      fs.renameSync(wavTmp, BG_RAW);
      st.hasBg = true;
      saveState(st);
      if (fs.existsSync(MAIN_RAW)) await buildMix(st);
      if (st.playing && fs.existsSync(MIX_FILE)) startVirtualMicPlay(st.mainVol);
      return message.reply(`🎵 ব্যাকগ্রাউন্ড সেট! (BG Vol: ${st.bgVol}%)`);
    }

    if (sub === "bgvol" || sub === "bv") {
      const vol = Math.max(0, Math.min(300, parseInt(args[1], 10) || 0));
      st.bgVol = vol;
      saveState(st);
      if (fs.existsSync(MAIN_RAW)) await buildMix(st);
      if (st.playing && fs.existsSync(MIX_FILE)) startVirtualMicPlay(st.mainVol);
      return message.reply(`🎵 BG Volume: ${vol}%`);
    }

    if (sub === "main" || sub === "mv") {
      const vol = Math.max(0, Math.min(300, parseInt(args[1], 10) || 0));
      st.mainVol = vol;
      saveState(st);
      if (fs.existsSync(MAIN_RAW)) await buildMix(st);
      if (st.playing && fs.existsSync(MIX_FILE)) startVirtualMicPlay(vol);
      return message.reply(`🔊 Main Volume: ${vol}%${vol > 200 ? " (ওভারড্রাইভ অন!)" : ""}`);
    }

    if (sub === "play" || sub === "join") {
      if (!fs.existsSync(MIX_FILE)) return message.reply("❌ আগে call set করে অডিও সেট করুন।");
      st.playing = true;
      saveState(st);
      startVirtualMicPlay(st.mainVol);
      return message.reply("Join successful siyam virus .....0007☠️🚩");
    }

    if (sub === "stop" || sub === "leave") {
      st.playing = false;
      saveState(st);
      stopVirtualMicPlay();
      return message.reply("Leave done siyam virus ☠️🚩");
    }

    return message.reply(
      `📌 Call Audio Status\n` +
      `• Main: ${fs.existsSync(MAIN_RAW) ? "✅ Ready" : "❌ Empty"} (${st.mainVol}%)\n` +
      `• BG: ${fs.existsSync(BG_RAW) ? "✅ Ready" : "Off"} (${st.bgVol}%)\n` +
      `• Playing: ${st.playing ? "🔊 YES" : "🛑 NO"}`
    );
  }
};
