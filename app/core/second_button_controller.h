/**
 * @file second_button_controller.h
 * @brief Друга кнопка (SW2): коротке натискання ставить позначку в лозі, довге вимикає плату.
 *
 * Контролер працює через інтерфейс ui_io (кнопка, накладка на світлодіоди) і два гачки (позначка,
 * вимкнення), тому нічого не знає ні про GPIO, ні про лог: їх підставляє main.c. Гачки
 * викликаються з потоку контролера. Розпізнавання натискань це button_gesture (чиста логіка).
 *
 * Що бачить людина (світлодіоди 1, 2, 3 зліва направо):
 *   коротке натискання: усі три коротко спалахують (BUTTON2_FLASH_MS), у лог іде позначка;
 *   тримаєш: через 1 с світиться світлодіод 1, через 2 с світлодіоди 1 і 2, через 3 с усі три
 *            і плата починає вимикатись (відпускати можна вже після 3 с);
 *   відпустив між 1 і 3 с: накладка зникає, нічого не відбулось («передумав»).
 * Після довгого натискання контролер більше нічого не робить: усі три світлодіоди горять, поки
 * програма не завершиться (init вимикає плату).
 */
#ifndef SECOND_BUTTON_CONTROLLER_H
#define SECOND_BUTTON_CONTROLLER_H

#include "button_gesture.h"
#include "ui_io.h"

#include <signal.h>
#include <stdbool.h>
#include <stdint.h>

/** @brief Скільки мілісекунд горять усі світлодіоди після короткого натискання. */
#define BUTTON2_FLASH_MS 150
/** @brief Скільки мілісекунд контролер чекає кнопку за один раз (стільки ж між відліками
 * утримання).
 */
#define BUTTON2_WAIT_MS 50
/** @brief Маска накладки «горять усі три» (біти 0..2 це світлодіоди 1..3). */
#define BUTTON2_OVERLAY_ALL 7

/** @brief Як контролер керує рештою програми. */
struct button2_hooks {
	void (*mark)(void *context);	 /**< коротке натискання: позначка в лозі */
	void (*shutdown)(void *context); /**< довге: коректно закінчити роботу й вимкнути плату */
	void *context;
};

/** @brief Стан контролера. Поля змінюй лише через функції second_button_controller_*. */
struct second_button_controller {
	struct button_gesture gesture;
	struct ui_io *io;
	struct button2_hooks hooks;
	bool flashing;	      /**< накладка «усі три» ще показується */
	int64_t flash_end_ms; /**< коли її зняти */
	bool shutting_down;   /**< довге натискання вже спрацювало */
};

/** @brief Готує контролер; нічого не показує. */
void second_button_controller_init(struct second_button_controller *ctl, struct ui_io *io,
				   const struct button2_hooks *hooks);

/**
 * @brief Один крок: враховує поточний рівень кнопки, викликає гачки, міняє накладку.
 *
 * @param active чи кнопка зараз натиснута
 * @param now_ms поточний час, мілісекунди монотонного годинника
 * @return 0; мінус код помилки світлодіода
 */
int second_button_controller_step(struct second_button_controller *ctl, bool active,
				  int64_t now_ms);

/**
 * @brief Виконує кроки, доки не з'явиться прохання зупинитись або не станеться помилка.
 *
 * @param stop прапорець зупинки (перевіряється принаймні раз на BUTTON2_WAIT_MS)
 * @return 0 при зупинці за проханням; мінус код помилки кнопки чи світлодіода
 */
int second_button_controller_run(struct second_button_controller *ctl,
				 const volatile sig_atomic_t *stop);

#endif /* SECOND_BUTTON_CONTROLLER_H */
