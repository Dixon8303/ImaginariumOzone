"""Video production: script in, vertical MP4 out.

Each beat becomes one segment: a plate with slow motion, the beat's
on-screen line, timed captions and the narration. Segments are joined
without re-encoding. The plate is a real image when one exists for the
property (`visual_assets/<property>/`), a ComfyUI render when that adapter
is switched on, and otherwise a typographic plate in the property's palette.

Pillow draws; ffmpeg encodes. Both already exist on the production Mac.
"""

from __future__ import annotations

import json
import random
import re
import shutil
import subprocess
from pathlib import Path

from . import comfy, config, creative, db
from .jobs import Blocked, Retry

CAPTION_WORDS = 5
PAD_SEC = 0.25
NARRATED_FORMATS = creative.NARRATED_FORMATS
IMAGE_TYPES = (".png", ".jpg", ".jpeg", ".webp")


def _run(cmd: list, timeout: int = 900) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout)
    except subprocess.TimeoutExpired:
        raise Retry("timed out: " + " ".join(cmd[:3]))


def have_ffmpeg() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def probe(path) -> dict:
    out = _run(["ffprobe", "-v", "error", "-print_format", "json",
                "-show_streams", "-show_format", str(path)], 60)
    if out.returncode:
        return {}
    data = json.loads(out.stdout or "{}")
    info = {"duration": float(data.get("format", {}).get("duration", 0) or 0),
            "size": int(data.get("format", {}).get("size", 0) or 0),
            "video": None, "audio": None}
    for s in data.get("streams", []):
        if s.get("codec_type") == "video" and not info["video"]:
            info["video"] = {"w": s.get("width"), "h": s.get("height"),
                             "codec": s.get("codec_name")}
        if s.get("codec_type") == "audio" and not info["audio"]:
            info["audio"] = {"codec": s.get("codec_name")}
    return info


# --- drawing ----------------------------------------------------------------

def _font(size: int):
    from PIL import ImageFont
    for p in config.fonts():
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, size)
            except OSError:
                continue
    raise Blocked("no usable font found; set EAT_ENGINE_FONTS to a .ttf path")


def _rgb(hex_color: str, fallback=(20, 20, 20)):
    m = re.fullmatch(r"#?([0-9a-fA-F]{6})", hex_color or "")
    if not m:
        return fallback
    v = m.group(1)
    return tuple(int(v[i:i + 2], 16) for i in (0, 2, 4))


