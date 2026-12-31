#!/bin/bash
# Installs the E.A.T. publishing engine on the Mac. Safe to run again.
#
#   bash publishing_engine/install.sh              set up and run the audit
#   bash publishing_engine/install.sh --schedule   also run a tick every 15 minutes
#   bash publishing_engine/install.sh --unschedule stop the 15-minute run
#
# It never uses sudo, never overwrites your settings file, and installs
# nothing: it uses the Python and ffmpeg you already have.
# Written for the macOS system bash (3.2).

set -u
REPO="$(cd "$(dirname "$0")/.." && pwd)"
ENGINE_HOME="${EAT_ENGINE_HOME:-$HOME/EAT_MEDIA_AUTONOMOUS}"
CONF="$ENGINE_HOME/system_config"
ENV_FILE="$CONF/engine.env"
RUNNER="$CONF/run_tick.sh"
LABEL="ai.eat.publishing-engine"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
MLX_PY="/Volumes/Dixon Automation Projects/EAT_MLX/venv/bin/python"
STD_PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

if [ "${1:-}" = "--unschedule" ]; then
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null
  rm -f "$PLIST"
  echo "Stopped. The engine no longer runs on a timer."
  exit 0
fi

# A Python with Pillow: the EAT_MLX environment first, then whatever is on the PATH.
PY=""
for cand in "${EAT_ENGINE_PYTHON:-}" "$MLX_PY" "$(PATH="$STD_PATH:$PATH" command -v python3)"; do
  if [ -n "$cand" ] && [ -x "$cand" ] && "$cand" -c "import PIL" 2>/dev/null; then
    PY="$cand"; break
  fi
done
if [ -z "$PY" ]; then
  echo "No Python with Pillow was found."
  echo "Fix: set EAT_ENGINE_PYTHON to the python inside your EAT_MLX environment and run this again."
  exit 1
fi
echo "Python: $PY"

mkdir -p "$CONF"
if [ ! -f "$ENV_FILE" ]; then
  sed "s|^EAT_ENGINE_HOME=.*|EAT_ENGINE_HOME=\"$ENGINE_HOME\"|" \
    "$REPO/publishing_engine/engine.env.example" > "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  echo "Settings file created: $ENV_FILE"
else
  echo "Settings file kept:    $ENV_FILE"
fi

# The one script both you and the timer run. It loads the settings file.
cat > "$RUNNER" <<RUN
#!/bin/bash
export PATH="$STD_PATH:\$PATH"
set -a
. "$ENV_FILE"
set +a
cd "$REPO" || exit 1
exec "$PY" -m publishing_engine "\$@"
RUN
chmod 700 "$RUNNER"
echo "Runner:  $RUNNER"

"$RUNNER" init >/dev/null || { echo "init failed"; exit 1; }
echo
"$RUNNER" doctor
echo
echo "Engine home: $ENGINE_HOME"
echo "Run any command with:  $RUNNER <command>      (for example: $RUNNER status)"

if [ "${1:-}" = "--schedule" ]; then
  mkdir -p "$HOME/Library/LaunchAgents" "$ENGINE_HOME/automation_logs"
  cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$RUNNER</string><string>tick</string></array>
  <key>StartInterval</key><integer>900</integer>
  <key>RunAtLoad</key><false/>
  <key>ProcessType</key><string>Background</string>
  <key>LowPriorityIO</key><true/>
  <key>StandardOutPath</key><string>$ENGINE_HOME/automation_logs/launchd.out.log</string>
  <key>StandardErrorPath</key><string>$ENGINE_HOME/automation_logs/launchd.err.log</string>
</dict></plist>
PL
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null
  launchctl bootstrap "gui/$(id -u)" "$PLIST" && \
    echo "Scheduled: a tick every 15 minutes. Stop it with: $RUNNER stop"
else
  echo "Not scheduled yet. Make a first video (nothing is posted):  $RUNNER first-run"
  echo "When the videos look right:  bash publishing_engine/install.sh --schedule"
fi
