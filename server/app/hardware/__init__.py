"""
The instruments WebDAQ can be taught without changing WebDAQ.

A laboratory's picoammeter is its own: one has a TetrAMM, the next a Keithley.
What the server needs from any of them is the same few things, so they are
written down once (hardware/current/base.py) and an instrument is a small file
that fills them in (doc/hardware-plugins.md says how).

Only the current modules are plug-ins so far. The digitizers are still wired
into the acquisition; the same document says what it would take.
"""
