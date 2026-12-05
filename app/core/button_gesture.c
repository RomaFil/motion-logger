/**
 * @file button_gesture.c
 * @brief Реалізація розпізнавання натискань. Правила дивись у button_gesture.h.
 */
#include "button_gesture.h"

void button_gesture_init(struct button_gesture *gesture)
{
	gesture->down = false;
	gesture->long_fired = false;
	gesture->stage = 0;
	gesture->pressed_ms = 0;
}

int button_gesture_get_stage(const struct button_gesture *gesture)
{
	return gesture->stage;
}

/* Кнопку щойно відпустили: що це було. */
static enum button_gesture_event handle_released_button(struct button_gesture *gesture,
							int64_t held_ms)
{
	enum button_gesture_event event = BUTTON_GESTURE_NONE;

	if (!gesture->long_fired && held_ms >= BUTTON_GESTURE_MIN_MS) {
		event = held_ms < BUTTON_GESTURE_SHORT_MAX_MS ? BUTTON_GESTURE_SHORT
							      : BUTTON_GESTURE_CANCEL;
	}
	gesture->down = false;
	gesture->long_fired = false;
	gesture->stage = 0;

	return event;
}

/* Кнопку тримають: чи дійшли до нової секунди відліку або до довгого. */
static enum button_gesture_event handle_held_button(struct button_gesture *gesture, int64_t held_ms)
{
	int stage;

	if (gesture->long_fired)
		return BUTTON_GESTURE_NONE;
	if (held_ms >= BUTTON_GESTURE_LONG_MS) {
		gesture->long_fired = true;
		gesture->stage = BUTTON_GESTURE_LONG_MS / BUTTON_GESTURE_STEP_MS;

		return BUTTON_GESTURE_LONG;
	}
	stage = (int)(held_ms / BUTTON_GESTURE_STEP_MS);
	if (stage > gesture->stage) {
		gesture->stage = stage;

		return BUTTON_GESTURE_PROGRESS;
	}

	return BUTTON_GESTURE_NONE;
}

enum button_gesture_event button_gesture_update(struct button_gesture *gesture, bool active,
						int64_t now_ms)
{
	if (!gesture->down) {
		if (active) {
			gesture->down = true;
			gesture->long_fired = false;
			gesture->stage = 0;
			gesture->pressed_ms = now_ms;
		}

		return BUTTON_GESTURE_NONE;
	}
	if (now_ms < gesture->pressed_ms) {
		/* Годинник пішов назад: сьогодні відлік зіпсовано, не рахуємо це натискання. */
		gesture->down = active;
		gesture->pressed_ms = now_ms;
		gesture->long_fired = true;

		return BUTTON_GESTURE_NONE;
	}

	return active ? handle_held_button(gesture, now_ms - gesture->pressed_ms)
		      : handle_released_button(gesture, now_ms - gesture->pressed_ms);
}
