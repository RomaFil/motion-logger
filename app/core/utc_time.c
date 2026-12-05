/**
 * @file utc_time.c
 * @brief Реалізація перетворень дати UTC. Опис дивись у utc_time.h.
 *
 * Алгоритми convert_civil_to_days і convert_days_to_civil Говарда Гіннанта (Howard Hinnant,
 * «chrono-Compatible Low-Level Date Algorithms»): рахують від 1 березня, тож високосний день стоїть
 * в кінці року.
 */
#include "utc_time.h"

#include <stdio.h>

#define SECONDS_PER_DAY 86400
#define SECONDS_PER_HOUR 3600
#define SECONDS_PER_MINUTE 60
#define MAX_EPOCH 253402300799LL /* 9999-12-31T23:59:59Z */
/* Григоріанський календар повторюється кожні 400 років (одна «ера»). */
#define YEARS_PER_ERA 400
#define DAYS_PER_ERA 146097
/* Днів від 0000-03-01 до 1970-01-01. */
#define UNIX_EPOCH_SHIFT_DAYS 719468

/* Днів від 1970-01-01 до заданої дати. */
static int64_t convert_civil_to_days(int64_t year, int month, int day)
{
	int64_t shifted_year = month <= 2 ? year - 1 : year;
	int64_t era =
	    shifted_year / YEARS_PER_ERA; /* для років >= 0 ділення вниз збігається зі звичайним */
	int64_t year_of_era = shifted_year - era * YEARS_PER_ERA;
	int64_t day_of_year = (153 * (month + (month > 2 ? -3 : 9)) + 2) / 5 + day - 1;
	int64_t day_of_era = year_of_era * 365 + year_of_era / 4 - year_of_era / 100 + day_of_year;

	return era * DAYS_PER_ERA + day_of_era - UNIX_EPOCH_SHIFT_DAYS;
}

/* Дата за кількістю днів від 1970-01-01. */
static void convert_days_to_civil(int64_t days, int *year, int *month, int *day)
{
	int64_t shifted = days + UNIX_EPOCH_SHIFT_DAYS;
	int64_t era = shifted / DAYS_PER_ERA;
	int64_t day_of_era = shifted - era * DAYS_PER_ERA;
	int64_t year_of_era =
	    (day_of_era - day_of_era / 1460 + day_of_era / 36524 - day_of_era / 146096) / 365;
	int64_t day_of_year =
	    day_of_era - (365 * year_of_era + year_of_era / 4 - year_of_era / 100);
	int64_t month_index = (5 * day_of_year + 2) / 153;

	*day = (int)(day_of_year - (153 * month_index + 2) / 5 + 1);
	*month = (int)(month_index < 10 ? month_index + 3 : month_index - 9);
	*year = (int)(year_of_era + era * YEARS_PER_ERA + (*month <= 2 ? 1 : 0));
}

int64_t utc_time_convert_to_epoch(int year, int month, int day, uint32_t seconds_of_day)
{
	return convert_civil_to_days(year, month, day) * SECONDS_PER_DAY + (int64_t)seconds_of_day;
}

int utc_time_format(char *out, size_t size, int64_t epoch)
{
	int64_t days;
	int64_t rest;
	int year;
	int month;
	int day;

	if (out == NULL || size < UTC_TIME_TEXT_SIZE || epoch < 0 || epoch > MAX_EPOCH)
		return -1;

	days = epoch / SECONDS_PER_DAY;
	rest = epoch % SECONDS_PER_DAY;
	convert_days_to_civil(days, &year, &month, &day);

	return snprintf(out, size, "%04d-%02d-%02dT%02d:%02d:%02dZ", year, month, day,
			(int)(rest / SECONDS_PER_HOUR),
			(int)(rest % SECONDS_PER_HOUR / SECONDS_PER_MINUTE),
			(int)(rest % SECONDS_PER_MINUTE));
}
