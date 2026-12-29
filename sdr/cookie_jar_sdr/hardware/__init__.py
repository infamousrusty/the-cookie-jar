"""What is known about each kind of radio before one is connected.

These are facts with a source, and functions that turn them into a
:class:`~cookie_jar_sdr.contracts.DeviceCapabilities`. A driver starts from here
and replaces every value that the radio itself reports.

Nothing here says that a radio was tested with this platform. That is recorded in
``docs/sdr/HARDWARE_SUPPORT.md``, one row for each run on real hardware.
"""
