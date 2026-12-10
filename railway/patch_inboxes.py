"""Build-time patch: Resend as an extra-inbox kind on the Inboxes page.

Run after patch_remote.py and patch_signals.py:  python patch_inboxes.py /app
An extra Resend inbox is an address on a domain verified in the Resend account whose API key
is saved under Sending and keys. No keychain is needed: the key is the account's.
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


# ── engine: sellbird/mailboxes.py ──
sub("sellbird/mailboxes.py",
    'PROVIDERS = ("google", "microsoft", "smtp")\nBUILT_IN_CONNECTIONS = ("oauth", "smtp")',
    'PROVIDERS = ("google", "microsoft", "smtp", "resend")\nBUILT_IN_CONNECTIONS = ("oauth", "smtp", "resend")')
sub("sellbird/mailboxes.py",
    '    from sellbird import extensions\n    builder = extensions.registry().mailbox_connections.get(connection)',
    '    if connection == "resend":\n'
    '        from sellbird.integrations.resend_mail import ResendProvider\n'
    '        from sellbird.paths import PROJECT_ROOT\n'
    '        return ResendProvider(config, env, identity=identity, reply_to="",\n'
    '                              seen_path=PROJECT_ROOT / "data" / f"resend-seen-{row[\'id\']}.json")\n'
    '    from sellbird import extensions\n    builder = extensions.registry().mailbox_connections.get(connection)')
sub("sellbird/mailboxes.py",
    '# ── One cycle\'s view of every inbox ──',
    'async def connect_resend_mailbox(store: MailboxStore, config, *, address: str,\n'
    '                                 display_name: str, warmup_started_at: str) -> str:\n'
    '    """An address on a domain verified in the Resend account (RESEND_API_KEY). The key is\n'
    '    the account\'s, kept in .env with the other keys, so nothing goes in the keychain."""\n'
    '    import os\n'
    '    check_provider_allows_inboxes(config)\n'
    '    if not os.getenv("RESEND_API_KEY", "").strip():\n'
    '        raise ConnectRefused("Add your Resend API key under Sending and keys first. One key "\n'
    '                             "covers every address on your verified domains.")\n'
    '    addr, mailbox_id = await _check_address(store, config, address)\n'
    '    warmup = check_warmup_start(warmup_started_at)\n'
    '    return await _insert(store, mailbox_id=mailbox_id, address=addr, provider="resend",\n'
    '                         connection="resend", display_name=display_name, credential_ref="",\n'
    '                         warmup_started_at=warmup)\n\n\n'
    '# ── One cycle\'s view of every inbox ──')

# ── routes: sellbird/inbox_routes.py ──
sub("sellbird/inbox_routes.py",
    "connect_smtp_mailbox, load_inboxes,",
    "connect_smtp_mailbox, connect_resend_mailbox, load_inboxes,")
sub("sellbird/inbox_routes.py",
    '    "smtp": "Fill in the SMTP settings under channels.email in sellbird.yaml and the "',
    '    "resend": "Add your Resend API key and From address under Sending and keys, then press Test.",\n'
    '    "smtp": "Fill in the SMTP settings under channels.email in sellbird.yaml and the "')
sub("sellbird/inbox_routes.py",
    '    if kind not in ("gmail", "microsoft", "smtp"):\n        return _refuse("Connect gmail, microsoft or smtp.", 404)',
    '    if kind not in ("gmail", "microsoft", "smtp", "resend"):\n        return _refuse("Connect gmail, microsoft, smtp or resend.", 404)')
sub("sellbird/inbox_routes.py",
    '    if kind == "smtp":\n        return await _connect_smtp(body, address, name, warmup, config, env)\n',
    '    if kind == "smtp":\n        return await _connect_smtp(body, address, name, warmup, config, env)\n'
    '    if kind == "resend":\n        return await _connect_resend(address, name, warmup, config, env)\n')
