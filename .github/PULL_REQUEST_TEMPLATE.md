## Summary
Brief description of the change and why it is needed.

## Verification
- [ ] `python -B -m unittest discover -s tests -v` passes
- [ ] `node --check jiglib/web/app.js` passes (if UI touched)
- [ ] `python -B build.py && python -B build.py --verify` passes
- [ ] Zero third-party runtime dependencies added
- [ ] No hardcoded organization URLs, IPs, credentials, or personal data
- [ ] Documentation updated (`README.md`, `docs/`, `CHANGELOG.md`) if user-facing behavior changed
