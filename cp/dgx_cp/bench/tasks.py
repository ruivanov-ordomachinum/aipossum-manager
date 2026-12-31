"""Задания бенчмарка: тексты для замеров скорости, длинные документы, вызовы функций и две задачи на код с проверками.

Проверки задач на код модель не видит; каждая требует только того, что сказано в задании. Эталонные решения, на которых
проверки проходят целиком, — в cp/tests/bench_refs. Меняется задание или проверка — поднять trends.SUITE.
"""

from __future__ import annotations

import random
import re
from collections.abc import Callable
from dataclasses import dataclass

# ── скорость ──
CODE = """Write a Python module `csvprofile.py` for a command-line tool that describes a CSV file.
For every column it reports the guessed type (integer, decimal, date, text), the number of empty cells, the number of
distinct values, the minimum and maximum, and the three most frequent values. It reads the file row by row, takes
--delimiter and --limit options and prints an aligned table. Use type hints, the standard library only, and add a short
docstring to every function. Reply with the code."""

PROSE = """A small town library is moving to a new building across the river next spring. Write a letter to its readers:
why the move is happening, what will change for them, how the volunteers are going to carry forty thousand books over in
two weeks, and what will stay the same. Keep it warm and concrete, in full paragraphs, without lists."""

TOPICS = ("server logs", "a recipe collection", "bus timetables", "bird sightings", "a stamp catalogue", "chess games",
          "weather records", "a tool shed inventory", "running times", "museum labels", "seed packets", "train tickets",
          "radio programmes", "a wine cellar", "ship manifests", "school timetables")


def code_about(i: int) -> str:
    """Похожие по объёму, но разные запросы: одинаковые движок обслужил бы из кэша префиксов."""
    return (f"Write a Python module that keeps {TOPICS[i % len(TOPICS)]} (collection no. {i + 1}) in SQLite: adding, editing, "
            "searching by several fields, and export to JSON. Type hints, standard library only. Reply with the code.")


def essay_about(i: int) -> str:
    return (f"Write about 300 words, in plain paragraphs, for a visitor who has never dealt with {TOPICS[i % len(TOPICS)]}: "
            f"what is interesting about them and where to begin. This is letter no. {i + 1}.")


# ── длинные документы ──
_WHO = "Mira Tobias Ines Harun Greta Pavel Noor Silas Yuki Bram Leila Oskar".split()
_HOW = "dusty spare polished cracked painted heavy folded unlabelled rusty wrapped".split()
_WHAT = ("brass hinges|glass jars|linen maps|copper pipes|wooden spools|oil lamps|tin boxes|door handles|leather straps|"
         "clay tiles|iron bolts|paper lanterns|cork stoppers|wool blankets").split("|")
_MARK = ("amber basil cobalt damson ebony fennel garnet hazel indigo juniper".split(),
         "anchor bridge comet drum engine feather glacier harbour island kettle".split())

ENVELOPE = "\n\nOne entry of this stock book mentions a sealed envelope. What is written on it? Reply with those words only."


def phrase(seed: int) -> str:
    rng = random.Random(f"phrase {seed}")
    return f"{rng.choice(_MARK[0])} {rng.choice(_MARK[1])} {rng.randint(1000, 9999)}"


def stock_book(lines: int, seed: int, envelopes: dict[float, str] | None = None) -> str:
    """Складская книга на lines записей; envelopes — {место от 0 до 1: надпись на конверте}."""
    rng = random.Random(f"book {seed}")
    rows = [f"Entry {i}: {rng.choice(_WHO)} counted {rng.randint(2, 980)} {rng.choice(_HOW)} {rng.choice(_WHAT)} "
            f"on shelf {rng.choice('ABCDEFGH')}{rng.randint(1, 60)}." for i in range(1, lines + 1)]
    for place, words in (envelopes or {}).items():
        i = min(int(lines * place), lines - 1)
        rows[i] = f'Entry {i + 1}: {rng.choice(_WHO)} found a sealed envelope behind the shelf, with the words "{words}" on it.'
    return "Stock book of the old warehouse.\n\n" + "\n".join(rows)


def mentions(answer: str, words: str) -> bool:
    return all(w in re.findall(r"\w+", answer.lower()) for w in words.lower().split())


