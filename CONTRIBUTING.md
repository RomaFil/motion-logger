# Як писати код у цьому репозиторії

## Стиль C

Linux kernel coding style: відступ TAB (8), рядок до 100 символів, дужка функції з нового рядка, дужка `if`/`for`/`while`
на тому ж рядку, навколо одного оператора дужок немає. Конфіг: `.clang-format`, редактор: `.editorconfig`.

Версія форматера зафіксована: **clang-format 23.1.1** (інша major-версія форматує інакше).

    python3 -m venv ~/.venvs/clang23
    ~/.venvs/clang23/bin/pip install clang-format==23.1.1
    make -C app format       CLANG_FORMAT=~/.venvs/clang23/bin/clang-format   # відформатувати
    make -C app format-check CLANG_FORMAT=~/.venvs/clang23/bin/clang-format   # лише перевірити (те саме робить CI)

## Імена, типи, порядок

- Функції й змінні `snake_case`. Назва функції: префікс модуля й дієслово (`ring_buffer_push`, `parse_two_digits`);
  предикати `is_...`, `has_...`. Цифр у назвах функцій немає.
- `typedef` не використовується: `struct x`, `enum y`.
- У структурах, даних і протоколах типи зі `stdint.h` (`uint32_t`, `int64_t`). `int` лишається там, де його задає POSIX:
  дескриптори й коди помилок `-errno`.
- Константи `#define` великими літерами; замість числа в коді назва константи.
- `#include`: власний заголовок модуля, порожній рядок, заголовки проєкту, порожній рядок, системні; в групі за абеткою.
- У `.c` спочатку оголошення приватних функцій, далі публічні, приватні в кінці файлу.
- Над кожною публічною функцією в `.h` коментар Doxygen (`@brief`, `@param`, `@return`).
- Коментарі пояснюють «чому».

## Перевірки перед комітом

    make -C app test check-samples check-replay check-sources
    make -C app clean && make -C app test-tsan
    make -C app clean && make -C app SANITIZE=address,undefined test
    make -C app clean && make -C app CFLAGS="-O1 -fanalyzer" all

Скрипти образу: `sh board/motion_logger/tests/check_{init_script,overlay,wireguard}.sh`.

Kernel `checkpatch.pl` (з дерева ядра, `<build>/build/linux-custom/scripts/checkpatch.pl`):

    perl checkpatch.pl --no-tree --terse --ignore SPDX_LICENSE_TAG,VOLATILE,SPLIT_STRING,STRCPY,PREFER_STRSCPY,ARRAY_SIZE \
        -f app/main.c app/core/*.[ch] app/drivers/*.[ch] app/interfaces/*.h

Свідомі відхилення, чому ці перевірки вимкнені:

| Перевірка | Чому |
|---|---|
| `SPDX_LICENSE_TAG` | ліцензію репозиторію ще не обрано |
| `VOLATILE` | прапорець зупинки `volatile sig_atomic_t` ставить обробник сигналу. Між потоками стандарт C11 цього не гарантує, це відомий борг (кандидат на `atomic_bool`) |
| `STRCPY`, `PREFER_STRSCPY`, `ARRAY_SIZE` | це правила коду ядра; у застосунку користувача `strscpy` і `ARRAY_SIZE` немає |
| `SPLIT_STRING` | довгі рядки повідомлень переносить форматер |

Поодинокі зауваження, що лишаються, виникають там, де `checkpatch` і `clang-format` розходяться; вирішує форматер.

## Коміти

- Переформатування і перейменування окремими комітами, ніколи разом зі зміною поведінки.
- Хеші комітів лише з форматуванням додаються в `.git-blame-ignore-revs`; увімкнути для `git blame`:

      git config blame.ignoreRevsFile .git-blame-ignore-revs

- Паролів, ключів, адрес серверів і назв мереж у репозиторії бути не повинно.

## Що не форматувати

`board/motion_logger/uboot-pl011-axi.patch` (чужий формат патча), `*.nmea` і `*.csv` (дані як є).

## Python

PEP 8 з довжиною рядка до 99 символів.
