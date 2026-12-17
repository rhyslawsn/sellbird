"""Build-time patch: say why a Claude call failed, and wait out a usage limit.

The CLI prints its reason (usage limit, expired login) on stdout and exits 1, so the log showed only
"Claude exited with code 1:". Now the reason is logged. A usage limit pauses Claude calls for 15
minutes, shown on the dashboard, instead of three tries per call; nothing is decided or written
without it. Shared mailbox domains (gmail.com...) are never added as companies.
Run after patch_data_sources.py:  python patch_claude_errors.py /app
"""
import sys
from pathlib import Path

root = Path(sys.argv[1])


def sub(path, old, new):
    p = root / path
    s = p.read_text(encoding="utf-8")
    if s.count(old) != 1:
        sys.exit(f"patch failed: {path}: expected 1 match, got {s.count(old)} for {old[:70]!r}")
    p.write_text(s.replace(old, new), encoding="utf-8")


B = "sellbird/brain.py"
sub(B, "USAGE_LIMIT_PAUSE_SECONDS = 3600\n", """USAGE_LIMIT_PAUSE_SECONDS = 3600
CLAUDE_LIMIT_PAUSE_SECONDS = 900
_CLAUDE_LIMIT_RE = re.compile(r"(usage|session|weekly|5-hour|opus|sonnet) limit|hit your limit|limit reached|out of (extra )?usage", re.I)
""")
sub(B, "    async def _start_usage_pause(self):\n        self._usage_limited_until = time.monotonic() + USAGE_LIMIT_PAUSE_SECONDS\n        until = time.time() + USAGE_LIMIT_PAUSE_SECONDS\n",
    "    async def _start_usage_pause(self, seconds: float | None = None):\n        seconds = USAGE_LIMIT_PAUSE_SECONDS if seconds is None else seconds\n        self._usage_limited_until = time.monotonic() + seconds\n        until = time.time() + seconds\n")
sub(B, """        from sellbird import claude_runtime

        # Never start an unisolated call""", """        from sellbird import claude_runtime

        await self._expire_usage_pause()
        if self.paused_reason and not self.unavailable:
            logger.debug(f"Claude call skipped: {self.paused_reason}")
            return ""
        # Never start an unisolated call""")
sub(B, """                    error = stderr.decode(errors="replace").strip()
                    logger.error(
                        f"Claude exited""", """                    error = stderr.decode(errors="replace").strip()
                    if not error:
                        said, payload = self._parse_result_payload(stdout.decode(errors="replace").strip())
                        error = said or str((payload or {}).get("subtype") or "") or "it gave no reason"
                    logger.error(
                        f"Claude exited""")
sub(B, """                    if any(p in error.lower() for p in _NON_RETRYABLE_PATTERNS):
                        logger.error(
                            "Non-retryable Claude error (auth). \"""", """                    if _CLAUDE_LIMIT_RE.search(error):
                        await self._start_usage_pause(CLAUDE_LIMIT_PAUSE_SECONDS)
                        return ""
                    if any(p in error.lower() for p in _NON_RETRYABLE_PATTERNS):
                        logger.error(
                            "Non-retryable Claude error (auth). \"""")
sub(B, """                    logger.error(f"Claude reported an error: {response[:300]}")
                    last_error = response
""", """                    logger.error(f"Claude reported an error: {response[:300]}")
                    last_error = response
                    if _CLAUDE_LIMIT_RE.search(response):
                        await self._start_usage_pause(CLAUDE_LIMIT_PAUSE_SECONDS)
                        return ""
""")
sub("sellbird/agents/scout.py", """        if not domain:
            return True, ""
        cache = await self._fit_cache()
""", """        if not domain:
            return True, ""
        from sellbird.state import FREE_MAIL_DOMAINS
        if domain in FREE_MAIL_DOMAINS:
            return False, "it is a shared mailbox domain, not a company"
        cache = await self._fit_cache()
""")
print("patched")
