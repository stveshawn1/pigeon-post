# CLAUDE.md

Read [AGENTS.md](AGENTS.md) for the complete repository map, setup steps, custom downstream sink contract, and safety rules.

Quick commands:

```bash
# Verify everything works locally
python3 -B -m unittest discover -s tests -v
python3 -m pigeon_post.cli demo ./output

# List available downstream sinks (built-in + custom stubs)
python3 -m pigeon_post.cli sinks

# Test a custom downstream sink without live delivery
python3 -m pigeon_post.cli deliver --sink ./my_sink.py --input examples/tech-daily.json --dry-run
```
