#!/bin/bash

# Script to run two commands simultaneously in tmux split screen
# Commands: "sleep 10" and "top"
# Requirements:
# - Both commands display in split screen
# - Ctrl-C interrupts both commands
# - If one command exits, interrupt the other
# - Exit with error code if either command fails

set -euo pipefail

# Session name
SESSION_NAME="split_runner_$$"

# PID files for tracking command processes
SLEEP_PID_FILE="/tmp/sleep_pid_$$"
TOP_PID_FILE="/tmp/top_pid_$$"
STATUS_FILE="/tmp/status_$$"

# Function to cleanup tmux session and temp files
cleanup() {
    echo "Cleaning up..."

    # Kill any remaining processes
    if [[ -f "$SLEEP_PID_FILE" ]]; then
        local sleep_pid=$(cat "$SLEEP_PID_FILE" 2>/dev/null || echo "")
        if [[ -n "$sleep_pid" ]] && kill -0 "$sleep_pid" 2>/dev/null; then
            kill "$sleep_pid" 2>/dev/null || true
        fi
    fi

    if [[ -f "$TOP_PID_FILE" ]]; then
        local top_pid=$(cat "$TOP_PID_FILE" 2>/dev/null || echo "")
        if [[ -n "$top_pid" ]] && kill -0 "$top_pid" 2>/dev/null; then
            kill "$top_pid" 2>/dev/null || true
        fi
    fi

    # Kill tmux session
    if tmux has-session -t "$SESSION_NAME" 2>/dev/null; then
        tmux kill-session -t "$SESSION_NAME" 2>/dev/null || true
    fi

    # Clean up temp files
    rm -f "$SLEEP_PID_FILE" "$TOP_PID_FILE" "$STATUS_FILE"
}

# Set up signal handlers
trap cleanup EXIT
trap cleanup INT
trap cleanup TERM

# Initialize status file
echo "sleep_running=true" > "$STATUS_FILE"
echo "top_running=true" >> "$STATUS_FILE"
echo "sleep_exit_code=0" >> "$STATUS_FILE"
echo "top_exit_code=0" >> "$STATUS_FILE"

echo "Starting split screen runner..."

# Create tmux session with sleep command
tmux new-session -d -s "$SESSION_NAME" bash -c "
    echo \$\$ > '$SLEEP_PID_FILE'
    echo 'Starting sleep 10...'
    sleep 10
    EXIT_CODE=\$?
    echo 'Sleep command finished with exit code:' \$EXIT_CODE
    sed -i 's/sleep_running=true/sleep_running=false/' '$STATUS_FILE'
    sed -i \"s/sleep_exit_code=0/sleep_exit_code=\$EXIT_CODE/\" '$STATUS_FILE'
    echo 'Press any key to exit...'
    read -n 1
"

# Split window and run top command
tmux split-window -h -t "$SESSION_NAME" bash -c "
    echo \$\$ > '$TOP_PID_FILE'
    echo 'Starting top...'
    top
    EXIT_CODE=\$?
    echo 'Top command finished with exit code:' \$EXIT_CODE
    sed -i 's/top_running=true/top_running=false/' '$STATUS_FILE'
    sed -i \"s/top_exit_code=0/top_exit_code=\$EXIT_CODE/\" '$STATUS_FILE'
    echo 'Press any key to exit...'
    read -n 1
"

# Monitor script running in background
{
    while true; do
        if [[ ! -f "$STATUS_FILE" ]]; then
            break
        fi

        source "$STATUS_FILE"

        # Check if one command finished and kill the other
        if [[ "$sleep_running" == "false" && "$top_running" == "true" ]]; then
            echo "Sleep finished, terminating top..."
            if [[ -f "$TOP_PID_FILE" ]]; then
                top_pid=$(cat "$TOP_PID_FILE" 2>/dev/null || echo "")
                if [[ -n "$top_pid" ]]; then
                    kill -INT "$top_pid" 2>/dev/null || true
                fi
            fi
            tmux send-keys -t "$SESSION_NAME:0.1" 'q' 2>/dev/null || true
            sed -i 's/top_running=true/top_running=false/' "$STATUS_FILE"
            break
        elif [[ "$top_running" == "false" && "$sleep_running" == "true" ]]; then
            echo "Top finished, terminating sleep..."
            if [[ -f "$SLEEP_PID_FILE" ]]; then
                sleep_pid=$(cat "$SLEEP_PID_FILE" 2>/dev/null || echo "")
                if [[ -n "$sleep_pid" ]]; then
                    kill -INT "$sleep_pid" 2>/dev/null || true
                fi
            fi
            sed -i 's/sleep_running=true/sleep_running=false/' "$STATUS_FILE"
            break
        elif [[ "$sleep_running" == "false" && "$top_running" == "false" ]]; then
            break
        fi

        sleep 1
    done
} &

MONITOR_PID=$!

# Attach to tmux session (this blocks until user exits or session ends)
tmux attach-session -t "$SESSION_NAME"

# Wait a moment for status to update
sleep 2

# Kill monitor if still running
kill $MONITOR_PID 2>/dev/null || true

# Check final exit codes
if [[ -f "$STATUS_FILE" ]]; then
    source "$STATUS_FILE"

    if [[ "$sleep_exit_code" -ne 0 || "$top_exit_code" -ne 0 ]]; then
        echo "Error: One or both commands failed (sleep: $sleep_exit_code, top: $top_exit_code)"
        cleanup
        exit 1
    fi
fi

echo "Commands completed successfully"
cleanup
exit 0
