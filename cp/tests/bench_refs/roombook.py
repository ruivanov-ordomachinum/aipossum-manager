import threading


class Clash(Exception):
    def __init__(self, ids):
        self.ids = sorted(set(ids))
        super().__init__(f"taken by {self.ids}")


class RoomBook:
    def __init__(self, rooms):
        self.rooms, self.items, self.last, self.lock = dict(rooms), {}, 0, threading.RLock()

    def _taken(self, room, start, end, but=None):
        return [i for i, b in self.items.items() if i != but and b[0] == room and b[1] < end and start < b[2]]

    def _check(self, room, spans, seats, but=None):
        if room not in self.rooms:
            raise KeyError(room)
        if any(e <= s for s, e in spans) or not 1 <= seats <= self.rooms[room]:
            raise ValueError("bad interval or seats")
        taken = [i for s, e in spans for i in self._taken(room, s, e, but)]
        if taken:
            raise Clash(taken)

    def _add(self, room, start, end, who, seats):
        self.last += 1
        self.items[self.last] = (room, start, end, who, seats)
        return self.last

    def book(self, room, start, end, who, seats=1):
        with self.lock:
            self._check(room, [(start, end)], seats)
            return self._add(room, start, end, who, seats)

    def cancel(self, id):
        with self.lock:
            return self.items.pop(id, None) is not None

    def move(self, id, start, end, room=None):
        with self.lock:
            old, _, _, who, seats = self.items[id]
            room = old if room is None else room
            self._check(room, [(start, end)], seats, but=id)
            self.items[id] = (room, start, end, who, seats)

    def series(self, room, start, end, who, every, count):
        with self.lock:
            if room in self.rooms and (count < 1 or every < end - start):
                raise ValueError("bad series")
            spans = [(start + i * every, end + i * every) for i in range(count)]
            self._check(room, spans, 1)
            return [self._add(room, s, e, who, 1) for s, e in spans]

    def free(self, room, start, end, length):
        with self.lock:
            busy = sorted((b[1], b[2]) for b in self.items.values() if b[0] == room and b[1] < end and start < b[2])
            out, at = [], start
            for s, e in [*busy, (end, end)]:
                if s - at >= length and s > at:
                    out.append((at, s))
                at = max(at, e)
            return out

    def pick(self, start, end, seats):
        with self.lock:
            fit = [(n, r) for r, n in self.rooms.items() if n >= seats and not self._taken(r, start, end)]
            return min(fit)[1] if fit else None

    def agenda(self, who):
        with self.lock:
            return sorted((b[1], b[2], b[0], i) for i, b in self.items.items() if b[3] == who)
