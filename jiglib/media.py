"""Local editing and independent movie measurements. No network, model, or renderer access."""

import hashlib
import json
import os
import shutil
import tempfile
from fractions import Fraction
from pathlib import Path

from . import runtime
from .project import VIDEO_FORMATS, delivered, file_digest, video_sheets

FPS = 24
SAMPLES = 12
SAMPLE_BYTES = 160 * 90 * 3
THUMB = "scale=160:90:force_original_aspect_ratio=decrease:flags=area,pad=160:90:(ow-iw)/2:(oh-ih)/2"
SHOTS_PER_SHEET = 60
MEASURE = 2  # bump whenever measure() changes what it accepts or reports


class MediaError(Exception):
    """Safe, actionable diagnostics, without tool output or credentials."""


def ffmpeg(root=None):
    # Never execute a binary from an uploaded project (including the Windows cwd search).
    name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    resolved_root = Path(root).resolve() if root else None
    for folder in os.get_exec_path():
        path = Path(folder) / name
        if path.is_absolute() and path.is_file() and os.access(path, os.X_OK):
            if resolved_root is None or not path.resolve().is_relative_to(resolved_root):
                return str(path.resolve())
    raise MediaError("FFmpeg is required for movies. Install it on the runner's PATH outside the project.")


def convert(exe, folder, args, purpose, *, seconds=0, consume=None):
    # -y: FFmpeg 7 exits 0 when it refuses to overwrite, which would silently reuse stale output in our private folders.
    cmd = [exe, "-nostdin", "-y", "-hide_banner", "-v", "error", "-xerror", "-filter_threads", "2", "-threads", "2", *args]
    rc, _ = runtime.run(cmd, folder, max(120, int(seconds * 3)), on_line=consume)
    if rc != 0:
        reason = "timed out or interrupted" if rc is None else "failed; check the file, codecs and audio streams"
        raise MediaError(f"FFmpeg {purpose} {reason}.")


