/**
 * @file test_second_button_controller.c
 * @brief Перевірки другої кнопки: позначка, вимкнення й підказки світлодіодами на підробному ui_io.
 *
 * Запуск: make test (звичайний) або make test-tsan. Код виходу 0 означає, що все пройшло.
 */
#include "second_button_controller.h"

#include "check.h"

#include <errno.h>
#include <signal.h>
#include <stdbool.h>
#include <stdio.h>

#define MAX_OVERLAYS 32

/* Скільки перевірок не пройшло. main повертає це як код виходу. */
static int failures;

/* Підробний ui_io: рівні кнопки за сценарієм і журнал накладок. */
struct fake_io {
	struct ui_io base;
	const int *levels; /* що віддає wait_second_button на кожному виклику: 0, 1 або мінус код */
	int level_count;
	int waits;
	int overlays[MAX_OVERLAYS];
	int overlay_count;
	int overlay_error; /* мінус код, який віддає set_overlay, або 0 */
	volatile sig_atomic_t *stop;
};

static int fake_wait_second_button(struct ui_io *self, int timeout_ms, bool *active)
{
	struct fake_io *io = (struct fake_io *)self;
	int level = 0;

	(void)timeout_ms;
	if (io->waits < io->level_count)
		level = io->levels[io->waits];
	io->waits++;
	if (io->waits >= io->level_count)
		*io->stop = 1; /* сценарій закінчився: просимо контролер зупинитись */
	if (level < 0)
		return level;
	*active = level != 0;

	return 0;
}

static int fake_set_overlay(struct ui_io *self, int mask)
{
	struct fake_io *io = (struct fake_io *)self;

	if (io->overlay_error != 0)
		return io->overlay_error;
	if (io->overlay_count < MAX_OVERLAYS)
		io->overlays[io->overlay_count] = mask;
	io->overlay_count++;

	return 0;
}

/* Що знає «решта програми»: скільки було позначок і вимкнень. */
struct fake_app {
	int marks;
	int shutdowns;
};

static void on_mark(void *context)
{
	((struct fake_app *)context)->marks++;
}

static void on_shutdown(void *context)
{
	((struct fake_app *)context)->shutdowns++;
}

static void make_io(struct fake_io *io, const int *levels, int count, volatile sig_atomic_t *stop)
{
	*io = (struct fake_io){.base = {.wait_second_button = fake_wait_second_button,
					.set_overlay = fake_set_overlay},
			       .levels = levels,
			       .level_count = count,
			       .stop = stop};
}

static void make_controller(struct second_button_controller *ctl, struct fake_io *io,
			    struct fake_app *app)
{
	struct button2_hooks hooks = {.mark = on_mark, .shutdown = on_shutdown, .context = app};

	second_button_controller_init(ctl, &io->base, &hooks);
}

/* Коротке натискання: одна позначка, усі світлодіоди спалахують і гаснуть приблизно через 150 мс.
 */
static void test_short_press_marks_and_flashes(void)
{
	volatile sig_atomic_t stop = 0;
	struct fake_io io;
	struct fake_app app = {0};
	struct second_button_controller ctl;

	make_io(&io, NULL, 0, &stop);
	make_controller(&ctl, &io, &app);
	CHECK(second_button_controller_step(&ctl, true, 1000) == 0);
	CHECK(app.marks == 0); /* позначка ставиться при відпусканні, а не при натисканні */
	CHECK(second_button_controller_step(&ctl, false, 1200) == 0);
	CHECK(app.marks == 1);
	CHECK(io.overlay_count == 1 && io.overlays[0] == BUTTON2_OVERLAY_ALL);
	CHECK(second_button_controller_step(&ctl, false, 1300) == 0); /* ще не минуло 150 мс */
	CHECK(io.overlay_count == 1);
	CHECK(second_button_controller_step(&ctl, false, 1200 + BUTTON2_FLASH_MS) == 0);
	CHECK(io.overlay_count == 2 && io.overlays[1] == -1); /* накладку знято */
	CHECK(app.shutdowns == 0);
}

/* Утримання: світлодіод 1 на першій секунді, 1 і 2 на другій, усі три й вимкнення на третій. */
static void test_hold_shows_progress_then_shuts_down_once(void)
{
	volatile sig_atomic_t stop = 0;
	struct fake_io io;
	struct fake_app app = {0};
	struct second_button_controller ctl;
	int64_t t;

	make_io(&io, NULL, 0, &stop);
	make_controller(&ctl, &io, &app);
	for (t = 0; t <= 4000; t += BUTTON2_WAIT_MS)
		CHECK(second_button_controller_step(&ctl, true, t) == 0);
	CHECK(app.shutdowns == 1);
	CHECK(app.marks == 0);
	CHECK(io.overlay_count == 3);
	CHECK(io.overlays[0] == 1); /* світлодіод 1 */
	CHECK(io.overlays[1] == 3); /* світлодіоди 1 і 2 */
	CHECK(io.overlays[2] == BUTTON2_OVERLAY_ALL);
	CHECK(second_button_controller_step(&ctl, false, 4100) ==
	      0); /* відпустили: нічого нового */
	CHECK(second_button_controller_step(&ctl, true, 5000) == 0);
	CHECK(second_button_controller_step(&ctl, false, 5100) == 0);
	CHECK(app.shutdowns == 1 && app.marks == 0 && io.overlay_count == 3);
}

