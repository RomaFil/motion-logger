#!/bin/sh
# Звіряє uboot.fragment із .config зібраного U-Boot (output/build/uboot-<версія>/.config): кожен рядок
# CONFIG_X=значення або "# CONFIG_X is not set" має збігатися. Найважливіше: CONFIG_AUTOBOOT_KEYED=y,
# без нього шум на «висячому» RX консолі JST зупиняє автозапуск (див. docs/uboot.md).
# Лише POSIX sh. Запуск: sh board/motion_logger/tests/check_uboot_fragment.sh <build/uboot-.../.config>
set -u

HERE=$(cd "$(dirname "$0")" && pwd)
exec sh "$HERE/check_kernel_fragment.sh" "${1:-}" "$HERE/../uboot.fragment"
