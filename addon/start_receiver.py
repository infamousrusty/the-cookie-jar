#!/usr/local/bin/python3 -I
"""Start the upload receiver (``wardrive_receiver``) in a profile of its own.

AppArmor goes by the path of the program that is started. The receiver is a
Python package, and the interpreter's path says nothing about what it runs; this
file's path does. ``apparmor.txt`` gives what starts here the receiver's own
files, the certificates and a network socket, and nothing else of the app's.

``receiver.sh`` runs it, with an environment that holds no secret.
"""

import sys

# -I leaves out the current directory and what PYTHON* variables add. Last, so
# that nothing in there can take the place of the standard library.
sys.path.append("/app")

from wardrive_receiver.service.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
