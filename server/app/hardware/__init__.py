"""
The instruments WebDAQ can be taught without changing WebDAQ.

A laboratory's picoammeter is its own: one has a TetrAMM, the next a Keithley.
So is its digitizer. What the server needs from any of them is the same few
things, so they are written down once — hardware/current/base.py for whatever
measures the beam current, boards/drivers/base.py for whatever takes the events
— and an instrument is a small file that fills them in
(doc/hardware-plugins.md says how).

plugins.py is what the two kinds share: where plug-in files live, how they
are loaded without ever stopping the server, and installing one from the
Settings page.
"""
