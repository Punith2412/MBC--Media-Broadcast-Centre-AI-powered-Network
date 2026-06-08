"""
patch_distro.py — Fixes two problems:
  1. Patches distro __init__.py to stop corrupting argparse on Python 3.14
  2. Rewrites _env and .env with correct keys

Run from MBC folder: python patch_distro.py
"""
import sys
import re
from pathlib import Path

BASE = Path(__file__).resolve().parent

# ── 1. Find and patch distro ──────────────────────────────────────────────────

distro_candidates = []
for p in sys.path:
    for name in ["distro/__init__.py", "distro/distro.py"]:
        candidate = Path(p) / name
        if candidate.exists():
            distro_candidates.append(candidate)

if not distro_candidates:
    print("[ERROR] Cannot find distro package files in sys.path")
    sys.exit(1)

for distro_path in distro_candidates:
    print(f"\n[PATCHING] {distro_path}")
    content = distro_path.read_text(encoding="utf-8")

    if "# argparse-patched" in content:
        print("  [OK] Already patched, skipping.")
        continue

    top_level = re.findall(r'^import argparse\s*$', content, re.MULTILINE)
    if not top_level:
        print("  [OK] No top-level 'import argparse' found, skipping.")
        continue

    # Remove all top-level argparse imports
    content = re.sub(r'^import argparse\s*\n', '# argparse-patched\n', content, flags=re.MULTILINE)

    # Inject local import before first argparse.ArgumentParser usage
    content = re.sub(
        r'([ \t]+)(argparse\.ArgumentParser)',
        lambda m: m.group(1) + "import argparse  # injected\n" + m.group(1) + m.group(2),
        content,
        count=1
    )

    distro_path.write_text(content, encoding="utf-8")
    print(f"  [OK] Patched successfully.")

# ── 2. Rewrite _env and .env ──────────────────────────────────────────────────

ENV_CONTENT = (
    "MAIL_USERNAME=punithpatil2412@gmail.com\n"
    "MAIL_PASSWORD=vyjplfhnmkucjwnz\n"
    "MAIL_FROM=punithpatil2412@gmail.com\n"
    "SECRET_KEY=5f10666ce41f4496eb490cb899a3397e1e04525688566e0e4726ac444b8601ce\n"
    "PEXELS_API_KEY=QGwBR6Z7QxjRriK1fgq5H6hWafk1EecRLM9dDEaDGXswfdOEmHCe8Uqa\n"
    "PEXELS_KEY=QGwBR6Z7QxjRriK1fgq5H6hWafk1EecRLM9dDEaDGXswfdOEmHCe8Uqa\n"
    "SITE_URL=http://127.0.0.1:5000\n"
    "GROQ_API_KEY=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\n"
    "NEWSDATA_KEY=pub_cdc1200a845c4d6781b2c9a951e024b2\n"
)

for fname in ["_env", ".env"]:
    p = BASE / fname
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(ENV_CONTENT)
    print(f"\n[OK] Rewrote {p}")

print("\n[ALL DONE] Now run: python auto_news_fetcher.py")