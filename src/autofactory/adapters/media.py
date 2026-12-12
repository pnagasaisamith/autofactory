"""Media tooling: headless-Chrome frames, text-to-speech, ffmpeg assembly and probing.

Chrome:   needs a Chrome/Chromium install (FACTORY_CHROME overrides the path). Free.
ffmpeg:   the binary bundled with imageio-ffmpeg (no system ffmpeg needed). Free.
TTS:      FACTORY_TTS=sapi (default): offline Windows voices, free, stock voices only.
          FACTORY_TTS=edge: edge-tts, free but sends the narration text to Microsoft's service; NOT TESTED here.
          owner_voice: the owner's authorised voice clone. NOT CONFIGURED: the GPT-SoVITS package is not touched or
          used by this code. Stock voices are a labelled fallback, never presented as the owner's voice.
Failure modes: Chrome/ffmpeg missing -> BlockedError (stage BLOCKED with the reason); TTS failure -> falls back to the
          next provider and records why.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import wave
from pathlib import Path

from ..agents import BlockedError
from ..models import MediaProbe

POWERSHELL = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
CHROME_PATHS = [r"C:\Program Files\Google\Chrome\Application\chrome.exe", r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"]
VOICE_PREFERENCE = ["Microsoft Zira Desktop", "Microsoft David Desktop", "Microsoft Hazel Desktop"]


def ffmpeg_exe() -> str:
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as e:  # noqa: BLE001
        raise BlockedError("ffmpeg is not available (pip install imageio-ffmpeg)") from e


def chrome_exe() -> str:
    for c in [os.environ.get("FACTORY_CHROME", ""), *CHROME_PATHS, shutil.which("chrome") or ""]:
        if c and Path(c).is_file():
            return c
    raise BlockedError("Chrome is not installed; needed to render video frames")


def screenshot(html: Path, png: Path, width: int, height: int, workdir: Path) -> None:
    prof = workdir / "chrome-profile"
    r = subprocess.run(
        [chrome_exe(), "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run", f"--user-data-dir={prof}",
         f"--window-size={width},{height}", f"--screenshot={png}", html.as_uri()],
        capture_output=True, text=True, timeout=90,
    )
    shutil.rmtree(prof, ignore_errors=True)
    if r.returncode != 0 or not png.is_file() or png.stat().st_size < 1000:
        raise RuntimeError("Chrome failed to render a frame: " + r.stderr[-200:])


def run_ffmpeg(*args: str, timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run([ffmpeg_exe(), "-hide_banner", "-y", *args], capture_output=True, text=True, timeout=timeout)


# ---------------- text to speech ----------------


def _sapi(text: str, wav: Path) -> dict:
    txt = wav.with_suffix(".txt")
    txt.write_text(text, encoding="utf-8")
    names = ", ".join(f"'{v}'" for v in VOICE_PREFERENCE)
    ps = (
        "Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$picked = $null; foreach ($n in @({names})) {{ try {{ $s.SelectVoice($n); $picked = $n; break }} catch {{}} }}; "
        f"$s.SetOutputToWaveFile('{wav}'); $s.Speak((Get-Content -Raw -Encoding UTF8 '{txt}')); $s.Dispose(); Write-Output $picked"
    )
    r = subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True, text=True, timeout=120)
    txt.unlink(missing_ok=True)
    if r.returncode != 0 or not wav.is_file() or wav.stat().st_size < 1000:
        raise RuntimeError("Windows speech synthesis failed: " + r.stderr[-200:])
    return {"provider": "sapi", "voice": r.stdout.strip() or "default", "is_owner_voice": False}


def _edge(text: str, wav: Path) -> dict:  # pragma: no cover - needs network, not tested here
    import asyncio

    import edge_tts

    mp3 = wav.with_suffix(".mp3")
    asyncio.run(edge_tts.Communicate(text, "en-IN-NeerjaNeural").save(str(mp3)))
    r = run_ffmpeg("-i", str(mp3), str(wav))
    if r.returncode != 0:
        raise RuntimeError("could not convert edge-tts audio")
    return {"provider": "edge", "voice": "en-IN-NeerjaNeural", "is_owner_voice": False}


def synthesize(text: str, wav: Path, preferred: str) -> dict:
    """Try providers in order. The owner's voice is only ever used if it is configured (it is not)."""
    notes = []
    if preferred == "owner_voice":
        notes.append("owner_voice requested but NOT CONFIGURED; used a stock voice instead")
        preferred = "sapi"
    order = [preferred] + [p for p in ("sapi", "edge") if p != preferred and p != "edge"]  # edge only if asked for explicitly
    for p in order:
        try:
            info = (_sapi if p == "sapi" else _edge)(text, wav)
            info["notes"] = notes
            return info
        except Exception as e:  # noqa: BLE001
            notes.append(f"{p} failed: {str(e)[:120]}")
    raise BlockedError("no text-to-speech provider worked: " + "; ".join(notes))


def audio_seconds(path: Path) -> float:
    try:
        with wave.open(str(path)) as w:
            return w.getnframes() / w.getframerate()
    except wave.Error:
        r = run_ffmpeg("-i", str(path), "-f", "null", "-")
        m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", r.stderr)
        return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else 0.0


# ---------------- probing / QC ----------------


def probe_video(path: Path) -> MediaProbe:
    info = run_ffmpeg("-i", str(path), "-f", "null", "-").stderr
    size = re.search(r"Video:.*?, (\d{2,5})x(\d{2,5})", info)
    fps = re.search(r"([\d.]+) fps", info)
    dur = re.search(r"Duration: (\d+):(\d+):([\d.]+)", info)
    seconds = int(dur[1]) * 3600 + int(dur[2]) * 60 + float(dur[3]) if dur else 0.0
    has_audio = bool(re.search(r"Stream #\d+:\d+.*Audio:", info))
    mean = None
    silence_ratio = None
    if has_audio:
        vol = run_ffmpeg("-i", str(path), "-af", "volumedetect", "-vn", "-f", "null", "-").stderr
        m = re.search(r"mean_volume: (-?[\d.]+) dB", vol)
        mean = float(m[1]) if m else None
        sil = run_ffmpeg("-i", str(path), "-af", "silencedetect=n=-45dB:d=0.7", "-vn", "-f", "null", "-").stderr
        silent = sum(float(x) for x in re.findall(r"silence_duration: ([\d.]+)", sil))
        silence_ratio = round(silent / seconds, 3) if seconds else None
    black = run_ffmpeg("-i", str(path), "-vf", "blackdetect=d=0.5:pix_th=0.08", "-an", "-f", "null", "-").stderr
    return MediaProbe(
        width=int(size[1]) if size else 0, height=int(size[2]) if size else 0, fps=float(fps[1]) if fps else 0.0,
        duration_s=round(seconds, 2), has_audio=has_audio, mean_volume_db=mean, black_frames=len(re.findall(r"black_start", black)),
        silence_ratio=silence_ratio, size_bytes=path.stat().st_size,
    )
