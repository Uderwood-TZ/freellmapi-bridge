"""Opt-in Windows launcher for a dedicated local FreeLLMAPI server."""
import ctypes as ct
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import struct
import subprocess
import threading
import time
from contextlib import contextmanager

from transport import ApiError, Client, DEFAULT_URL

LOCK = threading.Lock()
PORT = 3001
LOGIN = "bridge@localhost.invalid"


def profile():
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "FreeLLMAPI-Bridge" / "gateway.json"


class Blob(ct.Structure):
    _fields_ = [("size", ct.c_uint32), ("data", ct.c_void_p)]


def protect(raw, decrypt=False):
    data = ct.create_string_buffer(raw)
    inp = Blob(len(raw), ct.addressof(data))
    out = Blob()
    api = ct.windll.crypt32
    op = api.CryptUnprotectData if decrypt else api.CryptProtectData
    if not op(ct.byref(inp), None, None, None, None, 1, ct.byref(out)):
        raise ApiError("VAULT_ERROR", "Cannot access this Windows user's gateway credentials.")
    try:
        return ct.string_at(out.data, out.size)
    finally:
        ct.windll.kernel32.LocalFree(ct.c_void_p(out.data))


def listener():
    # MIB_TCPTABLE_OWNER_PID, listeners on IPv4 only. Do not send credentials
    # to a different application that happens to claim the configured port.
    size = ct.c_uint32()
    table = ct.windll.iphlpapi.GetExtendedTcpTable
    for _ in range(4):
        buf = ct.create_string_buffer(max(4, size.value))
        rc = table(buf, ct.byref(size), 0, socket.AF_INET, 3, 0)
        if rc == 122:
            continue
        if rc:
            break
        for i in range(struct.unpack_from("<I", buf)[0]):
            _, addr, port, _, _, pid = struct.unpack_from("<6I", buf, 4 + 24 * i)
            if socket.ntohs(port & 65535) == PORT:
                if addr == 0:
                    return -1
                if addr == 0x0100007F:
                    return pid
        return 0
    raise ApiError("PORT_CHECK", "Cannot verify the local gateway process.")


def identity(pid):
    """Tie the listener to a specific Windows process lifetime, not just its PID."""
    if pid <= 0:
        return None
    kernel = ct.windll.kernel32
    kernel.OpenProcess.restype = ct.c_void_p
    handle = ct.c_void_p(kernel.OpenProcess(0x1000, 0, pid))
    if not handle.value:
        return None
    try:
        size = ct.c_uint32(32768)
        path = ct.create_unicode_buffer(size.value)
        times = [ct.c_uint64() for _ in range(4)]
        if (kernel.QueryFullProcessImageNameW(handle, 0, path, ct.byref(size))
                and kernel.GetProcessTimes(handle, *(ct.byref(v) for v in times))):
            return [pid, times[0].value, os.path.normcase(path.value)]
    finally:
        kernel.CloseHandle(handle)
    return None


@contextmanager
def startup_lock(home):
    import msvcrt
    with LOCK, (home / "launch.lock").open("a+b") as lock:
        for _ in range(300):
            try:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                time.sleep(.1)
        else:
            raise ApiError("BUSY", "Another window is still starting the gateway. Try again.")
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def save(path, state):
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(protect(json.dumps(state).encode()))
    tmp.replace(path)


def install(folder):
    home = Path(folder).resolve(strict=True)
    node = shutil.which("node.exe")
    cfg = profile()
    if not cfg or not node or not (home / "gateway/server/dist/index.js").is_file():
        raise SystemExit("Requires Windows, Node.js and a built gateway under <folder>/gateway.")
    cfg.parent.mkdir(parents=True, exist_ok=True)
    if cfg.exists() or (home / "data").exists() or listener():
        raise SystemExit("Existing profile, data or port in use. No settings changed.")
    data = home / "data"
    data.mkdir()
    save(data / "vault.dat", {"encryption": secrets.token_hex(32), "password": secrets.token_hex(32)})
    with cfg.open("x", encoding="utf8") as f:
        json.dump({"home": str(home), "node": node}, f)


def launch(config, data, state):
    keep = {"SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP", "USERPROFILE", "APPDATA",
            "LOCALAPPDATA", "COMSPEC", "PATHEXT", "PROGRAMFILES"}
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    env.update(HOST="127.0.0.1", PORT=str(PORT), ENCRYPTION_KEY=state["encryption"],
               NODE_USE_SYSTEM_CA="1", FREEAPI_DB_PATH=str(data / "gateway.sqlite"),
               FREEAPI_ENV_PATH=str(data / "empty.env"), MODEL_PROBE_ENABLED="false",
               FREELLMAPI_UPDATE_CHECK="0", RESPONSE_CACHE="false")
    proc = subprocess.Popen([config["node"], "server/dist/index.js"],
                            cwd=data.parent / "gateway", env=env,
                            creationflags=subprocess.CREATE_NO_WINDOW,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    for _ in range(200):
        if proc.poll() is not None:
            break
        if listener() == proc.pid:
            return proc.pid
        time.sleep(.1)
    if proc.poll() is None:
        proc.terminate()
    raise ApiError("START_FAILED", "The dedicated gateway could not start. Check Node and port 3001.")


def connect(cfg):
    config = json.loads(cfg.read_text("utf8"))
    data = Path(config["home"]) / "data"
    vault = data / "vault.dat"
    with startup_lock(data):
        state = json.loads(protect(vault.read_bytes(), decrypt=True))
        pid = listener()
        if pid and (not state.get("owner") or identity(pid) != state["owner"]):
            raise ApiError("PORT_IN_USE", "Another program owns port 3001. No credentials sent.")
        if not pid:
            state["pid"] = launch(config, data, state)
            state["owner"] = identity(state["pid"])
            if not state["owner"] or state["owner"][2] != os.path.normcase(config["node"]):
                raise ApiError("PROCESS_CHECK", "Could not verify the new gateway process.")
            save(vault, state)

        def owner():
            return state["pid"] if identity(listener()) == state["owner"] else -1

        c = Client(DEFAULT_URL, state.get("key"), state.get("session"), state["pid"], owner)
        c.database = data / "gateway.sqlite"
        if c.session and c.key:
            try:
                current = c.call("/api/settings/api-key", c.session)[0]["apiKey"]
                if current != c.key:
                    state["key"] = c.key = current
                    save(vault, state)
                return c
            except ApiError as e:
                if e.code != "AUTH_REQUIRED":
                    raise
        body = {"email": LOGIN, "password": state["password"]}
        if not state.get("session"):
            try:
                c.session = c.call("/api/auth/setup", data=body)[0]["token"]
            except ApiError as e:
                if e.code != "HTTP_409":
                    raise
        if not c.session or c.session == state.get("session"):
            c.session = c.call("/api/auth/login", data=body)[0]["token"]
        c.key = c.call("/api/settings/api-key", c.session)[0]["apiKey"]
        state.update(session=c.session, key=c.key)
        save(vault, state)
        return c


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Register a new, dedicated loopback gateway.")
    parser.add_argument("folder", help="Private folder containing gateway/server/dist/index.js")
    install(parser.parse_args().folder)
    print("Registered. The gateway starts on first use.")
