"""Maker-only ComfyUI media batches. Pin the timeline, resume remote jobs and publish whole movies."""

import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import comfy, media, runtime
from .comfy import GatewayError, fingerprint
from .media import FPS, MediaError
from .project import approved_plan, delivered, delivery_path, file_digest, original_files, render_enabled, render_refs, video_issue

PLAN = "video-plan.json"
REQUEST = ".jig/render"
ID = re.compile(r"[a-zA-Z0-9_-]{1,64}")
FINAL = (400, 401, 403, 404, 405, 413, 415, 422)  # the request itself is wrong or unauthorized: waiting cannot help
BUSY = (429, 503)  # refused before queue admission


def inputs(shot):
    if "first" in shot:
        return [shot[n] for n in ("first", "last") if n in shot]
    return shot.get("refs") or []


def validate_entry(entry, fields):
    if (not isinstance(entry, dict) or entry.keys() - fields - {"prompt", "seed"}
            or not isinstance(entry.get("prompt"), str) or not entry["prompt"].strip() or len(entry["prompt"]) > 8000
            or type(entry.get("seed")) is not int or not 0 <= entry["seed"] < 2**63):
        raise MediaError("Each shot or image needs a prompt (1–8000 characters), a nonnegative integer seed and only supported fields.")


def timeline(doc, plan):
    """(movies, images, specs). Optional tracks are intermediate picture files that post-production turns into deliverables.
    specs also holds the size of each still as "@id"."""
    if not isinstance(plan, dict) or plan.keys() - {"movies", "images", "tracks"}:
        raise MediaError(f"{PLAN} must be a JSON object with movies, images and optional tracks.")
    movies, images, tracks = plan.get("movies", {}), plan.get("images", {}), plan.get("tracks", {})
    specs = dict(doc.get("videos", {}))
    taken = {Path(n) for key in ("preserve_files", "source_files") for n in doc.get(key, [])} | set(map(Path, render_refs(doc))) | set(map(Path, specs))
    if not isinstance(tracks, dict):
        raise MediaError("tracks must map intermediate MP4 paths to width, height and audio.")
    for name, track in tracks.items():
        if (not delivery_path(name) or not name.lower().endswith(".mp4") or Path(name) in taken | set(map(Path, doc["deliverables"]))
                or any(p.startswith(".") for p in Path(name).parts) or not isinstance(track, dict) or set(track) != {"width", "height", "audio"}):
            raise MediaError(f"tracks: {name} must be a new, non-hidden .mp4 work file (not a deliverable, input or original) "
                             'with only width, height and audio, e.g. "work/ep01-picture.mp4":{"width":640,"height":384,"audio":true}.')
        specs[name] = {**track, "seconds": 1}
    if not isinstance(movies, dict) or movies.keys() - specs.keys() or not isinstance(images, dict) or not movies and not images:
        raise MediaError("Use a movies map of approved MP4 deliverables or declared tracks, and/or an images map of stills.")
    saved = set()
    for key, image in images.items():
        if not ID.fullmatch(key):
            raise MediaError("Use 1–64 ASCII letters, numbers, - or _ for image IDs.")
        validate_entry(image, {"width", "height", "save"})
        user = next((specs[n] for n, shots in movies.items() if isinstance(shots, list)
                     for s in shots if isinstance(s, dict) and "@" + key in inputs(s)), None)
        if "width" in image or "height" in image:
            size = {n: image.get(n) for n in ("width", "height")}
            if any(type(v) is not int or not 256 <= v <= 2048 or v % 16 for v in size.values()):
                raise MediaError(f"image {key}: width and height must be multiples of 16 from 256 to 2048.")
        elif size := user or next(iter(doc.get("videos", {}).values()), None):
            size = {n: size[n] for n in ("width", "height")}
        else:
            raise MediaError(f"image {key}: give width and height, multiples of 16 from 256 to 2048.")
        specs["@" + key] = size
        if "save" in image:
            name = image["save"]
            if (not isinstance(name, str) or not delivery_path(name) or not name.lower().endswith(".png") or Path(name) in taken | saved
                    or Path(name) in set(map(Path, tracks)) or any(p.startswith(".") for p in Path(name).parts)):
                raise MediaError(f"image {key}: save to a new, non-hidden .png project path, not an input, original, movie or another still.")
            saved.add(Path(name))
    allowed = set(render_refs(doc)) | {"@" + k for k in images}
    for name, shots in movies.items():
        if not isinstance(shots, list) or not shots:
            raise MediaError(f"Provide an ordered list of shots for {name}.")
        ids, count = set(), 0
        for shot in shots:
            validate_entry(shot, {"id", "frames", "refs", "first", "last"})
            key = shot.get("id")
            if not isinstance(key, str) or not ID.fullmatch(key) or key in ids:
                raise MediaError(f"{name}: every shot needs a unique ID (1–64 ASCII letters, digits, - or _).")
            comfy.source_frames(shot.get("frames"))
            count += shot["frames"]
            refs = inputs(shot)
            if ("first" in shot and "refs" in shot or "last" in shot and "first" not in shot or not isinstance(refs, list)
                    or len(refs) > 3 or any(not isinstance(n, str) or n not in allowed and not (n.startswith("#") and n[1:] in ids) for n in refs)):
                raise MediaError(f"{name}, {key}: use up to three refs OR first and optional last. Each is an approved render_refs path, "
                                 "@id of an image, or #id of an EARLIER shot in this movie (its last kept frame).")
            ids.add(key)
        if name in tracks:
            specs[name] = {**tracks[name], "seconds": count / FPS}
            if issue := video_issue({"kind": "video", "deliverables": [name], "videos": {name: specs[name]}, "render": True}):
                raise MediaError(issue)
            continue
        target = round(doc["videos"][name]["seconds"] * FPS)
        if count != target:
            raise MediaError(f"{name}: timeline has {count} frames, expected {target} at {FPS} fps.")
    return movies, images, {n: specs[n] for n in (*movies, *("@" + k for k in images))}


