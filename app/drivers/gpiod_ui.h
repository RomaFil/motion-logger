/**
 * @file gpiod_ui.h
 * @brief Кнопка й три світлодіоди етапів руху через libgpiod 1.x (інтерфейс ui_io).
 *
 * Лінії за замовчуванням збігаються з нашою платою (docs: «Плата Motion Logger — таблиця
 * з'єднань»): кнопка BTN на GPIO17; світлодіоди, як їх видно зліва направо: 1 на GPIO22
 * (до руху), 2 (середній) на GPIO6 (рух), 3 на GPIO27 (після зупинки). Порядок ліній світлодіодів
 * перевірено на платі 01.11.2026 по черзі ввімкнення. Номер мікросхеми залежить від ядра: у нашому
 * образі RP1 це gpiochip0 (дивись gpiodetect). Світлодіоди підключені анодом через резистор, тож
 * 1 означає «світить».
 *
 * Лінія GPIO6 після старту прошивки висить на підтяжці до живлення, і світлодіод 2 ледь тліє;
 * щойно драйвер замовляє лінію як вихід із нулем, тління зникає.
 *
 * За замовчуванням кнопка активна високим рівнем (при натисканні сигнал стає 1, підтяжка до землі).
 * Кнопки нашої плати в корпусі замикають лінію на землю (виміряно 05.11.2026 мультиметром і
 * gpiomon), тому там `button_active_high = false` (підтяжка вгору, натисканню відповідає 0).
 *
 * Натискання визначається за справжнім рівнем лінії: після кожної події (фронту, обох напрямків)
 * драйвер чекає GPIOD_UI_BUTTON_SETTLE_MS, знімає зайві події, зчитує рівень і віддає його фільтру
 * core/button_filter: нове натискання це лише перехід «відпущено → натиснуто», тож дрижання
 * контакту при відпусканні не перемикає паузу. Без кнопки (`use_button = false`) wait_press просто
 * чекає заданий час.
 *
 * Друга кнопка (SW2, GPIO13, той самий рівень «натиснуто», що й перша): wait_second_button віддає
 * її рівень, а set_overlay на час утримання чи спалаху показує на світлодіодах підказку замість
 * етапу руху. Показ етапу й накладка захищені мьютексом: ними користуються два потоки. Решта
 * функцій не потокобезпечна: wait_press викликає лише потік першої кнопки, wait_second_button лише
 * потік другої.
 */
#ifndef GPIOD_UI_H
#define GPIOD_UI_H

#include "button_filter.h"
#include "ui_io.h"

#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>

/** @brief Скільки мілісекунд після події чекати, поки контакт заспокоїться, перед читанням рівня.
 */
#define GPIOD_UI_BUTTON_SETTLE_MS 30

#define GPIOD_UI_DEFAULT_BUTTON_LINE 17
#define GPIOD_UI_DEFAULT_BUTTON2_LINE 13 /* SW2: позначка й вимкнення */
#define GPIOD_UI_DEFAULT_BEFORE_LINE 22
#define GPIOD_UI_DEFAULT_MOVING_LINE 6
#define GPIOD_UI_DEFAULT_AFTER_LINE 27

#define GPIOD_UI_LED_COUNT 3

/** @brief Опис підключення. */
struct gpiod_ui_config {
	const char *chip;	 /**< ім'я чи шлях: "gpiochip0", "/dev/gpiochip0" */
	bool use_button;	 /**< чи є кнопка */
	uint32_t button_line;	 /**< номер лінії кнопки */
	bool use_button2;	 /**< чи є друга кнопка (потребує use_button) */
	uint32_t button2_line;	 /**< номер лінії другої кнопки */
	uint32_t before_line;	 /**< світлодіод 1: до руху */
	uint32_t moving_line;	 /**< світлодіод 2: рух */
	uint32_t after_line;	 /**< світлодіод 3: після зупинки */
	bool button_active_high; /**< true: натисканню відповідає зростання напруги */
};

/** @brief Структуру, що описує дефолтні лінії нашої плати, для мікросхеми chip. */
struct gpiod_ui_config gpiod_ui_get_default_config(const char *chip);

struct gpiod_chip;
struct gpiod_line;

/** @brief Стан драйвера. Поля змінюй лише через функції gpiod_ui_* і через base. */
struct gpiod_ui {
	struct ui_io base; /**< ПЕРШЕ поле: покажчик на нього це покажчик на драйвер */
	struct gpiod_chip *chip;
	struct gpiod_line *button;		    /**< або NULL, якщо кнопки нема */
	struct gpiod_line *button2;		    /**< друга кнопка, або NULL */
	bool button_active_high;		    /**< рівень лінії, що означає «натиснуто» */
	struct button_filter button_filter;	    /**< перехід «відпущено → натиснуто» */
	struct gpiod_line *led[GPIOD_UI_LED_COUNT]; /**< за номером етапу: до, рух, після */
	/* Світлодіодами керують два потоки: контролер етапів (show) і друга кнопка (set_overlay).
	 */
	pthread_mutex_t led_lock;
	int overlay;		/**< маска накладки або -1: накладки нема */
	enum ui_view last_view; /**< останній показаний етап (під накладкою) */
	bool last_view_valid;	/**< чи вже показували етап */
};

/**
 * @brief Відкриває мікросхему, замовляє лінії, вимикає всі світлодіоди.
 *
 * Закрити: ui->base.close(&ui->base).
 *
 * @return 0 при успіху; мінус код помилки відкриття мікросхеми чи замовлення лінії;
 *         -EINVAL, якщо ui чи config NULL
 */
int gpiod_ui_open(struct gpiod_ui *ui, const struct gpiod_ui_config *config);

#endif /* GPIOD_UI_H */
