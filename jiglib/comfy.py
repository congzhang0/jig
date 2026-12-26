"""Config-driven ComfyUI media rendering transport.

No proprietary model names or workflows are hardcoded in jig's core. Operators configure
an authorized ComfyUI endpoint and JSON workflow templates under `~/.jig/comfy/<owner>.json`
(or `~/.jig/comfy/default.json` for local single-user setups), or bundle templates via
`build.py --overlay`.
"""

import copy
import hashlib
import http.client
import json
import os
import re
import urllib.error
import urllib.request
import uuid
from importlib.resources import files
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from . import config, runtime
from .gateway import NoRedirect
from .media import MediaError

MAX_IMAGE = 16 << 20
MAX_VIDEO = 256 << 20
JOB_ID = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,159}")
LOADERS = {
    "UNETLoader": "unet_name",
    "CheckpointLoaderSimple": "ckpt_name",
    "CLIPLoader": "clip_name",
    "VAELoader": "vae_name",
    "LoraLoaderModelOnly": "lora_name",
    "LoraLoader": "lora_name",
}


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def source_frames(frames, rule=None):
    """Smallest legal frame count covering `frames` according to the workflow's frame_rule."""
    if type(frames) is not int or not 1 <= frames <= 120:
        raise MediaError("Rendered cuts need 1–120 frames per shot at 24 fps.")
    rule = rule if isinstance(rule, dict) else {}
    base = rule.get("base", 1)
    step = rule.get("step", 1)
    minimum = rule.get("min", base)
    if (type(base) is not int or type(step) is not int or type(minimum) is not int
            or base < 1 or step < 1 or minimum < base):
        raise MediaError("Invalid frame_rule in ComfyUI profile.")
    target = max(frames, minimum)
    if target <= base:
        return base
    return base + step * ((target - base + step - 1) // step)


def _substitute(obj, values):
    """Replace exact `$key` placeholders in a ComfyUI graph template without executing code."""
    if isinstance(obj, str) and obj.startswith("$") and obj[1:] in values:
        return values[obj[1:]]
    if isinstance(obj, list):
        return [_substitute(item, values) for item in obj]
    if isinstance(obj, dict):
        return {k: _substitute(v, values) for k, v in obj.items()}
    return obj


def _load_template(profile_cfg, kind):
    """Load a workflow graph dict from profile `workflows[kind]`, `workflow_dir`, or bundled overlay."""
    workflows = profile_cfg.get("workflows")
    if isinstance(workflows, dict) and kind in workflows:
        entry = workflows[kind]
        if isinstance(entry, dict):
            return copy.deepcopy(entry)
        if isinstance(entry, str):
            path = Path(entry).expanduser()
            if not path.is_file() or path.is_symlink():
                raise MediaError(f"ComfyUI workflow template not found: {kind}.")
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    if workflow_dir := profile_cfg.get("workflow_dir"):
        path = Path(workflow_dir).expanduser() / f"{kind}.json"
        if path.is_file() and not path.is_symlink():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    try:
        bundled = files("jiglib").joinpath("workflows", f"{kind}.json")
        if bundled.is_file():
            data = json.loads(bundled.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except (OSError, ValueError, ModuleNotFoundError):
        pass
    raise MediaError(f"ComfyUI profile defines no '{kind}' workflow template.")


class GatewayError(MediaError):
    def __init__(self, status=0):
        self.status = status
        reason = f"HTTP {status}" if status else "unavailable or returned an invalid response"
        super().__init__(f"ComfyUI gateway {reason}. Check the authorized service and profile setup.")


def remote_name(name):
    if (not isinstance(name, str) or len(name) > 255 or not name or name in (".", "..")
            or re.search(r"[\\/:\x00-\x1f]", name)):
        raise MediaError("ComfyUI returned an invalid asset name.")
    return name


def _profile_subdirs() -> list[str]:
    """Profile subdirectories under ~/.jig/ (defaults to ['comfy']; overlays may append legacy dirs)."""
    extra = (config.site_defaults().get("comfy_defaults") or {}).get("profile_subdirs")
    names = ["comfy"]
    if isinstance(extra, list):
        for item in extra:
            if isinstance(item, str) and re.fullmatch(r"[a-z0-9_-]{1,32}", item) and item not in names:
                names.append(item)
    return names


def configured_profiles() -> list[str]:
    """List profile names configured under ~/.jig/comfy/ (names only, never credentials)."""
    found = set()
    for sub in _profile_subdirs():
        folder = runtime.HOME / sub
        if folder.is_dir():
            found.update(p.stem for p in folder.glob("*.json") if p.is_file() and not p.is_symlink())
    return sorted(found)


def _profile_path(owner):
    """Locate private profile under ~/.jig/comfy/<owner>.json, with default.json fallback for local/CLI."""
    candidates = [runtime.HOME / "comfy" / f"{owner}.json"]
    if owner in ("cli", "local"):
        candidates.append(runtime.HOME / "comfy" / "default.json")
    for sub in _profile_subdirs()[1:]:
        candidates.append(runtime.HOME / sub / f"{owner}.json")
    for path in candidates:
        if path.exists() or path.is_symlink():
            return path
    return candidates[0]


def profile(root):
    """Operator-provisioned per owner. A team dashboard user never borrows the CLI operator's token."""
    owner = runtime.owner_of(root).get("owner", "cli")
    if not isinstance(owner, str) or not re.fullmatch(r"[a-z0-9._@+-]{1,254}", owner):
        raise MediaError("Unknown media rendering account.")
    path = _profile_path(owner)
    if path.resolve().is_relative_to(root) or path.is_symlink() or not path.is_file():
        raise MediaError("ComfyUI rendering is not enabled for this owner. Create ~/.jig/comfy/default.json (or <owner>.json) outside the project.")
    if os.name != "nt" and path.stat().st_mode & 0o077:
        raise MediaError("ComfyUI configuration must be private (mode 0600).")
    base = config.site_defaults().get("comfy_defaults")
    merged = {**(base if isinstance(base, dict) else {}), **runtime.load(path, {})}
    return Gateway(owner, merged)


class Gateway:
    def __init__(self, owner, profile_cfg):
        url = profile_cfg.get("url")
        token = profile_cfg.get("token", "")
        if not isinstance(url, str) or not isinstance(token, str) or (token and not re.fullmatch(r"[!-~]+", token)):
            raise MediaError("The private ComfyUI profile needs a valid url (and optional bearer token).")
        try:
            parsed = urlsplit(url)
            local = parsed.hostname in ("127.0.0.1", "localhost", "::1")
            if (not parsed.hostname or parsed.username is not None or parsed.query or parsed.fragment or re.search(r"[\\\s]", url)
                    or parsed.scheme != "https" and not (parsed.scheme == "http" and (local or profile_cfg.get("allow_http") is True))):
                raise ValueError
        except ValueError:
            raise MediaError("Use an authorized HTTPS ComfyUI endpoint (plain HTTP requires loopback or allow_http: true).") from None
        self.url = url.rstrip("/")
        self.config = profile_cfg
        self.identity = fingerprint([owner, self.url, profile_cfg.get("revision")])
        self.uploads = profile_cfg.get("allow_uploads") is True
        self.parallel = profile_cfg.get("parallel", 1)
        if type(self.parallel) is not int or not 1 <= self.parallel <= 16:
            raise MediaError("parallel in the ComfyUI profile must be an integer from 1 to 16 concurrent jobs.")
        self.frame_rule = profile_cfg.get("frame_rule") or {"base": 1, "step": 1}
        self.aliases = profile_cfg.get("model_aliases") if isinstance(profile_cfg.get("model_aliases"), dict) else {}
        self.output_nodes = profile_cfg.get("output_nodes") if isinstance(profile_cfg.get("output_nodes"), dict) else {}
        self.ref_nodes = profile_cfg.get("ref_nodes") if isinstance(profile_cfg.get("ref_nodes"), dict) else {}
        self._auth = {"Authorization": "Bearer " + token} if token else {}
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
        self._models = None

    def frames_for(self, cut):
        return source_frames(cut, self.frame_rule)

    def picture_graph(self, spec, image):
        template = _load_template(self.config, "image")
        return _substitute(template, {
            "prompt": image["prompt"],
            "seed": image["seed"],
            "width": spec["width"],
            "height": spec["height"],
            "prefix": "jig",
        })

    def motion_graph(self, spec, shot, references):
        first = "first" in shot
        if len(references) > (2 if first else 3) or first and not references:
            raise MediaError("Use first/last or up to three reference images, never both.")
        kind = "fl2video" if first else "ref2video"
        template = _load_template(self.config, kind)
        values = {
            "prompt": shot["prompt"],
            "seed": shot["seed"],
            "width": spec["width"],
            "height": spec["height"],
            "frames": self.frames_for(shot["frames"]),
            "prefix": "jig",
        }
        for i, name in enumerate(references):
            values[f"ref_{i}"] = name
            if first and i == 0:
                values["first_frame"] = name
            elif first and i == 1:
                values["last_frame"] = name
        graph = _substitute(template, values)
        # Optional dynamic reference wiring (LoadImage node IDs configured via ref_nodes or conventional "14"+i).
        ref_cfg = self.ref_nodes.get(kind) if isinstance(self.ref_nodes.get(kind), dict) else {}
        target_node = ref_cfg.get("target_node")
        input_keys = ref_cfg.get("input_keys")
        start_id = int(ref_cfg.get("start_node_id", 14))
        if target_node and target_node in graph and isinstance(input_keys, list):
            for i, name in enumerate(references):
                if i < len(input_keys):
                    nid = str(start_id + i)
                    graph[nid] = {"class_type": "LoadImage", "inputs": {"image": name}}
                    graph[target_node]["inputs"][input_keys[i]] = [nid, 0]
        return graph

    def apply_uploaded_refs(self, graph, kind, uploaded_names):
        """Inject uploaded remote image names into LoadImage nodes or ref placeholders."""
        ref_cfg = self.ref_nodes.get(kind) if isinstance(self.ref_nodes.get(kind), dict) else {}
        start_id = int(ref_cfg.get("start_node_id", 14))
        for i, remote in enumerate(uploaded_names):
            nid = str(start_id + i)
            if nid in graph and graph[nid].get("class_type") == "LoadImage":
                graph[nid]["inputs"]["image"] = remote
            else:
                for entry in graph.values():
                    if isinstance(entry, dict) and entry.get("class_type") == "LoadImage":
                        inp = entry.get("inputs") or {}
                        if inp.get("image") in (f"$ref_{i}", "$first_frame" if i == 0 else "$last_frame"):
                            inp["image"] = remote

    def set_prefix(self, graph, is_video, client_id):
        node_id = str(self.output_nodes.get("video" if is_video else "image", "13" if is_video else "9"))
        if node_id in graph and isinstance(graph[node_id].get("inputs"), dict):
            graph[node_id]["inputs"]["filename_prefix"] = client_id
            return
        for entry in graph.values():
            if isinstance(entry, dict) and entry.get("class_type") in ("SaveVideo", "SaveImage"):
                entry.setdefault("inputs", {})["filename_prefix"] = client_id

    def request(self, path, body=None, *, content_type="application/json", target=None):
        if body is not None and not isinstance(body, bytes):
            body = json.dumps(body).encode()
        try:
            req = urllib.request.Request(self.url + path, data=body, headers={**self._auth, "Content-Type": content_type})
            with self._opener.open(req, timeout=90 if target else 30) as response:
                if target:
                    limit = MAX_IMAGE if target.suffix == ".png" else MAX_VIDEO
                    length = response.headers.get("Content-Length")
                    if length is not None and not 0 < int(length) <= limit:
                        raise MediaError("Invalid or oversized ComfyUI output.")
                    with target.open("xb") as dest:
                        while block := response.read(256 << 10):
                            if dest.tell() + len(block) > limit:
                                raise MediaError("ComfyUI output exceeds the per-shot size limit.")
                            dest.write(block)
                        if not dest.tell() or length is not None and dest.tell() != int(length):
                            raise GatewayError()
                    return {}
                limit = 32 << 20 if path == "/object_info" else 4 << 20
                raw = response.read(limit + 1)
                data = json.loads(raw) if len(raw) <= limit else None
                if not isinstance(data, dict):
                    raise GatewayError()
                return data
        except urllib.error.HTTPError as e:
            e.close()
            raise GatewayError(e.code) from None
        except (http.client.HTTPException, OSError, ValueError, RecursionError):
            raise GatewayError() from None

    def resolve(self, graph):
        if self._models is None:
            info = self.request("/object_info")
            models = {}
            for kind, field in LOADERS.items():
                try:
                    choices = info[kind]["input"]["required"][field][0]
                except (KeyError, TypeError, IndexError):
                    choices = []
                models[kind] = set(n for n in choices if isinstance(n, str)) if isinstance(choices, list) else set()
            self._models = models
        for entry in graph.values():
            kind = entry.get("class_type")
            if field := LOADERS.get(kind):
                name = entry.get("inputs", {}).get(field)
                if isinstance(name, str) and self._models.get(kind) and name not in self._models[kind]:
                    alias = self.aliases.get(name.removesuffix(".safetensors")) or self.aliases.get(name)
                    candidate = (alias + ".safetensors") if alias and not alias.endswith(".safetensors") else alias
                    if not candidate or candidate not in self._models[kind]:
                        raise MediaError(f"Required ComfyUI model unavailable: {name}.")
                    entry["inputs"][field] = candidate

    def upload(self, image):
        boundary = uuid.uuid4().hex
        ext = "png" if image.startswith(b"\x89PNG\r\n\x1a\n") else "jpeg" if image.startswith(b"\xff\xd8\xff") else ""
        if not ext or len(image) > MAX_IMAGE:
            raise MediaError("Use a valid PNG or JPEG reference up to 16 MiB.")
        name = uuid.uuid4().hex + "." + ext
        head = f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="{name}"\r\nContent-Type: image/{ext}\r\n\r\n'
        body = head.encode() + image + f"\r\n--{boundary}--\r\n".encode()
        reply = self.request("/upload/image", body, content_type="multipart/form-data; boundary=" + boundary)
        return remote_name(reply.get("name"))

    def submit(self, graph, client_id):
        reply = self.request("/prompt", {"client_id": client_id, "prompt": graph})
        pid = reply.get("prompt_id")
        if not isinstance(pid, str) or not JOB_ID.fullmatch(pid):
            raise GatewayError()
        return pid

    def status(self, pid):
        if not isinstance(pid, str) or not JOB_ID.fullmatch(pid):
            raise MediaError("Invalid saved render job identifier; reconcile before resuming.")
        history = self.request("/history/" + pid)
        if pid not in history:
            queue = self.request("/queue")
            for state in ("running", "pending"):
                rows = queue.get("queue_" + state)
                if isinstance(rows, list) and any(isinstance(r, list) and len(r) > 1 and r[1] == pid for r in rows):
                    return state, {}
            return "not_found", {}
        entry = history[pid]
        if not isinstance(entry, dict) or not isinstance(entry.get("status"), dict):
            raise GatewayError()
        state = entry["status"].get("status_str")
        if state not in ("success", "error", "running", "pending"):
            raise GatewayError()
        return state, entry.get("outputs", {})

    def download(self, outputs, target):
        key = str(self.output_nodes.get("image" if target.suffix == ".png" else "video", "9" if target.suffix == ".png" else "13"))
        candidates = [outputs.get(key)] if isinstance(outputs, dict) and key in outputs else list(outputs.values()) if isinstance(outputs, dict) else []
        for saved in candidates:
            if not isinstance(saved, dict):
                continue
            for kind in ("videos", "gifs", "images"):
                items = saved.get(kind)
                for item in items if isinstance(items, list) else []:
                    if not isinstance(item, dict) or item.get("type", "output") != "output":
                        continue
                    name = remote_name(item.get("filename"))
                    if not name.lower().endswith(target.suffix):
                        continue
                    sub = item.get("subfolder", "")
                    if not isinstance(sub, str) or len(sub) > 1024 or sub and not all(remote_name(p) for p in sub.split("/")):
                        raise MediaError("Invalid ComfyUI output folder.")
                    query = urlencode({"filename": name, "subfolder": sub, "type": "output"})
                    self.request("/view?" + query, target=target)
                    return
        raise MediaError("ComfyUI completed but no matching output was returned.")
