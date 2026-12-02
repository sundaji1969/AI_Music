"""AI Music Studio – Streamlit front end.

Menu (sidebar):
  🎹 Instrument Studio – the browser synth (drums, bass, piano, guitar, flute); compose and export MP3s.
  🎛 MP3 Mixer        – upload several MP3/WAV files, play them simultaneously and export one mixed MP3.

Run:  .venv\\Scripts\\streamlit run app.py      (or double-click run.bat)
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import tempfile
import time
from pathlib import Path

import imageio_ffmpeg
import numpy as np
import streamlit as st

ROOT = Path(__file__).parent
SR = 44100
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()

st.set_page_config(page_title="AI Music Studio", page_icon="🎵", layout="wide")


# ───────────────────────── audio helpers (ffmpeg + numpy) ─────────────────────────
@st.cache_data(show_spinner=False, max_entries=64)
def decode(data: bytes, suffix: str) -> np.ndarray:
    """Decode any audio file to float32 stereo at 44.1 kHz, shape (n, 2)."""
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as f:
        f.write(data)
        path = f.name
    try:
        p = subprocess.run(
            [FFMPEG, "-v", "error", "-i", path, "-f", "f32le", "-ac", "2", "-ar", str(SR), "pipe:1"],
            capture_output=True,
        )
    finally:
        os.unlink(path)
    if p.returncode != 0 or not p.stdout:
        raise ValueError(p.stderr.decode(errors="replace").strip() or "could not decode file")
    return np.frombuffer(p.stdout, dtype=np.float32).reshape(-1, 2).copy()


def encode(audio: np.ndarray, fmt: str, kbps: int) -> bytes:
    """Encode float32 stereo to MP3 (libmp3lame) or 16-bit WAV."""
    codec = ["-c:a", "libmp3lame", "-b:a", f"{kbps}k", "-f", "mp3"] if fmt == "mp3" else ["-c:a", "pcm_s16le", "-f", "wav"]
    p = subprocess.run(
        [FFMPEG, "-v", "error", "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", "pipe:0", *codec, "pipe:1"],
        input=np.ascontiguousarray(audio, dtype=np.float32).tobytes(),
        capture_output=True,
    )
    if p.returncode != 0:
        raise RuntimeError(p.stderr.decode(errors="replace"))
    return p.stdout


def mix(tracks: list[dict], length_mode: str, custom_len: float, normalize: bool, target_db: float) -> np.ndarray:
    """Play every track simultaneously (each from its own start time) and sum them."""
    active = [t for t in tracks if t["on"]]
    ends = [t["start"] + len(t["audio"]) / SR for t in active]
    fixed = [e for t, e in zip(active, ends) if not t["loop"]]
    if length_mode == "Custom length":
        total = custom_len
    elif length_mode == "Shortest track":
        total = min(fixed or ends)
    else:  # longest non-looped track
        total = max(fixed or ends)
    n = max(1, int(round(total * SR)))
    out = np.zeros((n, 2), dtype=np.float32)

    for t in active:
        a = t["audio"]
        s0 = int(t["start"] * SR)
        if s0 >= n:
            continue
        need = n - s0
        if t["loop"] and len(a) < need:
            a = np.tile(a, (int(np.ceil(need / len(a))), 1))
        a = a[:need].copy()
        m = len(a)
        # fades
        fi, fo = int(t["fade_in"] * SR), int(t["fade_out"] * SR)
        if fi > 0:
            k = min(fi, m)
            a[:k] *= np.linspace(0, 1, k, dtype=np.float32)[:, None]
        if fo > 0:
            k = min(fo, m)
            a[m - k:] *= np.linspace(1, 0, k, dtype=np.float32)[:, None]
        # equal-power pan (0 = centre, unity gain), then volume
        ang = (t["pan"] + 1) * np.pi / 4
        a[:, 0] *= np.cos(ang) * np.sqrt(2)
        a[:, 1] *= np.sin(ang) * np.sqrt(2)
        out[s0:s0 + m] += a * t["vol"]

    out /= np.sqrt(max(1, len(active)))  # headroom for summing several full-volume songs
    peak = float(np.max(np.abs(out))) if out.size else 0.0
    if normalize and peak > 1e-5:
        out *= (10 ** (target_db / 20)) / peak
    elif peak > 0.98:  # soft-clip only what would otherwise distort
        out = np.tanh(out / 0.98) * 0.98
    return out


def envelope(audio: np.ndarray, points: int = 600) -> np.ndarray:
    mono = np.abs(audio).max(axis=1)
    if len(mono) < points:
        return mono
    return mono[: len(mono) // points * points].reshape(points, -1).max(axis=1)


def fmt_time(sec: float) -> str:
    return f"{int(sec // 60)}:{int(sec % 60):02d}"


# ───────────────────────── pages ─────────────────────────
def studio_page():
    st.title("🎹 Instrument Studio")
    st.caption(
        "Compose with drums, bass, piano, guitar and flute. Use **⏺ Record mix** or the studio's **Mix MP3s ▸ Export** "
        "to save MP3s, then open **🎛 MP3 Mixer** in the sidebar to combine them with other songs."
    )
    html = (ROOT / "index.html").read_text(encoding="utf-8")
    lame = (ROOT / "lib" / "lame.min.js").read_text(encoding="utf-8")
    html = html.replace('<script src="lib/lame.min.js"></script>', f"<script>{lame}</script>")
    st.iframe(html, height=1900)


def mixer_page():
    st.title("🎛 MP3 Mixer")
    st.caption("Upload several audio files. They play **at the same time**, layered on top of each other, and are saved as one MP3.")

    files = st.file_uploader(
        "Upload MP3 / WAV / OGG / M4A / FLAC files",
        type=["mp3", "wav", "ogg", "m4a", "flac", "aac"],
        accept_multiple_files=True,
    )
    if not files:
        st.info("⬆ Add two or more files to start mixing. Tip: export songs from the 🎹 Instrument Studio first.")
        return

    tracks = []
    for i, f in enumerate(files):
        data = f.getvalue()
        key = hashlib.md5(data).hexdigest()[:10] + str(i)
        try:
            with st.spinner(f"Decoding {f.name}…"):
                audio = decode(data, Path(f.name).suffix or ".mp3")
        except ValueError as e:
            st.error(f"❌ {f.name}: {e}")
            continue
        dur = len(audio) / SR
        with st.container(border=True):
            c0, c1 = st.columns([3, 2])
            with c0:
                st.markdown(f"**{i + 1}. {f.name}** · {fmt_time(dur)}")
                st.audio(data)
            with c1:
                st.area_chart(envelope(audio, 300), height=90, color="#8b6cff")
            c = st.columns(7)
            on = c[0].checkbox("Include", True, key=f"on{key}")
            vol = c[1].slider("Volume %", 0, 200, 100, 5, key=f"v{key}") / 100
            pan = c[2].slider("Pan (L–R)", -1.0, 1.0, 0.0, 0.05, key=f"p{key}")
            start = c[3].number_input("Start at (s)", 0.0, 3600.0, 0.0, 0.5, key=f"s{key}")
            fade_in = c[4].number_input("Fade in (s)", 0.0, 60.0, 0.0, 0.5, key=f"fi{key}")
            fade_out = c[5].number_input("Fade out (s)", 0.0, 60.0, 0.0, 0.5, key=f"fo{key}")
            loop = c[6].checkbox("Loop", False, key=f"l{key}", help="Repeat this track until the mix ends")
        tracks.append(dict(name=f.name, audio=audio, on=on, vol=vol, pan=pan, start=start,
                           fade_in=fade_in, fade_out=fade_out, loop=loop))

    if not any(t["on"] for t in tracks):
        st.warning("Select at least one track with **Include**.")
        return

    st.subheader("Output")
    o = st.columns(5)
    length_mode = o[0].selectbox("Mix length", ["Longest track", "Shortest track", "Custom length"],
                                 help="Tracks with Loop on are not counted when the mix length is worked out.")
    custom_len = o[1].number_input("Custom length (s)", 1.0, 3600.0, 60.0, 1.0, disabled=length_mode != "Custom length")
    fmt = o[2].selectbox("Format", ["mp3", "wav"])
    kbps = o[3].selectbox("MP3 bitrate", [128, 192, 256, 320], index=1, disabled=fmt != "mp3")
    normalize = o[4].checkbox("Normalize loudness", True)
    target_db = st.slider("Normalize peak to (dBFS)", -12.0, 0.0, -1.0, 0.5, disabled=not normalize)

    if st.button("🎚 Mix tracks now", type="primary", use_container_width=True):
        t0 = time.time()
        with st.spinner("Mixing…"):
            out = mix(tracks, length_mode, custom_len, normalize, target_db)
        with st.spinner(f"Encoding {fmt.upper()}…"):
            st.session_state["mix_bytes"] = encode(out, fmt, kbps)
        st.session_state["mix_fmt"] = fmt
        st.session_state["mix_env"] = envelope(out)
        st.session_state["mix_info"] = (
            f"{sum(t['on'] for t in tracks)} tracks · {fmt_time(len(out) / SR)} · "
            f"{len(st.session_state['mix_bytes']) / 1e6:.2f} MB · done in {time.time() - t0:.1f}s"
        )

    if "mix_bytes" in st.session_state:
        f = st.session_state["mix_fmt"]
        st.success("✅ Mix ready · " + st.session_state["mix_info"])
        st.area_chart(st.session_state["mix_env"], height=120, color="#2b8a3e")
        st.audio(st.session_state["mix_bytes"], format=f"audio/{'mpeg' if f == 'mp3' else 'wav'}")
        st.download_button(
            f"⬇ Download mixed {f.upper()}",
            st.session_state["mix_bytes"],
            file_name=f"mixed-music-{time.strftime('%Y%m%d-%H%M%S')}.{f}",
            mime="audio/mpeg" if f == "mp3" else "audio/wav",
            type="primary",
        )


# ───────────────────────── menu ─────────────────────────
PAGES = {"🎹 Instrument Studio": studio_page, "🎛 MP3 Mixer": mixer_page}
with st.sidebar:
    st.markdown("## 🎵 AI Music Studio")
    choice = st.radio("Menu", list(PAGES), label_visibility="collapsed")
    st.divider()
    st.caption("**Workflow**\n\n1. 🎹 Compose and export MP3s in the studio\n2. 🎛 Upload them in the mixer\n3. ⬇ Download one mixed MP3")
PAGES[choice]()
