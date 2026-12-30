#!/usr/bin/env python3
import subprocess, sys
cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--onefile", "--windowed",
       "--name", "puppy-drive", "--collect-all", "drivecore", "puppy_drive.py"]
print("Running:", " ".join(cmd)); raise SystemExit(subprocess.call(cmd))
