# Contributing to Pigeon Post

Thank you for your interest in contributing!

## Development Setup

```bash
git clone https://github.com/stveshawn1/pigeon-post.git
cd pigeon-post
pip install -e .
```

## Running Tests & Verification

```bash
# Unit tests
python3 -B -m unittest discover -s tests -v

# Zero-config offline demo (HTML + Feishu Card 2.0 + DocxXML)
pigeon-post demo ./output
```

## Guidelines

1. **Keep the core zero-dependency**: New modules in `pigeon_post/` should use the Python 3.9+ standard library unless an optional dependency has a graceful stdlib fallback (like `lxml` in `fetch_evidence.py`).
2. **Never commit credentials or personal IDs**: Keep `config/config.json`, `.env`, SQLite files, and chat/app IDs out of git.
3. **Preserve 29 KB card safety**: Any change to `cards.py` must pass the full-load compaction tests in `tests/test_reading.py`.
4. **Update documentation**: Update `docs/SCHEMA.md` or `README.md` when adding CLI flags, channels, or schema fields.
