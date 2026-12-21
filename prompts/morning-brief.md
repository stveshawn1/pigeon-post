# Morning Brief Agent Prompt (08:30 Daily + Sunday Weekly)

Copy this prompt into your scheduled AI coding agent (Codex Automations, Claude Code, Antigravity Automations, or cron wrapper):

```text
Run the Morning Three-Channel Brief workflow in the pigeon-post repository.

1. Read and strictly follow `prompts/WORKFLOW.md` for today's date (Asia/Shanghai).
2. Run `python3 -m pigeon_post.send_daily_card --mode <mode> --check YYYY-MM-DD` for `daily`, `finance`, and `geopolitics` (and `weekly` on Sundays). Only process missing editions.
3. For each missing channel, run the deterministic L1-L3 pipeline:
   `collect_candidates -> ranker -> fetch_evidence`, check `glossary --list` and `--history YYYY-MM-DD`, verify primary sources, and draft the brief JSON.
4. Always run `--dry-run` first and confirm `lint_warnings` is empty before sending with the matching idempotency key (`ai-brief-YYYYMMDD`, `fin-brief-YYYYMMDD`, `geo-brief-YYYYMMDD`, `ai-weekly-YYYYMMDD`).
5. Run `--bundle-html` to archive the unified 3-channel interactive HTML locally.
6. Never print credentials, chat IDs, or message IDs. If delivery fails or readback verification fails, report the reason clearly without blind retries.
```
