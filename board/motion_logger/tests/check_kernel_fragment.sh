#!/bin/sh
# Звіряє фрагмент конфігурації (за замовчуванням linux.fragment) із .config зібраного ядра або U-Boot:
# кожен рядок CONFIG_X=значення або "# CONFIG_X is not set" у фрагменті має збігатися з підсумковим
# .config. Якщо дефолт іншої версії перекриє наш рядок (або символ перейменують), перевірка впаде.
# Лише POSIX sh. Запуск:
#   sh board/motion_logger/tests/check_kernel_fragment.sh <build/linux-custom/.config> [фрагмент]
# Для U-Boot є обгортка check_uboot_fragment.sh.
set -u

HERE=$(cd "$(dirname "$0")" && pwd)
CONFIG=${1:-}
FRAGMENT=${2:-$HERE/../linux.fragment}

if [ -z "$CONFIG" ] || [ ! -r "$CONFIG" ] || [ ! -r "$FRAGMENT" ]; then
	echo "Використання: $0 <шлях до .config (output/build/linux-custom/.config)> [фрагмент]" >&2
	exit 2
fi

failures=0
checked=0
while IFS= read -r line; do
	case "$line" in
	CONFIG_*=* | "# CONFIG_"*" is not set")
		checked=$((checked + 1))
		if grep -qxF "$line" "$CONFIG"; then
			printf '  ok   %s\n' "$line"
		else
			symbol=$(printf '%s' "$line" | sed -e 's/^# //' -e 's/[= ].*//')
			actual=$(grep -E "^(# )?${symbol}[= ]" "$CONFIG" | head -n 1)
			printf '  FAIL %s (у .config: %s)\n' "$line" "${actual:-символа нема}"
			failures=$((failures + 1))
		fi
		;;
	esac
done <"$FRAGMENT"

if [ "$checked" -eq 0 ]; then
	echo "check_kernel_fragment: FAIL (у $FRAGMENT нема жодного рядка CONFIG_)"
	exit 1
fi
if [ "$failures" -ne 0 ]; then
	echo "check_kernel_fragment: FAIL ($failures з $checked)"
	exit 1
fi
echo "check_kernel_fragment: ok ($checked рядків)"
