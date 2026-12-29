"""``python -m cookie_jar_sdr.decoders``: one decoder, chosen by ``SDR_DECODER``."""

import sys

from ..runtime import run
from .service import serve

if __name__ == "__main__":
    sys.exit(run("cookie-jar-sdr-decoder", serve))