sub("sellbird/inbox_routes.py",
    '@router.post("/api/inboxes/{mailbox_id}/test")',
    'async def _connect_resend(address, name, warmup, config, env):\n'
    '    store, secrets = _store(), _secrets()\n'
    '    await store.init_db()\n'
    '    try:\n'
    '        mailbox_id = await connect_resend_mailbox(store, config, address=address,\n'
    '                                                  display_name=name, warmup_started_at=warmup)\n'
    '    except ConnectRefused as e:\n'
    '        return _refuse(str(e))\n'
    '    await store.log_action(action_type="inbox_connected", agent="you",\n'
    '                           details={"inbox": address, "provider": "resend"})\n'
    '    ok, detail = await _test(await store.get_mailbox(mailbox_id), config, env, secrets)\n'
    '    return {"success": True, "address": address, "test_ok": ok, "test_detail": detail}\n\n\n'
    '@router.post("/api/inboxes/{mailbox_id}/test")')

# ── page: sellbird/web/app.js ──
JS = "sellbird/web/app.js"
sub(JS,
    "  smtp: ['Other (SMTP)', 'Any other email host, with its SMTP server and password.'],\n};",
    "  smtp: ['Other (SMTP)', 'Any other email host, with its SMTP server and password.'],\n"
    "  resend: ['Resend', 'An address on a domain verified in Resend. Uses your Resend API key, no sign-in.'],\n};")
sub(JS,
    "Gmail, Microsoft 365 or SMTP. ' +", "Gmail, Microsoft 365, SMTP or Resend. ' +")
sub(JS,
    "  } else if (!can[_addKind]) {\n    note = connectSetupNotice(_addKind);",
    "  } else if (_addKind === 'resend') {\n"
    "    note = '<p class=\"form-hint\">Uses the Resend API key saved under Sending and keys, so there is no sign-in. "
    "The address must be on a domain verified in Resend. To read its replies, that domain\\'s inbound mail must point at Resend.</p>';\n"
    "  } else if (!can[_addKind]) {\n    note = connectSetupNotice(_addKind);")
sub(JS,
    "  note += '<div class=\"modal-section\"><h4>Or from your terminal</h4>",
    "  if (_addKind !== 'resend') note += '<div class=\"modal-section\"><h4>Or from your terminal</h4>")
sub(JS,
    "const disabled = _addKind !== 'smtp' && !can[_addKind];",
    "const disabled = _addKind !== 'smtp' && _addKind !== 'resend' && !can[_addKind];")
sub(JS,
    "(_addKind === 'smtp' ? 'Connect' : 'Sign in with '",
    "(_addKind === 'smtp' || _addKind === 'resend' ? 'Connect' : 'Sign in with '")
sub(JS,
    "  go.disabled = true;\n  addStatus('info', _addKind === 'smtp' ? 'Connecting and checking the sign-in...' : 'Opening the sign-in...');",
    "  const direct = _addKind === 'smtp' || _addKind === 'resend';\n"
    "  go.disabled = true;\n  addStatus('info', direct ? 'Connecting and checking it...' : 'Opening the sign-in...');")
sub(JS,
    "  if (_addKind === 'smtp') {\n    showToast('Connected ' + r.address, 'success');",
    "  if (direct) {\n    showToast('Connected ' + r.address, 'success');")
sub(JS,
    "    body += '<div class=\"modal-section\"><h4>Settings</h4><p>Your main mailbox comes from sellbird.yaml: ' +\n"
    "      'its address is persona.email, its daily cap is channels.email.per_inbox_daily_cap, and pausing it pauses ' +\n"
    "      'all sending, in the Outbox.</p></div>';",
    "    body += '<div class=\"modal-section\"><h4>Settings</h4><p>' + (ib.provider === 'resend'\n"
    "      ? 'Your main mailbox sends with Resend: its key, From address and Reply-To are under Sending and keys. ' +\n"
    "        'Its daily cap is channels.email.per_inbox_daily_cap, and pausing it pauses all sending, in the Outbox.'\n"
    "      : 'Your main mailbox comes from sellbird.yaml: ' +\n"
    "        'its address is persona.email, its daily cap is channels.email.per_inbox_daily_cap, and pausing it pauses ' +\n"
    "        'all sending, in the Outbox.') + '</p></div>';")
print("patched")