# ── вызовы функций ──
def _tool(name: str, about: str, required: str, **params: dict) -> dict:
    return {"type": "function", "function": {"name": name, "description": about, "parameters": {
        "type": "object", "properties": params, "required": required.split()}}}


_UNITS = ["km", "mi", "kg", "lb", "celsius", "fahrenheit"]
TOOLS = [
    _tool("set_light", "Switch or dim the light in a room.", "room state",
          room={"type": "string"}, state={"type": "string", "enum": ["on", "off"]},
          brightness={"type": "integer", "description": "percent, 1-100"}),
    _tool("convert_units", "Convert a value between units of measurement.", "value from_unit to_unit",
          value={"type": "number"}, from_unit={"type": "string", "enum": _UNITS}, to_unit={"type": "string", "enum": _UNITS}),
    _tool("search_notes", "Search the user's notes.", "query",
          query={"type": "string"}, limit={"type": "integer", "description": "how many notes to return at most"}),
    _tool("add_event", "Add an event to the user's calendar.", "title date start",
          title={"type": "string"}, date={"type": "string", "description": "YYYY-MM-DD"},
          start={"type": "string", "description": "HH:MM, 24-hour clock"}, minutes={"type": "integer", "description": "duration"}),
]


@dataclass(frozen=True)
class ToolCase:
    prompt: str
    tool: str | None                     # None — инструмент не нужен, правильно ответить словами
    fits: Callable[[dict], bool] = lambda a: True


TOOL_CASES = [
    ToolCase("Dim the bedroom light to 30 percent, please.", "set_light",
             lambda a: "bedroom" in a["room"].lower() and a["state"] == "on" and a["brightness"] == 30),
    ToolCase("How many kilometres is a 26.2 mile race? Use the converter.", "convert_units",
             lambda a: (a["value"], a["from_unit"], a["to_unit"]) == (26.2, "mi", "km")),
    ToolCase("Find what I wrote about sourdough. Five notes at most.", "search_notes",
             lambda a: "sourdough" in a["query"].lower() and a["limit"] == 5),
    ToolCase("Put a dentist appointment in my calendar for 14 March 2031 at half past nine in the morning, 45 minutes.",
             "add_event", lambda a: (a["date"], a["start"].zfill(5), a["minutes"]) == ("2031-03-14", "09:30", 45)
             and "dentist" in a["title"].lower()),
    ToolCase("I left the light on in the garage. Turn it off.", "set_light",
             lambda a: "garage" in a["room"].lower() and a["state"] == "off"),
    ToolCase("The recipe says 350 degrees Fahrenheit. What do I set on my Celsius oven? Use the converter.", "convert_units",
             lambda a: (a["value"], a["from_unit"], a["to_unit"]) == (350, "fahrenheit", "celsius")),
    ToolCase("Which word is longer, 'garden' or 'gardener'? Just tell me.", None),
    ToolCase("Block two hours for the tax return on 2 April 2031, starting at 18:00.", "add_event",
             lambda a: (a["date"], a["start"], a["minutes"]) == ("2031-04-02", "18:00", 120)),
]


# ── задачи на код ──
@dataclass(frozen=True)
class CodeTask:
    name: str                            # класс, который должно определить решение
    prompt: str
    checks: str


