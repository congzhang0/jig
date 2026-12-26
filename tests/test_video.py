"""No real profiles, video services or model calls. Optional FFmpeg tests use synthetic patterns."""

import base64
import http.client
import json
import os
import shutil
import subprocess
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlencode, urlsplit

from jiglib import checks, comfy, dashboard, evidence, harness, media, production, project, runner, runtime, sessions, views

if __package__:
    from .test_jig import IsolatedWish
else:
    from test_jig import IsolatedWish


SYNTHETIC_WORKFLOWS = {
    "image": {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "synthetic_still_fp16.safetensors"}},
        "6": {"class_type": "EmptySD3LatentImage", "inputs": {"width": "$width", "height": "$height", "prompt": "$prompt", "seed": "$seed"}},
        "9": {"class_type": "SaveImage", "inputs": {"images": ["6", 0], "filename_prefix": "$prefix"}},
    },
    "ref2video": {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "synthetic_ref2v_fp8.safetensors"}},
        "6": {"class_type": "SyntheticRefToVideo", "inputs": {"prompt": "$prompt", "width": "$width", "height": "$height", "length": "$frames", "seed": "$seed"}},
        "13": {"class_type": "SaveVideo", "inputs": {"video": ["6", 0], "filename_prefix": "$prefix", "format": "mp4"}},
    },
    "fl2video": {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "synthetic_fl2v_fp8.safetensors"}},
        "6": {"class_type": "SyntheticFirstLastToVideo", "inputs": {"prompt": "$prompt", "width": "$width", "height": "$height", "length": "$frames", "seed": "$seed"}},
        "13": {"class_type": "SaveVideo", "inputs": {"video": ["6", 0], "filename_prefix": "$prefix", "format": "mp4"}},
    },
}

SYNTHETIC_REF_NODES = {
    "ref2video": {"target_node": "6", "input_keys": ["ref_0", "ref_1", "ref_2"], "start_node_id": 14},
    "fl2video": {"target_node": "6", "input_keys": ["first_frame", "last_frame"], "start_node_id": 14},
}


