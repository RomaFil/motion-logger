/**
 * @file button_gesture.h
 * @brief Як саме натиснули кнопку: коротко, довго чи передумали. Чиста логіка без заліза й
 * годинника.
 *
 * Драйвер після кожної зміни лінії чекає, поки контакт заспокоїться, зчитує справжній рівень і
 * передає сюди, чи кнопка зараз «натиснута», разом з часом. Модуль сам нічого не чекає: час
 * передає викликач, тож усі випадки легко перевірити тестом.
 *
 * Правила для однієї кнопки:
 *   - натискання коротше за BUTTON_GESTURE_MIN_MS це дрижання контактів, його ігноруємо;
 *   - відпустили раніше за BUTTON_GESTURE_SHORT_MAX_MS: BUTTON_GESTURE_SHORT (коротке);
 *   - поки тримають, раз на секунду приходить BUTTON_GESTURE_PROGRESS з номером секунди 1 і 2
 *     (світлодіоди показують «ще тримати»);
 *   - дотримали до BUTTON_GESTURE_LONG_MS: BUTTON_GESTURE_LONG, один раз за натискання, ще
 *     під час утримання; відпускання після цього нічого не дає;
 *   - відпустили між SHORT_MAX і LONG_MS: BUTTON_GESTURE_CANCEL («передумав»), дії нема.
 *
 * Проміжок між короткою (до 1 с) і довгою (3 с) навмисно «мертвий»: людина, що передумала на
 * середині відліку, не отримує ні позначки, ні вимкнення.
 */
#ifndef BUTTON_GESTURE_H
#define BUTTON_GESTURE_H

#include <stdbool.h>
#include <stdint.h>

/** @brief Коротше за це: дрижання контактів, а не натискання. */
#define BUTTON_GESTURE_MIN_MS 40
/** @brief Відпустили раніше за це: коротке натискання. */
#define BUTTON_GESTURE_SHORT_MAX_MS 1000
/** @brief Тримали стільки: довге натискання. Кроки відліку (PROGRESS) йдуть щосекунди до нього. */
#define BUTTON_GESTURE_LONG_MS 3000
/** @brief Скільки мілісекунд між кроками відліку. */
#define BUTTON_GESTURE_STEP_MS 1000

/** @brief Що сталося з кнопкою від попереднього виклику. */
enum button_gesture_event {
	BUTTON_GESTURE_NONE,	 /**< нічого нового */
	BUTTON_GESTURE_PROGRESS, /**< тримають далі: нова секунда відліку (button_gesture_get_stage)
				  */
	BUTTON_GESTURE_SHORT,	 /**< відпустили після короткого натискання */
	BUTTON_GESTURE_LONG,	 /**< утримання дійшло до BUTTON_GESTURE_LONG_MS */
	BUTTON_GESTURE_CANCEL,	 /**< відпустили після секунди, але до довгого: передумав */
};

/** @brief Стан розпізнавача. Поля змінюй лише через функції button_gesture_*. */
struct button_gesture {
	bool down;	    /**< кнопку зараз утримують */
	bool long_fired;    /**< довге вже спрацювало в цьому натисканні */
	int stage;	    /**< скільки секунд відліку вже показано (0..3) */
	int64_t pressed_ms; /**< час натискання */
};

/** @brief Початковий стан: кнопку відпущено. */
void button_gesture_init(struct button_gesture *gesture);

/**
 * @brief Додає зчитаний рівень кнопки.
 *
 * @param active true, якщо лінія зараз у стані «натиснуто»
 * @param now_ms час зчитування, мілісекунди монотонного годинника
 * @return що сталося; годинник, що пішов назад, подій не дає
 */
enum button_gesture_event button_gesture_update(struct button_gesture *gesture, bool active,
						int64_t now_ms);

/** @brief Скільки секунд відліку показано в цьому натисканні (0..3); 3 після довгого. */
int button_gesture_get_stage(const struct button_gesture *gesture);

#endif /* BUTTON_GESTURE_H */
