"""The only program that touches radios.

It has the devices and no network. ``dsp`` of the same machine calls it over a Unix
socket and passes on what the controller wants. Each open radio, and the search for
radios, runs in a process of its own, so that a fault in the library of one radio
stops neither the others nor this program.
"""
