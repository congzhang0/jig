# Contributing to jig

Thank you for your interest in contributing to **jig**!

## Engineering principles

jig is intentionally restrained. Before proposing a change, please keep these invariants in mind:

1. **Zero third-party runtime dependencies** — Everything in `jig.py` and `jiglib/` must run on stock Python 3.10+ (stdlib only) and modern browsers (vanilla HTML/CSS/JS, no build toolchain).
2. **Single-file reproducibility** — Every runtime file under `jiglib/` must be explicitly listed in `build.py`'s `FILES` allowlist and pass `python build.py --release` (byte-for-byte reproducible `.pyz`).
3. **Verification integrity** — Never weaken evidence requirements, skip snapshot/fingerprint checks, or allow makers/checks to modify protected `.jig/` rules.
4. **Security by default** — No plaintext secrets returned to the browser, no symlink traversal in project/config reads, no unauthenticated network binding on non-loopback interfaces, and no hardcoded organization domains, IPs, or proprietary model names.
5. **Offline-testable** — Every feature and bug fix must come with fast, deterministic offline unit tests that never hit live models, external networks, or the developer's `~/.jig`.

6. **Honest claims** — Label sample data and simulations. Say what was tested, with which version, and what was not. Do not publish an effectiveness or savings figure without a reproducible measurement.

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

The README terminal image is rendered from real `jig --demo` output. If that
output changes, regenerate it with `python docs/assets/render_demo.py` (needs
Pillow; development only).

## Publishing a release

One-time setup for a maintainer: create the GitHub Actions environment `pypi`
and restrict it to release tags. Configure a [PyPI Trusted Publisher](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/)
for `jig-loop`, owner `congzhang0`, repository `jig`, workflow `release.yml`,
environment `pypi`. For the first release use a pending publisher. No API
token is needed.

1. Match the version in `pyproject.toml`, `jiglib/__init__.py` and the banner,
   and date the changelog. Run **Release jig** manually on the candidate commit.
   This builds and tests the artifacts without publishing them.
2. After the checks pass, push the matching `vX.Y.Z` tag. The workflow verifies
   the tag, publishes the tested `.pyz`, checksum, wheel and source archive
   on GitHub, then uploads the same Python packages to PyPI. Only the PyPI job has
   OIDC write permission. If its setup fails, correct it and rerun the failed
   job, not the successful GitHub release.
3. Confirm the published version with `uvx --from jig-loop==X.Y.Z jig --demo`.

To reproduce the Python packaging step locally in a clean virtual environment:

```sh
python -m pip install build twine
python -I -m build --outdir dist/python
python -I -m twine check --strict dist/python/*
```

Use `-I` to avoid importing the repository's `build.py` instead of the `build`
package. These are packaging tools only, not jig runtime dependencies.

## Pull request checklist

- [ ] Tests added/updated and passing (`python -B -m unittest discover -s tests -v`).
- [ ] If adding a new module under `jiglib/`, it is added to `build.py`'s `FILES` allowlist.
- [ ] No new external dependencies introduced.
- [ ] No organization-specific defaults, internal URLs, or credentials included.
- [ ] Documentation updated if CLI flags, config keys, or workflows changed.
