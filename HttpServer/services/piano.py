"""Send notes to the selected robots whose reported catalogs support them."""

import logging
from concurrent.futures import ThreadPoolExecutor

from HttpServer.mylib.ble_notes import NoteProtocolError


def play_notes(robots_by_slot, slots: list[str], note_ids: list[int]) -> list[str] | None:
    """Return slots that played the notes, or None if no slot supports the request."""
    requested_notes = set(note_ids)
    available_robots = {}
    for slot in slots:
        robot = robots_by_slot.get(slot)
        worker = robot.BLE_worker if robot else None
        catalog = worker.ble_handle.note_list if worker and worker.is_connected() else None
        if catalog and requested_notes.issubset(note["n"] for note in catalog):
            available_robots[slot] = robot
    if not available_robots:
        return None

    def play(robot):
        try:
            return bool(robot.play_note(note_ids))
        except NoteProtocolError as exc:
            logging.getLogger(__name__).warning("Piano note write failed: %s", exc)
            return False

    if len(available_robots) == 1:
        slot, robot = next(iter(available_robots.items()))
        return [slot] if play(robot) else []

    with ThreadPoolExecutor(max_workers=len(available_robots)) as executor:
        results = list(executor.map(play, available_robots.values()))
    return [slot for slot, played in zip(available_robots, results) if played]
