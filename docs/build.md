# Як зібрати образ `sdcard.img`

Образ для Raspberry Pi 5 збирає Buildroot **2026.08**. Цей репозиторій є його зовнішнім деревом (`BR2_EXTERNAL`):
сам Buildroot не змінюється.

## Що потрібно

| | |
|---|---|
| Машина | Linux x86-64 (підходить і WSL2); у нас Ubuntu 22.04 |
| Місце | не менше 15 ГБ вільних (наш каталог збірки ≈ 8,3 ГБ плюс завантажені архіви) |
| Час | перша збірка ≈ 1,5 години (6 ядер) |
| Інтернет | Buildroot завантажує сирці пакетів |

Пакети хоста (список обов'язкових із посібника Buildroot плюс `git` і `ncurses` для `menuconfig`):

    sudo apt update
    sudo apt install -y build-essential git wget cpio unzip rsync bc file perl bzip2 gzip patch libncurses-dev

У WSL приберіть із `PATH` шляхи Windows (Buildroot відмовляється від пробілів у `PATH`) і збирайте у файловій системі
Linux, а не в `/mnt/c`:

    export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

## Збірка трьома командами

    git clone https://github.com/RomaFil/motion-logger.git
    cd motion-logger
    scripts/build.sh build

`build.sh` сам клонує Buildroot 2026.08 у `../buildroot` (якщо його там ще нема), завантажує
`configs/motion_logger_defconfig` і збирає образ у `../build-pi5`. У кінці друкує розмір і SHA-256.

Результат: `../build-pi5/images/sdcard.img`.

Інші каталоги й низький пріоритет (на спільній машині):

    BUILDROOT_DIR=/шлях/buildroot BUILD_DIR=/шлях/build LOW_PRIORITY=1 scripts/build.sh build

Те саме без обгортки:

    git clone --branch 2026.08 https://gitlab.com/buildroot.org/buildroot.git
    cd buildroot
    make O=../build-pi5 BR2_EXTERNAL=/шлях/до/motion-logger motion_logger_defconfig
    cd ../build-pi5 && make

## Wi-Fi

Мережу можна задати до збірки (файл `~/workspace/wifi.secret`, зразок `board/motion_logger/wifi.txt.example`) або після
запису картки: створити `wifi.txt` на диску `boot`. Подробиці в [wifi.md](wifi.md). Образ із паролем нікому не передавайте.

## Записати й перевірити

Запис на картку, перше ввімкнення, SSH, консоль і перевірка роботи: [flash.md](flash.md).

## Після змін

| Що змінили | Команда |
|---|---|
| код у `app/` | `scripts/build.sh app` (пакет із локальними сирцями сам змін не помічає) |
| `configs/motion_logger_defconfig` | `scripts/build.sh config`, потім `scripts/build.sh build` |
| фрагменти ядра чи BusyBox, DTS | `make -C ../build-pi5 linux-rebuild` (чи `busybox-rebuild`), потім `scripts/build.sh build` |

## Що саме додано до стандартного Buildroot

| Файл | Що в ньому |
|---|---|
| `configs/motion_logger_defconfig` | конфігурація образу (від `raspberrypi5_defconfig`) |
| `board/motion_logger/dts/motion-logger-sensors.dts` | MPU6050 на I2C1, ADXL345 на SPI0, UART2 для GPS ([dts-overlay.md](dts-overlay.md)) |
| `board/motion_logger/linux.fragment`, `busybox.fragment`, `uboot.fragment` | потрібні опції ядра, BusyBox і U-Boot |
| `board/motion_logger/rootfs_overlay/` | скрипти автозапуску й налаштування |
| `board/motion_logger/genimage.cfg.in`, `post-image.sh` | три розділи картки |
| `package/motion_logger/` | рецепт збірки нашого застосунку |
