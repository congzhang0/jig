# Open-Core + Thin Site Overlay

If your team runs **jig** internally with organization defaults (email domain, corporate model gateway, team auth service, custom ComfyUI workflow templates, or internal systemd units), **do not fork the codebase**.

Instead, keep a tiny private overlay directory and bundle it directly into your site's `jig.pyz` at build time using `build.py --overlay`.

## Directory layout

```text
my-team-jig-overlay/
├── site.json              # Organization default settings (lowest precedence after user config & env vars)
├── workflows/             # Optional ComfyUI workflow templates bundled into jiglib/workflows/
│   ├── image.json
│   ├── ref2video.json
│   └── fl2video.json
└── systemd/               # Optional internal service unit files (never bundled into jig.pyz)
```

## Example `site.json`

```json
{
  "harness": "claude",
  "domain": "corp.example",
  "admin_email": "admin@corp.example",
  "auth_url": "https://auth.corp.example",
  "auth_endpoint": "/api/jig/auth",
  "gateway_url": "https://llm-gateway.corp.example",
  "preferred_model": "team-default-model",
  "model_limits": {
    "team-default-model": [262144, 32768]
  },
  "webhook_format": "teams"
}
```

> **Never put secrets (`api_key`, `webhook_url`, admin passwords, or ComfyUI tokens) inside `site.json`.** Keep secrets on the host under `~/.jig/` (`config.json`, `admin.json`, `comfy/*.json`) with mode `0600`.

## Building and verifying your internal `jig.pyz`

From a clean checkout of upstream `jig`:

```bash
python build.py --overlay /path/to/my-team-jig-overlay dist/jig.pyz
python build.py --overlay /path/to/my-team-jig-overlay --verify dist/jig.pyz
python dist/jig.pyz --self-test
```

### Why this pattern works

- **Zero merge conflicts**: Every upstream fix to the runner, evidence gate, process isolation, or dashboard applies cleanly to your internal distribution on the next build.
- **No accidental leaks**: Upstream stays 100% generic with zero internal hostnames, IPs, domains, or proprietary model names.
- **Standard deployment**: Stage and roll back your overlay `.pyz` on POSIX servers with `deploy.py` just like any upstream release.
