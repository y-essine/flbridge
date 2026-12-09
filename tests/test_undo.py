"""flbridge's undo marks (fl/flbridge_ops.py) against a model of FL's undo history, as measured on 26.1.7:
a ring of `cap` entries; pos = the newest entry's place (1..cap, wraps once full); last = how far back FL is;
a change after an undo drops the undone entries; restoreUndoLevel(n) goes to n entries before the newest."""

import pytest

from flbridge.fl import flbridge_ops as ops


class FakeFL:
    def __init__(self, cap=100, start=1):
        self.cap, self.states, self.last, self.pos, self.value = cap, [0], 0, start, 0

    # general.*
    def getUndoHistoryCount(self):
        return len(self.states)

    def getUndoHistoryPos(self):
        return self.pos

    def getUndoHistoryLast(self):
        return self.last

    def restoreUndoLevel(self, n):
        self.last = n
        self.value = self.states[-1 - n]

    def change(self, value):
        if self.last:
            del self.states[-self.last:]
            self.pos -= self.last
            self.last = 0
        self.states.append(value)
        self.pos = self.pos % self.cap + 1 if len(self.states) > 1 else self.pos
        del self.states[:-self.cap]
        self.value = value


@pytest.fixture
def fl(monkeypatch):
    f = FakeFL()
    monkeypatch.setattr(ops, "general", f)
    ops.undo_reset()
    return f


def run(fl, name, *values):
    ops.checkpoint(name)
    for v in values:
        fl.change(v)


def _marks():
    return {k: v for k, v in ops.OPS["undo.list"]({}).items() if k != "made"}


def test_undo_redo_steps_through_ops(fl):
    run(fl, "mixer.set", 1, 2)  # two entries for one op
    run(fl, "mixer.get")  # a read: no mark
    run(fl, "channels.set", 3)
    ops.OPS["undo"]({})
    assert fl.value == 2
    ops.OPS["undo"]({})
    assert fl.value == 0
    with pytest.raises(ops.OpError):
        ops.OPS["undo"]({})
    ops.OPS["redo"]({})
    assert fl.value == 2
    ops.OPS["redo"]({})
    assert fl.value == 3
    assert _marks() == {"done": ["mixer.set", "channels.set"], "undone": []}


def test_a_new_op_after_undo_drops_the_redo(fl):
    run(fl, "mixer.set", 1)
    run(fl, "mixer.set", 2)
    ops.OPS["undo"]({})
    run(fl, "channels.set", 5)
    assert _marks() == {"done": ["mixer.set", "channels.set"], "undone": []}
    ops.OPS["undo"]({})
    assert fl.value == 1


def test_an_op_that_adds_nothing_shares_the_next_ones_mark(fl):
    run(fl, "patterns.select")  # read-ish, no mark
    run(fl, "playlist.clip")  # no entry in FL's history
    run(fl, "mixer.set", 4)
    assert ops.OPS["undo.list"]({})["done"] == ["mixer.set"]
    ops.OPS["undo"]({})
    assert fl.value == 0


def test_works_once_the_ring_is_full_and_wraps(fl):
    fl.cap = 10
    for v in range(1, 30):
        run(fl, "mixer.set", v)
    ops.OPS["undo"]({"n": 3})
    assert fl.value == 26
    ops.OPS["redo"]({"n": 3})
    assert fl.value == 29
    with pytest.raises(ops.OpError):  # 10 entries: only 9 steps back
        ops.OPS["undo"]({"n": 12})


def test_a_refused_undo_changes_nothing(fl):
    fl.cap = 5
    for v in range(1, 9):
        run(fl, "mixer.set", v)
    with pytest.raises(ops.OpError):
        ops.OPS["undo"]({"n": 7})
    assert fl.value == 8 and len(ops.OPS["undo.list"]({})["done"]) == 8
    ops.OPS["undo"]({})
    assert fl.value == 7