def _wrap(draw, text: str, font, max_w: int) -> list:
    lines, cur = [], ""
    for word in text.split():
        trial = (cur + " " + word).strip()
        if draw.textlength(trial, font=font) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def _draw_block(img, text: str, size: int, y_center: int, fill, stroke,
                box=None, max_w: int = None):
    """Centered, wrapped text with an outline so it reads over any plate."""
    from PIL import ImageDraw
    draw = ImageDraw.Draw(img)
    max_w = max_w or int(img.width * 0.84)
    font = _font(size)
    lines = _wrap(draw, text, font, max_w)
    while len(lines) > 4 and size > 40:
        size -= 8
        font = _font(size)
        lines = _wrap(draw, text, font, max_w)
    line_h = int(size * 1.22)
    total = line_h * len(lines)
    y = y_center - total // 2
    if box:
        widest = max(draw.textlength(ln, font=font) for ln in lines)
        pad = int(size * 0.45)
        draw.rounded_rectangle(
            [(img.width - widest) // 2 - pad, y - pad // 2,
             (img.width + widest) // 2 + pad, y + total + pad // 2],
            radius=pad // 2, fill=box)
    for ln in lines:
        w = draw.textlength(ln, font=font)
        draw.text(((img.width - w) // 2, y), ln, font=font, fill=fill,
                  stroke_width=max(2, size // 22), stroke_fill=stroke)
        y += line_h


def typographic_plate(palette: dict, label: str, seed: int, out: Path) -> Path:
    """A plate in the property's colors: gradient, grain, a rule, the name."""
    from PIL import Image, ImageDraw
    w, h = int(config.VIDEO_W * 1.2), int(config.VIDEO_H * 1.2)
    top, bottom = _rgb(palette.get("bg")), _rgb(palette.get("panel"), (40, 40, 40))
    accent = _rgb(palette.get("accent"), (220, 160, 40))
    img = Image.new("RGB", (w, h), top)
    draw = ImageDraw.Draw(img)
    for y in range(h):
        t = y / (h - 1)
        draw.line([(0, y), (w, y)], fill=tuple(
            int(top[i] + (bottom[i] - top[i]) * t) for i in range(3)))
    rng = random.Random(seed)
    for _ in range(2600):  # fine grain, so the plate is not a flat gradient
        x, y = rng.randrange(w), rng.randrange(h)
        d = rng.choice((-10, 10))
        r, g, b = img.getpixel((x, y))
        img.putpixel((x, y), (max(0, min(255, r + d)), max(0, min(255, g + d)),
                              max(0, min(255, b + d))))
    # An off-center accent block that the slow zoom gives some movement to.
    # It sits in the middle band, clear of the headline above and the
    # captions below at every point of the zoom.
    bx = rng.randrange(int(w * 0.08), int(w * 0.5))
    by = rng.randrange(int(h * 0.47), int(h * 0.55))
    draw.rectangle([bx, by, bx + int(w * 0.34), by + 14], fill=accent)
    if label:
        font = _font(40)
        tw = draw.textlength(label.upper(), font=font)
        draw.text(((w - tw) // 2, int(h * 0.9)), label.upper(), font=font,
                  fill=accent)
    img.save(out)
    return out


def fit_plate(src: Path, out: Path) -> Path:
    """Crop any image to a 9:16 plate with room for the zoom."""
    from PIL import Image
    w, h = int(config.VIDEO_W * 1.2), int(config.VIDEO_H * 1.2)
    img = Image.open(src).convert("RGB")
    scale = max(w / img.width, h / img.height)
    img = img.resize((int(img.width * scale) + 1, int(img.height * scale) + 1))
    left, top = (img.width - w) // 2, (img.height - h) // 2
    img.crop((left, top, left + w, top + h)).save(out)
    return out


def overlay(text: str, kind: str, palette: dict, out: Path) -> Path:
    """A transparent frame carrying one line of text."""
    from PIL import Image
    img = Image.new("RGBA", (config.VIDEO_W, config.VIDEO_H), (0, 0, 0, 0))
    ink = _rgb(palette.get("text"), (250, 250, 250)) + (255,)
    dark = _rgb(palette.get("bg"), (10, 10, 10))
    if kind == "headline":
        _draw_block(img, text, 116, int(config.VIDEO_H * 0.30), ink, dark + (255,))
    else:  # caption, kept clear of the platform's bottom controls
        _draw_block(img, text, 66, int(config.VIDEO_H * 0.68), ink,
                    dark + (255,), box=dark + (190,))
    img.save(out)
    return out


# --- voice ------------------------------------------------------------------

def speak(text: str, out_wav: Path, voice: str = "") -> bool:
    """Narration for one beat. True when an audio file was written."""
    txt = out_wav.with_suffix(".txt")
    txt.write_text(text, encoding="utf-8")
    provider = config.voice_provider()
    if provider == "voicestudio":
        # Never falls through to another voice: a render in the wrong voice
        # is worse than a render that waits.
        from . import voicestudio
        return voicestudio.speak(text, out_wav, voice)
    template = config.voice_cmd()
    if template:
        # Paths are quoted by the template's author; the engine home may sit
        # on a volume with a space in its name.
        cmd = template.format(text_file=str(txt), out_file=str(out_wav),
                              voice=voice or config.voice_name())
        res = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                             timeout=config.VOICE_TIMEOUT_SEC)
        if res.returncode or not out_wav.exists():
            raise Retry("voice command failed: " + (res.stderr or "")[-300:])
        return True
    if shutil.which("say"):  # macOS fallback
        aiff = out_wav.with_suffix(".aiff")
        res = _run(["say", "-o", str(aiff), "-f", str(txt)], 300)
        if res.returncode == 0 and aiff.exists():
            _run(["ffmpeg", "-y", "-i", str(aiff), str(out_wav)], 120)
            return out_wav.exists()
    return False


# --- assembly ---------------------------------------------------------------

def _chunks(text: str) -> list:
    words = text.split()
    return [" ".join(words[i:i + CAPTION_WORDS])
            for i in range(0, len(words), CAPTION_WORDS)]


def _segment(plate: Path, headline: Path, captions: list, audio, dur: float,
             zoom_in: bool, out: Path) -> None:
    frames = max(1, int(round(dur * config.VIDEO_FPS)))
    z = ("1+0.10*on/%d" if zoom_in else "1.10-0.10*on/%d") % frames
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-framerate",
           str(config.VIDEO_FPS), "-loop", "1", "-t", "%.3f" % dur,
           "-i", str(plate), "-i", str(headline)]
    for cap, _a, _b in captions:
        cmd += ["-i", str(cap)]
    if audio:
        cmd += ["-i", str(audio)]
    else:
        cmd += ["-f", "lavfi", "-t", "%.3f" % dur, "-i",
                "anullsrc=r=44100:cl=stereo"]
    graph = ["[0:v]zoompan=z='%s':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
             ":d=1:s=%dx%d:fps=%d[bg]" % (z, config.VIDEO_W, config.VIDEO_H,
                                          config.VIDEO_FPS),
             "[bg][1:v]overlay=0:0[v0]"]
    last = "v0"
    for i, (_cap, a, b) in enumerate(captions):
        graph.append("[%s][%d:v]overlay=0:0:enable='between(t,%.3f,%.3f)'[v%d]"
                     % (last, i + 2, a, b, i + 1))
        last = "v%d" % (i + 1)
    a_idx = len(captions) + 2
    graph.append("[%d:a]aresample=44100,apad[a]" % a_idx)
    cmd += ["-filter_complex", ";".join(graph), "-map", "[%s]" % last,
            "-map", "[a]", "-t", "%.3f" % dur, "-r", str(config.VIDEO_FPS),
            "-c:v", "libx264", "-preset", "medium", "-crf", "20",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-ac", "2",
            "-ar", "44100", str(out)]
    res = _run(cmd)
    if res.returncode or not out.exists():
        raise Retry("ffmpeg segment failed: " + (res.stderr or "")[-400:])


def _plates_for(con, c, beats: list, work: Path, palette: dict,
                label: str) -> tuple:
    """One plate per beat and whether any came from an AI image model."""
    folder = config.path("visual_assets") / c["property_id"]
    folder.mkdir(parents=True, exist_ok=True)
    stock = sorted(p for p in folder.iterdir()
                   if p.suffix.lower() in IMAGE_TYPES)
    plates, used_ai = [], False
    for i, beat in enumerate(beats):
        out = work / ("plate_%02d.png" % i)
        made = None
        if comfy.enabled():
            made = comfy.generate(con, c["property_id"],
                                  str(beat.get("visual", "")),
                                  seed=c["id"] * 100 + i,
                                  out=work / ("comfy_%02d.png" % i))
        if made:
            fit_plate(made, out)
            used_ai = True
        elif stock:
            fit_plate(stock[(c["id"] + i) % len(stock)], out)
        else:
            typographic_plate(palette, label, c["id"] * 100 + i, out)
        plates.append(out)
    return plates, used_ai


def free_disk_gb(path) -> float:
    usage = shutil.disk_usage(str(path))
    return usage.free / 1e9


def render(con, content_id: int) -> dict:
    c = con.execute("SELECT * FROM content WHERE id=?", (content_id,)).fetchone()
    if c["state"] != "approved":
        raise Blocked("content %s is %s, not approved" % (content_id, c["state"]))
    if not have_ffmpeg():
        raise Blocked("ffmpeg and ffprobe are not on the PATH")
    try:
        import PIL  # noqa: F401
    except ImportError:
        raise Blocked("Pillow is not installed in this Python")
    out_dir = config.path("rendered_videos") / c["property_id"]
    out_dir.mkdir(parents=True, exist_ok=True)
    need = float(config.env("EAT_ENGINE_MIN_FREE_GB") or config.MIN_FREE_DISK_GB)
    if free_disk_gb(out_dir) < need:
        raise Retry("free disk is under %.0f GB; not rendering" % need)

    script = db.unj(c["script"], {})
    beats = [b for b in script.get("beats", []) if isinstance(b, dict)]
    prop = con.execute("SELECT * FROM properties WHERE id=?",
                       (c["property_id"],)).fetchone()
    palette = db.unj(prop["palette"], {})
    work = config.path("video_projects") / ("content_%05d" % content_id)
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)

    plates, used_ai = _plates_for(con, c, beats, work, palette, prop["name"])
    segments, voiced, timeline, t0 = [], 0, [], 0.0
    first_text = str((script.get("first_frame") or {}).get("text", ""))
    for i, beat in enumerate(beats):
        narration = " ".join(str(beat.get("narration", "")).split())
        wav = work / ("voice_%02d.wav" % i)
        has_voice = False
        if narration and c["format"] in NARRATED_FORMATS:
            has_voice = speak(narration, wav)
        if has_voice:
            voiced += 1
            dur = probe(wav).get("duration", 0) + PAD_SEC
        else:
            dur = float(beat.get("seconds") or 0) or max(
                2.0, len(narration.split()) / config.WORDS_PER_SECOND)
        dur = max(1.5, dur)
        head_text = first_text if i == 0 and first_text else str(
            beat.get("on_screen", ""))
        head = overlay(head_text, "headline", palette,
                       work / ("head_%02d.png" % i))
        caps, chunks = [], _chunks(narration)
        total_words = max(1, len(narration.split()))
        at = 0.0
        for k, chunk in enumerate(chunks):
            span = dur * len(chunk.split()) / total_words
            png = overlay(chunk, "caption", palette,
                          work / ("cap_%02d_%02d.png" % (i, k)))
            caps.append((png, at, min(dur, at + span)))
            at += span
        seg = work / ("seg_%02d.mp4" % i)
        _segment(plates[i], head, caps, wav if has_voice else None, dur,
                 i % 2 == 0, seg)
        segments.append(seg)
        timeline.append({"beat": i, "role": beat.get("role"), "start": round(t0, 2),
                         "seconds": round(dur, 2), "captions": len(caps),
                         "voice": has_voice})
        t0 += dur

    listing = work / "segments.txt"
    listing.write_text("".join("file '%s'\n" % s.as_posix() for s in segments),
                       encoding="utf-8")
    final = out_dir / ("content_%05d.mp4" % content_id)
    res = _run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe",
                "0", "-i", str(listing), "-c", "copy", "-movflags",
                "+faststart", str(final)])
    if res.returncode or not final.exists():
        raise Retry("ffmpeg join failed: " + (res.stderr or "")[-400:])
    cover = out_dir / ("content_%05d_cover.jpg" % content_id)
    _run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(final), "-frames:v",
          "1", "-q:v", "3", str(cover)], 120)
    (work / "timeline.json").write_text(db.j({
        "beats": timeline, "voiced_beats": voiced, "ai_imagery": used_ai,
        "synthetic_voice": voiced > 0}), encoding="utf-8")
    # Synthetic voice or generated imagery must be declared to the platform.
    creative.set_state(con, content_id, "rendered", video_path=str(final),
                       ai_generated=int(used_ai or voiced > 0))
    return {"content": content_id, "video": str(final),
            "seconds": round(t0, 1), "voiced_beats": voiced}


