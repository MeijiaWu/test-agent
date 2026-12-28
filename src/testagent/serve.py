"""Start a local llama-server for one run and stop it afterwards.

A run should say which model answered it. A profile in ``configs/models.yaml``
names a model file and the server flags. ``serving`` starts llama-server for
that profile on a port of its own, waits until it is ready, and returns what
it started (command, model file, size, fingerprint, server version) so the run
can record it. ``LLAMA_ARG_*`` and ``LLAMA_API_KEY`` are not passed on: llama-server
reads its flags and its API key from them, and the recorded command should be the
whole configuration.

Only the process started here is ever stopped. To free the GPU from a server
that is already running, name the commands yourself in ``before`` and ``after``.

    server: /home/you/llama.cpp/llama-server
    port: 8090
    default: qwen-q8                          # the profile used when none is named
    args: [-c, "65536", -np, "2"]             # args, before and after here apply to every profile
    before: systemctl --user stop llama       # optional
    after: systemctl --user start llama       # optional, runs even after a failure
    profiles:
      qwen-q8:
        model: /models/Qwen-Q8_0.gguf        # or  hf: owner/repo:QUANT
        alias: qwen                           # model name sent with requests (default: the profile name)
"""

from __future__ import annotations

import atexit
import contextlib
import hashlib
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import yaml

_CHUNK = 8 * 1024 * 1024


def _argv(value) -> list[str]:
    return [str(v) for v in value] if isinstance(value, (list, tuple)) else [str(value)]


def _fingerprint(path: Path) -> str:
    """SHA-256 of the size, the first and the last 8 MiB: enough to tell model files apart
    without reading tens of gigabytes."""
    size = path.stat().st_size
    digest = hashlib.sha256(str(size).encode())
    with path.open("rb") as stream:
        digest.update(stream.read(_CHUNK))
        if size > 2 * _CHUNK:
            stream.seek(size - _CHUNK)
            digest.update(stream.read(_CHUNK))
    return digest.hexdigest()[:16]


def describe(name: str | None, config: dict) -> dict:
    """The command and the identity of one profile (the default one if ``name`` is empty).
    Nothing is started."""
    profiles = config.get("profiles") or {}
    name = name or config.get("default")
    if not name:
        raise ValueError("no model profile named and no 'default:' in the profile file")
    if name not in profiles:
        raise ValueError(f"unknown model profile {name!r}; defined: {sorted(profiles) or 'none'}")
    spec = profiles[name] or {}
    if bool(spec.get("model")) == bool(spec.get("hf")):
        raise ValueError(f"profile {name!r} needs exactly one of 'model' (a .gguf path) and 'hf' (repo:quant)")
    port = int(spec.get("port", config.get("port", 8090)))
    alias = str(spec.get("alias", name))
    if spec.get("model"):
        path = Path(str(spec["model"])).expanduser().resolve()
        if not path.is_file():
            raise ValueError(f"profile {name!r}: model file not found: {path}")
        model = {"path": str(path), "bytes": path.stat().st_size, "fingerprint": _fingerprint(path)}
        source = ["-m", str(path)]
    else:
        model = {"hf": str(spec["hf"])}
        source = ["-hf", str(spec["hf"])]
    server = _argv(spec.get("server", config.get("server", "llama-server")))
    command = [*server, *source, "--alias", alias, "--host", "127.0.0.1", "--port", str(port),
               *_argv(spec.get("args", config.get("args", [])))]
    return {"profile": name, "alias": alias, "port": port, "base_url": f"http://127.0.0.1:{port}/v1",
            "command": command, "model": model, "server": server,
            "timeout": int(spec.get("timeout", config.get("timeout", 900))),
            "before": spec.get("before", config.get("before")),
            "after": spec.get("after", config.get("after"))}


def _status(url: str) -> int:
    try:
        with urllib.request.urlopen(url, timeout=5) as reply:
            return reply.status
    except urllib.error.HTTPError as error:
        return error.code
    except Exception:                                   # noqa: BLE001 -- not listening yet
        return 0


def _listening(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def _version(server: list[str]) -> str:
    try:
        done = subprocess.run([*server, "--version"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return ""
    return " | ".join(line.strip() for line in (done.stderr + done.stdout).splitlines() if line.strip())[:300]


def run_hook(command, label: str):
    if command:
        print(f"[serve] {label}: {command}", file=sys.stderr, flush=True)
        subprocess.run(str(command), shell=True, check=False)


def read(config_path: str | Path = "configs/models.yaml") -> dict:
    """The content of the profile file."""
    config_path = Path(config_path)
    if not config_path.is_file():
        raise ValueError(f"{config_path} not found: copy configs/models.example.yaml and set your paths")
    return yaml.safe_load(config_path.read_text()) or {}


@contextlib.contextmanager
def serving(name: str | None, config: str | Path | dict = "configs/models.yaml",
            log: str | Path | None = None):
    """Run llama-server for one profile while the block runs. Yields what was started.
    ``config`` is the profile file or its loaded content."""
    info = describe(name, config if isinstance(config, dict) else read(config))
    name = info["profile"]
    before, after, timeout = info.pop("before"), info.pop("after"), info.pop("timeout")
    info["server_version"] = _version(info.pop("server"))
    # A SIGTERM would skip the cleanup below and leave the server holding the GPU.
    restore = None
    if threading.current_thread() is threading.main_thread():
        restore = signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    process = stream = None
    try:
        run_hook(before, "before")
        if _listening(info["port"]):
            raise RuntimeError(f"port {info['port']} is already in use: stop that server in 'before', "
                               "or give the profile another 'port'")
        log = Path(log) if log else Path(os.devnull)
        log.parent.mkdir(parents=True, exist_ok=True)
        stream = log.open("w")
        environment = {k: v for k, v in os.environ.items()
                       if not k.startswith("LLAMA_ARG_") and k != "LLAMA_API_KEY"}
        print(f"[serve] starting {name}: {' '.join(info['command'])}", file=sys.stderr, flush=True)
        process = subprocess.Popen(info["command"], stdout=stream, stderr=subprocess.STDOUT, env=environment)
        deadline = time.time() + timeout
        while _status(f"http://127.0.0.1:{info['port']}/health") != 200:
            if process.poll() is not None or time.time() > deadline:
                tail = log.read_text(errors="replace")[-1500:] if log.is_file() else ""
                why = f"exited with code {process.returncode}" if process.poll() is not None else \
                    f"was not ready after {timeout}s"
                raise RuntimeError(f"llama-server for {name!r} {why}\n{tail}".rstrip())
            time.sleep(1)
        print(f"[serve] ready on {info['base_url']} (model name: {info['alias']})", file=sys.stderr, flush=True)
        yield info
    finally:
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        if stream is not None:
            stream.close()
        run_hook(after, "after")
        if restore is not None:
            signal.signal(signal.SIGTERM, restore)


def attach(llm_config, name: str | None, config: str | Path | dict = "configs/models.yaml",
           log: str | Path | None = None) -> dict:
    """Serve ``name`` (or the default profile) until the interpreter exits and point
    ``llm_config`` at it. Returns what was started, to be saved with the run."""
    stack = contextlib.ExitStack()
    atexit.register(stack.close)
    info = stack.enter_context(serving(name, config, log))
    llm_config.base_url, llm_config.model = info["base_url"], info["alias"]
    return info
