#!/bin/sh
# Перевіряє rootfs_overlay/etc/init.d/S42wireguard без плати й без мережі (фейкові wg, ip, modprobe, ping, date):
#   * без конфігурації і з неповною конфігурацією тунель вимкнений, а start повертає 0 і нічого не запускає;
#   * start із повним конфігом: генерує ключ (0600), пише публічний ключ на «картку», налаштовує інтерфейс і пір;
#   * PRIVATE_KEY з файлу імпортується й ВИДАЛЯЄТЬСЯ з картки, новий ключ тоді не генерується;
#   * start швидкий навіть коли пінг сервера «висить» (інтернету нема): завантаження й запис лога не блокуються;
#   * ALLOWED_IPS=0.0.0.0/0 ігнорується (тунель не забирає маршрут за замовчуванням);
#   * наглядач (check): до синхронізації годинника не штовхає тунель, після неї штовхає, якщо handshake нема чи застарів,
#     і не чіпає живий тунель;
#   * stop прибирає наглядача й інтерфейс; status повертає 0 / 3; повторний start ідемпотентний.
# Лише POSIX sh. Запуск: sh board/motion_logger/tests/check_wireguard.sh
set -u

HERE=$(cd "$(dirname "$0")" && pwd)
SCRIPT="$HERE/../rootfs_overlay/etc/init.d/S42wireguard"
WORK=$(mktemp -d /tmp/check_wg_XXXXXX)
failures=0
cleanup() {
	for f in "$WORK"/run/*.pid; do
		[ -f "$f" ] && kill -9 "$(cat "$f")" 2>/dev/null
	done
	rm -rf "$WORK"
}
trap cleanup EXIT

check() {
	description=$1
	shift
	if "$@"; then
		echo "  ok   $description"
	else
		echo "  FAIL $description"
		failures=$((failures + 1))
	fi
}
has() { grep -q -e "$1" "$2"; }
hasnt() { ! grep -q -e "$1" "$2"; }

mkdir -p "$WORK/bin" "$WORK/boot" "$WORK/data" "$WORK/run"
# Фейкові команди пишуть виклики у $WORK/calls; поведінку задають файли в $WORK (hs = рядок latest-handshakes, ping_sleep, ip_exists).
for cmd in wg ip modprobe ping mountpoint mount; do
	cat >"$WORK/bin/$cmd" <<FAKE
#!/bin/sh
echo "$cmd \$*" >>"$WORK/calls"
case "$cmd" in
wg)
	case "\$1" in
	genkey) echo "GENERATEDPRIVATEKEY=" ;;
	pubkey) cat >/dev/null; echo "BOARDPUBLICKEY=" ;;
	show) [ -f "$WORK/hs" ] && cat "$WORK/hs" ;;
	esac ;;
ip)
	[ "\$1" = link ] && [ "\$2" = show ] && [ -f "$WORK/iface_up" ] && exit 0
	[ "\$1" = link ] && [ "\$2" = show ] && exit 1
	[ "\$1" = link ] && [ "\$2" = add ] && touch "$WORK/iface_up"
	[ "\$1" = link ] && [ "\$2" = del ] && rm -f "$WORK/iface_up"
	exit 0 ;;
ping)
	[ -f "$WORK/ping_sleep" ] && sleep "\$(cat "$WORK/ping_sleep")"
	exit 1 ;;
mountpoint) exit 0 ;;
esac
exit 0
FAKE
	chmod +x "$WORK/bin/$cmd"
done
cat >"$WORK/bin/date" <<FAKE
#!/bin/sh
if [ "\${1:-}" = "+%s" ]; then cat "$WORK/now"; else /bin/date "\$@"; fi
FAKE
chmod +x "$WORK/bin/date"

# Копія скрипта з підміненими шляхами: нічого на машині розробника не чіпається.
sed -e "s|/boot|$WORK/boot|g" -e "s|/data/wireguard|$WORK/data/wireguard|g" -e "s|/run/|$WORK/run/|g" \
	-e "s|CHECK_EVERY=30|CHECK_EVERY=1|" "$SCRIPT" >"$WORK/S42"
run() { PATH="$WORK/bin:$PATH" sh "$WORK/S42" "$@"; }
reset() {
	run stop >/dev/null 2>&1
	rm -rf "$WORK/calls" "$WORK/hs" "$WORK/iface_up" "$WORK/ping_sleep" "$WORK/data/wireguard" "$WORK/run"/*
	: >"$WORK/calls"
	echo 1790000000 >"$WORK/now"
}
full_conf() {
	cat >"$WORK/boot/wireguard.txt" <<CONF
ADDRESS=10.0.0.5/24
SERVER_PUBLIC_KEY=SERVERPUBKEY=
ENDPOINT=203.0.113.7:51820
CONF
}
rc() {
	expected=$1
	shift
	"$@" >/dev/null 2>&1
	[ "$?" -eq "$expected" ]
}

echo "S42wireguard: файл і синтаксис"
check "shebang #!/bin/sh" sh -c "head -n 1 '$SCRIPT' | grep -qx '#!/bin/sh'"
check "виконуваний" test -x "$SCRIPT"
check "sh -n" sh -n "$SCRIPT"
check "без аргументу = 1" rc 1 sh "$SCRIPT"
check "bogus = 1" rc 1 sh "$SCRIPT" bogus
check "у defconfig є wireguard-tools і iproute2" sh -c "grep -q '^BR2_PACKAGE_WIREGUARD_TOOLS=y' '$HERE/../../../configs/motion_logger_defconfig' && grep -q '^BR2_PACKAGE_IPROUTE2=y' '$HERE/../../../configs/motion_logger_defconfig'"
check "у linux.fragment є CONFIG_WIREGUARD=m" grep -q '^CONFIG_WIREGUARD=m' "$HERE/../linux.fragment"
check "wireguard.txt і ключі в .gitignore" sh -c "grep -q '^wireguard.txt' '$HERE/../../../.gitignore' && grep -q 'private.key' '$HERE/../../../.gitignore'"
check "зразок конфігу не містить справжнього приватного ключа" sh -c "! grep -E '^PRIVATE_KEY=.' '$HERE/../wireguard.txt.example'"

echo "без конфігурації тунель вимкнений"
reset
rm -f "$WORK/boot/wireguard.txt"
check "start без файла = 0" rc 0 run start
check "нічого не налаштовано (жодного wg/ip)" hasnt "^wg \|^ip " "$WORK/calls"
check "наглядача нема" test ! -f "$WORK/run/wireguard.supervisor.pid"
check "status = 3" rc 3 run status
reset
printf 'ADDRESS=10.0.0.5/24\n' >"$WORK/boot/wireguard.txt"
check "start без SERVER_PUBLIC_KEY і ENDPOINT = 0" rc 0 run start
check "нічого не налаштовано (неповний конфіг)" hasnt "^wg \|^ip " "$WORK/calls"

echo "повний конфіг, ключа ще нема"
reset
full_conf
check "start = 0" rc 0 run start
check "ключ згенеровано" has "^wg genkey" "$WORK/calls"
check "ключ лежить у data/wireguard/private.key" test -s "$WORK/data/wireguard/private.key"
check "права ключа 600" sh -c "[ \"\$(stat -c %a '$WORK/data/wireguard/private.key')\" = 600 ]"
check "публічний ключ записано на «картку»" has "PUBLIC_KEY=BOARDPUBLICKEY=" "$WORK/boot/wireguard-public.txt"
check "інтерфейс створено типу wireguard" has "^ip link add dev wg0 type wireguard" "$WORK/calls"
check "пір налаштовано (endpoint, allowed-ips, keepalive)" has "^wg set wg0 private-key .*peer SERVERPUBKEY= endpoint 203.0.113.7:51820 allowed-ips 10.0.0.0/24 persistent-keepalive 25" "$WORK/calls"
check "адреса плати призначена" has "^ip addr add 10.0.0.5/24 dev wg0" "$WORK/calls"
check "інтерфейс піднято" has "^ip link set up dev wg0" "$WORK/calls"
check "модуль завантажується" has "^modprobe wireguard" "$WORK/calls"
check "наглядач запущено (PID-файл)" test -s "$WORK/run/wireguard.supervisor.pid"
check "status = 0" rc 0 run status
echo "  повторний start і stop"
check "другий start ідемпотентний = 0" rc 0 run start
check "genkey викликано один раз" sh -c "[ \"\$(grep -c '^wg genkey' '$WORK/calls')\" = 1 ]"
check "stop = 0" rc 0 run stop
check "після stop інтерфейс видалено" has "^ip link del wg0" "$WORK/calls"
check "після stop наглядача нема" test ! -f "$WORK/run/wireguard.supervisor.pid"
check "після stop status = 3" rc 3 run status

echo "PRIVATE_KEY з картки переїжджає в /data і видаляється"
reset
full_conf
echo "PRIVATE_KEY=IMPORTEDPRIVATEKEY=" >>"$WORK/boot/wireguard.txt"
check "start = 0" rc 0 run start
check "ключ імпортовано" has "^IMPORTEDPRIVATEKEY=" "$WORK/data/wireguard/private.key"
check "новий ключ не генерувався" hasnt "^wg genkey" "$WORK/calls"
check "рядка PRIVATE_KEY на картці більше нема" hasnt "PRIVATE_KEY" "$WORK/boot/wireguard.txt"
check "решта конфігу на картці цілa" has "^ENDPOINT=203.0.113.7:51820" "$WORK/boot/wireguard.txt"
run stop >/dev/null 2>&1

echo "без інтернету start не блокується"
reset
full_conf
echo 60 >"$WORK/ping_sleep"
start_ts=$(date +%s)
PATH="$WORK/bin:$PATH" sh "$WORK/S42" start >/dev/null 2>&1
end_ts=$(date +%s)
check "start відпрацював швидше ніж за 5 с, хоча пінг сервера висить" sh -c "[ $((end_ts - start_ts)) -lt 5 ]"
run stop >/dev/null 2>&1

echo "ALLOWED_IPS=0.0.0.0/0 ігнорується"
reset
full_conf
echo "ALLOWED_IPS=0.0.0.0/0" >>"$WORK/boot/wireguard.txt"
run start >/dev/null 2>&1
check "маршрут у 0.0.0.0/0 не додавався" hasnt "^ip route replace 0.0.0.0/0" "$WORK/calls"
run stop >/dev/null 2>&1

echo "наглядач: годинник і handshake"
reset
full_conf
run start >/dev/null 2>&1
: >"$WORK/calls"
echo 100000 >"$WORK/now"
run check >/dev/null 2>&1
check "годинник 1970-х: тунель не штовхаємо (ні wg set, ні ping)" hasnt "^wg set\|^ping" "$WORK/calls"
echo 1790000000 >"$WORK/now"
printf 'SERVERPUBKEY=\t0\n' >"$WORK/hs"
: >"$WORK/calls"
run check >/dev/null 2>&1
check "час розумний, handshake нема: штовхаємо (wg set + ping 10.0.0.1)" sh -c "grep -q '^wg set wg0 peer SERVERPUBKEY=' '$WORK/calls' && grep -q '^ping -c 1 -W 2 10.0.0.1' '$WORK/calls'"
printf 'SERVERPUBKEY=\t%s\n' "$((1790000000 - 600))" >"$WORK/hs"
: >"$WORK/calls"
run check >/dev/null 2>&1
check "handshake старий (10 хв): штовхаємо" has "^ping" "$WORK/calls"
printf 'SERVERPUBKEY=\t%s\n' "$((1790000000 - 20))" >"$WORK/hs"
: >"$WORK/calls"
run check >/dev/null 2>&1
check "handshake свіжий: нічого не чіпаємо" hasnt "^wg set\|^ping" "$WORK/calls"
run stop >/dev/null 2>&1

echo
if [ "$failures" -eq 0 ]; then
	echo "S42wireguard: all checks passed"
	exit 0
fi
echo "S42wireguard: $failures check(s) FAILED"
exit 1
