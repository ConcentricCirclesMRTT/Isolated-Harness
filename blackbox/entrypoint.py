#!/usr/bin/python3
"""Bridge container loopback to the restricted gateway Unix socket."""
import os
import socket
import socketserver
import sys
from gateway import relay


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as remote:
                remote.connect('/gateway/proxy.sock')
                relay(self.request, remote)
        except OSError:
            pass


class Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


server = Server(('127.0.0.1', 18080), Handler)
# Keep the bridge alive separately when PID 1 execs Codex; Docker tears down both.
if os.fork() == 0:
    server.serve_forever()
    os._exit(0)
server.server_close()
os.execvp(sys.argv[1], sys.argv[1:])
