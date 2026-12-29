#!/system/bin/sh
# Read only. Force a fresh SDR104 tuning N times and see which phase it picks and whether 256 MiB then reads clean.
# Each round: host clock 150 MHz -> 200 MHz (the old phase no longer fits, the first CRC error makes the kernel re-tune),
# settle with 16 MiB, note the phase, read 256 MiB, count new tunings / re-inits.
N=${1:-20}; C=/sys/kernel/debug/mmc0/clock; D=/dev/block/mmcblk0; SKIP=0
tn() { dmesg | grep -c "Successfully tuned"; }
ph() { dmesg | grep -o "tuned phase to [0-9]*" | tail -1 | cut -d" " -f4; }
ri() { dmesg | grep -c "slot req 400000Hz"; }
i=1
while [ $i -le $N ]; do
  echo 150000000 > $C; echo 3 > /proc/sys/vm/drop_caches; dd if=$D of=/dev/null bs=1048576 count=16 2>/dev/null
  echo 200000000 > $C; echo 3 > /proc/sys/vm/drop_caches; dd if=$D of=/dev/null bs=1048576 count=16 skip=64 2>/dev/null
  P0=$(ph); T0=$(tn); R0=$(ri); echo 3 > /proc/sys/vm/drop_caches; read a _ < /proc/uptime
  dd if=$D of=/dev/null bs=1048576 count=256 skip=$((256 + i * 256)) 2>/dev/null; e=$?
  read b _ < /proc/uptime
  echo "R $i phase $P0 -> $(ph) retune $(( $(tn) - T0 )) reinit $(( $(ri) - R0 )) sec $a $b dd=$e clk $(grep actual /sys/kernel/debug/mmc0/ios | grep -o '[0-9]*' | head -1)"
  i=$((i + 1))
done
echo DONE
