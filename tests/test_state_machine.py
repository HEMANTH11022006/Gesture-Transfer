from app.state import State, StateMachine


def test_happy_path():
    sm = StateMachine()
    assert sm.current == State.IDLE
    for target in (State.DEVICE_CONNECTED, State.FILE_SELECTED,
                   State.WAITING_FOR_CONFIRMATION, State.TRANSFERRING,
                   State.VERIFYING, State.COMPLETED):
        assert sm.transition(target), target
    assert sm.current == State.COMPLETED


def test_illegal_transition_rejected():
    sm = StateMachine()
    assert not sm.transition(State.TRANSFERRING)   # IDLE -> TRANSFERRING illegal
    assert sm.current == State.IDLE


def test_failed_and_cancelled_paths():
    sm = StateMachine()
    sm.transition(State.DEVICE_CONNECTED)
    sm.transition(State.FILE_SELECTED)
    sm.transition(State.WAITING_FOR_CONFIRMATION)
    assert sm.transition(State.CANCELLED)
    assert sm.transition(State.DEVICE_CONNECTED)   # recovery path
    sm.transition(State.FILE_SELECTED)
    sm.transition(State.WAITING_FOR_CONFIRMATION)
    sm.transition(State.TRANSFERRING)
    assert sm.transition(State.FAILED)
    assert sm.transition(State.DEVICE_CONNECTED)


def test_listener_notified():
    seen = []
    sm = StateMachine()
    sm.add_listener(seen.append)
    sm.transition(State.DEVICE_CONNECTED)
    assert seen == [State.DEVICE_CONNECTED]