class Decoded:
    """Accumulate the time base and decoded packets, not a transcript or a movie in memory."""

    def __init__(self):
        self.tick = [0.0, 0.0]
        self.end = [0, 0]
        self.size = ""
        self.frames = self.sound = 0
        self.distinct = set()

    def consume(self, line):
        line = line.strip()
        if line.startswith("#dimensions 0: "):
            self.size = line.split()[-1]
        elif line.startswith(("#tb 0: ", "#tb 1: ")):
            self.tick[int(line[4])] = float(Fraction(line.split()[-1]))
        elif line.startswith(("0,", "1,")):
            fields = line.split(",")
            stream, pts, duration, size = (int(fields[i]) for i in (0, 2, 3, 4))
            if duration <= 0 or size <= 0 or not self.tick[stream] or abs(pts - self.end[stream]) * self.tick[stream] > 0.08:
                raise MediaError("Missing decoded data or discontinuous timestamps.")
            self.end[stream] = pts + duration
            checksum = int(fields[5], 16)
            if stream == 0:
                self.frames += 1
                if len(self.distinct) < 256:
                    self.distinct.add(checksum)
            elif checksum:  # framecrc of all-zero signed PCM is zero
                self.sound += duration

    def verify(self, spec, cut):
        width, height = spec["width"], spec["height"]
        if self.size != f"{width}x{height}":
            raise MediaError(f"Decoded {self.size or 'no video'}, expected {width}x{height}.")
        seconds, audio = (n * t for n, t in zip(self.end, self.tick))
        if self.frames < 2 or seconds <= 0 or len(self.distinct) < min(8, max(2, self.frames // 4)):
            raise MediaError("Too few different decoded video frames.")
        fps = self.frames / seconds
        if cut is not None:
            if self.frames < cut or abs(fps - FPS) > 0.01:
                raise MediaError(f"Expected at least {cut} source frames at {FPS} fps, got {self.frames} at {fps:.3f}.")
        elif abs(seconds - spec["seconds"]) > min(0.05, 1 / fps) + 0.0001:
            raise MediaError(f"Decoded {seconds:.3f}s; expected {spec['seconds']}s.")
        if spec["audio"] and (not audio or abs(audio - seconds) > 0.1 or not self.sound and cut is None):
            raise MediaError("Required soundtrack is absent, silent or does not span the movie.")
        if cut is None and not spec["audio"] and self.tick[1]:
            raise MediaError("A movie requested without audio still has an audio stream.")
        return dict(width=width, height=height, seconds=round(seconds, 4), fps=round(fps, 4), frames=self.frames, audio=bool(audio))


def check_samples(path):
    # Small changes due to compression of a still don't count as visible motion.
    with path.open("rb") as src:
        frames = [src.read(SAMPLE_BYTES) for _ in range(SAMPLES)]
    first = frames[0]
    if (len(frames[-1]) != SAMPLE_BYTES or not any(max(f) - min(f) > 16 for f in frames)
            or not any(sum(abs(a - b) >= 12 for a, b in zip(first[::7], f[::7])) >= 20 for f in frames[1:])):
        raise MediaError("Incomplete, blank or static movie samples; inspect the actual motion.")


def measure(exe, path, spec, *, sheet=None, cut=None):
    """Decode every frame and the first audio stream; also sample a bounded 4×3 review sheet."""
    digest = file_digest(path).hex()
    data = Decoded()
    demux = VIDEO_FORMATS[path.suffix.lower()]
    seconds = spec["seconds"]
    # round=up: tile k is the frame at k*seconds/12 (within one frame), as the scope tells reviewers; the default is half a tile later.
    rate = f"fps={SAMPLES}/{seconds:.8f}:round=up,{THUMB}"
    with tempfile.TemporaryDirectory(prefix="decode-", dir=sheet.parent if sheet else None) as tmp:
        folder = Path(tmp)
        convert(exe, folder, ["-protocol_whitelist", "file", "-f", demux, "-i", str(path), "-map", "0:V:0", "-map", "0:a:0?",
                "-c:v", "rawvideo", "-pix_fmt", "yuv420p", "-threads:v", "1", "-c:a", "pcm_s16le", "-ar", "48000",
                "-ac", "2", "-f", "framecrc", "-", "-map", "0:V:0", "-vf", rate, "-pix_fmt", "rgb24", "-frames:v", str(SAMPLES),
                "-c:v", "rawvideo", "-threads:v", "1", "-f", "rawvideo", "samples.rgb"], "decode", seconds=seconds, consume=data.consume)
        result = data.verify(spec, cut)
        check_samples(folder / "samples.rgb")
        if file_digest(path).hex() != digest:
            raise MediaError("Movie changed during decode. Recheck the new bytes.")
        result["sha256"] = digest
        if sheet:
            convert(exe, folder, ["-f", "rawvideo", "-pixel_format", "rgb24", "-video_size", "160x90", "-i", "samples.rgb",
                    "-vf", "tile=4x3", "-frames:v", "1", "-threads:v", "1", "-update", "1", "sheet.png"], "review sheet")
            image = folder / "sheet.png"
            result["sheet"] = file_digest(image).hex()
            image.replace(sheet)
        return result


def measured(exe, path, spec, sheet):
    """Reuse a full decode of identical bytes, so a long series is not decoded again on every check."""
    digest = file_digest(path).hex()
    key = hashlib.sha256(json.dumps([MEASURE, SAMPLES, digest, spec], sort_keys=True).encode()).hexdigest()
    cache = runtime.HOME / "run" / f"movie-{key}.json"
    image = cache.with_suffix(".png")
    known = runtime.load(cache, {})
    if known.get("sha256") == digest and image.is_file() and file_digest(image).hex() == known.get("sheet"):
        shutil.copyfile(image, sheet)
        return known
    result = measure(exe, path, spec, sheet=sheet)
    image.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    shutil.copyfile(sheet, image)
    runtime.private(cache, json.dumps(result))
    return result


def video_result(root, doc):
    results, seen = {}, set()
    for name, relative in video_sheets(doc).items():
        if not delivered(root, name):
            continue  # _deliverables blocks final acceptance, not the audit of a pilot
        try:
            sheet = root / relative
            if sheet.parent.resolve() != sheet.parent:
                raise MediaError("Use a real .jig/frames directory, not a link.")
            sheet.parent.mkdir(exist_ok=True)
            result = measured(ffmpeg(root), root / name, doc["videos"][name], sheet)
            if result["sheet"] in seen:
                raise MediaError("Identical sampled footage in another movie; check for a duplicate episode.")
            seen.add(result["sheet"])
            results[name] = result
        except MediaError as e:
            return False, f"{name}: {e}"
        except (OSError, ValueError, IndexError, ArithmeticError, RuntimeError):
            return False, f"{name}: cannot verify decoded media or write its review sheet."
    if results:
        return True, json.dumps(results, ensure_ascii=False, sort_keys=True)
    return None


def assemble(exe, folder, shots, spec):
    """Normalize precise video and PCM cuts. Encode AAC only once to avoid per-shot delay."""
    entries = []
    for i, (clip, frames) in enumerate(shots):
        segment = f"{i}.nut"
        audio = ["-map", "0:a:0", "-af", f"aresample=48000,atrim=end_sample={frames * 48000 // FPS},asetpts=PTS-STARTPTS",
                 "-ac", "2", "-c:a", "pcm_s16le"] if spec["audio"] else ["-an"]
        convert(exe, folder, ["-protocol_whitelist", "file", "-f", "mov", "-i", str(clip), "-map", "0:V:0", "-vf",
                f"fps={FPS},trim=end_frame={frames},setpts=PTS-STARTPTS", "-c:v", "libx264", "-threads:v", "2", "-bf", "0",
                "-pix_fmt", "yuv420p", *audio, segment], f"cut {i+1}")
        entries.append(f"file {segment}\nduration {frames / FPS:.9f}\n")
    (folder / "cuts.txt").write_text("".join(entries), encoding="ascii")
    convert(exe, folder, ["-protocol_whitelist", "file", "-f", "concat", "-safe", "1", "-i", "cuts.txt", "-c:v", "copy",
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "movie.mp4"], "assembly", seconds=spec["seconds"])
    movie = folder / "movie.mp4"
    facts = measure(exe, movie, spec)
    if facts["frames"] != round(spec["seconds"] * FPS) or facts["fps"] != FPS:
        raise MediaError("Frame count or playback rate changed during assembly.")
    return movie, facts["sha256"]


def shot_sheets(exe, folder, clips):
    """The middle frame of every kept shot, row-major, so reviewers can name the shot to revise."""
    tiles = []
    for i, (clip, frames) in enumerate(clips):
        convert(exe, folder, ["-protocol_whitelist", "file", "-ss", f"{frames / 2 / FPS:.4f}", "-f", "mov", "-i", str(clip), "-map", "0:V:0",
                "-vf", THUMB, "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "tile.rgb"], f"shot {i + 1} thumbnail")
        tile = (folder / "tile.rgb").read_bytes()
        if len(tile) != SAMPLE_BYTES:
            raise MediaError(f"Shot {i + 1} has no decodable middle frame.")
        tiles.append(tile)
    sheets = []
    for start in range(0, len(tiles), SHOTS_PER_SHEET):
        chunk = tiles[start:start + SHOTS_PER_SHEET]
        columns = min(10, len(chunk))
        rows = -(-len(chunk) // columns)
        (folder / "tiles.rgb").write_bytes(b"".join(chunk) + bytes(SAMPLE_BYTES * (columns * rows - len(chunk))))
        image = folder / f"shots-{len(sheets) + 1}.png"
        convert(exe, folder, ["-f", "rawvideo", "-pixel_format", "rgb24", "-video_size", "160x90", "-i", "tiles.rgb",
                "-vf", f"tile={columns}x{rows}", "-frames:v", "1", "-update", "1", image.name], "shot sheet")
        sheets.append(image)
    return sheets
