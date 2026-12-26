# ComfyUI Media Pipeline

jig verifies delivered videos locally with **FFmpeg** (`jiglib/media.py`), independent of how the footage was created.

When a wish also requires generating original stills or video shots headlessly, jig includes a **config-driven ComfyUI transport** (`jiglib/comfy.py` + `jiglib/production.py`) with zero hardcoded models or proprietary node graphs.

## Enabling ComfyUI rendering

Create a private profile outside every project (mode `0600` on POSIX):

- Single-user local or CLI wishes: `~/.jig/comfy/default.json` (or `~/.jig/comfy/cli.json`)
- Team dashboard wishes: `~/.jig/comfy/<user-email>.json` (team users never inherit `default.json` or `cli.json`)

Example `~/.jig/comfy/default.json`:

```json
{
  "url": "http://127.0.0.1:8188",
  "token": "",
  "allow_http": false,
  "allow_uploads": true,
  "parallel": 1,
  "revision": 1,
  "frame_rule": {"base": 1, "step": 1},
  "output_nodes": {"image": "9", "video": "13"},
  "model_aliases": {},
  "workflow_dir": "~/.jig/comfy/workflows",
  "ref_nodes": {
    "ref2video": {"target_node": "6", "input_keys": ["ref_0", "ref_1", "ref_2"], "start_node_id": 14},
    "fl2video": {"target_node": "6", "input_keys": ["first_frame", "last_frame"], "start_node_id": 14}
  }
}
```

### Profile fields

| Field | Description |
| --- | --- |
| `url` | Authorized ComfyUI API endpoint (`/prompt`, `/history`, `/queue`, `/view`, `/object_info`, `/upload/image`). HTTPS is required unless pointing to loopback (`127.0.0.1` / `localhost` / `::1`) or `allow_http: true` on a trusted LAN. |
| `token` | Optional bearer token sent via `Authorization: Bearer ...`. Never enters project files. |
| `allow_uploads` | Must be `true` to upload reference PNG/JPEG images or continuity frames. |
| `parallel` | Concurrent render jobs (`1`–`16`). |
| `revision` | Bump when changing models or workflows to invalidate cached shot receipts. |
| `frame_rule` | Legal clip length rule `base + step * k` (e.g. `{"base": 5, "step": 17}` for 5+17k models, or `{"base": 1, "step": 1}` for arbitrary frame counts). jig requests the shortest legal clip and trims with FFmpeg. |
| `workflows` / `workflow_dir` | Inline JSON dicts or a folder containing `image.json`, `ref2video.json`, and `fl2video.json`. |
| `output_nodes` | Node IDs in your workflow that save the output PNG (`image`) or MP4 (`video`). |
| `model_aliases` | Optional fallback model name map when `/object_info` reports a quantized/renamed checkpoint. |

## Workflow placeholders

In your ComfyUI API-format workflow JSON, use exact string placeholders:

- `$prompt` — Shot or still prompt text
- `$seed` — Integer seed (`0 .. 2^63 - 1`)
- `$width`, `$height` — Frame dimensions in pixels
- `$frames` — Computed source frame count (per `frame_rule`)
- `$prefix` — Output filename prefix (replaced with unique job `client_id` on submit)
- `$ref_0`, `$ref_1`, `$ref_2`, `$first_frame`, `$last_frame` — Uploaded reference filenames (or use `ref_nodes` for dynamic `LoadImage` node injection)

## Brief & maker contract

1. The reviewer authorizes rendering in `.jig/brief.json` with `"render": true` (and optional `"render_refs": ["ref.png"]` for goal-start reference images).
2. The maker writes `video-plan.json` with `images`, `movies`, and optional intermediate `tracks`, writes `ready` to `.jig/render`, and finishes with `DONE`.
3. Only the runner submits jobs, saves durable receipts outside the project before every POST, trims/assembles with FFmpeg, writes `.jig/shots/index.json` + thumbnail sheets, and refuses to overwrite manually edited files.
