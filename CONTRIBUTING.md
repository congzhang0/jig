# Contributing to jig

Thank you for your interest in contributing to **jig**!

## Engineering principles

jig is intentionally restrained. Before proposing a change, please keep these invariants in mind:

1. **Zero third-party runtime dependencies** — Everything in `jig.py` and `jiglib/` must run on stock Python 3.10+ (stdlib only) and modern browsers (vanilla HTML/CSS/JS, no build toolchain).
2. **Single-file reproducibility** — Every runtime file under `jiglib/` must be explicitly listed in `build.py`'s `FILES` allowlist and pass `python build.py --release` (byte-for-byte reproducible `.pyz`).
3. **Verification integrity** — Never weaken evidence requirements, skip snapshot/fingerprint checks, or allow makers/checks to modify protected `.jig/` rules.
4. **Security by default** — No plaintext secrets returned to the browser, no symlink traversal in project/config reads, no unauthenticated network binding on non-loopback interfaces, and no hardcoded organization domains, IPs, or proprietary model names.
5. **Offline-testable** — Every feature and bug fix must come with fast, deterministic offline unit tests that never hit live models, external networks, or the developer's `~/.jig`.

## Development setup

```bash
# Run the full offline test suite
python -B -m unittest discover -s tests -v

# Check frontend syntax (requires Node.js)
node --check jiglib/web/app.js

# Build and verify jig.pyz
python build.py
python build.py --verify

# Full release gate (requires Node.js and FFmpeg on PATH)
python build.py --release
```

## Pull request checklist

- [ ] Tests added/updated and passing (`python -B -m unittest discover -s tests -v`).
- [ ] If adding a new module under `jiglib/`, it is added to `build.py`'s `FILES` allowlist.
- [ ] No new external dependencies introduced.
- [ ] No organization-specific defaults, internal URLs, or credentials included.
- [ ] Documentation updated if CLI flags, config keys, or workflows changed.