def quality_control(con, content_id: int) -> dict:
    """§15 stage 7, on the finished file. Measured, not judged."""
    c = con.execute("SELECT * FROM content WHERE id=?", (content_id,)).fetchone()
    if c["state"] != "rendered":
        raise Blocked("content %s is %s, not rendered" % (content_id, c["state"]))
    info = probe(c["video_path"]) if c["video_path"] else {}
    work = config.path("video_projects") / ("content_%05d" % content_id)
    timeline = db.unj((work / "timeline.json").read_text("utf-8"), {}) \
        if (work / "timeline.json").exists() else {}
    lo, hi = config.LENGTH_BUCKETS.get(c["length_bucket"], (20, 35))
    checks = []

    def add(name, ok, detail=""):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    v = info.get("video") or {}
    add("file exists and decodes", bool(v), c["video_path"])
    add("vertical 1080x1920", v.get("w") == config.VIDEO_W
        and v.get("h") == config.VIDEO_H, "%sx%s" % (v.get("w"), v.get("h")))
    add("audio track present", bool(info.get("audio")))
    dur = info.get("duration", 0)
    add("duration in bucket", lo - 4 <= dur <= hi + 6,
        "%.1f s against %d-%d s" % (dur, lo, hi))
    add("file size plausible", info.get("size", 0) > 60_000,
        "%d bytes" % info.get("size", 0))
    beats = timeline.get("beats", [])
    add("captions on every narrated beat",
        bool(beats) and all(b["captions"] > 0 for b in beats))
    if c["format"] in NARRATED_FORMATS:
        add("narration on every beat",
            bool(beats) and all(b["voice"] for b in beats),
            "voiced %s of %s" % (timeline.get("voiced_beats"), len(beats)))
    cover = Path(c["video_path"]).with_name(
        "content_%05d_cover.jpg" % content_id) if c["video_path"] else None
    blank = True
    if cover and cover.exists():
        from PIL import Image, ImageStat
        stat = ImageStat.Stat(Image.open(cover).convert("L"))
        blank = stat.stddev[0] < 6
    add("first frame is not blank", not blank)

    failed = [k for k in checks if not k["ok"]]
    prior = db.unj(c["checks"], [])
    reason = "render checks failed: " + "; ".join(
        k["name"] + (" (" + k["detail"] + ")" if k["detail"] else "")
        for k in failed) if failed else ""
    creative.set_state(con, content_id, "ready" if not failed else "render_failed",
                       reason, checks=db.j(prior + checks))
    return {"content": content_id, "ready": not failed,
            "failed": [k["name"] for k in failed]}
