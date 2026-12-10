"""Build-time patch: signals_propose over MCP (the agent recommends signals; you confirm them).

Run after patch_remote.py:  python patch_signals.py /app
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

# 8. signals_propose over MCP: the agent recommends signals (with a reason) for the user to
# confirm on the Signals screen. It changes no decision: confirmed/skipped signals are left alone.
sub("sellbird/agent_policy.py",
    '    ("POST", r"/api/offer/propose"),       # you confirm it on Your company\n',
    '    ("POST", r"/api/offer/propose"),       # you confirm it on Your company\n'
    '    ("POST", r"/api/signals/propose"),     # a recommendation; you confirm each signal\n')
sub("sellbird/agent_policy.py",
    '    (r"/api/offer/propose", "Propose an offer for you to confirm"),\n',
    '    (r"/api/offer/propose", "Propose an offer for you to confirm"),\n'
    '    (r"/api/signals/propose", "Recommend signals for you to confirm"),\n')
sub("sellbird/mcp_server.py",
    '        return await guarded(lambda c: c.post("/api/offer/propose", {"entry": entry, "why": why}))\n',
    '        return await guarded(lambda c: c.post("/api/offer/propose", {"entry": entry, "why": why}))\n'
    '\n'
    '    @server.tool()\n'
    '    async def signals_propose(codes: list[str], why: str = "") -> dict:\n'
    '        """Recommend signals (codes from signals_list) for the user to confirm on the Signals\n'
    '        screen, with a short reason in `why`. It changes no decision: the user confirms or\n'
    '        skips each one, and a signal they already confirmed or turned off is left as it is."""\n'
    '        return await guarded(lambda c: c.post("/api/signals/propose", {"codes": codes, "why": why}))\n')
sub("sellbird/dashboard.py",
    '@app.post("/api/signals/status")',
    '''SIGNALS_RECOMMENDED_KEY = "signals_recommended"


@app.post("/api/signals/propose")
async def propose_signals(request: Request):
    """Your agent's recommendation of signals, with a reason, for you to confirm.
    Nothing is turned on or off here: it only labels still-proposed signals."""
    try:
        body = await request.json()
    except Exception:
        body = None
    codes = body.get("codes") if isinstance(body, dict) else None
    why = str((body or {}).get("why") or "").strip()[:300] if isinstance(body, dict) else ""
    if (not isinstance(codes, list) or not codes or len(codes) > 30
            or not all(isinstance(c, str) for c in codes)):
        return JSONResponse({"success": False, "message": "Give 1 to 30 signal codes."}, status_code=400)
    from sellbird.signals import seed_signal_catalog
    state = _state()
    await state.init_db()
    await seed_signal_catalog(state)
    known = {s["code"]: s for s in await state.get_signal_codes()}
    try:
        rec = json.loads(await state.get_setting(SIGNALS_RECOMMENDED_KEY) or "{}")
    except ValueError:
        rec = {}
    proposed, decided, unknown = [], [], []
    for code in dict.fromkeys(c.strip().upper() for c in codes):
        sig = known.get(code)
        if not sig:
            unknown.append(code)
        elif sig.get("status") != "proposed":
            decided.append({"code": code, "status": sig.get("status")})
        else:
            rec[code] = why or "Recommended by your agent"
            proposed.append(code)
    await state.set_setting(SIGNALS_RECOMMENDED_KEY, json.dumps(rec))
    return {"success": True, "proposed": proposed, "already_decided": decided, "unknown": unknown}


@app.post("/api/signals/status")''')
sub("sellbird/dashboard.py",
    '        counts = {c["signal_code"]: c for c in await state.signal_counts()}\n',
    '        counts = {c["signal_code"]: c for c in await state.signal_counts()}\n'
    '        try:\n'
    '            recommended = json.loads(await state.get_setting(SIGNALS_RECOMMENDED_KEY) or "{}")\n'
    '        except ValueError:\n'
    '            recommended = {}\n')
sub("sellbird/dashboard.py",
    '                    "observations": seen.get("observations", 0),\n                })',
    '                    "observations": seen.get("observations", 0),\n'
    '                    "recommended": recommended.get(sig["code"], "") if sig.get("status") == "proposed" else "",\n'
    '                })')
sub("sellbird/web/app.js",
    "function sigRow(sig) {\n",
    "function sigRow(sig) {\n"
    "  const rec = sig.recommended\n"
    "    ? '<div class=\"sig-desc\"><b>Your agent recommends this:</b> ' + escHtml(sig.recommended) + '</div>' : '';\n")
sub("sellbird/web/app.js",
    "      '<div class=\"sig-desc\">' + escHtml(sig.description) + '</div>' +\n      '<div class=\"sig-meta\">' +",
    "      '<div class=\"sig-desc\">' + escHtml(sig.description) + '</div>' + rec +\n      '<div class=\"sig-meta\">' +")
print("patched")
