#!/data/data/com.termux/files/usr/bin/bash

cd "$HOME/AFG_PINGX"

while true
do
    if [ -f .update_in_progress ]; then
        sleep 2
        continue
    fi

    echo "[$(date)] Starting AFG PINGX..." >> bot.log
    python bot.py >> bot.log 2>&1

    echo "[$(date)] Bot stopped. Restarting in 5 seconds..." >> bot.log
    sleep 5
done