ROOMS = CodeTask("RoomBook", '''Write a Python 3.12 module with two classes, `RoomBook` and `Clash`. Use the standard library only.

`RoomBook` keeps bookings of meeting rooms. Times are integers. A booking takes the half-open interval [start, end), so a
booking that ends at 60 and one that starts at 60 don't clash.

- RoomBook(rooms): `rooms` is a dict from room name to number of seats.
- book(room, start, end, who, seats=1) -> int: adds a booking and returns its id. Ids are 1, 2, 3 and so on, in the order of
  successful bookings, and are never reused. Errors, checked in this order: KeyError if the room is unknown; ValueError if
  end <= start, seats < 1 or seats is more than the room has; Clash if the room is taken for any part of the interval.
- Clash is an exception. Its attribute `ids` is the sorted list of ids of all bookings that are in the way.
- cancel(id) -> bool: removes a booking; False if there is no such booking.
- move(id, start, end, room=None): changes the time and, if `room` is given, the room. A booking never clashes with itself.
  KeyError if the id is unknown; otherwise the same errors as in book().
- series(room, start, end, who, every, count) -> list of ids: books `count` intervals, each `every` later than the one before.
  All or nothing: if any of them is taken, raises Clash whose `ids` lists the obstacles of the whole series. ValueError if
  count < 1, or if every < end - start.
- free(room, start, end, length) -> list of (start, end): the free gaps inside the window [start, end), clipped to it, that are
  at least `length` long, in order of time.
- pick(start, end, seats) -> str or None: the name of a room that is free for the whole interval and has at least `seats`
  seats. Of several, the one with the fewest seats; if equal, the first by name.
- agenda(who) -> list of (start, end, room, id) of that person's bookings, sorted.

A call that raises changes nothing and uses up no id. The class is safe to use from several threads at once.

Reply with the complete module in one python code block.''', '''
import threading
from solution import Clash, RoomBook

def book():
    return RoomBook({"oak": 4, "elm": 8, "ash": 8})

def raises(kind, f, *a, **k):
    try: f(*a, **k)
    except kind as e: return e
    raise AssertionError("expected " + kind.__name__)

def check_ids_in_order():
    b = book()
    assert [b.book("oak", 0, 10, "ann"), b.book("elm", 0, 10, "ann"), b.book("oak", 20, 30, "bo")] == [1, 2, 3]

def check_touching_is_fine():
    b = book(); b.book("oak", 0, 60, "ann"); b.book("oak", 60, 90, "bo"); b.book("oak", -10, 0, "cy")

def check_clash_lists_obstacles():
    b = book(); b.book("oak", 0, 10, "a"); b.book("oak", 40, 50, "a"); b.book("oak", 20, 30, "a"); b.book("elm", 0, 99, "a")
    assert list(raises(Clash, b.book, "oak", 5, 41, "bo").ids) == [1, 2, 3]
    assert list(raises(Clash, b.book, "oak", 22, 23, "bo").ids) == [3]

def check_bad_arguments():
    b = book()
    raises(KeyError, b.book, "fir", 5, 1, "ann")
    for a in ((5, 5, "ann"), (6, 5, "ann"), (0, 5, "ann", 0), (0, 5, "ann", 5)): raises(ValueError, b.book, "oak", *a)

def check_failure_uses_no_id():
    b = book(); b.book("oak", 0, 10, "ann")
    raises(Clash, b.book, "oak", 0, 10, "bo"); raises(ValueError, b.book, "oak", 9, 1, "bo")
    assert b.book("oak", 10, 20, "bo") == 2

def check_cancel_frees_and_ids_stay_used():
    b = book(); i = b.book("oak", 0, 10, "ann")
    assert b.cancel(i) is True and b.cancel(i) is False and b.cancel(77) is False
    assert b.book("oak", 0, 10, "bo") == 2

def check_move_over_itself():
    b = book(); i = b.book("oak", 0, 10, "ann"); b.move(i, 5, 15)
    assert b.agenda("ann") == [(5, 15, "oak", 1)]

def check_move_to_other_room():
    b = book(); i = b.book("oak", 0, 10, "ann"); b.move(i, 0, 10, room="elm")
    assert b.agenda("ann") == [(0, 10, "elm", 1)] and b.book("oak", 0, 10, "bo") == 2

def check_failed_move_changes_nothing():
    b = book(); i = b.book("oak", 0, 10, "ann", 4); b.book("elm", 0, 10, "bo")
    assert list(raises(Clash, b.move, i, 5, 9, room="elm").ids) == [2]
    raises(ValueError, b.move, i, 9, 9); raises(KeyError, b.move, i, 1, 2, room="fir"); raises(KeyError, b.move, 99, 1, 2)
    assert b.agenda("ann") == [(0, 10, "oak", 1)]
    raises(Clash, b.book, "oak", 9, 10, "bo")

def check_move_keeps_seats():
    b = book(); i = b.book("elm", 0, 10, "ann", 6)
    raises(ValueError, b.move, i, 0, 10, room="oak")

def check_series():
    b = book(); assert b.series("oak", 0, 10, "ann", 100, 3) == [1, 2, 3]
    assert b.agenda("ann") == [(0, 10, "oak", 1), (100, 110, "oak", 2), (200, 210, "oak", 3)]
    raises(ValueError, b.series, "oak", 500, 510, "ann", 9, 2); raises(ValueError, b.series, "oak", 500, 510, "ann", 10, 0)

def check_series_is_all_or_nothing():
    b = book(); b.book("oak", 105, 106, "bo"); b.book("oak", 203, 204, "bo"); b.book("oak", 207, 220, "bo")
    assert list(raises(Clash, b.series, "oak", 0, 10, "ann", 100, 4).ids) == [1, 2, 3]
    assert b.agenda("ann") == [] and b.book("oak", 0, 10, "ann") == 4

def check_free_gaps():
    b = book(); b.book("oak", 30, 40, "a"); b.book("oak", 10, 20, "a"); b.book("oak", 45, 200, "a")
    assert [tuple(g) for g in b.free("oak", 0, 100, 1)] == [(0, 10), (20, 30), (40, 45)]
    assert [tuple(g) for g in b.free("oak", 15, 44, 5)] == [(20, 30)]
    assert [tuple(g) for g in b.free("elm", 3, 9, 6)] == [(3, 9)] and list(b.free("oak", 50, 60, 1)) == []

def check_pick_smallest():
    b = book()
    assert b.pick(0, 10, 2) == "oak" and b.pick(0, 10, 5) == "ash" and b.pick(0, 10, 9) is None
    b.book("oak", 9, 12, "a"); b.book("ash", 0, 1, "a")
    assert b.pick(0, 10, 2) == "elm" and b.pick(0, 9, 2) == "oak"

def check_one_winner_among_threads():
    b = book(); start = threading.Barrier(12); won, lost = [], []
    def go(i):
        start.wait()
        for t in range(40):
            try: won.append((t, b.book("oak", t * 10, t * 10 + 10, str(i))))
            except Clash: lost.append(t)
    ts = [threading.Thread(target=go, args=(i,)) for i in range(12)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert sorted(t for t, _ in won) == list(range(40)) and sorted(i for _, i in won) == list(range(1, 41)) and len(lost) == 440
''')

