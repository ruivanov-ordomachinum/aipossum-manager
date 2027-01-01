"""Две одновременные операции, встреченные ровно в уязвимом месте."""

import threading


def meet(fn, timeout=0.7):
    """Обёртка fn: после вызова ждёт, пока сюда же дойдёт второй поток. Если проверка и запись разделены, оба потока
    выйдут с одним и тем же ответом; если это одно целое — второй не дойдёт, и первый продолжит по таймауту."""
    b = threading.Barrier(2)

    def wrapped(*a, **kw):
        r = fn(*a, **kw)
        try:
            b.wait(timeout)
        except threading.BrokenBarrierError:
            pass
        return r
    return wrapped


def both(*calls):
    """Выполнить одновременно; → результаты или исключения в порядке вызовов."""
    out = [None] * len(calls)

    def run(i, f):
        try:
            out[i] = f()
        except Exception as e:  # noqa: BLE001
            out[i] = e
    ts = [threading.Thread(target=run, args=(i, f)) for i, f in enumerate(calls)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(20)
    return out