/* Передумав між 1 і 3 с: накладка знімається, ні позначки, ні вимкнення. */
static void test_release_before_three_seconds_cancels(void)
{
	volatile sig_atomic_t stop = 0;
	struct fake_io io;
	struct fake_app app = {0};
	struct second_button_controller ctl;
	int64_t t;

	make_io(&io, NULL, 0, &stop);
	make_controller(&ctl, &io, &app);
	for (t = 0; t <= 2000; t += BUTTON2_WAIT_MS)
		CHECK(second_button_controller_step(&ctl, true, t) == 0);
	CHECK(second_button_controller_step(&ctl, false, 2100) == 0);
	CHECK(app.marks == 0 && app.shutdowns == 0);
	CHECK(io.overlay_count == 3);
	CHECK(io.overlays[0] == 1 && io.overlays[1] == 3 && io.overlays[2] == -1);
}

/* Нове коротке натискання під час спалаху не губиться, а дрижання коротше 40 мс не дає позначки. */
static void test_bounce_gives_nothing_and_quick_second_tap_marks_again(void)
{
	volatile sig_atomic_t stop = 0;
	struct fake_io io;
	struct fake_app app = {0};
	struct second_button_controller ctl;

	make_io(&io, NULL, 0, &stop);
	make_controller(&ctl, &io, &app);
	CHECK(second_button_controller_step(&ctl, true, 0) == 0);
	CHECK(second_button_controller_step(&ctl, false, 20) == 0);
	CHECK(app.marks == 0 && io.overlay_count == 0);
	CHECK(second_button_controller_step(&ctl, true, 100) == 0);
	CHECK(second_button_controller_step(&ctl, false, 250) == 0);
	CHECK(second_button_controller_step(&ctl, true, 300) == 0);
	CHECK(second_button_controller_step(&ctl, false, 450) == 0);
	CHECK(app.marks == 2);
}

static void test_overlay_error_is_returned(void)
{
	volatile sig_atomic_t stop = 0;
	struct fake_io io;
	struct fake_app app = {0};
	struct second_button_controller ctl;

	make_io(&io, NULL, 0, &stop);
	io.overlay_error = -EIO;
	make_controller(&ctl, &io, &app);
	CHECK(second_button_controller_step(&ctl, true, 0) == 0);
	CHECK(second_button_controller_step(&ctl, false, 200) == -EIO);
	CHECK(app.marks == 1); /* позначка вже поставлена: збій світлодіода її не скасовує */
}

/* Цикл: кроки за сценарієм (50 мс між рівнями), по закінченню сценарію зупинка й зняття накладки.
 */
static void test_run_follows_the_script_and_clears_overlay_on_stop(void)
{
	volatile sig_atomic_t stop = 0;
	const int levels[] = {0, 0, 1, 1, 1, 1, 1, 1, 0, 0};
	struct fake_io io;
	struct fake_app app = {0};
	struct second_button_controller ctl;

	make_io(&io, levels, 10, &stop);
	make_controller(&ctl, &io, &app);
	CHECK(second_button_controller_run(&ctl, &stop) == 0);
	CHECK(io.waits == 10);
	CHECK(io.overlay_count >= 1);
	CHECK(io.overlays[io.overlay_count - 1] == -1); /* накладку знято при зупинці */
}

static void test_run_stops_with_the_input_error(void)
{
	volatile sig_atomic_t stop = 0;
	const int levels[] = {0, -EIO, 0};
	struct fake_io io;
	struct fake_app app = {0};
	struct second_button_controller ctl;

	make_io(&io, levels, 3, &stop);
	make_controller(&ctl, &io, &app);
	CHECK(second_button_controller_run(&ctl, &stop) == -EIO);
	CHECK(io.waits == 2);
}

/* Після вимкнення цикл не знімає накладку: світлодіоди горять, поки програма не завершиться. */
static void test_run_keeps_overlay_after_shutdown(void)
{
	volatile sig_atomic_t stop = 0;
	struct fake_io io;
	struct fake_app app = {0};
	struct second_button_controller ctl;
	int64_t t;

	make_io(&io, NULL, 0, &stop);
	make_controller(&ctl, &io, &app);
	for (t = 0; t <= 3000; t += BUTTON2_WAIT_MS)
		CHECK(second_button_controller_step(&ctl, true, t) == 0);
	CHECK(app.shutdowns == 1);
	stop = 1;
	CHECK(second_button_controller_run(&ctl, &stop) == 0);
	CHECK(io.overlays[io.overlay_count - 1] == BUTTON2_OVERLAY_ALL);
}

int main(void)
{
	test_short_press_marks_and_flashes();
	test_hold_shows_progress_then_shuts_down_once();
	test_release_before_three_seconds_cancels();
	test_bounce_gives_nothing_and_quick_second_tap_marks_again();
	test_overlay_error_is_returned();
	test_run_follows_the_script_and_clears_overlay_on_stop();
	test_run_stops_with_the_input_error();
	test_run_keeps_overlay_after_shutdown();

	if (failures == 0)
		printf("test_second_button_controller: all checks passed\n");

	return failures == 0 ? 0 : 1;
}
