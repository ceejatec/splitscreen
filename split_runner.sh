#!/bin/bash

# Script to run two commands simultaneously in tmux split screen
# Takes two commands as arguments and runs them in top/bottom split panes
# Requirements:
# - Both commands display in split screen
# - Ctrl-C interrupts both commands
# - If one command exits, interrupt the other
# - Exit with error code if either command fails

set -euo pipefail

# Check arguments
if [[ $# -ne 2 ]]; then
    echo "Usage: $0 \"<command1>\" \"<command2>\""
    echo "Example: $0 \"sleep 10\" \"top\""
    echo "Example: $0 \"ping google.com\" \"htop\""
    echo ""
    echo "Runs two commands simultaneously in tmux split screen (top/bottom layout)."
    echo "Both commands are interrupted if Ctrl-C is pressed."
    echo "If one command fails (non-zero exit), the other command is terminated."
    echo "If one command succeeds, it waits for the other command to complete."
    echo "Script exits with error code if either command fails."
    exit 1
fi

# Store the commands
COMMAND1="$1"
COMMAND2="$2"

# Session name
SESSION_NAME="split_runner_$$"

# PID files for tracking command processes
CMD1_PID_FILE="/tmp/cmd1_pid_$$"
CMD2_PID_FILE="/tmp/cmd2_pid_$$"
STATUS_FILE="/tmp/status_$$"
CMD1_OUTPUT_FILE="/tmp/cmd1_output_$$"
CMD2_OUTPUT_FILE="/tmp/cmd2_output_$$"

# Function to cleanup tmux session and temp files
cleanup() {
    echo "Cleaning up..."

    # Kill any remaining processes
    if [[ -f "$CMD1_PID_FILE" ]]; then
        local cmd1_pid=$(cat "$CMD1_PID_FILE" 2>/dev/null || echo "")
        if [[ -n "$cmd1_pid" ]] && kill -0 "$cmd1_pid" 2>/dev/null; then
            kill "$cmd1_pid" 2>/dev/null || true
        fi
    fi

    if [[ -f "$CMD2_PID_FILE" ]]; then
        local cmd2_pid=$(cat "$CMD2_PID_FILE" 2>/dev/null || echo "")
        if [[ -n "$cmd2_pid" ]] && kill -0 "$cmd2_pid" 2>/dev/null; then
            kill "$cmd2_pid" 2>/dev/null || true
        fi
    fi

    # Kill tmux session
    if tmux has-session -t "$SESSION_NAME" 2>/dev/null; then
        tmux kill-session -t "$SESSION_NAME" 2>/dev/null || true
    fi

    # Clean up temp files
    rm -f "$CMD1_PID_FILE" "$CMD2_PID_FILE" "$STATUS_FILE" "$CMD1_OUTPUT_FILE" "$CMD2_OUTPUT_FILE"
}

# Set up signal handlers
trap cleanup EXIT
trap cleanup INT
trap cleanup TERM

# Initialize status file
echo "cmd1_running=true" > "$STATUS_FILE"
echo "cmd2_running=true" >> "$STATUS_FILE"
echo "cmd1_exit_code=0" >> "$STATUS_FILE"
echo "cmd2_exit_code=0" >> "$STATUS_FILE"

echo "Starting split screen runner with commands:"
echo "  Top pane: $COMMAND1"
echo "  Bottom pane: $COMMAND2"

# Create tmux session with first command
tmux new-session -d -s "$SESSION_NAME" bash -c "
    echo \$\$ > '$CMD1_PID_FILE'
    echo 'Starting command 1: $COMMAND1'
    # Run command and capture output
    ($COMMAND1) 2>&1 | tee '$CMD1_OUTPUT_FILE'
    EXIT_CODE=\${PIPESTATUS[0]}
    echo 'Command 1 finished with exit code:' \$EXIT_CODE
    sed -i 's/cmd1_running=true/cmd1_running=false/' '$STATUS_FILE'
    sed -i \"s/cmd1_exit_code=0/cmd1_exit_code=\$EXIT_CODE/\" '$STATUS_FILE'
    echo 'Press any key to exit...'
    read -n 1
"

# Split window vertically (top/bottom) and run second command
tmux split-window -v -t "$SESSION_NAME" bash -c "
    echo \$\$ > '$CMD2_PID_FILE'
    echo 'Starting command 2: $COMMAND2'
    # Run command and capture output
    ($COMMAND2) 2>&1 | tee '$CMD2_OUTPUT_FILE'
    EXIT_CODE=\${PIPESTATUS[0]}
    echo 'Command 2 finished with exit code:' \$EXIT_CODE
    sed -i 's/cmd2_running=true/cmd2_running=false/' '$STATUS_FILE'
    sed -i \"s/cmd2_exit_code=0/cmd2_exit_code=\$EXIT_CODE/\" '$STATUS_FILE'
    echo 'Press any key to exit...'
    read -n 1
"

# Monitor script running in background
{
    cmd1_notified=false
    cmd2_notified=false

    while true; do
        if [[ ! -f "$STATUS_FILE" ]]; then
            break
        fi

        source "$STATUS_FILE"

        # Check if command 1 finished
        if [[ "$cmd1_running" == "false" && "$cmd1_notified" == "false" ]]; then
            cmd1_notified=true
            if [[ "$cmd1_exit_code" -eq 0 ]]; then
                echo "Command 1 exited successfully (exit code: $cmd1_exit_code)"
                echo "Waiting for command 2 to complete..."
            else
                echo "Command 1 failed (exit code: $cmd1_exit_code), terminating command 2..."
                if [[ -f "$CMD2_PID_FILE" ]]; then
                    cmd2_pid=$(cat "$CMD2_PID_FILE" 2>/dev/null || echo "")
                    if [[ -n "$cmd2_pid" ]]; then
                        kill -INT "$cmd2_pid" 2>/dev/null || true
                    fi
                fi
                tmux send-keys -t "$SESSION_NAME:0.1" C-c 2>/dev/null || true
                sed -i 's/cmd2_running=true/cmd2_running=false/' "$STATUS_FILE"
            fi
        fi

        # Check if command 2 finished
        if [[ "$cmd2_running" == "false" && "$cmd2_notified" == "false" ]]; then
            cmd2_notified=true
            if [[ "$cmd2_exit_code" -eq 0 ]]; then
                echo "Command 2 exited successfully (exit code: $cmd2_exit_code)"
                echo "Waiting for command 1 to complete..."
            else
                echo "Command 2 failed (exit code: $cmd2_exit_code), terminating command 1..."
                if [[ -f "$CMD1_PID_FILE" ]]; then
                    cmd1_pid=$(cat "$CMD1_PID_FILE" 2>/dev/null || echo "")
                    if [[ -n "$cmd1_pid" ]]; then
                        kill -INT "$cmd1_pid" 2>/dev/null || true
                    fi
                fi
                tmux send-keys -t "$SESSION_NAME:0.0" C-c 2>/dev/null || true
                sed -i 's/cmd1_running=true/cmd1_running=false/' "$STATUS_FILE"
            fi
        fi

        # Exit when both commands are done
        if [[ "$cmd1_running" == "false" && "$cmd2_running" == "false" ]]; then
            break
        fi

        sleep 1
    done
} &

MONITOR_PID=$!

# Attach to tmux session (this blocks until user exits or session ends)
tmux attach-session -t "$SESSION_NAME"

# Wait a moment for status to update and output files to be written
sleep 3

# Kill monitor if still running
kill $MONITOR_PID 2>/dev/null || true

# Check final exit codes
if [[ -f "$STATUS_FILE" ]]; then
    source "$STATUS_FILE"

    if [[ "$cmd1_exit_code" -ne 0 || "$cmd2_exit_code" -ne 0 ]]; then
        echo ""
        echo "=========================================="
        echo "ERROR: One or both commands failed!"
        echo "Command 1 exit code: $cmd1_exit_code"
        echo "Command 2 exit code: $cmd2_exit_code"
        echo "=========================================="
        echo ""

        # Display output of failed command(s)
        if [[ "$cmd1_exit_code" -ne 0 ]]; then
            echo "========================================"
            echo "OUTPUT OF FAILED COMMAND 1: $COMMAND1"
            echo "========================================"
            if [[ -f "$CMD1_OUTPUT_FILE" && -s "$CMD1_OUTPUT_FILE" ]]; then
                cat "$CMD1_OUTPUT_FILE"
            else
                echo "(No output captured or file empty)"
            fi
            echo ""
        fi

        if [[ "$cmd2_exit_code" -ne 0 ]]; then
            echo "========================================"
            echo "OUTPUT OF FAILED COMMAND 2: $COMMAND2"
            echo "========================================"
            if [[ -f "$CMD2_OUTPUT_FILE" && -s "$CMD2_OUTPUT_FILE" ]]; then
                cat "$CMD2_OUTPUT_FILE"
            else
                echo "(No output captured or file empty)"
            fi
            echo ""
        fi

        cleanup
        exit 1
    fi
fi

echo ""
echo "Both commands have completed."
cleanup
exit 0
