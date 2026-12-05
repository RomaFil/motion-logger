/**
 * @file test_button_gesture.c
 * @brief Перевірки розпізнавання коротких і довгих натискань (core/button_gesture).
 *
 * Запуск: make test (звичайний) або make test-tsan. Код виходу 0 означає, що все пройшло.
 */
#include "button_gesture.h"

#include "check.h"

#include <stdbool.h>
#include <stdio.h>

/* Скільки перевірок не пройшло. main повертає це як код виходу. */
static int failures;

/* Натискання й відпускання: повертає подію при відпусканні через held_ms. */
static enum button_gesture_event tap(struct button_gesture *g, int64_t start_ms, int64_t held_ms)
{
	CHECK(button_gesture_update(g, true, start_ms) == BUTTON_GESTURE_NONE);

	return button_gesture_update(g, false, start_ms + held_ms);
}

static void test_short_press_is_reported_on_release(void)
{
	struct button_gesture g;

	button_gesture_init(&g);
	CHECK(tap(&g, 1000, 300) == BUTTON_GESTURE_SHORT);
	CHECK(button_gesture_get_stage(&g) == 0);
}

static void test_bounce_shorter_than_minimum_is_ignored(void)
{
	struct button_gesture g;

	button_gesture_init(&g);
	CHECK(tap(&g, 0, BUTTON_GESTURE_MIN_MS - 1) == BUTTON_GESTURE_NONE);
	CHECK(tap(&g, 500, BUTTON_GESTURE_MIN_MS) ==
	      BUTTON_GESTURE_SHORT); /* межа: вже натискання */
}

static void test_short_press_boundary_is_one_second(void)
{
	struct button_gesture g;

	button_gesture_init(&g);
	CHECK(tap(&g, 0, BUTTON_GESTURE_SHORT_MAX_MS - 1) == BUTTON_GESTURE_SHORT);
	CHECK(tap(&g, 5000, BUTTON_GESTURE_SHORT_MAX_MS) == BUTTON_GESTURE_CANCEL);
}

/* Тримають: після кожної секунди одна подія PROGRESS, на 3 с одна LONG, далі тиша й відпускання
 * мовчить.
 */
static void test_hold_reports_progress_then_long_once(void)
{
	struct button_gesture g;
	int64_t t;
	int progress_events = 0;
	int long_events = 0;

	button_gesture_init(&g);
	CHECK(button_gesture_update(&g, true, 0) == BUTTON_GESTURE_NONE);
	for (t = 50; t <= 3500; t += 50) { /* опитування кожні 50 мс, як у контролері */
		enum button_gesture_event e = button_gesture_update(&g, true, t);

		if (e == BUTTON_GESTURE_PROGRESS) {
			progress_events++;
			CHECK(button_gesture_get_stage(&g) == progress_events);
			CHECK(t >= progress_events * BUTTON_GESTURE_STEP_MS);
		} else if (e == BUTTON_GESTURE_LONG) {
			long_events++;
			CHECK(t == BUTTON_GESTURE_LONG_MS);
			CHECK(button_gesture_get_stage(&g) == 3);
		} else {
			CHECK(e == BUTTON_GESTURE_NONE);
		}
	}
	CHECK(progress_events == 2); /* на 1 с і на 2 с */
	CHECK(long_events == 1);
	CHECK(button_gesture_update(&g, false, 3600) ==
	      BUTTON_GESTURE_NONE); /* відпускання після LONG */
	CHECK(button_gesture_get_stage(&g) == 0);
}

static void test_release_between_short_and_long_is_cancel(void)
{
	struct button_gesture g;

	button_gesture_init(&g);
	CHECK(button_gesture_update(&g, true, 0) == BUTTON_GESTURE_NONE);
	CHECK(button_gesture_update(&g, true, 1000) == BUTTON_GESTURE_PROGRESS);
	CHECK(button_gesture_update(&g, true, 2000) == BUTTON_GESTURE_PROGRESS);
	CHECK(button_gesture_update(&g, false, 2500) == BUTTON_GESTURE_CANCEL);
	CHECK(button_gesture_get_stage(&g) == 0);
}

/* Одне опитування може проскочити кілька секунд (процес довго не прокидався): стадія йде одним
 * стрибком.
 */
static void test_long_pause_between_polls_still_ends_in_long(void)
{
	struct button_gesture g;

	button_gesture_init(&g);
	CHECK(button_gesture_update(&g, true, 0) == BUTTON_GESTURE_NONE);
	CHECK(button_gesture_update(&g, true, 4000) == BUTTON_GESTURE_LONG);
	CHECK(button_gesture_update(&g, true, 4100) == BUTTON_GESTURE_NONE);
}

static void test_next_press_after_long_starts_fresh(void)
{
	struct button_gesture g;

	button_gesture_init(&g);
	(void)button_gesture_update(&g, true, 0);
	CHECK(button_gesture_update(&g, true, 3000) == BUTTON_GESTURE_LONG);
	CHECK(button_gesture_update(&g, false, 3100) == BUTTON_GESTURE_NONE);
	CHECK(tap(&g, 4000, 200) == BUTTON_GESTURE_SHORT);
}

static void test_release_without_press_and_repeated_levels_are_silent(void)
{
	struct button_gesture g;

	button_gesture_init(&g);
	CHECK(button_gesture_update(&g, false, 0) == BUTTON_GESTURE_NONE);
	CHECK(button_gesture_update(&g, false, 100) == BUTTON_GESTURE_NONE);
	CHECK(button_gesture_update(&g, true, 200) == BUTTON_GESTURE_NONE);
	CHECK(button_gesture_update(&g, true, 250) == BUTTON_GESTURE_NONE); /* ще не секунда */
}

static void test_clock_going_backwards_never_triggers_anything(void)
{
	struct button_gesture g;

	button_gesture_init(&g);
	(void)button_gesture_update(&g, true, 10000);
	CHECK(button_gesture_update(&g, true, 5000) == BUTTON_GESTURE_NONE);
	CHECK(button_gesture_update(&g, true, 9000) == BUTTON_GESTURE_NONE);
	CHECK(button_gesture_update(&g, false, 9100) == BUTTON_GESTURE_NONE);
	CHECK(tap(&g, 20000, 300) == BUTTON_GESTURE_SHORT); /* далі працює як завжди */
}

int main(void)
{
	test_short_press_is_reported_on_release();
	test_bounce_shorter_than_minimum_is_ignored();
	test_short_press_boundary_is_one_second();
	test_hold_reports_progress_then_long_once();
	test_release_between_short_and_long_is_cancel();
	test_long_pause_between_polls_still_ends_in_long();
	test_next_press_after_long_starts_fresh();
	test_release_without_press_and_repeated_levels_are_silent();
	test_clock_going_backwards_never_triggers_anything();

	if (failures == 0)
		printf("test_button_gesture: all checks passed\n");

	return failures == 0 ? 0 : 1;
}
