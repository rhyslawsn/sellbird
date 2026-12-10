"""Build-time patch: SELLBIRD_MENTION_SOURCES env var sets mentions.sources.

The Railway home keeps its own config on the volume, so editing the image's sellbird.yaml
doesn't change it. An env var does, and survives redeploys. Run after patch_remote.py:
python patch_mentions.py /app
"""
import sys
from pathlib import Path

root = Path(sys.argv[1])
p = root / "sellbird/config.py"
s = p.read_text(encoding="utf-8")
old = "        config = SellbirdConfig(**data)\n        config._source_path = str(config_path)"
new = (
    '        _ms = os.environ.get("SELLBIRD_MENTION_SOURCES", "").strip()\n'
    "        if _ms:\n"
    '            data.setdefault("mentions", {})["sources"] = [x.strip().lower() for x in _ms.split(",") if x.strip()]\n'
    + old
)
if s.count(old) != 1:
    sys.exit(f"patch failed: config.py: expected 1 match, got {s.count(old)}")
p.write_text(s.replace(old, new), encoding="utf-8")
print("patched")
