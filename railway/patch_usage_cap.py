"""Build-time patch: the Claude usage cap is a dashboard option, and hitting it no longer idles the engine.

Upstream, going over usage.max_daily_claude_percent put the whole cycle to sleep for an hour.
Now the cap comes from the dashboard option usage_max_percent (default: the yaml value), and over the
cap the cycle still reads websites (no Claude calls) and rechecks after the normal interval.
Run after patch_event_campaigns.py:  python patch_usage_cap.py /app
"""
import sys
from pathlib import Path

root = Path(sys.argv[1])


def sub(path, old, new):
    p = root / path
    s = p.read_text(encoding="utf-8")
    if s.count(old) != 1:
        sys.exit(f"patch failed: {path}: expected 1 match, got {s.count(old)} for {old[:60]!r}")
    p.write_text(s.replace(old, new), encoding="utf-8")


M = "sellbird/main.py"

sub(M, "            if not await brain.is_within_budget(\n                max_calls, max_percent=config.usage.max_daily_claude_percent\n            ):\n"
       "                logger.info(\n"
       "                    f\"{brain.provider_label} usage limit reached \"\n"
       "                    f\"({config.usage.max_daily_claude_percent}% of quota or \"\n"
       "                    f\"{max_calls} calls). Sleeping 1h, then re-checking.\"\n"
       "                )\n"
       "                if await _interruptible_sleep(3600, stop_event):\n"
       "                    break\n"
       "                continue\n",
'''            from sellbird import engine_options
            cap = float(engine_options.get("usage_max_percent"))
            max_calls = max(int(float(engine_options.get("usage_daily_calls")) * (cap / 100)), 1)
            if not await brain.is_within_budget(max_calls, max_percent=cap):
                logger.info(
                    f"{brain.provider_label} usage cap reached ({cap:.0f}% of quota or "
                    f"{max_calls} calls). Writing and deciding wait; reading websites goes on. "
                    f"Re-checking in {config.usage.heartbeat_interval_minutes} minutes."
                )
                try:
                    if (await state.get_state_summary()).get("unprofiled", 0):
                        await _run_agents([("profile", run_profile_stage(state, limit=25, config=config))])
                except Exception as e:
                    logger.warning(f"Profiling over the usage cap failed: {type(e).__name__}")
                if await _interruptible_sleep(interval, stop_event):
                    break
                continue
''')
