"""Quick verification script for virtual Xbox 360 gamepad via vgamepad."""

import time
import vgamepad as vg


def main() -> None:
    """Initialize a virtual Xbox 360 controller, flick Right Stick up, and reset."""
    gamepad = vg.VX360Gamepad()
    print("Initialized virtual Xbox 360 controller.")
    try:
        gamepad.right_joystick_float(x_value_float=0.0, y_value_float=1.0)
        gamepad.update()
        print("Flicked Right Stick up; holding for 0.2s...")
        time.sleep(0.2)
    finally:
        gamepad.reset()
        gamepad.update()
        print("Reset controller to neutral. Exiting cleanly.")


if __name__ == "__main__":
    main()
