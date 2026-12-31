import math
import operator
import re

TOKEN = re.compile(r'\s*(?:(\d+\.?\d*(?:[eE][-+]?\d+)?|\.\d+)|("(?:[^"]|"")*")|(#REF!)|(\$?[A-Za-z]{1,2}\$?\d{1,4})(?![\w(])'
                   r'|([A-Za-z_]\w*)|(<>|<=|>=|[-+*/^&=<>(),:]))')
COMPARE = {"=": operator.eq, "<>": operator.ne, "<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge}
KINDS = "num str bad ref name op".split()


class Err(Exception):
    pass


def split(cell):
    m = re.fullmatch(r"(\$?)([A-Za-z]{1,2})(\$?)([1-9]\d{0,3})", cell)
    if not m:
        raise ValueError(cell)
    col = 0
    for ch in m[2].upper():
        col = col * 26 + ord(ch) - 64
    return col, int(m[4]), bool(m[1]), bool(m[3])


def join(col, row, pin_c=False, pin_r=False):
    if not (1 <= col <= 702 and 1 <= row <= 9999):
        return "#REF!"
    s = ""
    while col:
        col, r = divmod(col - 1, 26)
        s = chr(65 + r) + s
    return "$" * pin_c + s + "$" * pin_r + str(row)


def tokens(src):
    out, i, src = [], 0, src.rstrip()
    while i < len(src):
        m = TOKEN.match(src, i)
        if not m:
            raise Err("#ERROR!")
        out.append((KINDS[m.lastindex - 1], m[m.lastindex]))
        i = m.end()
    return out


class Parser:
    def __init__(self, src):
        self.t, self.i, self.deps = tokens(src), 0, set()

    def peek(self, *ops):
        return self.i < len(self.t) and self.t[self.i][0] == "op" and self.t[self.i][1] in ops

    def take(self, *ops):
        if not self.peek(*ops):
            raise Err("#ERROR!")
        self.i += 1
        return self.t[self.i - 1][1]

    def parse(self):
        e = self.level(0)
        if self.i != len(self.t):
            raise Err("#ERROR!")
        return e

    LEVELS = [("=", "<>", "<", "<=", ">", ">="), ("&",), ("+", "-"), ("*", "/")]

    def level(self, n):
        if n == 4:
            if self.peek("-"):
                self.i += 1
                return ("neg", self.level(4))
            return self.power()
        e = self.level(n + 1)
        while self.peek(*self.LEVELS[n]):
            e = ("bin", self.take(*self.LEVELS[n]), e, self.level(n + 1))
        return e

    def power(self):
        e = self.atom()
        if self.peek("^"):
            self.i += 1
            if self.peek("-"):
                self.i += 1
                return ("bin", "^", e, ("neg", self.power()))
            return ("bin", "^", e, self.power())
        return e

    def atom(self):
        if self.i >= len(self.t):
            raise Err("#ERROR!")
        kind, v = self.t[self.i]
        self.i += 1
        if kind == "num":
            return ("val", float(v))
        if kind == "str":
            return ("val", v[1:-1].replace('""', '"'))
        if kind == "bad":
            return ("err", v)
        if kind == "ref":
            a = split(v)[:2]
            if not self.peek(":"):
                self.deps.add(a)
                return ("ref", a)
            self.i += 1
            if self.i >= len(self.t) or self.t[self.i][0] not in ("ref", "bad"):
                raise Err("#ERROR!")
            kind, v = self.t[self.i]
            self.i += 1
            if kind == "bad":
                return ("err", v)
            b = split(v)[:2]
            cells = [(c, r) for c in range(min(a[0], b[0]), max(a[0], b[0]) + 1) for r in range(min(a[1], b[1]), max(a[1], b[1]) + 1)]
            self.deps.update(cells)
            return ("range", cells)
        if kind == "name":
            if v.upper() in ("TRUE", "FALSE") and not self.peek("("):
                return ("val", v.upper() == "TRUE")
            self.take("(")
            args = []
            if not self.peek(")"):
                args.append(self.level(0))
                while self.peek(","):
                    self.i += 1
                    args.append(self.level(0))
            self.take(")")
            return ("call", v.upper(), args)
        if v == "(":
            e = self.level(0)
            self.take(")")
            return e
        raise Err("#ERROR!")


def num(v):
    if v is None:
        return 0
    if isinstance(v, str):
        raise Err("#VALUE!")
    return v


def words(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return str(v).upper()
    return v if isinstance(v, str) else str(int(v)) if v == int(v) else repr(v)


class Sheet:
    def __init__(self):
        self.cells, self.past, self.future, self.cache, self.asts = {}, [], [], None, {}

    def _change(self, new):
        self.past.append(self.cells)
        self.future.clear()
        self.cells, self.cache = new, None

    def set(self, cell, text):
        key, new = split(cell)[:2], dict(self.cells)
        new.pop(key, None)
        if text != "":
            new[key] = text
        self._change(new)

    def text(self, cell):
        return self.cells.get(split(cell)[:2], "")

    @staticmethod
    def _rewrite(text, f):
        if not text.startswith("="):
            return text
        try:
            t = tokens(text[1:])
        except Err:
            return text
        new = [(k, f(*split(v)) if k == "ref" else v) for k, v in t]
        if [v.upper() for k, v in t if k == "ref"] == [v for k, v in new if k == "ref"]:
            return text
        return "=" + "".join(v.upper() if k == "name" else v for k, v in new)

    def copy(self, source, target):
        a, b, new = split(source)[:2], split(target)[:2], dict(self.cells)
        dc, dr = b[0] - a[0], b[1] - a[1]
        new.pop(b, None)
        if a in self.cells:
            new[b] = self._rewrite(self.cells[a], lambda c, r, pc, pr: join(c + dc * (not pc), r + dr * (not pr), pc, pr))
        self._change(new)

    def insert_row(self, n):
        def f(c, r, pc, pr):
            return join(c, r + (r >= n), pc, pr)
        self._change({(c, r + (r >= n)): self._rewrite(t, f) for (c, r), t in self.cells.items()})

    def undo(self):
        return self._step(self.past, self.future)

    def redo(self):
        return self._step(self.future, self.past)

    def _step(self, a, b):
        if not a:
            return False
        b.append(self.cells)
        self.cells, self.cache = a.pop(), None
        return True

    def get(self, cell):
        if self.cache is None:
            self._compute()
        return self.cache.get(split(cell)[:2])

    def _compute(self):
        val, asts, deps = {}, {}, {}
        for k, t in self.cells.items():
            if t.startswith("="):
                try:
                    p = Parser(t[1:])
                    asts[k], deps[k] = p.parse(), p.deps
                except Err as e:
                    val[k] = str(e)
            else:
                try:
                    val[k] = float(t) if math.isfinite(float(t)) else t
                except ValueError:
                    val[k] = t
        waits = {k: {d for d in deps[k] if d in asts} for k in asts}
        users = {}
        for k, ds in waits.items():
            for d in ds:
                users.setdefault(d, []).append(k)
        ready = [k for k, ds in waits.items() if not ds]
        while ready:
            k = ready.pop()
            try:
                v = self._eval(asts[k], val)
                val[k] = 0 if v is None else v
            except Err as e:
                val[k] = str(e)
            for u in users.get(k, ()):
                waits[u].discard(k)
                if not waits[u]:
                    ready.append(u)
        for k in asts:
            val.setdefault(k, "#CYCLE!")
        self.cache = val

    def _eval(self, e, val):
        kind = e[0]
        if kind == "val":
            return e[1]
        if kind == "err":
            raise Err(e[1])
        if kind == "ref":
            v = val.get(e[1])
            if isinstance(v, str) and v in ("#DIV/0!", "#VALUE!", "#NAME?", "#REF!", "#ERROR!", "#CYCLE!"):
                raise Err(v)
            return v
        if kind == "range":
            raise Err("#VALUE!")
        if kind == "neg":
            return -num(self._eval(e[1], val))
        if kind == "call":
            return self._call(e[1], e[2], val)
        op, a, b = e[1], self._eval(e[2], val), self._eval(e[3], val)
        if op == "&":
            return words(a) + words(b)
        if op in COMPARE:
            other = {str: ""}
            a, b = (other.get(type(b), 0) if a is None else a), (other.get(type(a), 0) if b is None else b)
            if isinstance(a, str) != isinstance(b, str):
                return op == "<>" if op in ("=", "<>") else (op in ("<", "<=")) == isinstance(b, str)
            return COMPARE[op](a, b)
        a, b = num(a), num(b)
        if op == "/":
            if b == 0:
                raise Err("#DIV/0!")
            return a / b
        return {"+": operator.add, "-": operator.sub, "*": operator.mul, "^": operator.pow}[op](a, b)

    def _call(self, name, args, val):
        if name in ("SUM", "AVG", "MIN", "MAX", "COUNT"):
            ns = []
            for a in args:
                if a[0] == "range":
                    vs = [self._eval(("ref", c), val) for c in a[1]]
                    ns += [v for v in vs if isinstance(v, int | float) and not isinstance(v, bool)]
                else:
                    ns.append(num(self._eval(a, val)))
            if name == "AVG" and not ns:
                raise Err("#DIV/0!")
            return {"SUM": sum, "AVG": lambda x: sum(x) / len(x), "MIN": lambda x: min(x, default=0),
                    "MAX": lambda x: max(x, default=0), "COUNT": len}[name](ns)
        arity = {"IF": 3, "IFERROR": 2, "ROUND": 2, "LEN": 1, "UPPER": 1}
        if name not in arity:
            raise Err("#NAME?")
        if len(args) != arity[name]:
            raise Err("#ERROR!")
        if name == "IF":
            return self._eval(args[1] if num(self._eval(args[0], val)) else args[2], val)
        if name == "IFERROR":
            try:
                return self._eval(args[0], val)
            except Err as e:
                if str(e) == "#CYCLE!":
                    raise
                return self._eval(args[1], val)
        if name == "ROUND":
            x, d = num(self._eval(args[0], val)), int(num(self._eval(args[1], val)))
            return math.copysign(math.floor(abs(x) * 10.0 ** d + 0.5) / 10.0 ** d, x)
        text = words(self._eval(args[0], val))
        return len(text) if name == "LEN" else text.upper()
