#!/bin/zsh
# Restart only when nothing is applying; never cut off an open form. Gives up after 40 minutes.
R="/Users/ammaralam/Documents/Resume Bot"; cd "$R" || exit 1
for i in $(seq 1 240); do
  open=$(sqlite3 -readonly data/resumebot.db "select count(*) from job where status='applying'" 2>/dev/null)
  if [ "$open" = "0" ] && ls .venv/bin/resumebot >/dev/null 2>&1; then
    curl -s -m 10 -o /dev/null -X POST -d "paused=on" http://127.0.0.1:8765/control/global-pause; sleep 4
    open=$(sqlite3 -readonly data/resumebot.db "select count(*) from job where status='applying'" 2>/dev/null)
    if [ "$open" = "0" ]; then
      pid=$(cat data/bot.pid 2>/dev/null); ps -p "$pid" >/dev/null 2>&1 || pid=$(pgrep -f "\.venv/bin/resumebot run" | head -1)
      [ -n "$pid" ] && kill $pid; for j in $(seq 1 30); do ps -p $pid >/dev/null 2>&1 || break; sleep 1; done
      # Detached in its own session: a bot started from a Claude shell dies when that session ends (Oct 7 and Oct 12 outages).
      python3 -c "import subprocess; p=subprocess.Popen(['$R/.venv/bin/resumebot','run'], cwd='$R', stdin=subprocess.DEVNULL, stdout=open('$R/data/logs/bot.log','ab'), stderr=subprocess.STDOUT, start_new_session=True, close_fds=True); open('$R/data/bot.pid','w').write(str(p.pid))" 2>/dev/null || python3 -c "import subprocess; p=subprocess.Popen(['$R/.venv/bin/resumebot','run'], cwd='$R', stdin=subprocess.DEVNULL, stdout=open('$R/data/logs/bot.log','ab'), stderr=subprocess.STDOUT, start_new_session=True, close_fds=True); open('$R/data/bot.pid','w').write(str(p.pid))"
      for j in $(seq 1 25); do curl -s -m 5 -o /dev/null http://127.0.0.1:8765/api/automation && break; sleep 3; done
      echo "restarted at $(date +%H:%M:%S)"; exit 0
    fi
    curl -s -m 10 -o /dev/null -X POST -d "paused=off" http://127.0.0.1:8765/control/global-pause
  fi
  sleep 10
done
echo "ABORTED: a form was still open after 40 minutes; bot left running"; exit 1
