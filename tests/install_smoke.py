"""Run smoke test against a freshly installed local wheel (no network)."""
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import venv

base = Path(__file__).resolve().parents[1]
wheel = base / "dist" / "pflreview-1.0.0-py3-none-any.whl"
if not wheel.is_file():
    raise SystemExit("Build the local wheel first.")
with tempfile.TemporaryDirectory() as directory:
    root = Path(directory)
    venv.EnvBuilder(with_pip=True).create(root / "env")
    scripts = root / "env" / ("Scripts" if os.name == "nt" else "bin")
    python = scripts / ("python.exe" if os.name == "nt" else "python")
    cli = scripts / ("pflreview.exe" if os.name == "nt" else "pflreview")
    env = {k:v for k,v in os.environ.items() if k != "PYTHONPATH"}
    subprocess.run([str(python), "-m", "pip", "install", "--no-index", "--no-deps", str(wheel)],
                   cwd=root, env=env, check=True)
    subprocess.run([str(python), "-m", "pip", "check"], cwd=root, env=env, check=True)
    version = subprocess.check_output([str(cli), "--version"], cwd=root, env=env, text=True).strip()
    if version != "PFLReview 1.0.0":
        raise SystemExit("Unexpected installed CLI version.")
    result = subprocess.run([str(cli), "compare", str(base/"examples/before/manifest.json"),
                             str(base/"examples/after/manifest.json"), "--json"], cwd=root, env=env,
                            capture_output=True, text=True, timeout=10)
    if result.returncode != 1:
        raise SystemExit("Installed demo did not return expected changes.")
    data = json.loads(result.stdout)
    if data["counts"]["masked-change"] != 2 or data["counts"]["source-changed"] != 1 or "rdisp/" in result.stdout:
        raise SystemExit("Unexpected installed demo; redaction or counts failed.")
    print(version + " clean-env wheel install and redacted demo PASS.")
