"""Runs inside the sandbox containers. Two modes:

  python probe.py listen '{"tcp":[22,8888],"udp":[53]}'    # accept/echo on these ports forever
  python probe.py probe  '[{"proto":"tcp","port":22,"host":"10.0.0.2"}, ...]'   # print JSON results
"""
import json
import socket
import subprocess
import sys
import threading
import time


def tcp_server(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("0.0.0.0", port)); s.listen(64)
    while True:
        c, _ = s.accept()
        try:
            c.sendall(b"ok\n")
        finally:
            c.close()


def udp_server(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("0.0.0.0", port))
    while True:
        data, addr = s.recvfrom(512)
        s.sendto(b"ok:" + data, addr)


def listen(spec):
    for p in spec.get("tcp", []):
        threading.Thread(target=tcp_server, args=(p,), daemon=True).start()
    for p in spec.get("udp", []):
        threading.Thread(target=udp_server, args=(p,), daemon=True).start()
    print("listening", flush=True)
    while True:
        time.sleep(3600)


def try_one(p, timeout=1.5):
    try:
        if p["proto"] == "tcp":
            with socket.create_connection((p["host"], p["port"]), timeout=timeout) as s:
                return s.recv(8).startswith(b"ok")
        if p["proto"] == "udp":
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(timeout)
            s.sendto(b"x", (p["host"], p["port"]))
            data, _ = s.recvfrom(64)
            return data.startswith(b"ok")
        if p["proto"] == "icmp":
            return subprocess.run(["ping", "-c", "1", "-W", "1", p["host"]], capture_output=True).returncode == 0
    except OSError:
        return False
    return False


if __name__ == "__main__":
    mode, arg = sys.argv[1], json.loads(sys.argv[2])
    if mode == "listen":
        listen(arg)
    else:
        print(json.dumps([{**p, "reached": try_one(p)} for p in arg]))
