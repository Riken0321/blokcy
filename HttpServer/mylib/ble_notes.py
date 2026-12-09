import json


OP_CATALOG = 0xD2
TARGET_CATALOG_REPORT = 0x01
QUERY_FRAME = b"\xaa\x55\xd2\x02\x00\x0d\x0a"
QUERY_WINDOW_SECONDS = 5.0
QUERY_ATTEMPTS = 3
WRITE_TIMEOUT_SECONDS = 2.0
MAX_NOTE_ID = 22
MAX_NOTES_PER_FRAME = 32


class NoteProtocolError(RuntimeError):
    pass


def play_frame(note_ids):
    if len(note_ids) > MAX_NOTES_PER_FRAME:
        raise NoteProtocolError(f"每条播放指令最多包含 {MAX_NOTES_PER_FRAME} 个音符")
    if any(type(note) is not int or not 1 <= note <= MAX_NOTE_ID for note in note_ids):
        raise NoteProtocolError("请选择每个和声的音符")
    return b"\xaa\x55\xd1\x01" + bytes((len(note_ids), *note_ids)) + b"\x0d\x0a"


def _parse_fragment(payload):
    try:
        fragment = json.loads(payload.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    if not isinstance(fragment, dict):
        return None
    seq, total, count, status = (fragment.get(key) for key in ("seq", "total", "count", "status"))
    if any(type(value) is not int for value in (seq, total, count, status)):
        return None
    if status != 0 or not 0 <= count <= MAX_NOTE_ID or not 0 <= seq < total <= max(1, count):
        return None
    items = fragment.get("items")
    if not isinstance(items, list) or len(items) > count or (count > 0 and not items):
        return None
    for item in items:
        if not isinstance(item, dict):
            return None
        number = item.get("n")
        if type(number) is not int or not 1 <= number <= MAX_NOTE_ID:
            return None
        if not isinstance(item.get("name"), str) or not isinstance(item.get("file"), str):
            return None
    return seq, total, count, items


class NoteCatalog:
    def __init__(self):
        self.notes = None
        self.discard_fragments()

    def discard_fragments(self):
        self._next_seq = 0
        self._total = 0
        self._count = 0
        self._items = {}

    def accept(self, payload):
        fragment = _parse_fragment(payload)
        if fragment is None:
            self.discard_fragments()
            return False
        seq, total, count, items = fragment
        if seq == 0:
            self.discard_fragments()
            self._total, self._count = total, count
        if (seq, total, count) != (self._next_seq, self._total, self._count):
            self.discard_fragments()
            return False

        for item in items:
            number = item["n"]
            if number in self._items or len(self._items) == count:
                self.discard_fragments()
                return False
            self._items[number] = {"n": number, "name": item["name"], "file": item["file"]}
        self._next_seq += 1
        if self._next_seq < total:
            return False

        complete = len(self._items) == count
        if complete:
            self.notes = tuple(self._items[number] for number in sorted(self._items))
        self.discard_fragments()
        return complete
