"""Inside the isolated network namespace, forward loopback only to the gateway socket."""
import os
import selectors
import socket
import socketserver
import sys
from threading import Thread


class Handler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as remote:
            remote.connect(os.environ["CIRCUITCITY_OLLAMA_SOCKET"])
            with selectors.DefaultSelector() as selector:
                selector.register(self.request, selectors.EVENT_READ, remote)
                selector.register(remote, selectors.EVENT_READ, self.request)
                while True:
                    for key, _ in selector.select():
                        source = key.fileobj
                        if not isinstance(source, socket.socket):
                            return
                        data = source.recv(65536)
                        if not data:
                            return
                        key.data.sendall(data)


class Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


def main() -> int:
    # Keep a relay process in the sandbox while the CLI runs; no shell invocation.
    import subprocess
    with Server(("127.0.0.1", 11434), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            return subprocess.call(sys.argv[1:])
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    raise SystemExit(main())
