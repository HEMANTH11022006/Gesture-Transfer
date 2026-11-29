# Camera active area
CAMERA_MARGIN = 150

# Cursor movement & smoothing
SMOOTHING = 8
MOUSE_MIN_CUTOFF = 1.2      # Adaptive One Euro filter: lower = more jitter rejection at low speed
MOUSE_BETA = 0.05           # Adaptive One Euro filter: higher = less lag during rapid movement

# Click & Pinch thresholds
LEFT_CLICK_DISTANCE = 35    # Pixel fallback threshold
RIGHT_CLICK_DISTANCE = 35   # Pixel fallback threshold
PINCH_ENTER_RATIO = 0.30    # Normalized ratio (dist / palm_size) to enter pinch
PINCH_RELEASE_RATIO = 0.40  # Normalized ratio to release pinch (hysteresis)

# Scroll
SCROLL_THRESHOLD = 4           # Pixel movement threshold before scrolling initiates (reduced for responsiveness)
SCROLL_SPEED = 6               # Scroll speed multiplier (increased from 2 for fast scrolling)
SCROLL_MAX_CLICKS = 30         # Maximum scroll clicks per frame (raised from 10 to allow rapid sweeps)
SCROLL_STABLE_FRAMES = 2       # Consecutive frames required to activate scroll mode
SCROLL_MIN_CUTOFF = 1.2        # Adaptive One Euro filter min cutoff for jitter rejection
SCROLL_BETA = 0.1              # Adaptive One Euro filter beta (lower lag during movement)

# Cooldowns
CLICK_COOLDOWN = 0.5
RIGHT_CLICK_COOLDOWN = 0.5
DOUBLE_CLICK_TIME = 0.35

# Stable frames & debounce
CLICK_STABLE_FRAMES = 2        # Consecutive pinch frames required to commit a click
RELEASE_STABLE_FRAMES = 2      # Consecutive release frames before another click can fire
RIGHT_CLICK_STABLE_FRAMES = 2  # Consecutive frames required for right-click gesture

# Gesture hold times
SCROLL_HOLD_TIME = 0.3
DRAG_HOLD_TIME = 0.35          # Seconds held in pinch before engaging drag mode
