"""Resolve offline note destinations by exact identity, never by a stale index.

Names alone are not durable UUIDs. Ambiguous names fail closed; an optional
live snapshot additionally checks the destination type and muted state.
"""
from .format import FlpError


def resolve_generator(channels, name, live_channels=None, mixer_insert=None):
    if not isinstance(name, str) or not name:
        raise FlpError('expected channel name must be non-empty text')
    if mixer_insert is not None and (type(mixer_insert) is not int or not 0 <= mixer_insert <= 125):
        raise FlpError('mixer_insert must be an integer in 0..125')
    matches = [c for c in channels.values() if c.get('name') == name
               and (mixer_insert is None or c.get('mixer_insert') == mixer_insert)]
    if len(matches) != 1:
        raise FlpError(f'channel identity {name!r}: expected one match, got {len(matches)}')
    channel = matches[0]
    if channel.get('type') not in {0, 2, 3}:  # sampler, plug-in, Layer (holds notes of its own)
        raise FlpError(f'{name!r} is not a note generator')
    index = channel['index']
    if live_channels is not None:
        rows = [c for c in live_channels if c.get('channel_index') == index]
        if len(rows) != 1 or rows[0].get('name') != name or rows[0].get('channel_type_code') != channel['type']:
            raise FlpError(f'live channel identity does not match offline destination {name!r}')
        if rows[0].get('muted') is not False:
            raise FlpError(f'live destination {name!r} is muted or its state is unknown')
        if mixer_insert is not None and rows[0].get('mixer_destination') != mixer_insert:
            raise FlpError(f'live routing changed for {name!r}')
    return index
