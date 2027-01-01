# No MIDI connection: what to check

`fl_state` with scope `connection` reports the state of the link. When it fails, its `diagnosis` field lists the checks
(`check`, `ok`, `detail`), the `cause` and the `next_step`. It only reads: it opens no port and sends nothing to FL.

Check in this order:

1. **FL Studio is running** in the same Windows session as the MCP client.
2. **The script is loaded.** View > Script output must end with `ready: MIDI`. If not, install the script again
   (`docs/BRIDGE-INSTALL.md`) and restart FL.
3. **Both directions are enabled.** Options > MIDI settings: the port is active as Input and as Output, both have the same
   port number, and the Input's controller type is `Universal Bridge`.
4. **The port name matches** `FL_BRIDGE_MIDI_PORT` exactly.
5. **The virtual port is not muted.** `ready: MIDI` does not prove that data gets through. loopMIDI can mute a port
   (`[muted]` in its window), and neither FL nor this server can see that. Unmute it there; keep the feedback protection on.
   If it is muted again, find out which program sends data in a loop.
6. **No other program uses the port.** Keep the bridge port for this server only. A program that both listens and sends on
   it (for example an audio-to-MIDI converter) can cause a loop; give it a port of its own.
7. **Only one operation at a time.** A second server process waits up to 20 s and then returns `PORT_OWNED`.

After a failed or `unknown` write do not repeat it: restore the link, read the state in FL, then use `fl_write_ack`.