class FakeComfy(BaseHTTPRequestHandler):
    """Generic ComfyUI-compatible test server; renders synthetic clips with real FFmpeg."""
    MODELS = {
        "UNETLoader": ("unet_name", ["synthetic_still_fp16.safetensors", "synthetic_ref2v_int8.safetensors", "synthetic_fl2v_fp8.safetensors"]),
    }

    def log_message(self, *args):
        pass

    def reply(self, code, data, *, cut=False):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body[:len(body) // 2] if cut else body)
        self.close_connection = cut

    def allowed(self):
        if self.headers.get("Authorization") == "Bearer " + self.server.token:
            return True
        self.reply(401, {"error": "unauthorized"})
        return False

    def do_GET(self):
        if not self.allowed():
            return
        url, s = urlsplit(self.path), self.server
        s.log.append(self.path)
        if url.path == "/object_info":
            return self.reply(200, {k: {"input": {"required": {f: [names]}}} for k, (f, names) in self.MODELS.items()})
        if url.path == "/queue":
            running = [[0, pid, {}] for pid, job in s.jobs.items() if job["polls"] == 1]
            return self.reply(200, {"queue_running": running, "queue_pending": []})
        if url.path.startswith("/history/"):
            pid = url.path.removeprefix("/history/")
            job = s.jobs[pid]
            job["polls"] += 1
            if job["polls"] == 1:
                return self.reply(200, {})
            saved = {"filename": "jig_00001_.mp4", "subfolder": pid, "type": "output"}
            return self.reply(200, {pid: {"status": {"status_str": "success"}, "outputs": {"13": {"videos": [saved]}}}})
        if url.path == "/view":
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            data = (s.out / q["subfolder"] / q["filename"]).read_bytes()
            s.drops -= 1
            return self.reply(200, data, cut=s.drops >= 0)
        self.reply(404, {})

    def do_POST(self):
        if not self.allowed():
            return
        s = self.server
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/upload/image":
            image = body.partition(b"\r\n\r\n")[2].rpartition(b"\r\n--")[0]
            assert image.startswith(b"\x89PNG\r\n\x1a\n")
            s.uploads.append(image)
            return self.reply(200, {"name": f"upload-{len(s.uploads)}.png", "subfolder": "", "type": "input"})
        body = json.loads(body)
        graph = body["prompt"]
        if "14" in graph:
            assert graph["14"]["inputs"]["image"] == f"upload-{len(s.uploads)}.png"
        for entry in graph.values():
            if spec := self.MODELS.get(entry["class_type"]):
                assert entry["inputs"][spec[0]] in spec[1], entry
        assert graph["13"]["inputs"]["filename_prefix"] == body["client_id"]
        shot = graph["6"]["inputs"]
        pid = f"p{len(s.jobs) + 1}"
        folder = s.out / pid
        folder.mkdir(parents=True)
        seconds = shot["length"] / 24
        subprocess.run([s.ffmpeg, "-v", "error", "-f", "lavfi", "-i", f"testsrc2=size={shot['width']}x{shot['height']}:rate=24:duration={seconds}",
                        "-f", "lavfi", "-i", f"sine=frequency={300 + 200 * len(s.jobs)}:sample_rate=48000:duration={seconds}",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(folder / "jig_00001_.mp4")], check=True, timeout=60)
        s.jobs[pid] = {"polls": 0}
        s.graphs.append(graph)
        self.reply(200, {"prompt_id": pid, "number": len(s.jobs)})


class VideoTests(IsolatedWish):
    def setUp(self):
        super().setUp()
        runtime.write(self.j / "kind", "video")
        runtime.write(self.j / ".gitignore", "*")
        self.name = "dist/episode 01.mp4"
        self.spec = dict(width=320, height=192, seconds=2, audio=True)
        self.doc = dict(kind="video", outcome="Film", deliverables=[self.name], requirements=["Two seconds of motion with sound"],
                        videos={self.name: self.spec}, render=True)
        self.shots = [dict(id="a", prompt="Sunrise", seed=1, frames=24), dict(id="b", prompt="Sunset", seed=2, frames=24)]
        self.script = {"movies": {self.name: self.shots}}
        self.movie = self.root / self.name
        self.use(patch.object(runtime, "sessions_left", 7))
        self.delay = self.use(patch.object(runtime, "retry_delay"))

    def begin(self):
        runner.begin_goal(self.root, "No subagents. Create a short movie with sound.")
        runtime.write(self.j / "brief.json", json.dumps(self.doc))
        runtime.write(self.j / "checks/movie.py", "from pathlib import Path\nassert Path('dist/episode 01.mp4').is_file()")
        doc, error = project.delivery_brief(self.root)
        self.assertFalse(error)
        scope = project.scope_id(self.root, doc)
        progress = runner.progress_for(scope, runtime.STATE["checkpoint"])
        progress["course"].update(brief=doc, aligned=scope, suite=project.check_versions(self.root))
        runtime.show(self.root, checkpoint=progress)
        return progress

    def request(self, progress):
        runtime.write(self.root / production.PLAN, json.dumps(self.script))
        runtime.write(self.root / production.REQUEST, "ready")
        return production.render(self.root, progress, after_maker=True)

    def make_gateway(self, **extra):
        cfg = {
            "url": "https://comfy.invalid",
            "token": "fixture",
            "allow_uploads": True,
            "parallel": 1,
            "frame_rule": {"base": 5, "step": 17},
            "workflows": SYNTHETIC_WORKFLOWS,
            "ref_nodes": SYNTHETIC_REF_NODES,
            "model_aliases": {"synthetic_ref2v_fp8": "synthetic_ref2v_int8"},
            **extra,
        }
        return comfy.Gateway("stub", cfg)

    def fake_service(self):
        real = self.make_gateway()
        client = Mock(identity="stub", uploads=True, parallel=1)
        client.frames_for.side_effect = real.frames_for
        client.picture_graph.side_effect = real.picture_graph
        client.motion_graph.side_effect = real.motion_graph
        client.apply_uploaded_refs.side_effect = real.apply_uploaded_refs
        client.set_prefix.side_effect = real.set_prefix
        client.submit.side_effect = lambda graph, cid: "job-" + str(client.submit.call_count)
        client.status.return_value = ("success", {})
        client.download.side_effect = lambda outputs, path: path.write_bytes(f"clip {client.download.call_count}".encode())
        self.use(patch.object(comfy, "profile", return_value=client))
        self.use(patch.object(media, "ffmpeg", return_value="mock"))

        def fake_measure(exe, path, spec, sheet=None, cut=None):
            if sheet:
                sheet.write_bytes(b"sheet " + path.read_bytes())
            return {"sha256": project.file_digest(path).hex(), "sheet": project.file_digest(sheet).hex() if sheet else "sample"}

        self.use(patch.object(media, "measure", side_effect=fake_measure))

        def edit(exe, folder, clips, spec):
            movie = folder / "movie.mp4"
            movie.write_bytes(b"+".join(p.read_bytes() for p, _ in clips))
            return movie, project.file_digest(movie).hex()

        self.use(patch.object(media, "assemble", side_effect=edit))
        self.use(patch.object(media, "shot_sheets", return_value=[]))
        return client

    def test_video_scope_and_per_episode_contract(self):
        self.assertIn("video", self.cli("--help"))
        self.assertFalse(project.input_issue(self.doc))
        self.assertFalse(project.input_issue({**self.doc, "kind": "mixed"}))
        for wrong in [dict(videos={}), dict(render="true"), dict(deliverables=["script.txt"], videos={}, render=False),
                      dict(deliverables=[self.name, "episode2.mp4"]), dict(render_refs=["/other/face.png"]),
                      dict(render_refs=[".jig/frames/0001.png"]), dict(render_refs=["../img.png"]), dict(preserve_files=[self.name])]:
            self.assertTrue(project.input_issue({**self.doc, **wrong}), wrong)
        for wrong in [dict(width=321), dict(height=1920), dict(seconds=True), dict(seconds=0), dict(audio=1)]:
            self.assertTrue(project.input_issue({**self.doc, "videos": {self.name: {**self.spec, **wrong}}}), wrong)
        shorter = {**self.doc, "videos": {self.name: {**self.spec, "seconds": 1}}}
        self.assertTrue(project.replacements({"brief": self.doc}, shorter, {}))
        self.assertNotEqual(project.scope_id(self.root, self.doc), project.scope_id(self.root, shorter))
        self.assertIn("playable film", sessions.planning_role(self.root))

    def test_opened_movie_sheet_is_read_evidence_for_picture_claims(self):
        doc = {**self.doc, "verify": {"R1": "read"}}
        sheet = project.video_sheets(doc)[self.name]
        row = f"- [x] R1: Read {sheet} => tiles show sunrise then sunset\nVERDICT: MET"
        seen = evidence.Observations(self.root, doc)
        self.assertNotIn("R1", seen.match(row))
        png = base64.b64encode(b"\x89PNG\r\n\x1a\nfixture").decode()
        seen.consume(json.dumps({"type": "assistant", "message": {"content": [dict(type="tool_use", id="s", name="Read", input={"file_path": sheet})]}}))
        seen.consume(json.dumps({"type": "user", "message": {"content": [dict(type="tool_result", tool_use_id="s", content=[
            dict(type="image", source=dict(type="base64", media_type="image/png", data=png))])]}}))
        found = seen.match(row)
        self.assertEqual(found["R1"]["tool"], "Read")
        self.assertNotIn("R1", seen.match("- [x] R1: the film shows sunrise then sunset => looks right\nVERDICT: MET"))
        seen.consume(json.dumps({"type": "assistant", "message": {"content": [dict(type="tool_use", id="a", name="Bash", input={"command": "python3 rms.py"})]}}))
        seen.consume(json.dumps({"type": "user", "message": {"content": [dict(type="tool_result", tool_use_id="a", content="rms_med=0.0049 no tonal peaks")]}}))
        measured = seen.match('- [x] R1: ran rms.py on the movie => "rms_med=0.0049 no tonal peaks"\nVERDICT: MET')
        self.assertEqual(measured["R1"]["tool"], "Bash")
        done = {**measured, "_frames": {"tool": "Read", "digest": "0" * 64}, "_video": {"tool": "ffmpeg", "digest": "0" * 64}}
        self.assertEqual(evidence.observation_issue(doc, done), "")
        self.assertIn("_frames", evidence.observation_issue(doc, {**done, "_frames": {"tool": "Bash", "digest": "0" * 64}}))
        text = evidence.Observations(self.root, {**doc, "videos": {}, "deliverables": ["notes.txt"]})
        text.samples.append(("Bash", "x", "rms_med=0.0049 no tonal peaks", False))
        self.assertNotIn("R1", text.match('- [x] R1: ran rms.py => "rms_med=0.0049 no tonal peaks"\nVERDICT: MET'))

    def test_sheet_tiles_are_timed_for_reviewers(self):
        runtime.write(self.j / "brief.json", json.dumps(self.doc))
        scope = project.scope_text(self.root)
        self.assertIn('"tile_seconds": [0.0, 0.17, 0.33, 0.5', scope)
        self.assertIn("NOT one per second or shot", scope)
        self.assertIn("tile k shows about k/12", evidence.inspection_jobs(self.root, "accept", self.doc, 0)["picture"][1])

    def test_shot_limits_and_exact_long_timeline(self):
        rule = {"base": 5, "step": 17}
        self.assertEqual([comfy.source_frames(n, rule) for n in (1, 5, 6, 22, 23, 56, 120)], [5, 5, 22, 22, 39, 56, 124])
        for wrong in [dict(frames=0), dict(frames=121), dict(frames=23), dict(id="b"), dict(seed=-1), dict(workflow={}),
                      dict(refs=["unlisted.png"]), dict(last="@lead"), dict(refs=["@lead"] * 4), dict(first="@lead", refs=[])]:
            with self.assertRaises(media.MediaError):
                production.timeline(self.doc, {"images": {"lead": dict(prompt="face", seed=1)},
                                               "movies": {self.name: [{**self.shots[0], **wrong}, self.shots[1]]}})
        self.spec["seconds"] = 600
        cuts = [dict(id=f"s{i}", prompt=f"shot {i}", seed=i, frames=120) for i in range(120)]
        movies, _, _ = production.timeline(self.doc, {"movies": {self.name: cuts}})
        self.assertEqual(sum(comfy.source_frames(s["frames"], rule) - s["frames"] for s in movies[self.name]), 480)
        gw = self.make_gateway()
        self.assertEqual(gw.motion_graph(self.spec, cuts[0], ["a", "b"])["6"]["inputs"]["ref_1"], ["15", 0])
        graph = gw.motion_graph(self.spec, dict(cuts[0], first="a", last="b"), ["a", "b"])
        self.assertEqual(graph["6"]["inputs"]["last_frame"], ["15", 0])
        self.assertEqual(graph["6"]["class_type"], "SyntheticFirstLastToVideo")

    def test_tracks_allow_post_production_and_shot_revisions(self):
        track = "work/ep01-picture.mp4"
        for wrong in [self.name, "raw.mp4", ".work/p.mp4", "work/p.mov"]:
            with self.assertRaises(media.MediaError, msg=wrong):
                production.timeline({**self.doc, "source_files": ["raw.mp4"]},
                                     {"tracks": {wrong: dict(width=320, height=192, audio=True)}, "movies": {wrong: self.shots}})
        with self.assertRaisesRegex(media.MediaError, "multiples of 16"):
            production.timeline(self.doc, {"tracks": {track: dict(width=330, height=192, audio=True)}, "movies": {track: self.shots}})
        progress = self.begin()
        client = self.fake_service()
        self.script = {"tracks": {track: dict(width=320, height=192, audio=True)}, "movies": {track: self.shots[:1]}}
        self.assertFalse(self.request(progress))
        self.assertEqual(client.submit.call_args.args[0]["6"]["inputs"]["length"], 39)
        self.assertEqual((self.root / track).read_bytes(), b"clip 1")
        self.movie.parent.mkdir()
        self.movie.write_bytes(b"titled " + (self.root / track).read_bytes())
        self.shots[0]["seed"] += 1
        self.assertFalse(self.request(progress))
        self.assertEqual((self.root / track).read_bytes(), b"clip 2")
        self.assertEqual(self.movie.read_bytes(), b"titled clip 1")

    def test_continuity_frames_and_shot_specific_errors(self):
        for refs in (["#b"], ["#later"], ["b"]):
            with self.assertRaises(media.MediaError, msg=refs):
                production.timeline(self.doc, {"movies": {self.name: [self.shots[0], {**self.shots[1], "refs": refs}]}})
        self.shots[1]["first"] = "#a"
        progress = self.begin()
        client = self.fake_service()
        client.upload.return_value = "uploaded.png"

        def frame(exe, folder, args, purpose, **kw):
            self.assertIn("select='eq(n,23)'", args)
            (Path(folder) / args[-1]).write_bytes(b"\x89PNG\r\n\x1a\nlast frame of a")

        self.use(patch.object(media, "convert", side_effect=frame))
        self.assertFalse(self.request(progress))
        self.assertEqual(client.upload.call_args.args[0], b"\x89PNG\r\n\x1a\nlast frame of a")
        graph = client.submit.call_args_list[1].args[0]
        self.assertEqual((graph["6"]["class_type"], graph["14"]["inputs"]["image"]), ("SyntheticFirstLastToVideo", "uploaded.png"))
        self.shots[1]["seed"] += 1
        client.status.return_value = ("error", {})
        self.assertIn(f"{self.name}, shot b: ComfyUI reported a failed job", self.request(progress))
        self.assertIn("shot b", checks.run_checks(self.root)["_render"][1])

    def test_unchanged_movie_bytes_are_not_decoded_again(self):
        self.movie.parent.mkdir()
        self.movie.write_bytes(b"movie")
        sheet = self.j / "frames/0001.png"
        sheet.parent.mkdir()

        def decode(exe, path, spec, sheet=None, cut=None):
            sheet.write_bytes(b"png of " + path.read_bytes())
            return {"sha256": project.file_digest(path).hex(), "sheet": project.file_digest(sheet).hex()}

        with patch.object(media, "measure", side_effect=decode) as full:
            first = media.measured("ffmpeg", self.movie, self.spec, sheet)
            sheet.unlink()
            self.assertEqual(media.measured("ffmpeg", self.movie, self.spec, sheet), first)
            self.assertEqual(sheet.read_bytes(), b"png of movie")
            self.assertEqual(full.call_count, 1)
            media.measured("ffmpeg", self.movie, {**self.spec, "seconds": 3}, sheet)
            self.movie.write_bytes(b"edited")
            media.measured("ffmpeg", self.movie, self.spec, sheet)
            self.assertEqual(full.call_count, 3)

    def test_parallel_jobs_respect_continuity_and_stop_on_failure(self):
        self.shots = [dict(id="a", prompt="A", seed=1, frames=12), dict(id="b", prompt="B", seed=2, frames=12),
                      dict(id="c", prompt="C", seed=3, frames=12, first="#a"), dict(id="d", prompt="D", seed=4, frames=12)]
        self.script = {"movies": {self.name: self.shots}}
        progress = self.begin()
        client = self.fake_service()
        client.parallel = 2
        client.upload.return_value = "uploaded.png"
        both, order = threading.Barrier(2, timeout=5), []

        def submit(graph, cid):
            prompt = graph["6"]["inputs"]["prompt"]
            order.append(prompt)
            if prompt in "AB":
                both.wait()
            return "job-" + prompt

        client.submit.side_effect = submit
        self.use(patch.object(media, "convert", side_effect=lambda exe, folder, args, purpose, **kw:
                              (Path(folder) / args[-1]).write_bytes(b"\x89PNG\r\n\x1a\nlast")))
        self.assertFalse(self.request(progress))
        self.assertEqual(sorted(order), ["A", "B", "C", "D"])
        self.assertLess(order.index("A"), order.index("C"))
        self.assertEqual(self.movie.read_bytes().count(b"clip"), 4)
        for shot in self.shots:
            shot["seed"] += 10
        client.submit.side_effect = lambda graph, cid: "job-" + graph["6"]["inputs"]["prompt"]
        client.status.side_effect = lambda pid: ("error", {}) if pid == "job-A" else ("success", {})
        client.submit.reset_mock()
        self.assertIn("shot a: ComfyUI reported a failed job", self.request(progress))
        self.assertLessEqual(client.submit.call_count, 2)

    def test_picture_specialist_looks_at_rotating_episode_sheets(self):
        self.doc["deliverables"].append("ep2.mp4")
        self.doc["videos"]["ep2.mp4"] = self.spec
        jobs = [evidence.inspection_jobs(self.root, "accept", self.doc, lens, [".jig/brief.json"])["picture"] for lens in range(3)]
        self.assertEqual([job[0] for job in jobs], [".jig/frames/0001.png", ".jig/frames/0002.png", ".jig/frames/0001.png"])
        self.assertEqual(jobs[0][2:], (".jig/frames/0002.png",))
        self.assertNotIn("picture", evidence.inspection_jobs(self.root, "audit", self.doc, 0, [".jig/brief.json"]))
        image = [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "iVBORw0KGgo="}}]
        self.assertTrue(evidence.read_content(image))
        self.assertFalse(evidence.read_content([{"type": "image", "source": {"type": "base64", "data": ""}}]))

    def test_stills_for_design_and_keyframe_first_movies(self):
        poster = dict(prompt="Poster", seed=5, width=512, height=768, save="art/poster.png")
        for wrong in [dict(width=500), dict(height=4096), dict(save="raw.png"), dict(save=".art/p.png"), dict(save="p.jpg"),
                      dict(save=self.name)]:
            with self.assertRaises(media.MediaError, msg=wrong):
                production.timeline({**self.doc, "source_files": ["raw.png"]}, {"images": {"p": {**poster, **wrong}}})
        design = dict(kind="design", outcome="Poster", deliverables=["art/poster.png"], requirements=["A poster"], render=True)
        self.assertFalse(project.input_issue(design))
        self.assertTrue(project.input_issue({**design, "kind": "code"}))
        runtime.write(self.j / "kind", "design")
        self.doc = design
        progress = self.begin()
        client = self.fake_service()
        self.use(patch.object(media, "convert"))
        self.script = {"images": {"poster": poster}}
        self.assertFalse(self.request(progress))
        graph = client.submit.call_args.args[0]
        self.assertEqual((graph["6"]["inputs"]["width"], graph["6"]["inputs"]["height"]), (512, 768))
        self.assertEqual((self.root / "art/poster.png").read_bytes(), b"clip 1")
        self.assertEqual((self.j / "stills/poster.png").read_bytes(), b"clip 1")
        self.assertFalse(self.request(progress))
        self.assertEqual(client.submit.call_count, 1)
        (self.root / "art/poster.png").write_bytes(b"retouched")
        poster["seed"] += 1
        self.assertIn("overwrite", self.request(progress))
        self.assertEqual((self.root / "art/poster.png").read_bytes(), b"retouched")

    def test_keyframe_preview_is_reused_by_the_movie(self):
        self.shots[1]["first"] = "@key"
        self.script = {"images": {"key": dict(prompt="Key frame", seed=7)}, "movies": {self.name: self.shots}}
        progress = self.begin()
        client = self.fake_service()
        client.upload.return_value = "uploaded.png"
        self.use(patch.object(media, "convert"))
        movies = self.script.pop("movies")
        self.assertFalse(self.request(progress))
        self.assertEqual(client.submit.call_count, 1)
        preview = (self.j / "stills/key.png").read_bytes()
        self.script["movies"] = movies
        self.assertFalse(self.request(progress))
        self.assertEqual(client.submit.call_count, 3)
        self.assertEqual(client.upload.call_args.args[0], preview)

    def test_owner_opt_in_and_model_resolution(self):
        runtime.private(self.home / "comfy/default.json", json.dumps({
            "url": "https://comfy.invalid", "token": "fixture", "workflows": SYNTHETIC_WORKFLOWS,
        }))
        cli = comfy.profile(self.root)
        self.assertFalse(cli.uploads)
        runtime.set_owner(self.root, owner="director@example.invalid")
        with self.assertRaisesRegex(media.MediaError, "not enabled"):
            comfy.profile(self.root)
        for url in ("http://comfy.invalid", "https://user@comfy.invalid", "file:///etc", "https://comfy.invalid/?x"):
            with self.assertRaises(media.MediaError):
                comfy.Gateway("test", dict(url=url, token="offline"))
        graph = cli.motion_graph(self.spec, self.shots[0], [])
        with patch.object(cli, "request", return_value={"UNETLoader": {"input": {"required": {"unet_name": [["other.safetensors"]]}}}}) as query:
            with self.assertRaisesRegex(media.MediaError, "model unavailable"):
                cli.resolve(graph)
        query.assert_called_once_with("/object_info")

    def test_only_finished_maker_arms_render(self):
        progress = self.begin()
        client = self.fake_service()
        runtime.write(self.root / production.PLAN, json.dumps(self.script))
        runtime.write(self.j / "render", "ready")
        results = checks.run_checks(self.root)
        self.assertFalse(results["_deliverables"][0])
        self.assertFalse(production.render(self.root, progress))
        with patch.object(runner, "build", return_value=(True, "no request")), self.use(runtime.lock(self.root)):
            runner.build_round(self.root, progress, results)
        if old := runtime.KEPT.pop("files", None):
            old.close()
        with patch.dict(os.environ, JIG_SESSION="reviewer"):
            self.assertFalse(self.request(progress))
        runtime.write(self.j / "checks/movie.py", "assert False")
        self.assertIn("changed", self.request(progress))
        client.submit.assert_not_called()

    def test_resume_known_job_and_reuse_unchanged_clips(self):
        progress = self.begin()
        client = self.fake_service()
        client.status.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.request(progress)
        self.assertEqual(client.submit.call_count, 1)
        state = runtime.load(self.j / "state.json", {})
        self.assertIn("render", state["checkpoint"]["course"])
        runtime.STATE.clear()
        runtime.STATE.update(state)
        client.status.side_effect = [("pending", {}), ("running", {}), ("success", {}), ("success", {})]
        progress, _ = runner.resume_round(self.root)
        self.assertEqual(client.status.call_args_list[1].args, ("job-1",))
        self.assertEqual((runtime.sessions_left, self.delay.call_count, client.submit.call_count), (7, 2, 2))
        self.assertEqual(self.movie.read_bytes(), b"clip 1+clip 2")
        self.assertFalse(self.request(progress))
        self.assertEqual(client.submit.call_count, 2)
        client.status.side_effect = None
        self.shots[1]["seed"] += 1
        self.assertFalse(self.request(progress))
        self.assertEqual(client.submit.call_count, 3)
        self.assertEqual(self.movie.read_bytes(), b"clip 1+clip 3")
        self.movie.write_bytes(b"manual edit")
        self.assertIn("overwrite", self.request(progress))
        self.assertEqual(self.movie.read_bytes(), b"manual edit")
        self.assertFalse(any("renders/" in n for n, _ in project.walk_project(self.root)))

    def test_busy_or_unreachable_service_waits_inside_the_batch(self):
        progress = self.begin()
        client = self.fake_service()
        client.resolve.side_effect = [comfy.GatewayError(), None, None]
        client.submit.side_effect = [comfy.GatewayError(429), "job-1", comfy.GatewayError(503), "job-2"]
        client.status.side_effect = [comfy.GatewayError(502), ("success", {}), ("success", {})]
        self.assertFalse(self.request(progress))
        self.assertEqual(client.submit.call_count, 4)
        self.assertEqual([c.args[1] for c in self.delay.call_args_list], [15, 15, 15, 15])
        self.assertEqual(len(list(runtime.goal_queue(self.root).with_suffix(".render").glob("*.json"))), 3)
        client.status.side_effect = client.resolve.side_effect = None
        self.shots[0]["seed"] += 1
        client.submit.side_effect = [comfy.GatewayError(401)]
        self.assertIn("HTTP 401", self.request(progress))

    def test_uncertain_submission_never_automatically_repeated(self):
        progress = self.begin()
        client = self.fake_service()
        client.submit.side_effect = comfy.GatewayError()
        for _ in range(2):
            self.assertIn("uncertain", self.request(progress))
        self.assertEqual(client.submit.call_count, 1)
        self.assertFalse(checks.run_checks(self.root)["_render"][0])
        self.assertFalse(self.movie.exists())

    def test_missing_job_and_failed_job_are_not_queue_success(self):
        progress = self.begin()
        client = self.fake_service()
        client.status.return_value = ("not_found", {})
        self.assertIn("not found", self.request(progress))
        client.status.return_value = ("error", {})
        self.assertIn("failed", self.request(progress))
        self.assertIn("failed", self.request(progress))
        self.assertEqual(client.submit.call_count, 1)
        self.assertFalse(self.movie.exists())
        client.download.assert_not_called()

    def test_reference_upload_requires_original_and_permission(self):
        ref = self.root / "face.png"
        ref.write_bytes(b"\x89PNG\r\n\x1a\noriginal")
        self.doc["render_refs"] = [ref.name]
        self.shots[0]["refs"] = [ref.name]
        progress = self.begin()
        client = self.fake_service()
        client.uploads = False
        self.assertIn("allow_uploads", self.request(progress))
        client.uploads = True
        ref.write_bytes(b"\x89PNG\r\n\x1a\nchanged")
        self.assertIn("intact", self.request(progress))
        client.upload.assert_not_called()
        client.submit.assert_not_called()

    def test_no_decoder_and_no_pilot_shortcut(self):
        self.doc["deliverables"].append("later.mp4")
        self.doc["videos"]["later.mp4"] = self.spec
        self.begin()
        runtime.write(self.movie, "not a real movie")
        with patch.object(media.os, "get_exec_path", return_value=[]):
            bad = checks.run_checks(self.root)
        self.assertIn("FFmpeg", bad["_video"][1])
        self.assertFalse(runner.slice_passed(bad))
        with patch.object(checks, "video_result", return_value=(True, "{}")):
            partial = checks.run_checks(self.root)
        self.assertTrue(runner.slice_passed(partial))
        self.assertFalse(partial["_deliverables"][0])
        self.assertEqual(runner.next_role(partial, self.j / "dispute.md", 0, "accept"), "build")

    def serve(self, server):
        self.use(server)
        worker = threading.Thread(target=server.serve_forever, args=(0.02,))
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        return server.server_port

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg is not on PATH")
    def test_local_gateway_ffmpeg_and_three_reviews(self):
        service = ThreadingHTTPServer(("127.0.0.1", 0), FakeComfy)
        service.token, service.jobs, service.log, service.graphs, service.drops, service.uploads = "fixture-token", {}, [], [], 1, []
        service.out, service.ffmpeg = self.root.parent / "comfy output", shutil.which("ffmpeg")
        port = self.serve(service)
        profile = {
            "url": f"http://127.0.0.1:{port}",
            "token": service.token,
            "allow_uploads": True,
            "frame_rule": {"base": 5, "step": 17},
            "workflows": SYNTHETIC_WORKFLOWS,
            "ref_nodes": SYNTHETIC_REF_NODES,
            "model_aliases": {"synthetic_ref2v_fp8": "synthetic_ref2v_int8"},
        }
        runtime.private(self.home / "comfy/default.json", json.dumps(profile))
        self.shots[1]["first"] = "#a"
        runtime.KEPT["lock"] = self.use(runtime.lock(self.root))
        runner.begin_goal(self.root, "No subagents. Create a short movie with sound.")
        sheet = project.video_sheets(self.doc)[self.name]
        calls, makers = [], []

        def respond(cmd, cwd, timeout, *, stdin, env, on_line=None):
            self.assertIn("--strict-mcp-config", cmd)
            self.assertNotIn(service.token, stdin)
            stage = runtime.STATE["doing"]
            calls.append(stage)
            if stage == "reviewer (start)":
                runtime.write(self.j / "brief.json", json.dumps(self.doc))
                runtime.write(self.j / "notes.md", "## Plan\n- [ ] R1 movie.py")
                runtime.write(self.j / "checks/movie.py", "from pathlib import Path\nassert Path('dist/episode 01.mp4').is_file()")
            elif stage == "builder":
                makers.append(stdin)
                runtime.write(self.root / production.PLAN, json.dumps(self.script))
                runtime.write(self.root / production.REQUEST, "ready")
                runtime.write(self.j / "notes.md", "## Plan\n- [x] R1 movie.py")
            result = json.dumps({"type": "result", "result": "DONE"})
            if not on_line:
                return 0, result
            self.assertEqual(stage, "reviewer (accept)")
            image = dict(type="image", source=dict(type="base64", media_type="image/png",
                                                    data=base64.b64encode((self.root / sheet).read_bytes()).decode()))
            call = dict(type="tool_use", id="sheet", name="Read", input={"file_path": sheet})
            for role, part in (("assistant", call), ("user", dict(type="tool_result", tool_use_id="sheet", content=[image]))):
                on_line(json.dumps({"type": role, "message": {"content": [part]}}))
            runtime.write(self.j / "verdict.md", f"- [x] R1: {sheet} shows moving footage => 2 s with sound\nVERDICT: MET")
            on_line(result)
            return 0, ""

        self.use(patch.object(harness.ClaudeHarness, "binary", return_value="offline-model"))
        self.use(patch.object(sessions, "gateway", return_value=("offline", {})))
        self.use(patch.object(sessions, "run", respond))
        self.use(patch.object(runtime, "sessions_left", 12))
        try:
            done, results = runner.loop(self.root)
        finally:
            sessions.forget_baseline()
            if saved := runtime.KEPT.get("files"):
                saved.close()
        self.assertTrue(done, (calls, results, runtime.STATE.get("feedback")))
        self.assertEqual(calls, ["reviewer (start)", "builder", "reviewer (audit)", "reviewer (slice)"] + ["reviewer (accept)"] * 3)
        self.assertEqual(len(service.graphs), 2)
        self.assertEqual(len(makers), 1)
        views_ = [entry for entry in service.log if entry.startswith("/view")]
        self.assertEqual(len(views_), 3)
        self.assertEqual({parse_qs(urlsplit(v).query)["subfolder"][0] for v in views_}, {"p1", "p2"})
        self.assertEqual(service.graphs[0]["1"]["inputs"]["unet_name"], "synthetic_ref2v_int8.safetensors")
        self.assertEqual(service.graphs[1]["6"]["class_type"], "SyntheticFirstLastToVideo")
        self.assertEqual(len(service.uploads), 1)
        shots = json.loads(runtime.read(self.j / "shots/index.json"))[self.name]
        self.assertEqual(shots["shots"], [{"id": "a", "start": 0, "end": 1}, {"id": "b", "start": 1, "end": 2}])
        self.assertTrue((self.root / shots["sheets"][0]).read_bytes().startswith(b"\x89PNG"))
        facts = json.loads(runtime.STATE["checks"]["_video"][1])[self.name]
        self.assertEqual((facts["frames"], facts["seconds"], facts["fps"], facts["audio"]), (48, 2, 24, True))
        self.assertTrue(evidence.current_result(self.root, runtime.STATE))
        records = runtime.goal_queue(self.root).with_suffix(".render")
        self.assertEqual(len(list(records.glob("*.json"))), 3)
        with views.web_zip(self.root) as stream, zipfile.ZipFile(stream) as archive:
            names = archive.namelist()
            self.assertIn(f"{self.root.name}/{self.name}", names)
            self.assertFalse([n for n in names if "/.jig/renders" in n or "/.jig/frames" in n or "/.jig/shots" in n])
            self.assertFalse([n for n in names if service.token.encode() in archive.read(n)])
        held = self.j / "lock"
        self.assertFalse([p for p in self.root.rglob("*") if p.is_file() and p != held and service.token.encode() in p.read_bytes()])
        self.movie.write_bytes(self.movie.read_bytes()[:-1] + b"\0")
        self.assertFalse(evidence.current_result(self.root, runtime.STATE))

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg is not on PATH")
    def test_shot_sheet_shows_each_shot(self):
        exe, folder = shutil.which("ffmpeg"), self.root
        clips = []
        for i, color in enumerate(("hue=h=0", "hue=h=180", "negate")):
            clip = folder / f"c{i}.mp4"
            media.convert(exe, folder, ["-f", "lavfi", "-i", "testsrc2=size=320x192:rate=24:duration=1", "-vf", color,
                                        "-c:v", "libx264", "-pix_fmt", "yuv420p", clip.name], "fixture")
            clips.append((clip, 22))
        sheet, = media.shot_sheets(exe, folder, clips)
        media.convert(exe, folder, ["-i", sheet.name, "-f", "rawvideo", "-pix_fmt", "rgb24", "sheet.rgb"], "fixture")
        data, row = (folder / "sheet.rgb").read_bytes(), 160 * 3
        self.assertEqual(len(data), 480 * 90 * 3)
        tiles = [b"".join(data[y * 3 * row + i * row:y * 3 * row + (i + 1) * row] for y in range(90)) for i in range(3)]
        self.assertEqual(len(set(tiles)), 3)

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg is not on PATH")
    def test_review_sheet_tiles_show_their_declared_times(self):
        exe, folder = shutil.which("ffmpeg"), self.root
        movie, sheet, frames = folder / "count.mp4", folder / "sheet.png", 250
        media.convert(exe, folder, ["-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=10", "-c:v", "libx264",
                                    "-pix_fmt", "yuv420p", "-g", "1", movie.name], "fixture")
        media.measure(exe, movie, dict(width=320, height=180, seconds=10, audio=False), sheet=sheet)
        media.convert(exe, folder, ["-i", sheet.name, "-f", "rawvideo", "-pix_fmt", "rgb24", "sheet.rgb"], "fixture")
        data, row = (folder / "sheet.rgb").read_bytes(), 160 * 3
        tiles = [b"".join(data[(k // 4 * 90 + y) * 4 * row + k % 4 * row:][:row] for y in range(90)) for k in range(12)]
        media.convert(exe, folder, ["-i", movie.name, "-vf", media.THUMB, "-pix_fmt", "rgb24", "-f", "rawvideo", "all.rgb"], "fixture")
        every = (folder / "all.rgb").read_bytes()
        self.assertEqual(len(every), frames * media.SAMPLE_BYTES)
        for k, tile in enumerate(tiles):
            nearest = min(range(frames), key=lambda n: sum(abs(a - b) for a, b in zip(
                tile[::97], every[n * media.SAMPLE_BYTES:(n + 1) * media.SAMPLE_BYTES][::97])))
            self.assertLessEqual(abs(nearest - k * frames / 12), 1, f"tile {k} shows {nearest / 25:.2f}s, not {k * 10 / 12:.2f}s")

    def test_authenticated_movie_streaming_and_ranges(self):
        self.begin()
        runtime.set_owner(self.root, owner="owner@example.invalid")
        runtime.write(self.movie, "0123456789")
        port = self.serve(dashboard.Server(("127.0.0.1", 0), dashboard.Web))
        self.use(patch.object(dashboard.Web, "hosts", {f"127.0.0.1:{port}"}))

        def get(header=None, name=self.name, **extra):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=4)
            query = urlencode(dict(root=str(self.root), path=name, **extra))
            conn.request("GET", "/api/file?" + query, headers={"Range": header} if header else {})
            response = conn.getresponse()
            body = response.read()
            conn.close()
            return response, body

        self.assertEqual(get(media=1)[0].status, 401)
        auth = self.use(patch.object(dashboard.Web, "session", return_value=(None, {"email": "other@example.invalid"})))
        self.assertEqual(get(media=1)[0].status, 404)
        auth.return_value = (None, {"email": "owner@example.invalid"})
        meta = json.loads(get()[1])
        self.assertTrue(meta["video"])
        self.assertNotIn("text", meta)
        for header, code, expected in [(None, 200, b"0123456789"), ("bytes=0-1", 206, b"01"), ("bytes=5-", 206, b"56789"),
                                       ("bytes=-2", 206, b"89"), ("bytes=8-10", 206, b"89"), ("bytes=10-", 416, b""),
                                       ("bytes=4-2", 416, b""), ("bytes=-0", 416, b""), ("bytes=2-4,6-8", 416, b"")]:
            response, body = get(header, media=1)
            self.assertEqual((response.status, body), (code, expected), header)
            if code == 206:
                self.assertEqual(response.getheader("Content-Type"), "video/mp4")
                self.assertEqual(response.getheader("Content-Range"), f"bytes {expected[0]-48}-{expected[-1]-48}/10")
            if code == 416:
                self.assertEqual(response.getheader("Content-Range"), "bytes */10")
        self.assertEqual(get(name=".jig/brief.json", media=1)[0].status, 404)
        self.assertEqual(get(name="../outside.mp4", media=1)[0].status, 404)
        self.assertIn("attachment", get(raw=1)[0].getheader("Content-Disposition"))
