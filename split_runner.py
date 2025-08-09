#!/usr/bin/env python3
"""
Split Runner - Run two commands simultaneously in tmux split screen

Takes two commands as arguments and runs them in top/bottom split panes.
Features:
- Both commands display in split screen
- Ctrl-C interrupts both commands
- If one command fails (non-zero exit), the other command is terminated
- If one command succeeds, it waits for the other command to complete
- Script exits with error code if either command fails
- Shows full output of failed commands after tmux session ends
"""

import argparse
import os
import sys
import time
import threading
import tempfile
import signal
import subprocess
from pathlib import Path
from typing import Optional, Tuple

try:
    import libtmux
except ImportError:
    print("Error: libtmux is required. Install with: pip install libtmux")
    sys.exit(1)


class SplitRunner:
    def __init__(self, command1: str, command2: str):
        self.command1 = command1
        self.command2 = command2
        self.session_name = f"split_runner_{os.getpid()}"

        # Create temporary files for tracking
        self.temp_dir = Path(tempfile.gettempdir())
        self.pid_suffix = str(os.getpid())

        self.cmd1_pid_file = self.temp_dir / f"cmd1_pid_{self.pid_suffix}"
        self.cmd2_pid_file = self.temp_dir / f"cmd2_pid_{self.pid_suffix}"
        self.status_file = self.temp_dir / f"status_{self.pid_suffix}"
        self.cmd1_output_file = self.temp_dir / f"cmd1_output_{self.pid_suffix}"
        self.cmd2_output_file = self.temp_dir / f"cmd2_output_{self.pid_suffix}"

        # Initialize status
        self.cmd1_running = True
        self.cmd2_running = True
        self.cmd1_exit_code = 0
        self.cmd2_exit_code = 0
        self.cmd1_notified = False
        self.cmd2_notified = False

        self.server = None
        self.session = None
        self.monitor_thread = None
        self.cleanup_done = False

        # Set up signal handlers
        signal.signal(signal.SIGINT, self._signal_handler)
        signal.signal(signal.SIGTERM, self._signal_handler)

    def _signal_handler(self, signum, frame):
        """Handle interrupt signals"""
        try:
            print("\nReceived interrupt signal, cleaning up...")
        except RuntimeError:
            # Handle reentrant call issues during cleanup
            pass
        self.cleanup()
        sys.exit(1)

    def cleanup(self):
        """Clean up tmux session and temporary files"""
        if self.cleanup_done:
            return

        self.cleanup_done = True
        print("Cleaning up...")

        try:
            # Kill any remaining processes
            self._kill_process_from_file(self.cmd1_pid_file)
            self._kill_process_from_file(self.cmd2_pid_file)

            # Kill tmux session
            if self.session:
                try:
                    self.session.kill()
                except:
                    pass

            # Clean up temp files
            for temp_file in [self.cmd1_pid_file, self.cmd2_pid_file, self.status_file,
                            self.cmd1_output_file, self.cmd2_output_file]:
                try:
                    temp_file.unlink(missing_ok=True)
                except:
                    pass

        except Exception as e:
            print(f"Warning: Error during cleanup: {e}")

    def _kill_process_from_file(self, pid_file: Path):
        """Kill process whose PID is stored in file"""
        try:
            if pid_file.exists():
                pid = int(pid_file.read_text().strip())
                os.kill(pid, signal.SIGINT)
        except (ValueError, ProcessLookupError, OSError):
            pass

    def _write_status_file(self):
        """Write current status to file"""
        try:
            status_content = f"""cmd1_running={str(self.cmd1_running).lower()}
cmd2_running={str(self.cmd2_running).lower()}
cmd1_exit_code={self.cmd1_exit_code}
cmd2_exit_code={self.cmd2_exit_code}
"""
            self.status_file.write_text(status_content)
        except Exception:
            pass

    def _create_command_script(self, command: str, cmd_num: int) -> str:
        """Create a bash script that runs the command with output capture"""
        pid_file = self.cmd1_pid_file if cmd_num == 1 else self.cmd2_pid_file
        output_file = self.cmd1_output_file if cmd_num == 1 else self.cmd2_output_file

        script = f'''#!/bin/bash
echo $$ > '{pid_file}'
echo 'Starting command {cmd_num}: {command}'
# Run command and capture output
({command}) 2>&1 | tee '{output_file}'
EXIT_CODE=${{PIPESTATUS[0]}}
echo "Command {cmd_num} finished with exit code: $EXIT_CODE"
# Update status file
sed -i 's/cmd{cmd_num}_running=true/cmd{cmd_num}_running=false/' '{self.status_file}'
sed -i "s/cmd{cmd_num}_exit_code=0/cmd{cmd_num}_exit_code=$EXIT_CODE/" '{self.status_file}'
echo 'Press any key to exit...'
read -n 1
'''
        return script

    def _monitor_commands(self):
        """Monitor command completion and handle conditional termination"""
        while self.cmd1_running or self.cmd2_running:
            try:
                if self.status_file.exists():
                    # Read status from file
                    status_content = self.status_file.read_text()
                    for line in status_content.strip().split('\n'):
                        if '=' in line:
                            key, value = line.split('=', 1)
                            if key == 'cmd1_running':
                                self.cmd1_running = value == 'true'
                            elif key == 'cmd2_running':
                                self.cmd2_running = value == 'true'
                            elif key == 'cmd1_exit_code':
                                try:
                                    self.cmd1_exit_code = int(value) if value else 0
                                except ValueError:
                                    self.cmd1_exit_code = 0
                            elif key == 'cmd2_exit_code':
                                try:
                                    self.cmd2_exit_code = int(value) if value else 0
                                except ValueError:
                                    self.cmd2_exit_code = 0

                # Check if command 1 finished
                if not self.cmd1_running and not self.cmd1_notified:
                    self.cmd1_notified = True
                    if self.cmd1_exit_code == 0:
                        print(f"Command 1 exited successfully (exit code: {self.cmd1_exit_code})")
                        print("Waiting for command 2 to complete...")
                    else:
                        print(f"Command 1 failed (exit code: {self.cmd1_exit_code}), terminating command 2...")
                        self._terminate_command(2)
                        self.cmd2_running = False

                # Check if command 2 finished
                if not self.cmd2_running and not self.cmd2_notified:
                    self.cmd2_notified = True
                    if self.cmd2_exit_code == 0:
                        print(f"Command 2 exited successfully (exit code: {self.cmd2_exit_code})")
                        print("Waiting for command 1 to complete...")
                    else:
                        print(f"Command 2 failed (exit code: {self.cmd2_exit_code}), terminating command 1...")
                        self._terminate_command(1)
                        self.cmd1_running = False

                # Exit when both commands are done
                if not self.cmd1_running and not self.cmd2_running:
                    break

                time.sleep(1)

            except Exception as e:
                print(f"Monitor error: {e}")
                break

    def _terminate_command(self, cmd_num: int):
        """Terminate a specific command"""
        try:
            if cmd_num == 1:
                self._kill_process_from_file(self.cmd1_pid_file)
                pane_id = f"{self.session_name}:0.0"
            else:
                self._kill_process_from_file(self.cmd2_pid_file)
                pane_id = f"{self.session_name}:0.1"

            # Send Ctrl-C to the pane
            if self.session:
                try:
                    window = self.session.windows[0]
                    pane = window.panes[cmd_num - 1]
                    pane.send_keys('C-c', enter=False)
                except:
                    pass

        except Exception as e:
            print(f"Error terminating command {cmd_num}: {e}")

    def run(self) -> int:
        """Run the split screen commands"""
        try:
            print("Starting split screen runner with commands:")
            print(f"  Top pane: {self.command1}")
            print(f"  Bottom pane: {self.command2}")

            # Initialize status file
            self._write_status_file()

            # Create tmux server and session
            self.server = libtmux.Server()
            self.session = self.server.new_session(
                session_name=self.session_name,
                kill_session=True,
                attach=False
            )

            # Get the default window and pane
            window = self.session.windows[0]
            pane1 = window.panes[0]

            # Create command scripts
            cmd1_script = self._create_command_script(self.command1, 1)
            cmd2_script = self._create_command_script(self.command2, 2)

            # Run first command in top pane
            pane1.send_keys(cmd1_script, enter=True)

            # Split window vertically (top/bottom) and run second command
            pane2 = window.split()
            pane2.send_keys(cmd2_script, enter=True)

            # Start monitoring thread
            self.monitor_thread = threading.Thread(target=self._monitor_commands, daemon=True)
            self.monitor_thread.start()

            # Attach to session (this blocks until user exits)
            self.session.attach()

            # Wait for monitoring to complete
            time.sleep(3)

            # Check final results
            return self._handle_final_results()

        except KeyboardInterrupt:
            print("\nInterrupted by user")
            return 1
        except Exception as e:
            print(f"Error: {e}")
            return 1
        finally:
            self.cleanup()

    def _handle_final_results(self) -> int:
        """Handle final exit codes and display error output if needed"""
        if self.cmd1_exit_code != 0 or self.cmd2_exit_code != 0:
            print()
            print("=" * 42)
            print("ERROR: One or both commands failed!")
            print(f"Command 1 exit code: {self.cmd1_exit_code}")
            print(f"Command 2 exit code: {self.cmd2_exit_code}")
            print("=" * 42)
            print()

            # Display output of failed command(s)
            if self.cmd1_exit_code != 0:
                print("=" * 40)
                print(f"OUTPUT OF FAILED COMMAND 1: {self.command1}")
                print("=" * 40)
                if self.cmd1_output_file.exists() and self.cmd1_output_file.stat().st_size > 0:
                    print(self.cmd1_output_file.read_text())
                else:
                    print("(No output captured or file empty)")
                print()

            if self.cmd2_exit_code != 0:
                print("=" * 40)
                print(f"OUTPUT OF FAILED COMMAND 2: {self.command2}")
                print("=" * 40)
                if self.cmd2_output_file.exists() and self.cmd2_output_file.stat().st_size > 0:
                    print(self.cmd2_output_file.read_text())
                else:
                    print("(No output captured or file empty)")
                print()

            return 1

        print()
        print("Both commands have completed.")
        return 0


def create_parser() -> argparse.ArgumentParser:
    """Create command line argument parser"""
    parser = argparse.ArgumentParser(
        description="Run two commands simultaneously in tmux split screen (top/bottom layout).",
        epilog="""
Examples:
  %(prog)s "sleep 10" "top"
  %(prog)s "ping google.com" "htop"
  %(prog)s "watch date" "tail -f /var/log/messages"

Behavior:
- Both commands are interrupted if Ctrl-C is pressed
- If one command fails (non-zero exit), the other command is terminated
- If one command succeeds, it waits for the other command to complete
- Script exits with error code if either command fails
- Shows full output of failed commands after tmux session ends
        """,
        formatter_class=argparse.RawDescriptionHelpFormatter
    )

    parser.add_argument(
        "command1",
        help="First command to run (top pane)"
    )

    parser.add_argument(
        "command2",
        help="Second command to run (bottom pane)"
    )

    return parser


def main():
    """Main entry point"""
    parser = create_parser()
    args = parser.parse_args()

    runner = SplitRunner(args.command1, args.command2)
    return runner.run()


if __name__ == "__main__":
    sys.exit(main())
