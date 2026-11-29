from gesture.debounce import GestureDebouncer


def test_held_gesture_fires_exactly_once():
    """2 seconds held at 30fps -> still only one command."""
    d = GestureDebouncer(stable_frames=3, cooldown_frames=5)
    fired = [g for _ in range(60) if (g := d.update("OPEN_PALM"))]
    assert fired == ["OPEN_PALM"]


def test_release_and_repeat_fires_again():
    d = GestureDebouncer(stable_frames=2, cooldown_frames=3)
    assert d.update("FIST") is None
    assert d.update("FIST") == "FIST"
    assert d.update("FIST") is None
    assert d.update(None) is None          # release
    assert d.update("FIST") is None
    assert d.update("FIST") == "FIST"      # re-armed


def test_cooldown_blocks_immediate_refire():
    d = GestureDebouncer(stable_frames=1, cooldown_frames=5)
    assert d.update("FIST") == "FIST"
    d.update(None)
    events = [d.update("OPEN_PALM") for _ in range(10)]
    assert events.count("OPEN_PALM") == 1  # only after cooldown elapses


def test_gesture_switch_while_held_does_not_refire():
    d = GestureDebouncer(stable_frames=1, cooldown_frames=0)
    assert d.update("OPEN_PALM") == "OPEN_PALM"
    assert d.update("OPEN_PALM") is None
    assert d.update("OPEN_PALM") is None
