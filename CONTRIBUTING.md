# Contributing to Pigeon Post

## Branching, PR, and Release Workflow

`main` is protected and always kept releasable. Direct pushes to `main` are blocked.

1. **Create a short-lived branch from `main`**:
   - Personal / agent workstreams: `dev-<topic>` (e.g. `dev-slack-sink`, `dev-html-search`)
   - Open-source contributor PRs: `feat/<topic>`, `fix/<topic>`, or `docs/<topic>`
2. **Keep commits clean**: Use conventional prefixes (`feat:`, `fix:`, `docs:`, `chore:`, `ci:`).
3. **Open a Pull Request into `main`**:
   - All CI checks (`test (3.10)` through `test (3.13)`) must pass before merging.
   - Use **Squash and merge** to keep `main` history linear, then delete the branch.
4. **Release**: Tag a semantic version (`git tag v1.1.0 && git push origin v1.1.0`) to draft categorized release notes via `.github/release.yml`.

## Local Development & Verification

```bash
git clone https://github.com/stveshawn1/pigeon-post.git
cd pigeon-post
pip install -e .

# Run full unit tests and offline demo
bash scripts/quickstart.sh
```

## Guidelines

1. Keep the core package runnable on Python 3.9+ standard library only. Any external import must be optional with a stdlib fallback.
2. Never commit `.env`, `config/config.json`, `reading-route.json`, SQLite files, or personal Feishu IDs/webhooks.
3. Preserve Feishu's 29 KB compaction tests in `tests/test_reading.py`.
4. Update `docs/SCHEMA.md` or `docs/CUSTOM_SINKS.md` when adding CLI flags or downstream sinks.
