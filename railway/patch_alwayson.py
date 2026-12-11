"""Build-time patch: finding people never stops; only emailing has downtime.

Upstream, quiet hours put the whole engine to sleep (no prospecting, writing, profiling or
analysis), and a day's worth of prospects with no verified email pauses Scout for a day.
This patch changes both:
  * Quiet hours (usage.quiet_hours) keep Scout, the Writer, the profiler and the Analyst running.
    In quiet hours nothing is sent and replies are not read or answered; they wait for the
    operator's hours, as before. Drafts still land in the Outbox for approval.
    SELLBIRD_QUIET_HOURS_WORK=0 restores the full sleep.
  * A backlog of prospects with no usable email is logged as a warning and prospecting goes on.
    SELLBIRD_PAUSE_PROSPECTING_ON_BACKLOG=1 restores the one-day pause.
Run after patch_people_search.py:  python patch_alwayson.py /app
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

sub(M, "def sends_through_quiet_hours(config: SellbirdConfig) -> bool:",
    '''def _env_flag(name: str, default: str) -> bool:
    import os
    return os.environ.get(name, default).strip().lower() not in ("0", "false", "no", "off", "")


def works_through_quiet_hours() -> bool:
    """Quiet hours stop only sending (and reading replies); finding and writing go on."""
    return _env_flag("SELLBIRD_QUIET_HOURS_WORK", "1")


def sends_through_quiet_hours(config: SellbirdConfig) -> bool:''')

sub(M, "            if quiet and not send_only:\n                sleep_for = seconds_until_quiet_hours_end(config)\n",
    "            background = bool(quiet and not send_only and works_through_quiet_hours())\n"
    "            if quiet and not send_only and not background:\n"
    "                sleep_for = seconds_until_quiet_hours_end(config)\n")

sub(M, "                summary = await state.get_state_summary()\n"
       "                action = await decide_next_action(brain, state, config, summary=summary)\n",
    '''                summary = await state.get_state_summary()
                if background:
                    logger.info("Quiet hours: finding people and writing drafts go on; "
                                "nothing is sent and replies wait for your hours.")
                    # Nothing deploys tonight, so a ready draft must not win the cycle.
                    summary = {**summary, "draft_campaigns": 0}
                action = await decide_next_action(brain, state, config, summary=summary)
''')

sub(M, '''            if action == "send_campaign":
                send_tasks.append(("send_campaign", sender.run))
            elif sender.is_native:
                send_tasks.append(("send_outbox", sender.run))
            if sender.is_native or has_open_convos:''',
    '''            if background:
                pass  # quiet hours: no sending, no replies
            elif action == "send_campaign":
                send_tasks.append(("send_campaign", sender.run))
            elif sender.is_native:
                send_tasks.append(("send_outbox", sender.run))
            if not background and (sender.is_native or has_open_convos):''')

# A backlog of unusable prospects is a warning, not a pause.
sub(M, '''    elif unusable_backlog_notice(summary):
        action, reason = "idle", "a day's worth of prospects with no usable email"
        logger.warning(unusable_backlog_notice(summary))
    else:
        action, reason = "prospect", f"{new_prospects} new prospect(s), none ready to write for"
''', '''    elif unusable_backlog_notice(summary) and _env_flag("SELLBIRD_PAUSE_PROSPECTING_ON_BACKLOG", "0"):
        action, reason = "idle", "a day's worth of prospects with no usable email"
        logger.warning(unusable_backlog_notice(summary))
    else:
        if unusable_backlog_notice(summary):
            logger.warning("Many prospects have no verified email yet; finding people goes on. "
                           "Check the email verifier key and its credits.")
        action, reason = "prospect", f"{new_prospects} new prospect(s), none ready to write for"
''')
print("patched")
