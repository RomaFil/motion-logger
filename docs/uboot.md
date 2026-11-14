# U-Boot між прошивкою Pi 5 і ядром (крок 4.7)

> Гілка `feature/uboot` (разом з Wi-Fi і кнопкою: `feature/uboot-wifi`). Основна гілка `main` збирає образ без U-Boot (`kernel=Image`).
>
> **Перевірено на платі 02.11.2026 без консольного кабеля.** Чиста картка з образом `da1be05` стартує сама: Wi-Fi піднявся, застосунок працює (`motion_logger --iio-rate 100`), лог росте, `mpu6050` і `adxl345` у IIO. U-Boot справді запускався: у device tree є `/sys/firmware/devicetree/base/chosen/u-boot,version` = `2026.07`, а `u-boot.bin` і `Image` на розділі boot збігаються з зібраними (SHA-256 `67432c6e…`, `81b39e69…`). Не перевірено: командний рядок `U-Boot>`.
>
> **Кабель JST-SH, 05.11.2026: банера U-Boot на консолі не було.** Лог показав EEPROM-завантажувач, BL31 і ядро без жодного рядка U-Boot, хоча він запускався (між передачею від прошивки і першим рядком ядра ≈ 4 с: `bootdelay` 2 с і `pci enum; usb start` з `CONFIG_PREBOOT`; `u-boot,version` у DT). Причина: device tree від прошивки описує debug-UART (`serial@7d001000`, `serial10` у `stdout-path`) як `compatible = "arm,pl011-axi"`, а драйвер PL011 в U-Boot (`drivers/serial/serial_pl01x.c`) знає лише `arm,pl011` і `arm,pl010`, тож жодного драйвера консолі не прив'язується. Виправлення: патч `board/motion_logger/uboot-pl011-axi.patch` (підключений у `BR2_TARGET_UBOOT_PATCH`) додає `arm,pl011-axi` і пропускає налаштування лінії, бо UART уже налаштувала прошивка (115200). Патч накладається на U-Boot 2026.07 (`patch --dry-run`). **Перевірено на платі 05.11.2026 (образ `2476d6a`): банер `U-Boot 2026.07 (Nov 05 2026 - 14:56:14 +0200)`, `DRAM: 16 GiB`, `In: serial,usbkbd` з'явився на JST, завантаження скриптом дійшло до `Starting kernel ...`.** У тому ж лозі лишилися повідомлення, що нічого не означають для нашого образу: `Unable to read "uboot.env"`, `No USB controllers found`, `Cannot persist EFI variables`, `Boot failed (err=-14)` від спроби EFI. Їх має прибрати `uboot.fragment` (див. таблицю нижче). **Перевірено на платі 05.11.2026 (образ `3ed1ef6`): банер `U-Boot 2026.07 (Nov 05 2026 - 15:45:18)`, `Loading Environment from nowhere... OK`, без `uboot.env`, EFI, `Boot failed` і `USB`.** `Net: No ethernet found.` лишається: Ethernet Pi 5 сидить за RP1 і в U-Boot не підтримується, це не помилка.

## Що змінюється в ланцюгу завантаження

Без U-Boot (гілка `main`): прошивка плати → ядро `Image` → `init`.
З U-Boot (ця гілка): прошивка плати → `u-boot.bin` → `boot.scr` → ядро `Image` → `init`.

Прошивка Pi 5 (GPU-прошивка і EEPROM) лишається першою ланкою: вона застосовує `dtoverlay` з `config.txt` до device tree і передає цей уже готовий опис у U-Boot. Власного дерева для Pi 5 в U-Boot немає (станом на червень 2026), тому U-Boot користується тим, що дала прошивка. Датчики описані overlay для Linux (`docs/dts-overlay.md`), U-Boot про них не знає: в U-Boot лише мінімум обладнання, потрібний щоб завантажити ядро (порада ментора Юрія, 29.10.2026).

## Що додано в цій гілці

| Файл | Що робить |
|---|---|
| `configs/motion_logger_defconfig` | `BR2_TARGET_UBOOT=y`, плата `rpi_arm64`, `uboot.fragment` вимикає `CONFIG_TOOLS_MKEFICAPSULE` (інакше потрібен gnutls) |
| `board/motion_logger/config.txt` | `arm_64bit=1`, `kernel=u-boot.bin` замість `kernel=Image` |
| `board/motion_logger/uboot-pl011-axi.patch` | драйвер PL011 в U-Boot приймає `arm,pl011-axi` (debug-UART Pi 5), інакше U-Boot без консолі |
| `board/motion_logger/uboot.fragment` | також вимикає `ENV_IS_IN_FAT` (нема `uboot.env`), EFI boot manager (нема EFI-розділу) і `preboot` з `pci enum; usb start;` (USB Pi 5 за RP1, U-Boot його не бачить) |
| `board/motion_logger/boot.cmd` | скрипт U-Boot: задає `bootargs`, вантажить `Image` з розділу boot, `booti` |
| `board/motion_logger/post-image.sh` | коли `kernel=u-boot.bin`: додає `Image` на розділ boot і збирає `boot.scr` з `boot.cmd` програмою `mkimage` з дерева збірки U-Boot |

Рядок ядра в `boot.cmd` (`root=/dev/mmcblk0p2 rootwait console=tty1 console=ttyAMA10,115200`) дублює `cmdline.txt`, бо U-Boot бере `bootargs` зі свого середовища. Змінюєш один файл, змінюй і другий.

## Як перевірити на платі

