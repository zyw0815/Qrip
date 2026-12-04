"""Select independent Windows WSL or macOS Lima packaging without cross-builds."""
from pathlib import Path
import platform
import subprocess
import sys

script = 'fetch-windows-apple-runtime.py' if platform.system() == 'Windows' else 'stage-apple-runtime.py'
raise SystemExit(subprocess.call([sys.executable, str(Path(__file__).with_name(script))]))
