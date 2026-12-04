"""Public synthetic Linux CPU build: compile C, test result, return evidence."""
import hashlib
import json
import os
import platform
import shutil
import subprocess
from pathlib import Path

if platform.system() != "Linux":
    raise RuntimeError("This canary must run on the remote Linux runtime")
compiler = shutil.which("cc") or shutil.which("gcc")
if not compiler:
    raise RuntimeError("Remote C compiler unavailable")
source = b'#include <stdio.h>\nint main(void) { printf("%d\\n", 6 * 7); return 0; }\n'
Path("canary.c").write_bytes(source)
subprocess.run([compiler, "-O2", "-Wall", "-Werror", "canary.c", "-o", "canary"],
               check=True, capture_output=True, text=True, timeout=45)
result = subprocess.run([str(Path("canary").resolve())], check=True, capture_output=True,
                        text=True, timeout=10)
if result.stdout != "42\n":
    raise RuntimeError("Compiled canary produced incorrect output")
receipt = {"build": "passed", "test": "passed", "system": platform.system(),
           "machine": platform.machine(), "cpu_count": os.cpu_count(),
           "source_sha256": hashlib.sha256(source).hexdigest(), "stdout": result.stdout,
           "compiler": Path(compiler).name, "cuda_used": False}
(Path(os.environ["JCC_OUTPUT_DIR"]) / "build-result.json").write_text(json.dumps(receipt, sort_keys=True) + "\n")