1. Зібрати образ (`scripts/build.sh` або `make` у каталозі збірки), записати `sdcard.img` на **окрему** картку.
2. Підключити JST-кабель до відлагоджувального UART (115200), `picocom -b 115200 /dev/ttyUSB0`.
3. Увімкнути плату. Очікуємо: рядки U-Boot з версією, потім виконання `boot.scr`, `Starting kernel ...`, повідомлення ядра, вхід `getty`.
4. Набрати слово `stop` під час затримки автозавантаження (2 с, підказка `Autoboot in 2 s, to stop type: stop`): з'явиться командний рядок `U-Boot>`. Одна випадкова клавіша автозапуск більше не зупиняє (див. розділ про шум на RX). Корисні команди: `printenv`, `mmc list`, `ls mmc 0:1`, `fdt addr ${fdt_addr}`, `fdt print /chosen`.
5. Після входу в систему перевірити, що датчики працюють як без U-Boot: `ls /sys/bus/iio/devices/`.

## Старт без кабеля: шум на RX консолі (14.11.2026)

**Симптом.** Без адаптера USB-UART плата не стартувала: середній світлодіод гас (це робить прошивка за `config.txt`), решта світлодіодів, Wi-Fi і застосунок мовчали. З підключеним адаптером той самий образ і блок живлення стартували нормально. Виймання трипінового роз'єму не допомагало. Запуск із `kernel=Image` в `config.txt` (без U-Boot) на платі завантажувався (одночасно взято потужніший блок живлення, тож причини були змішані).

**Причина (виведена зі вихідників U-Boot 2026.07 і конфігурації збірки; на платі до виправлення не спостерігалась).** Після патча `uboot-pl011-axi.patch` (05.11.2026) U-Boot читає консоль на JST. У стандартній конфігурації `rpi_arm64` `CONFIG_BOOTDELAY=2` і `CONFIG_AUTOBOOT_KEYED` вимкнено: **будь-який символ** за 2 с затримки зупиняє автозапуск (`boot/Kconfig`: «If not enabled, any input key will abort»). Коли кабель не підключено, лінія RX висить без підтяжки й ловить наводки, U-Boot бачить «клавішу» і лишається на `U-Boot>`; ядро не стартує. З адаптером лінія в спокої (високий рівень). До патча U-Boot консолі на JST не мав, тому образ `da1be05` (02.11.2026) стартував без кабеля.

**Виправлення (`uboot.fragment`).** `CONFIG_AUTOBOOT_KEYED=y` і `CONFIG_AUTOBOOT_STOP_STR="stop"`: автозапуск зупиняє лише набране слово `stop`. Випадкові символи не збігаються з ним (`common/autoboot.c`, `passwd_abort_key()` порівнює введене з рядками зупинки). Ctrl-C теж не зупиняє (`AUTOBOOT_KEYED_CTRLC` вимкнено, на час `bootcmd` U-Boot вимикає Ctrl-C). Підказка в промпті: `Autoboot in 2 s, to stop type: stop`. За правилом ментора про DTS критична опція продубльована в конфігурації з коментарем «навіщо»; `tests/check_uboot_fragment.sh` звіряє фрагмент із `.config` збірки (на зіпсованій копії падає).

**Перевірено без плати:** збірку (`uboot-dirclean`, `make`, 3 хв, exit 0), `check_uboot_fragment.sh` на справжньому `.config` U-Boot (ok), у `u-boot.bin` є нова підказка, патч `pl011-axi` на місці, `Image`, DTB, overlay, `config.txt` (`kernel=u-boot.bin`), `cmdline.txt`, модулі, застосунок і скрипти `init.d` побайтово як у `52a63cb`; відрізняються лише `u-boot.bin`, заголовок `boot.scr` (мітка часу `mkimage`) і хеш пароля root в `etc/shadow`.
**Не перевірено на платі:** що без кабеля тепер стартує, і що слово `stop` у консолі справді зупиняє автозапуск.

## Якщо не завантажується

- Тиша на UART: прошивка не знайшла `u-boot.bin` (перевір розділ boot: `u-boot.bin`, `config.txt`) або кабель підключено не до того UART.
- Банер U-Boot є, ядро не стартує: перевір `ls mmc 0:1` (чи є `Image` і `boot.scr`), змінні `kernel_addr_r`, `fdt_addr`; руками: `load mmc 0:1 ${kernel_addr_r} Image` і `booti ${kernel_addr_r} - ${fdt_addr}`.
- `Starting kernel ...` і далі panic: рядок `bootargs`, device tree, `root=`.
- Повернення до базового образу: у `config.txt` `kernel=Image` (або картка зі збіркою з `main`).

## Відомі невизначеності

- Номер пристрою `mmc 0` для SD на Pi 5 в U-Boot; у `boot.cmd` ми користуємось змінними `devtype`, `devnum`, `distro_bootpart`, які виставляє distro boot, щоб не зашивати номер.
- Чи залишається в device tree від прошивки застосований `dtoverlay=motion-logger-sensors` (за описом прошивки так, перевіряється командою `fdt print /soc/...` або просто появою датчиків в IIO).
- Чи достатньо `rpi_arm64_defconfig` для SD на Pi 5: U-Boot 2026.07 з Buildroot 2026.08 **зібрано на VPS** (`u-boot.bin` ≈ 0,9 МБ), `mkimage` зібрав `boot.scr` з `boot.cmd` без помилок; повний образ із U-Boot не збирався, на платі не запускалось. Мережа, USB і NVMe в U-Boot для Pi 5 неповні, для завантаження з SD це не заважає.
