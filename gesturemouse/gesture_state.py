class GestureState:

    IDLE = "IDLE"

    MOVE = "MOVE"

    LEFT_CLICK = "LEFT_CLICK"

    RIGHT_CLICK = "RIGHT_CLICK"

    SCROLL = "SCROLL"

    DRAG = "DRAG"

    DOUBLE_CLICK = "DOUBLE_CLICK"

    HOLD = "HOLD"


# Module-level aliases so both `gesture_state.IDLE` and `GestureState.IDLE` work consistently
IDLE = GestureState.IDLE
MOVE = GestureState.MOVE
LEFT_CLICK = GestureState.LEFT_CLICK
RIGHT_CLICK = GestureState.RIGHT_CLICK
SCROLL = GestureState.SCROLL
DRAG = GestureState.DRAG
DOUBLE_CLICK = GestureState.DOUBLE_CLICK
HOLD = GestureState.HOLD