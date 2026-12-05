/**
 * @file second_button_controller.c
 * @brief Реалізація другої кнопки. Опис і правила дивись у second_button_controller.h.
 */
#include "second_button_controller.h"

#include "io_util.h"

#define NO_OVERLAY (-1)

void second_button_controller_init(struct second_button_controller *ctl, struct ui_io *io,
				   const struct button2_hooks *hooks)
{
	button_gesture_init(&ctl->gesture);
	ctl->io = io;
	ctl->hooks = *hooks;
	ctl->flashing = false;
	ctl->flash_end_ms = 0;
	ctl->shutting_down = false;
}

int second_button_controller_step(struct second_button_controller *ctl, bool active, int64_t now_ms)
{
	enum button_gesture_event event;
	int result = 0;

	if (ctl->shutting_down)
		return 0; /* вимикаємось: світлодіоди лишаються горіти, нових дій нема */

	event = button_gesture_update(&ctl->gesture, active, now_ms);
	switch (event) {
	case BUTTON_GESTURE_PROGRESS:
		/* стадія 1: світлодіод 1; стадія 2: світлодіоди 1 і 2 */
		ctl->flashing = false;
		result = ctl->io->set_overlay(ctl->io,
					      (1 << button_gesture_get_stage(&ctl->gesture)) - 1);
		break;
	case BUTTON_GESTURE_SHORT:
		ctl->hooks.mark(ctl->hooks.context);
		ctl->flashing = true;
		ctl->flash_end_ms = now_ms + BUTTON2_FLASH_MS;
		result = ctl->io->set_overlay(ctl->io, BUTTON2_OVERLAY_ALL);
		break;
	case BUTTON_GESTURE_LONG:
		ctl->shutting_down = true;
		ctl->flashing = false;
		result = ctl->io->set_overlay(ctl->io, BUTTON2_OVERLAY_ALL);
		ctl->hooks.shutdown(ctl->hooks.context);
		return result;
	case BUTTON_GESTURE_CANCEL:
		ctl->flashing = false;
		result = ctl->io->set_overlay(ctl->io, NO_OVERLAY);
		break;
	case BUTTON_GESTURE_NONE:
		break;
	}
	if (result == 0 && ctl->flashing && now_ms >= ctl->flash_end_ms) {
		ctl->flashing = false;
		result = ctl->io->set_overlay(ctl->io, NO_OVERLAY);
	}

	return result;
}

int second_button_controller_run(struct second_button_controller *ctl,
				 const volatile sig_atomic_t *stop)
{
	int result = 0;

	while (result == 0 && !*stop) {
		bool active = false;

		result = ctl->io->wait_second_button(ctl->io, BUTTON2_WAIT_MS, &active);
		if (result < 0)
			break;
		result = second_button_controller_step(ctl, active, get_monotonic_ms());
	}
	if (!ctl->shutting_down)
		(void)ctl->io->set_overlay(ctl->io, NO_OVERLAY); /* лишати накладку не можна */

	return result;
}
