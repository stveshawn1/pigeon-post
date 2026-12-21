# Evening Incremental Brief Agent Prompt (19:30 Daily)

```text
Run the Evening Incremental Brief workflow in the pigeon-post repository.

1. Read and strictly follow `prompts/WORKFLOW.md` (Evening section) for today's date (Asia/Shanghai).
2. Check missing status with `python3 -m pigeon_post.send_daily_card --mode evening --check YYYY-MM-DD`. If already completed, stop.
3. Check `--history YYYY-MM-DD` and collect only material, primary-source-verified developments that emerged after 08:30 today (1-3 deep reads max, no quick_signals).
4. If there is no material new signal and upstream sources are healthy, record a quiet run via:
   `python3 -m pigeon_post.send_daily_card --mode evening --quiet YYYY-MM-DD`
   and do NOT send an empty message.
5. Otherwise, run `--dry-run` (confirm zero `lint_warnings`) and send with `--idempotency-key ai-evening-YYYYMMDD`.
```
