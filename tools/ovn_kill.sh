#!/bin/bash
# ovn_kill.sh — 停掉板子上所有過夜測試（包含它們的子程序與被留下的 log 追蹤程序），並清掉紀錄目錄。
# 用工作階段 (session id) 來砍：測試是用 setsid 啟動的，一次執行的所有程序同一個 session。
# 注意：不要用 pkill -f 加腳本檔名去砍，呼叫端的指令字串裡有同樣的字，會把自己也砍掉。
for sid in $(ps -eo sid=,args= | awk '$2 == "bash" && $3 ~ /_overnight\.sh$/ {print $1}' | sort -u); do
    pkill -9 -s "$sid"
done
sleep 1
pkill -x dmesg 2>/dev/null     # 之前被砍掉的那次留下來的 log 追蹤
pkill -f 'if=/dev/mmcblk1 of=/dev/null' 2>/dev/null
sleep 1
rm -f /root/.sd_overnight.bin /dev/shm/ovn.bin
rm -rf /root/sd_overnight
mkdir -p /root/sd_overnight
echo "OVNKILL left: test_bash=$(ps -eo args= | awk '$1 == "bash" && $2 ~ /_overnight\.sh$/' | wc -l) dmesg=$(pgrep -x dmesg | wc -l) dd=$(pgrep -x dd | wc -l)"
