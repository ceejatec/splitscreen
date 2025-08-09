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
import signal
import subprocess
import io
from typing import Optional, List

try:
    import libtmux
except ImportError:
    print("Error: libtmux is required. Install with: pip install libtmux")
    sys.exit(1)


class SimpleCommandTracker:
    """Simple tracker for command state"""
    
    def __init__(self):
        self.exit_code: Optional[int] = None


class SplitRunner:
    def __init__(self, command1: str, command2: str):
        self.command1 = command1
        self.command2 = command2
        self.session_name = f"split_runner_{os.getpid()}"
        
        # Command trackers
        self.cmd1_tracker = SimpleCommandTracker()
        self.cmd2_tracker = SimpleCommandTracker()
        
        # State tracking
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
            pass
        self.cleanup()
        sys.exit(1)

    def cleanup(self):
        """Clean up tmux session"""
        if self.cleanup_done:
            return
            
        self.cleanup_done = True
        print("Cleaning up...")
        
        try:
            # Kill tmux session
            if self.session:
                try:
                    self.session.kill()
                except:
                    pass
                    
        except Exception as e:
            print(f"Warning: Error during cleanup: {e}")

    def _monitor_tmux_panes(self):
        """Monitor tmux panes for command completion and handle conditional termination"""
        pane1_finished = False
        pane2_finished = False
        pane1_exit_code = None
        pane2_exit_code = None
        
        while True:
            try:
                if not self.session:
                    break
                    
                window = self.session.windows[0]
                panes = window.panes
                
                if len(panes) < 2:
                    time.sleep(0.5)
                    continue
                
                pane1, pane2 = panes[0], panes[1]
                
                # Check pane 1 status
                if not pane1_finished:
                    # Capture pane content to check for completion
                    content = pane1.capture_pane()
                    
                    # Look for shell prompt or command completion indicators
                    if self._is_pane_idle(pane1):
                        pane1_finished = True
                        pane1_exit_code = self._get_last_exit_code(pane1)
                        
                        if not self.cmd1_notified:
                            self.cmd1_notified = True
                            if pane1_exit_code == 0:
                                print(f"Command 1 exited successfully (exit code: {pane1_exit_code})")
                                print("Waiting for command 2 to complete...")
                            else:
                                print(f"Command 1 failed (exit code: {pane1_exit_code}), terminating command 2...")
                                pane2.send_keys('C-c', enter=False)
                
                # Check pane 2 status  
                if not pane2_finished:
                    if self._is_pane_idle(pane2):
                        pane2_finished = True
                        pane2_exit_code = self._get_last_exit_code(pane2)
                        
                        if not self.cmd2_notified:
                            self.cmd2_notified = True
                            if pane2_exit_code == 0:
                                print(f"Command 2 exited successfully (exit code: {pane2_exit_code})")
                                print("Waiting for command 1 to complete...")
                            else:
                                print(f"Command 2 failed (exit code: {pane2_exit_code}), terminating command 1...")
                                pane1.send_keys('C-c', enter=False)
                
                # Store exit codes for final results
                if pane1_finished:
                    self.cmd1_tracker.exit_code = pane1_exit_code
                if pane2_finished:
                    self.cmd2_tracker.exit_code = pane2_exit_code
                
                # Exit when both panes are done
                if pane1_finished and pane2_finished:
                    break
                    
                time.sleep(1)  # Check every second
                
            except Exception as e:
                print(f"Monitor error: {e}")
                break
    
    def _is_pane_idle(self, pane) -> bool:
        """Check if a pane is idle (command finished)"""
        try:
            # Get pane information - if there's no active process, it's idle
            pane_info = pane.server.cmd('list-panes', '-t', pane.session.id, '-F', '#{pane_pid}:#{pane_current_command}')
            for line in pane_info.stdout:
                if pane.id in line and ('bash' in line or 'zsh' in line or 'sh' in line):
                    return True
            return False
        except:
            return False
    
    def _get_last_exit_code(self, pane) -> int:
        """Get the last exit code from a pane"""
        try:
            # Send command to get last exit code
            pane.send_keys('echo "LAST_EXIT_CODE:$?"', enter=True)
            time.sleep(0.5)
            
            # Capture the output
            content = pane.capture_pane()
            lines = content.split('\n')
            
            # Look for our exit code marker
            for line in reversed(lines):
                if 'LAST_EXIT_CODE:' in line:
                    exit_code_str = line.split('LAST_EXIT_CODE:')[1].strip()
                    try:
                        return int(exit_code_str)
                    except ValueError:
                        pass
            
            return 0  # Default to success if we can't determine
        except:
            return 0



    def run(self) -> int:
        """Run the split screen commands"""
        try:
            print("Starting split screen runner with commands:")
            print(f"  Top pane: {self.command1}")
            print(f"  Bottom pane: {self.command2}")
            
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
            
            # Run the actual commands in tmux panes (this is the right way)
            pane1.send_keys(self.command1, enter=True)
            
            # Split window and run second command
            pane2 = window.split()
            pane2.send_keys(self.command2, enter=True)
            
            # Start background monitoring of pane processes
            self.monitor_thread = threading.Thread(target=self._monitor_tmux_panes, daemon=True)
            self.monitor_thread.start()
            
            # Attach to session (this blocks until user exits)
            self.session.attach()
            
            # Wait for monitoring to complete
            if self.monitor_thread.is_alive():
                self.monitor_thread.join(timeout=5)
            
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
        cmd1_exit = self.cmd1_tracker.exit_code or 0
        cmd2_exit = self.cmd2_tracker.exit_code or 0
        
        if cmd1_exit != 0 or cmd2_exit != 0:
            print()
            print("=" * 42)
            print("ERROR: One or both commands failed!")
            print(f"Command 1 exit code: {cmd1_exit}")
            print(f"Command 2 exit code: {cmd2_exit}")
            print("=" * 42)
            print()
            
            # Capture pane contents for failed commands
            try:
                if self.session and len(self.session.windows[0].panes) >= 2:
                    pane1, pane2 = self.session.windows[0].panes[0], self.session.windows[0].panes[1]
                    
                    if cmd1_exit != 0:
                        print("=" * 40)
                        print(f"OUTPUT OF FAILED COMMAND 1: {self.command1}")
                        print("=" * 40)
                        try:
                            output = pane1.capture_pane()
                            if output.strip():
                                print(output)
                            else:
                                print("(No output captured)")
                        except:
                            print("(Could not capture output)")
                        print()
                    
                    if cmd2_exit != 0:
                        print("=" * 40)
                        print(f"OUTPUT OF FAILED COMMAND 2: {self.command2}")
                        print("=" * 40)
                        try:
                            output = pane2.capture_pane()
                            if output.strip():
                                print(output)
                            else:
                                print("(No output captured)")
                        except:
                            print("(Could not capture output)")
                        print()
            except Exception as e:
                print(f"Could not capture pane output: {e}")
            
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
