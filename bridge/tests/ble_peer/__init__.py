"""A Biscuit made of software, for tests of the bridge's own Bluetooth link.

``biscuit``   the device: the documented GATT service on bumble's virtual radio.
``radio``     this host's side: bleak's public classes on the same virtual radio.

There is no Bluetooth hardware, no BlueZ and no D-Bus in it. It shows that the
bridge keeps to the protocol as it is documented (docs/biscuit-ble-protocol.md),
not that a real Biscuit does; docs/testing.md says what only hardware shows.
"""
