#!/usr/local/bin/python3 -I
"""Start one of the radio's processes (``cookie_jar_sdr``).

The image has this file once for each of them, as ``/usr/local/bin/radio-controller`` and so on,
because AppArmor goes by the path of the program that is started (``apparmor.txt``). The file's
name says which one it is. ``radio.sh`` runs it, as a user of its own and with an environment
that holds no secret.
"""

import runpy
import sys
from pathlib import Path

# -I leaves out the current directory and what PYTHON* variables add. Last, so that nothing in
# there can take the place of the standard library.
sys.path.append("/app")

#: Each name with its module, if that has another one.
PROCESSES = ("controller", "api", "gate", "scanner", "dsp", "agent", "decoder", "sdrctl")
MODULES = {"decoder": "decoders"}

if __name__ == "__main__":
    name = Path(__file__).name.removeprefix("radio-")
    if name not in PROCESSES:
        raise SystemExit(f"{name} is none of: {', '.join(PROCESSES)}")
    runpy.run_module(
        f"cookie_jar_sdr.{MODULES.get(name, name)}", run_name="__main__", alter_sys=True
    )
