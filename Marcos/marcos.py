"""Bring up and shut down an existing MaRCoS installation."""

import configparser
import importlib
import ipaddress
import os
from pathlib import Path
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time

SSH_OPTIONS = [
    "-o",
    "BatchMode=yes",
    "-o",
    "ConnectTimeout=5",
    "-o",
    "LogLevel=ERROR",
    "-o",
    "ServerAliveInterval=5",
    "-o",
    "ServerAliveCountMax=1",
]
DEFAULTS = {
    "sdr_ip": "192.168.2.4",
    "sdr_device": "rp-122",
    "marcos_pack_path": "~/git/marcos_pack",
}


class Marcos:
    """Manage a MaRCoS board without starting it on construction.

    Parameters
    ----------
    sdr_ip : str, optional
        Board IP address. Overrides the current folder's active.ini.
    sdr_device : str, optional
        Bitstream device, rp-122 or rp-125.
    marcos_pack_path : str or pathlib.Path, optional
        Existing marcos_pack checkout; defaults to ~/git/marcos_pack.

    Notes
    -----
    Leaving the context closes the client socket only. Call quit explicitly
    to halt the sequencer and stop the server.
    """

    def __init__(self, sdr_ip=None, sdr_device=None, marcos_pack_path=None):
        config = configparser.ConfigParser(interpolation=None)
        config.read("active.ini")
        settings = {
            key: config.get("network_params", key, fallback=value)
            for key, value in DEFAULTS.items()
        }
        self.ip = sdr_ip or settings["sdr_ip"]
        ipaddress.IPv4Address(self.ip)
        self.device = sdr_device or settings["sdr_device"]
        if self.device not in ("rp-122", "rp-125"):
            raise ValueError("sdr_device must be rp-122 or rp-125")
        self.pack = (
            Path(marcos_pack_path or settings["marcos_pack_path"])
            .expanduser()
            .resolve()
        )
        self.sock = None
        self._comms = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

    def close(self):
        """Close the client socket, leaving the board and server running."""
        if self.sock is not None:
            self.sock.close()
            self.sock = None

    @property
    def comms(self):
        """Load the upstream protocol helpers only when needed."""
        if self._comms is None:
            client = self.pack / "marcos_client"
            if not (client / "server_comms.py").is_file():
                raise RuntimeError(f"Missing {client / 'server_comms.py'}")
            sys.path.insert(0, str(client))
            try:
                self._comms = importlib.import_module("server_comms")
            except ImportError as exc:
                raise RuntimeError(
                    "Cannot import marcos_client.server_comms; check the "
                    "checkout and install its dependencies (including msgpack)"
                ) from exc
            finally:
                sys.path.remove(str(client))
        return self._comms

    def _run(self, args, *, timeout=15, accepted=(0,), **kwargs):
        try:
            result = subprocess.run(
                args,
                timeout=timeout,
                check=False,
                capture_output=True,
                text=True,
                **kwargs,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"{args[0]} failed: {exc}") from exc
        if result.returncode not in accepted:
            detail = (result.stderr or result.stdout).strip()
            if "permission denied" in detail.lower():
                detail += f"\nSet up SSH key login: ssh-copy-id root@{self.ip}"
            raise RuntimeError(
                f"{args[0]} exited {result.returncode}: {detail}"
            )
        return result

    def _ssh(self, command, *, accepted=(0,), detached=False):
        return self._run(
            [
                "ssh",
                *SSH_OPTIONS,
                *(["-n", "-f"] if detached else []),
                f"root@{self.ip}",
                command,
            ],
            accepted=accepted,
        )

    def _check_ssh(self):
        try:
            return self._ssh("uname -n").stdout.strip()
        except RuntimeError as exc:
            raise RuntimeError(
                f"Board {self.ip} is not reachable over SSH. Check macOS "
                "Internet Sharing and cat /private/var/db/dhcpd_leases. "
                f"{exc}"
            ) from exc

    def _load_bitstream(self):
        # {{{ Wrap transport commands for the unmodified upstream loader.
        #     Preserve its scp -O probe, but remember other transfer failures
        #     even if a later successful command masks the script exit code.
        with tempfile.TemporaryDirectory(prefix="flinst-marcos-") as tmp:
            failed = Path(tmp) / "failed"
            for tool in ("ssh", "scp"):
                executable = shutil.which(tool)
                if executable is None:
                    raise RuntimeError(f"Required executable missing: {tool}")
                wrapper = Path(tmp) / tool
                preamble = ""
                if tool == "ssh":
                    preamble = (
                        f'if [ "$#" = 1 ] && [ "$1" = root@{self.ip} ]; '
                        'then set -- "$@" "sh -e"; fi\n'
                    )
                probe = (
                    'case " $* " in *" readme.org "*) exit "$rc";; esac\n'
                    if tool == "scp"
                    else ""
                )
                wrapper.write_text(
                    "#!/bin/sh\n"
                    + preamble
                    + shlex.join([executable, *SSH_OPTIONS])
                    + ' "$@"\n'
                    + "rc=$?\n"
                    + probe
                    + f'if [ "$rc" != 0 ]; then echo {tool} >> '
                    + shlex.quote(str(failed))
                    + '; fi\nexit "$rc"\n'
                )
                wrapper.chmod(0o700)
            env = dict(os.environ)
            env["PATH"] = tmp + os.pathsep + env.get("PATH", os.defpath)
            result = self._run(
                ["./copy_bitstream.sh", self.ip, self.device],
                cwd=self.pack / "marcos_extras",
                timeout=120,
                env=env,
            )
            if failed.exists():
                raise RuntimeError(
                    "Bitstream transport failed; server was not started. "
                    + result.stderr.strip()
                )
        # }}}

    def _connect(self, timeout=1):
        self.close()
        self.sock = socket.create_connection((self.ip, 11111), timeout=timeout)
        self.sock.settimeout(timeout)

    def _command(self, data):
        try:
            reply, status = self.comms.command(data, self.sock)
            if status.get("errors"):
                raise RuntimeError(f"MaRCoS server errors: {status['errors']}")
            return reply
        except (TypeError, IndexError, KeyError) as exc:
            raise RuntimeError("Malformed or empty MaRCoS reply") from exc

    def _identity(self):
        reply = self._command({"are_you_real": 0})
        try:
            identity = reply[4]["are_you_real"]
            version = reply[3]
        except (TypeError, IndexError, KeyError) as exc:
            raise RuntimeError("Missing MaRCoS identity in reply") from exc
        if identity not in ("hardware", "simulation", "software"):
            raise RuntimeError(f"Unexpected MaRCoS identity: {identity!r}")
        if isinstance(version, int):
            version = ".".join(str((version >> n) & 255) for n in (16, 8, 0))
        return identity, version

    def start(self):
        """Reload the FPGA, start the server, and verify hardware identity."""
        self._check_ssh()
        self._ssh("killall marcos_server", accepted=(0, 1))
        self._load_bitstream()
        self._ssh(
            "nohup ~/marcos_server > /tmp/marcos_server.log 2>&1 &",
            detached=True,
        )
        deadline = time.monotonic() + 5
        while True:
            try:
                self._connect(
                    timeout=min(1, max(0.01, deadline - time.monotonic()))
                )
                identity, version = self._identity()
                if identity != "hardware":
                    raise RuntimeError(f"Expected hardware, got {identity}")
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise RuntimeError(
                        "Server did not answer within 5 s; inspect the "
                        "board's /tmp/marcos_server.log"
                    ) from exc
                time.sleep(0.1)
            finally:
                self.close()
        print(
            f"MaRCoS {version} at {self.ip} is ready; "
            "FLInst marcos quit stops it."
        )

    def _wait_stopped(self):
        deadline = time.monotonic() + 3
        while True:
            result = self._ssh("pgrep marcos_server", accepted=(0, 1))
            if result.returncode == 1:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.2)

    def quit(self):
        """Halt the sequencer, close the server, and verify process exit."""
        halted = False
        problem = None
        try:
            try:
                self._connect()
            except ConnectionRefusedError:
                pass
            else:
                deadline = time.monotonic() + 3
                while True:
                    reply = self._command({"halt_and_reset": 0})
                    if reply[4].get("halt_and_reset") is True:
                        halted = True
                        break
                    if time.monotonic() >= deadline:
                        raise RuntimeError("FPGA halt was not confirmed")
                    time.sleep(0.01)
                packet = self.comms.construct_packet(
                    {}, 0, command=self.comms.close_server_pkt
                )
                reply = self.comms.send_packet(packet, self.sock)
                if reply is None or reply[5].get("errors"):
                    raise RuntimeError("Server close was not acknowledged")
        except (OSError, RuntimeError, TypeError, IndexError, KeyError) as exc:
            problem = exc
        finally:
            self.close()
        stopped = self._wait_stopped()
        if not stopped:
            self._ssh("killall marcos_server", accepted=(0, 1))
            print("A forced stop of marcos_server was needed.")
            if not self._wait_stopped():
                raise RuntimeError("marcos_server is still running")
            if not halted:
                problem = problem or RuntimeError(
                    "FPGA halt was not confirmed"
                )
        if problem is not None and not halted:
            raise RuntimeError(
                "Server is stopped, but FPGA halt could not be confirmed. "
                "The sequence may still be running. " + str(problem)
            ) from problem
        if problem is not None:
            print(
                f"Close acknowledgement failed ({problem}); "
                "process exit verified."
            )
        print(
            "Server is stopped; the board is still on. After a power cycle, "
            "run FLInst marcos again to reload the bitstream."
        )

    def status(self):
        """Report SSH and protocol availability without changing the board."""
        try:
            host = self._check_ssh()
            print(f"SSH {self.ip}: reachable ({host})")
        except RuntimeError as exc:
            print(f"SSH {self.ip}: {exc}")
        try:
            self._connect()
            identity, version = self._identity()
            print(f"Server {self.ip}:11111: {identity}, version {version}")
        except ConnectionRefusedError:
            print(f"Server {self.ip}:11111: not running (connection refused)")
        except (OSError, RuntimeError) as exc:
            print(f"Server {self.ip}:11111: unavailable ({exc})")
        finally:
            self.close()

    def poweroff(self):
        """Stop MaRCoS before requesting Linux shutdown."""
        self.quit()
        self._ssh("poweroff")
        print("Wait until the red LED stops blinking before removing power")


def main(action="start"):
    """Dispatch a MaRCoS lifecycle action.

    Parameters
    ----------
    action : str, optional
        One of start (default), quit, status, or poweroff.
    """
    if action not in ("start", "quit", "status", "poweroff"):
        raise ValueError(
            "Valid MaRCoS actions: start (default), quit, status, poweroff"
        )
    with Marcos() as board:
        getattr(board, action)()
