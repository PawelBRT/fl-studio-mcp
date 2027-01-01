"""Read-only Zstandard (RFC 8878) in plain Python, for the small compressed parts of preset files; ``store`` writes a frame without compressing.

No dictionaries. Every length is checked: a broken file raises ZstdError and never reads past its data.
"""
from __future__ import annotations

import struct

MAGIC = b"\x28\xb5\x2f\xfd"
BLOCK = 128 * 1024
LL_DEFAULT = (6, [4, 3, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 3, 2, 1, 1, 1, 1, 1, -1, -1, -1, -1])
OF_DEFAULT = (5, [1, 1, 1, 1, 1, 1, 2, 2, 2] + [1] * 15 + [-1] * 5)
ML_DEFAULT = (6, [1, 4, 3, 2, 2, 2, 2, 2, 2] + [1] * 37 + [-1] * 7)
LL = [(n, 0) for n in range(16)] + [(16, 1), (18, 1), (20, 1), (22, 1), (24, 2), (28, 2), (32, 3), (40, 3), (48, 4), (64, 6)] + [(1 << n, n) for n in range(7, 17)]
ML = [(n + 3, 0) for n in range(32)] + [(35, 1), (37, 1), (39, 1), (41, 1), (43, 2), (47, 2), (51, 3), (59, 3), (67, 4), (83, 4), (99, 5)] + [((1 << n) + 3, n) for n in range(7, 17)]


class ZstdError(ValueError):
    pass


class _Back:
    """Bits read from the end of the data to its start."""

    def __init__(self, data: bytes):
        if not data or not data[-1]:
            raise ZstdError("a bit stream without its end mark")
        self.data, self.at = data, len(data) * 8 - 9 + data[-1].bit_length()

    def peek(self, count: int) -> int:
        start = self.at - count
        if start < 0:              # zeros stand before the start
            return (int.from_bytes(self.data[:8], "little") & ((1 << max(self.at, 0)) - 1)) << min(-start, count)
        return (int.from_bytes(self.data[start >> 3:(start >> 3) + 8], "little") >> (start & 7)) & ((1 << count) - 1)

    def read(self, count: int) -> int:
        value = self.peek(count)
        self.at -= count
        return value


def _table(log: int, counts: list[int]) -> tuple[int, list[tuple[int, int, int]]]:
    """(log, [(symbol, bits, base)]) of an FSE table."""
    size = 1 << log
    symbols, high, following = [0] * size, size - 1, {}
    for symbol, count in enumerate(counts):
        if count == -1:
            symbols[high] = symbol
            high -= 1
        following[symbol] = abs(count)
    place, step = 0, (size >> 1) + (size >> 3) + 3
    for symbol, count in enumerate(counts):
        for _ in range(max(count, 0)):
            symbols[place] = symbol
            place = (place + step) & (size - 1)
            while place > high:
                place = (place + step) & (size - 1)
    if place:
        raise ZstdError("a broken FSE table")
    rows = []
    for symbol in symbols:
        state = following[symbol]
        following[symbol] += 1
        bits = log - state.bit_length() + 1
        rows.append((symbol, bits, (state << bits) - size))
    return log, rows


def _read_table(data: bytes, most: int, symbols: int) -> tuple[tuple[int, list], int]:
    """(table, bytes used) of a table description."""
    whole, at = int.from_bytes(data[:512], "little"), 4
    log = (whole & 15) + 5
    if log > most:
        raise ZstdError("an FSE table that is too large")
    left, counts = 1 << log, []
    while left > 0:
        bits = (left + 1).bit_length()
        value = (whole >> at) & ((1 << bits) - 1)
        low, limit = value & ((1 << (bits - 1)) - 1), (1 << bits) - 1 - (left + 1)
        if low < limit:
            value, at = low, at + bits - 1
        else:
            value, at = value - limit if value >= 1 << (bits - 1) else value, at + bits
        count = value - 1
        counts.append(count)
        left -= abs(count)
        if count == 0:
            while True:
                more = (whole >> at) & 3
                at += 2
                counts += [0] * more
                if more != 3 or len(counts) > symbols:
                    break
        if len(counts) > symbols:
            raise ZstdError("an FSE table with too many symbols")
    used = (at + 7) // 8
    if left or used > len(data):
        raise ZstdError("a broken FSE table")
    return _table(log, counts), used