def plan_digest(root):
    path = root / PLAN
    if not delivered(root, PLAN) or path.stat().st_size > 16 << 20:
        raise MediaError(f"Write {PLAN} as an ordinary project file up to 16 MiB.")
    return file_digest(path).hex()


def save(path, **data):
    runtime.private(path, json.dumps(data, sort_keys=True))


def receipt(path):
    if not path.exists():
        return {}
    record = runtime.load(path, {})
    if not record:
        raise MediaError(f"Unreadable render receipt {path.name}; reconcile before resuming.")
    return record


def same_file(path, digest):
    return bool(digest and delivered(path.parent, path.name) and file_digest(path).hex() == digest)


class Cancelled(MediaError):
    """Another shot of this batch failed or was interrupted first."""


class Batch:
    def __init__(self, root, progress):
        self.root, self.progress = root, progress
        course = progress["course"]
        self.doc, self.binding = course["brief"], course["render"]
        self.cache = root / ".jig" / "renders"
        self.records = runtime.goal_queue(root).with_suffix(".render")
        self.status = {}
        self.used_images = {}
        self.lock, self.image_lock, self.cancel, self.keys = threading.Lock(), threading.Lock(), threading.Event(), {}
        if (self.cache.resolve() != self.cache or self.records.resolve().is_relative_to(root)
                or self.records.is_symlink() or os.environ.get("JIG_SESSION")):
            raise MediaError("Media rendering requires a runner, a private record directory outside the project and unlinked cache paths.")
        self.guard()
        self.movies, self.images, self.specs = timeline(self.doc, runtime.load(root / PLAN, {}))
        self.exe = media.ffmpeg(root)
        self.client = comfy.profile(root)
        if self.binding.get("service", self.client.identity) != self.client.identity:
            raise MediaError("ComfyUI profile changed during rendering. Reconcile the pending jobs first.")
        self.binding["service"] = self.client.identity
        self.parallel = self.client.parallel
        refs = {n for shots in self.movies.values() for shot in shots for n in inputs(shot)}
        if refs and not self.client.uploads:
            raise MediaError("Reference uploads require allow_uploads in the owner's private ComfyUI profile.")
        self.originals = original_files(root, course) or {}
        for name in refs & set(render_refs(self.doc)):
            self.reference(name)
        self.cache.mkdir(exist_ok=True, mode=0o700)

    def guard(self):
        if self.cancel.is_set():
            raise Cancelled("Render batch stopped by another shot.")
        if (runtime.STOP.is_set() or runtime.pending_goal(self.root) or self.progress.get("integrity")
                or self.binding["scope"] != self.progress["scope"] or not approved_plan(self.root, self.progress)
                or plan_digest(self.root) != self.binding["plan"]):
            raise MediaError("Render stopped: wish, approved rules or timeline changed. Reconcile the current work.")

    def announce(self, phase):
        with self.lock:
            status = {**self.status, "phase": phase}
        runtime.show(self.root, doing="Render: " + phase, since=runtime.time.time(), sid=None, checking=None,
                     render=status, checkpoint=self.progress)

    def reference(self, name):
        path = self.root / name
        if (not delivered(self.root, name) or path.stat().st_size > comfy.MAX_IMAGE or path.stat().st_nlink != 1
                or not same_file(path, self.originals.get(name))):
            raise MediaError(f"Render reference {name} must be an intact, authorized goal-start PNG/JPEG (≤16 MiB).")
        return path, self.originals[name]

    def patient(self, phase, call, retry=lambda e: e.status not in FINAL, attempts=None):
        pause = 15
        while True:
            self.guard()
            try:
                return call()
            except GatewayError as e:
                attempts = attempts - 1 if attempts else attempts
                if not retry(e) or attempts == 0:
                    raise
            self.announce(f"{phase}: renderer busy or unreachable, retrying in {pause}s")
            runtime.retry_delay(self.root, pause, stop=self.cancel)
            pause = min(pause * 2, 1800)

    def wait(self, job, record):
        misses = 0
        while True:
            state, outputs = self.patient("checking job", lambda: self.client.status(job["prompt_id"]),
                                          retry=lambda e: e.status not in (401, 403))
            if state == "success":
                return outputs
            if state == "error":
                save(record, **job, failed=True)
                raise MediaError("ComfyUI reported a failed job. Correct this shot or change its seed.")
            misses = misses + 1 if state == "not_found" else 0
            if misses >= 4:
                raise MediaError(f"Render job not found. Check {record.name} with the operator; no duplicate submitted.")
            self.announce(state)
            runtime.retry_delay(self.root, 5, stop=self.cancel)

    def asset(self, spec, graph, references=(), cut=None, kind="image"):
        key = fingerprint([self.client.identity, graph])
        with self.keys.setdefault(key, threading.Lock()):
            return self.job(key, spec, graph, references, cut, kind)

    def job(self, key, spec, graph, references, cut, kind):
        suffix = ".mp4" if cut is not None else ".png"
        output = self.cache / (key + suffix)
        record = self.records / (key + ".json")
        job = receipt(record)
        if job.get("failed"):
            raise MediaError("This render job failed. Revise its prompt, inputs or seed; don't replay it unchanged.")
        if job and not job.get("prompt_id"):
            raise MediaError(f"Render submission uncertain. Reconcile {record.name} with the operator, not a second submission.")
        if same_file(output, job.get("sha256")):
            return output, job["sha256"]
        self.announce("waiting for render slot")
        with runtime.auxiliary(self.root, render=self.parallel) as acquired:
            if not acquired:
                raise MediaError("Render interrupted.")
            self.guard()
            if not job:
                self.patient("connecting", lambda: self.client.resolve(graph))
                uploaded = []
                for path, digest in references:
                    if not same_file(path, digest) or path.stat().st_size > comfy.MAX_IMAGE:
                        raise MediaError("Reference changed before upload.")
                    with path.open("rb") as src:
                        data = src.read(comfy.MAX_IMAGE + 1)
                    if hashlib.sha256(data).hexdigest() != digest:
                        raise MediaError("Reference changed during upload preparation.")
                    uploaded.append(self.patient("uploading", lambda d=data: self.client.upload(d)))
                if uploaded:
                    self.client.apply_uploaded_refs(graph, kind, uploaded)
                job = {}

                def submit():
                    job.clear()
                    job["client_id"] = "jig-" + uuid.uuid4().hex
                    self.client.set_prefix(graph, cut is not None, job["client_id"])
                    self.announce("submitting")
                    save(record, **job)
                    try:
                        job["prompt_id"] = self.client.submit(graph, job["client_id"])
                    except GatewayError as e:
                        if e.status in FINAL + BUSY:
                            record.unlink()
                            raise
                        raise MediaError(f"Render submission uncertain. Operator must reconcile {record.name} before retrying.") from None

                self.patient("submitting", submit, retry=lambda e: e.status in BUSY)
                save(record, **job)
            outputs = self.wait(job, record)
        self.announce("downloading")
        with tempfile.TemporaryDirectory(dir=self.cache) as tmp:
            asset = Path(tmp) / ("result" + suffix)

            def fetch():
                asset.unlink(missing_ok=True)
                self.client.download(outputs, asset)

            self.patient("downloading", fetch, retry=lambda e: e.status not in (401, 403, 404), attempts=6)
            self.announce("checking source")
            if cut is None:
                media.convert(self.exe, tmp, ["-protocol_whitelist", "file", "-f", "image2", "-c:v", "png", "-i", str(asset),
                              "-frames:v", "1", "-f", "null", "-"], "reference image decode")
                digest = file_digest(asset).hex()
            else:
                source = {**spec, "seconds": self.client.frames_for(cut) / FPS}
                digest = media.measure(self.exe, asset, source, cut=cut)["sha256"]
            if job.get("sha256", digest) != digest:
                raise MediaError("ComfyUI returned different bytes for a previously verified result.")
            asset.replace(output)
            save(record, **{**job, "sha256": digest})
        return output, digest

    def ref(self, name, spec):
        if name in render_refs(self.doc):
            return self.reference(name)
        key = (name, spec["width"], spec["height"])
        with self.image_lock:
            if key not in self.used_images:
                self.used_images[key] = self.asset(spec, self.client.picture_graph(spec, self.images[name[1:]]), kind="image")
            return self.used_images[key]

    def last_frame(self, clip, frames):
        image = self.cache / f"{file_digest(clip).hex()}-{frames}.png"
        if not image.is_file():
            with tempfile.TemporaryDirectory(dir=self.cache) as tmp:
                media.convert(self.exe, tmp, ["-protocol_whitelist", "file", "-f", "mov", "-i", str(clip), "-map", "0:V:0",
                              "-vf", f"select='eq(n,{frames - 1})'", "-frames:v", "1", "-c:v", "png", "-update", "1", "last.png"],
                              "continuity frame")
                (Path(tmp) / "last.png").replace(image)
        return image, file_digest(image).hex()

    def shoot(self, name, spec, shot, earlier):
        self.guard()
        try:
            refs = []
            for n in inputs(shot):
                if n.startswith("#") and n not in render_refs(self.doc):
                    previous, frames = earlier[n[1:]]
                    refs.append(self.last_frame(previous.result()[0], frames))
                else:
                    refs.append(self.ref(n, spec))
            kind = "fl2video" if "first" in shot else "ref2video"
            graph = self.client.motion_graph(spec, shot, [digest for _, digest in refs])
            result = self.asset(spec, graph, refs, shot["frames"], kind=kind)
        except MediaError as e:
            self.cancel.set()
            if isinstance(e, Cancelled) or str(e).startswith(name + ", shot "):
                raise
            raise MediaError(f"{name}, shot {shot['id']}: {e}") from None
        except BaseException:
            self.cancel.set()
            raise
        with self.lock:
            self.status["ready"] += 1
            self.status["shot"] = shot["id"]
        return result

    def stills(self):
        folder = self.root / ".jig" / "stills"
        for key, image in self.images.items():
            self.guard()
            self.status = dict(still=key, ready=0, total=1)
            try:
                path, digest = self.ref("@" + key, self.specs["@" + key])
            except MediaError as e:
                raise MediaError(f"image {key}: {e}") from None
            folder.mkdir(exist_ok=True)
            shutil.copyfile(path, folder / f"{key}.png")
            if name := image.get("save"):
                def copy(target, source=path, result=digest):
                    shutil.copyfile(source, target)
                    return result

                self.publish(name, digest, copy)

    def publish(self, name, recipe, make):
        dest = self.root / name
        record = self.records / ("movie-" + fingerprint(name) + ".json")
        old = receipt(record)
        if dest.resolve() != dest or dest.exists() and not same_file(dest, old.get("sha256")):
            raise MediaError(f"Refusing to overwrite an original or independently edited file: {name}.")
        if recipe == old.get("recipe") and dest.exists():
            return False
        with tempfile.TemporaryDirectory(dir=self.cache) as tmp:
            target = Path(tmp) / dest.name
            digest = make(target)
            self.guard()
            if dest.resolve() != dest or dest.exists() and not same_file(dest, old.get("sha256")):
                raise MediaError(f"Destination changed while rendering: {name}.")
            dest.parent.mkdir(parents=True, exist_ok=True)
            target.replace(dest)
            save(record, recipe=recipe, sha256=digest)
        return True

    def produce(self):
        self.stills()
        for number, (name, shots) in enumerate(self.movies.items(), 1):
            self.guard()
            self.status = dict(movie=name, number=number, movies=len(self.movies), ready=0, total=len(shots), shot=None)
            dest = self.root / name
            published = self.records / ("movie-" + fingerprint(name) + ".json")
            old = receipt(published)
            if dest.resolve() != dest or dest.exists() and not same_file(dest, old.get("sha256")):
                raise MediaError(f"Refusing to overwrite an original or independently edited file: {name}.")
            spec = self.specs[name]
            earlier, pending = {}, []
            with ThreadPoolExecutor(max_workers=self.parallel, thread_name_prefix="render") as pool:
                for shot in shots:
                    future = pool.submit(self.shoot, name, spec, shot, earlier)
                    earlier[shot["id"]] = future, shot["frames"]
                    pending.append(future)
                try:
                    results = [future.result() for future in pending]
                except BaseException as error:
                    self.cancel.set()
                    pool.shutdown(wait=True, cancel_futures=True)
                    if not isinstance(error, MediaError):
                        raise
                    causes = [f.exception() for f in pending if f.done() and not f.cancelled()]
                    raise next((e for e in causes if e and not isinstance(e, Cancelled)), error) from None
            clips = [(clip, shot["frames"]) for (clip, _), shot in zip(results, shots)]
            identities = [(digest, shot["frames"]) for (_, digest), shot in zip(results, shots)]
            recipe = fingerprint([spec, identities])
            if recipe == old.get("recipe") and same_file(dest, old.get("sha256")):
                continue
            self.announce("editing")
            with tempfile.TemporaryDirectory(dir=self.cache) as tmp:
                movie, digest = media.assemble(self.exe, Path(tmp), clips, spec)
                sheets = media.shot_sheets(self.exe, Path(tmp), clips)
                self.guard()
                if dest.resolve() != dest or dest.exists() and not same_file(dest, old.get("sha256")):
                    raise MediaError(f"Destination changed while rendering: {name}.")
                dest.parent.mkdir(parents=True, exist_ok=True)
                movie.replace(dest)
                save(published, recipe=recipe, sha256=digest)
                self.index(name, shots, sheets)
            self.announce("assembled")

    def index(self, name, shots, sheets):
        folder = self.root / ".jig" / "shots"
        folder.mkdir(exist_ok=True)
        stem = fingerprint(name)[:12]
        for old in folder.glob(stem + "-*.png"):
            old.unlink()
        names = []
        for i, image in enumerate(sheets, 1):
            image.replace(folder / f"{stem}-{i}.png")
            names.append(f".jig/shots/{stem}-{i}.png")
        rows, start = [], 0
        for shot in shots:
            rows.append({"id": shot["id"], "start": round(start / FPS, 3), "end": round((start + shot["frames"]) / FPS, 3)})
            start += shot["frames"]
        catalog = runtime.load(folder / "index.json", {})
        catalog[name] = {"sheets": names, "shots_per_sheet": media.SHOTS_PER_SHEET, "columns": 10, "shots": rows}
        runtime.write(folder / "index.json", json.dumps(catalog, ensure_ascii=False, indent=1))


def render(root, progress, *, after_maker=False):
    """Only a finished maker may arm a batch. A restart continues a previously armed one."""
    course = progress["course"]
    doc = course.get("brief", {})
    if not render_enabled(doc) or os.environ.get("JIG_SESSION"):
        return ""
    try:
        if after_maker:
            course.pop("render_error", None)
            flag = root / REQUEST
            if not delivered(root, REQUEST) or flag.stat().st_size > 32 or runtime.read(flag) != "ready":
                return ""
            course["render"] = {"scope": progress["scope"], "plan": plan_digest(root)}
            runtime.show(root, checkpoint=progress, accepted=0, sid=None)
            flag.unlink()
        if "render" not in course:
            return course.get("render_error", "")
        batch = Batch(root, progress)
        batch.produce()
        runtime.say(root, f"Render: {len(batch.images)} still(s), {len(batch.movies)} movie(s) ready; independent review required")
    except MediaError as e:
        course["render_error"] = str(e)
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        course["render_error"] = "Check ComfyUI configuration, timeline, media files, permissions and free disk space."
    course.pop("render", None)
    issue = course.get("render_error", "")
    runtime.show(root, checkpoint=progress, render=None, feedback=issue)
    return issue