SHEET = CodeTask("Sheet", '''Write a Python 3.12 module with a class `Sheet`: the engine of a small spreadsheet. Use the standard library only. Write
your own formula parser; don't use eval, exec or the ast module.

Cells are named by column letters and a row number, "A1" to "ZZ9999", in upper or lower case.

Methods
- set(cell, text): puts text into a cell. "" empties it. Text that starts with "=" is a formula. Text that Python's float()
  would read as a finite number is a number. Everything else is plain text.
- get(cell): the value. None for an empty cell, a number, a str, True or False, or one of the error strings below.
- text(cell): what is stored: the text given to set(), or the formula as later changed by copy() or insert_row(). "" if empty.
  A formula that copy() or insert_row() has to change is written back without spaces outside of quoted strings, with
  references and names in upper case. Otherwise the text stays as it was given.
- copy(source, target): copies a cell. In a formula, references move by the same distance as the cell. A part marked with $
  doesn't move: $A1 keeps the column, A$1 keeps the row. A reference that would leave the sheet becomes #REF!.
- insert_row(n): inserts an empty row above row n. Cells from row n on move down by one, and every formula keeps pointing at
  the cells it pointed at before, with or without $. A range grows if the new row lands inside it.
- undo() and redo() -> bool: step back and forward through set, copy and insert_row, without a limit. False if there is
  nothing to do. A new change clears what could be redone.

Formulas
- Numbers, strings in double quotes ("" inside a string is one quote), TRUE, FALSE, references, parentheses.
- Operators, from the tightest: ^ (right to left), unary minus, * and /, + and -, & (joins text), then = <> < <= > >=.
  So -2^2 is -4.
- Functions, in any case, arguments separated by commas: SUM, AVG, MIN, MAX, COUNT, IF(condition, a, b), IFERROR(a, b),
  ROUND(x, digits), LEN(x), UPPER(x). Arguments of SUM, AVG, MIN, MAX and COUNT may be ranges such as A1:B9; in a range only
  numbers count, text, TRUE, FALSE and empty cells are skipped. AVG of no numbers is #DIV/0!, MIN and MAX of none are 0.
  ROUND rounds halves away from zero.
- An empty cell counts as 0 in arithmetic and comparisons with numbers, and as "" with & and in text functions. A formula that
  is just a reference to an empty cell gives 0. A whole number joined to text is written without a decimal point.

Errors are values: "#DIV/0!"; "#VALUE!" for arithmetic on text; "#NAME?" for an unknown function; "#REF!"; "#ERROR!" for a
formula that can't be parsed; "#CYCLE!" for a cell that depends on itself, directly or through others, and for every cell that
depends on such a cell. An error passes through operators and functions to the result (in ranges too), except that IFERROR
returns b instead of any error but #CYCLE!, and IF returns only the chosen side. References count for cycles even on the side of
IF that isn't chosen.

Values are always up to date after any change. A chain of 3000 cells, each referring to the one before, must work.

Reply with the complete module in one python code block.''', '''
from solution import Sheet

def sheet(**cells):
    s = Sheet()
    for k, v in cells.items(): s.set(k, v)
    return s

def calc(formula, **cells):
    s = sheet(**cells); s.set("Z99", "=" + formula); return s.get("Z99")

def near(a, b): return not isinstance(a, (str, bool)) and a is not None and abs(a - b) < 1e-9

def check_plain_values():
    s = sheet(A1="12", b2="-2.5e1", C3="12 apples", D4="nan")
    assert s.get("a1") == 12 and s.get("B2") == -25 and s.get("C3") == "12 apples" and s.get("D4") == "nan" and s.get("ZZ9999") is None
    s.set("A1", ""); assert s.get("A1") is None and s.text("A1") == "" and s.text("C3") == "12 apples"

def check_precedence():
    assert near(calc("2+3*4"), 14) and near(calc("(2+3)*4"), 20) and near(calc("-2^2"), -4) and near(calc("2^3^2"), 512)
    assert near(calc("10-4-3"), 3) and near(calc("2*-3"), -6) and near(calc("2^-1"), 0.5) and near(calc("24/4/2"), 3)

def check_text_and_join():
    assert calc('"say ""hi"""') == 'say "hi"' and calc('"n="&1+2') == "n=3" and calc('A1&"!"&7/2', A1="") == "!3.5"
    assert calc('UPPER("ab"&LEN("four"))') == "AB4" and calc("LEN(B7)") == 0

def check_comparisons():
    assert calc("1+1=2") is True and calc('"a"<>"b"') is True and calc("3<=2") is False and calc("B5=0") is True and calc("TRUE") is True

def check_recalculation():
    s = sheet(A1="1", A2="=A1+1", A3="=A2*10"); assert near(s.get("A3"), 20)
    s.set("a1", "4"); assert near(s.get("A3"), 50)
    s.set("A1", ""); assert near(s.get("A3"), 10)

def check_reference_to_empty():
    assert calc("C5") == 0 and calc("C5+2") == 2

def check_ranges():
    c = dict(A1="1", A2="2", A3="text", B1="4", B2="=TRUE")
    assert near(calc("SUM(A1:B3)", **c), 7) and calc("COUNT(A1:B3)", **c) == 3 and near(calc("avg(A1:B3, 5)", **c), 3)
    assert calc("MIN(A1:B3)", **c) == 1 and calc("Max(A1:B3,9)", **c) == 9 and calc("MAX(D1:D9)") == 0 and calc("AVG(D1:D9)") == "#DIV/0!"

def check_round():
    assert calc("ROUND(2.5,0)") == 3 and calc("ROUND(-2.5,0)") == -3 and near(calc("ROUND(3.14159,2)"), 3.14) and calc("ROUND(1250,-2)") == 1300

def check_if_takes_one_side():
    assert calc("IF(1<2,10,1/0)") == 10 and calc("IF(1>2,1/0,A1)", A1="7") == 7 and calc("IF(1/0,1,2)") == "#DIV/0!"

def check_errors():
    assert calc("1/0") == "#DIV/0!" and calc('"a"+1') == "#VALUE!" and calc("NOPE(1)") == "#NAME?"
    for bad in ("1+", "(1", "1 2", "SUM(1", '"open', "A1:", "*3", ""): assert calc(bad) == "#ERROR!", bad

def check_errors_spread():
    c = dict(A1="=1/0", A2="=A1+1", A3='=IFERROR(A2,"none")', A4="=SUM(A1:A2)")
    s = sheet(**c); assert s.get("A2") == s.get("A4") == "#DIV/0!" and s.get("A3") == "none"
    assert calc("IFERROR(5,1/0)") == 5

def check_cycles():
    s = sheet(A1="=B1", B1="=C1+1", C1="=A1", D1="=A1*2", E1="=IFERROR(A1,1)", F1="5", G1="=G1", H1="=IF(TRUE,1,H1)")
    for c in ("A1", "B1", "C1", "D1", "E1", "G1", "H1"): assert s.get(c) == "#CYCLE!", c
    assert s.get("F1") == 5
    s.set("C1", "3"); assert (s.get("A1"), s.get("D1"), s.get("E1")) == (4, 8, 4)

def check_cycle_through_range():
    s = sheet(A1="1", A2="=SUM(A1:A3)"); assert s.get("A2") == "#CYCLE!"

def check_copy_moves_references():
    s = sheet(A1="1", A2="2", B1="10", B2="20", C1="=A1+B1"); s.copy("C1", "C2")
    assert s.get("C2") == 22 and s.text("C2") == "=A2+B2"
    s.copy("A2", "E5"); assert s.get("E5") == 2 and s.text("E5") == "2"

def check_copy_keeps_pinned():
    s = sheet(D4='= $A1 + a$1 & "x y" & sum( $B$2 : C3 )'); s.copy("D4", "E6")
    assert s.text("E6") == '=$A3+B$1&"x y"&SUM($B$2:D5)' and s.text("D4") == '= $A1 + a$1 & "x y" & sum( $B$2 : C3 )'

def check_copy_off_the_sheet():
    s = sheet(B2="=A1+1"); s.copy("B2", "A1")
    assert s.get("A1") == "#REF!" and s.text("A1") == "=#REF!+1"

def check_insert_row():
    s = sheet(A1="1", A2="2", A3="=A1+A2", B1="=$A$3*2", C5="=B1"); s.insert_row(2)
    assert s.get("A2") is None and s.get("A3") == 2 and s.text("A4") == "=A1+A3" and s.get("A4") == 3
    assert s.text("B1") == "=$A$4*2" and s.get("B1") == 6 and s.get("C6") == 6 and s.text("C6") == "=B1" and s.get("C5") is None

def check_insert_row_grows_ranges():
    s = sheet(A1="1", A2="2", A3="3", B1="=SUM(A1:A3)", B2="=SUM(A2:A3)"); s.insert_row(2)
    assert s.text("B1") == "=SUM(A1:A4)" and s.text("B3") == "=SUM(A3:A4)"
    s.set("A2", "10"); assert s.get("B1") == 16 and s.get("B3") == 5

def check_undo_redo():
    s = Sheet(); assert s.undo() is False and s.redo() is False
    s.set("A1", "1"); s.set("A1", "2"); s.set("B1", "=A1*2")
    assert s.undo() is True and s.get("B1") is None and s.undo() is True and s.get("A1") == 1
    assert s.redo() is True and s.redo() is True and s.get("B1") == 4 and s.redo() is False
    s.undo(); s.set("C1", "9"); assert s.redo() is False and s.get("A1") == 2

def check_undo_structure():
    s = sheet(A1="1", A2="=A1", B5="7"); s.insert_row(1); s.copy("A3", "C3")
    assert s.get("C3") == 0 and s.undo() and s.get("C3") is None and s.undo()
    assert s.text("A2") == "=A1" and s.get("A2") == 1 and s.get("B5") == 7 and s.get("A3") is None
    assert s.redo() and s.text("A3") == "=A2" and s.get("B6") == 7

def check_long_chain():
    s = Sheet(); s.set("A1", "1")
    for i in range(2, 3001): s.set("A%d" % i, "=A%d+1" % (i - 1))
    assert s.get("A3000") == 3000
    s.set("A1", "5"); assert s.get("A3000") == 3004 and s.get("A2") == 6
''')