def _huffman(data: bytes) -> tuple[tuple[int, list[tuple[int, int]]], int]:
    """((bits, [(symbol, bits)]), bytes used)."""
    head = data[0]
    if head >= 128:
        count = head - 127
        used = 1 + (count + 1) // 2
        weights = [data[1 + n // 2] >> (0 if n % 2 else 4) & 15 for n in range(count)]
    else:
        used = 1 + head
        (log, rows), start = _read_table(data[1:used], 6, 256)
        stream, weights = _Back(data[1 + start:used]), []
        states = [stream.read(log), stream.read(log)]
        turn = 0
        while True:
            symbol, bits, base = rows[states[turn]]
            weights.append(symbol)
            states[turn] = base + stream.read(bits)
            turn ^= 1
            if stream.at < 0:
                weights.append(rows[states[turn]][0])
                break
            if len(weights) > 255:
                raise ZstdError("too many Huffman weights")
    total = sum(1 << (w - 1) for w in weights if w)
    if not total or max(weights) > 12:
        raise ZstdError("a broken Huffman table")
    most = total.bit_length()
    rest = (1 << most) - total
    if rest & (rest - 1) or most > 12:
        raise ZstdError("a broken Huffman table")
    weights.append(rest.bit_length())
    rows = []
    for weight in range(1, most + 1):
        for symbol, own in enumerate(weights):
            if own == weight:
                rows += [(symbol, most + 1 - weight)] * (1 << (weight - 1))
    return (most, rows), used


def _literals(stream: bytes, table: tuple[int, list], count: int) -> bytes:
    most, rows = table
    bits, out = _Back(stream), bytearray()
    for _ in range(count):
        symbol, used = rows[bits.peek(most)]
        bits.at -= used
        out.append(symbol)
    if bits.at:
        raise ZstdError("a Huffman stream of another length")
    return bytes(out)


class _Frame:
    def __init__(self, limit: int):
        self.out, self.limit = bytearray(), limit
        self.huffman: tuple[int, list] | None = None
        self.tables: list = [None, None, None]
        self.offsets = [1, 4, 8]

    def literals(self, data: bytes) -> tuple[bytes, int]:
        kind, form = data[0] & 3, data[0] >> 2 & 3
        if kind < 2:
            head = {1: 2, 3: 3}.get(form, 1)
            size = int.from_bytes(data[:head], "little") >> (3 if head == 1 else 4)
            if size > BLOCK:
                raise ZstdError("a block that is too large")
            return (data[head:head + size], head + size) if kind == 0 else (data[head:head + 1] * size, head + 1)
        head, wide = ((3, 10), (3, 10), (4, 14), (5, 18))[form]
        value = int.from_bytes(data[:head], "little") >> 4
        size, packed = value & ((1 << wide) - 1), value >> wide
        body, used = data[head:head + packed], 0
        if len(body) != packed or size > BLOCK:
            raise ZstdError("a block that is cut off")
        if kind == 2:
            self.huffman, used = _huffman(body)
        if self.huffman is None:
            raise ZstdError("no Huffman table")
        body = body[used:]
        if form == 0:
            return _literals(body, self.huffman, size), head + packed
        sizes = struct.unpack_from("<3H", body)
        each, at, parts = (size + 3) // 4, 6, []
        for n in range(4):
            end = at + sizes[n] if n < 3 else len(body)
            parts.append(_literals(body[at:end], self.huffman, each if n < 3 else size - 3 * each))
            at = end
        return b"".join(parts), head + packed

    def block(self, data: bytes) -> None:
        literals, at = self.literals(data)
        count = data[at]
        at += 1
        if count == 255:
            count, at = data[at] + (data[at + 1] << 8) + 0x7F00, at + 2
        elif count > 127:
            count, at = ((count - 128) << 8) + data[at], at + 1
        if not count:
            self.out += literals
            return
        modes = data[at]
        at += 1
        for n, (shift, default, most, codes) in enumerate(((6, LL_DEFAULT, 9, 36), (4, OF_DEFAULT, 8, 32), (2, ML_DEFAULT, 9, 53))):
            mode = modes >> shift & 3
            if mode == 0:
                self.tables[n] = _table(*default)
            elif mode == 1:
                self.tables[n] = (0, [(data[at], 0, 0)])
                at += 1
            elif mode == 2:
                self.tables[n], used = _read_table(data[at:], most, codes)
                at += used
            if self.tables[n] is None:
                raise ZstdError("no table to repeat")
        bits, place, out = _Back(data[at:]), 0, self.out
        (ll_log, ll), (of_log, of), (ml_log, ml) = self.tables
        a, b, c = bits.read(ll_log), bits.read(of_log), bits.read(ml_log)
        for n in range(count):
            code = of[b][0]
            if code > 31:
                raise ZstdError("an offset that is too large")
            value = (1 << code) + bits.read(code)
            base, extra = ML[ml[c][0]]
            length = base + bits.read(extra)
            base, extra = LL[ll[a][0]]
            fresh = base + bits.read(extra)
            if n < count - 1:
                a, c, b = ll[a][2] + bits.read(ll[a][1]), ml[c][2] + bits.read(ml[c][1]), of[b][2] + bits.read(of[b][1])
            if bits.at < 0:
                raise ZstdError("a bit stream that is too short")
            if value > 3:
                self.offsets = [value - 3, *self.offsets[:2]]
            else:
                value -= fresh != 0
                offset = self.offsets[value] if value < 3 else self.offsets[0] - 1
                if value:
                    self.offsets = [offset, self.offsets[0], self.offsets[2 if value == 1 else 1]]
            offset = self.offsets[0]
            if place + fresh > len(literals) or len(out) + fresh + length > self.limit:
                raise ZstdError("a sequence that is too long")
            out += literals[place:place + fresh]
            place += fresh
            if not 0 < offset <= len(out):
                raise ZstdError("an offset before the start")
            piece = bytes(out[len(out) - offset:len(out) - offset + length])
            out += (piece * (length // len(piece) + 1))[:length]
        if bits.at:
            raise ZstdError("a bit stream of another length")
        out += literals[place:]


def read(data: bytes, size: int) -> bytes:
    """The content of one frame, which must be exactly ``size`` bytes long."""
    try:
        if data[:4] != MAGIC:
            raise ZstdError("not Zstandard")
        head = data[4]
        single = head >> 5 & 1
        if head & 3 or head & 8:
            raise ZstdError("a frame with a dictionary")
        at, frame = 5 + (0 if single else 1) + ((single, 2, 4, 8)[head >> 6]), _Frame(size)
        last = False
        while not last:
            if at + 3 > len(data):
                raise ZstdError("a frame that is cut off")
            value = int.from_bytes(data[at:at + 3], "little")
            last, kind, length = bool(value & 1), value >> 1 & 3, value >> 3
            at += 3
            stored = 1 if kind == 1 else length
            body = data[at:at + stored]
            if len(body) != stored or kind == 3 or length > BLOCK:
                raise ZstdError("a frame that is cut off")
            if kind == 2:
                frame.block(body)
            else:
                frame.out += body if kind == 0 else body * length
            at += stored
            if len(frame.out) > size:
                raise ZstdError("more content than announced")
    except (IndexError, struct.error) as exc:
        raise ZstdError("a frame that is cut off") from exc
    if len(frame.out) != size:
        raise ZstdError("less content than announced")
    return bytes(frame.out)


def store(data: bytes) -> bytes:
    """A frame that holds ``data`` as it is."""
    parts = [data[at:at + BLOCK] for at in range(0, len(data), BLOCK)] or [b""]
    body = b"".join((len(part) << 3 | (n == len(parts) - 1)).to_bytes(3, "little") + part for n, part in enumerate(parts))
    return MAGIC + b"\xa0" + struct.pack("<I", len(data)) + body
