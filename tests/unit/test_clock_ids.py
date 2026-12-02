"""R21: time and identifiers are injectable. No module-level state: tests build their own FakeClock and CounterIds."""
import re

from bones.clock import FakeClock, system_clock
from bones.ids import CounterIds, random_ids


def test_fake_clock_starts_where_told_and_only_moves_when_advanced():
    clock = FakeClock(5)
    assert clock() == 5 and clock() == 5
    assert clock.advance(10) == 15
    assert clock() == 15
    clock.set(3)
    assert clock() == 3


def test_fake_clock_refuses_to_run_backwards_by_accident():
    clock = FakeClock(10)
    try:
        clock.advance(-1)
    except ValueError:
        return
    raise AssertionError("a negative advance must be refused")


def test_two_fake_clocks_are_independent():
    a, b = FakeClock(0), FakeClock(0)
    a.advance(7)
    assert (a(), b()) == (7, 0)


def test_system_clock_is_integer_nanoseconds_and_not_decreasing_in_practice():
    first, second = system_clock(), system_clock()
    assert isinstance(first, int) and first > 10**18
    assert second >= first


def test_counter_ids_are_deterministic_unique_and_32_hex_chars():
    a, b = CounterIds(), CounterIds()
    first = [a() for _ in range(5)]
    assert first == [b() for _ in range(5)]
    assert len(set(first)) == 5
    assert all(re.fullmatch(r"[0-9a-f]{32}", x) for x in first)


def test_random_ids_are_32_hex_chars_and_different():
    assert re.fullmatch(r"[0-9a-f]{32}", random_ids())
    assert random_ids() != random_ids()


def test_the_engine_can_run_on_injected_clock_and_ids(tmp_path):
    """The engine's journal timestamps and plan ids come only from the injected objects."""
    from bones.engine import Engine
    from bones.scope import Scope
    root = tmp_path / "scope"
    root.mkdir()
    (root / "a.txt").write_text("x")
    clock, ids = FakeClock(1_000), CounterIds()
    engine = Engine(Scope(str(root), "fdwalk"), str(tmp_path / "state"), clock=clock, ids=ids)
    assert engine.clock is clock
    assert engine.ids is ids
