"""Runtime adapter for the wardrive receiver core.

The modules beside this package (``parser``, ``database``, ``security`` and the
rest) are pure logic with no network or event-loop dependency. This package is
the part that listens: the bearer-token upload endpoint for nodes, the
local-only administration socket, and the process that runs both.

It is a separate process from the bridge by design (ADR-0006, ADR-0007). An
upload is untrusted, CPU-bound work, and a worker thread does not stop a large
parse from holding the interpreter. In its own process the worst a hostile
upload can do is slow the upload listener; it cannot stall node control.
"""
