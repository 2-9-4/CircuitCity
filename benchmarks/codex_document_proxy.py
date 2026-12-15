"""Experimental public-document Codex lane: TLS CONNECT allowlist, no broad egress.

TLS and OAuth are handled by Pi's native provider. The proxy cannot see encrypted
request contents or enforce a monetary limit; the worker reports usage separately.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import selectors
import socket
import socketserver
import stat
from threading import Lock, Thread
import time

from circuitcity.agents.process import AgentError

HOSTS={"chatgpt.com:443","auth.openai.com:443"}
MAX_BYTES=64*1024*1024


def connect_target(line):
    try:
        method,target,version=line.decode("ascii").strip().split()
    except (UnicodeError,ValueError):
        raise AgentError("REMOTE_CONNECT_DENIED") from None
    if method!="CONNECT" or target not in HOSTS or version not in ("HTTP/1.0","HTTP/1.1"):
        raise AgentError("REMOTE_CONNECT_DENIED")
    return target.rsplit(":",1)[0]


def read_auth(path:Path):
    """Only an explicit, private Pi Codex OAuth entry, never a general auth store."""
    try:
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as f:
            mode=os.fstat(f.fileno())
            if not stat.S_ISREG(mode.st_mode) or mode.st_uid!=os.getuid() or mode.st_mode & 0o077:
                raise ValueError
            raw=f.read(1024*1024+1)
            if len(raw)>1024*1024:
                raise ValueError
        data=json.loads(raw)
        entry=data["openai-codex"]
        if not isinstance(entry,dict) or entry.get("type")!="oauth" or not isinstance(entry.get("access"),str):
            raise ValueError
        if type(entry.get("expires")) in (int,float) and entry["expires"]<=time.time()*1000+300000:
            raise AgentError("CODEX_OAUTH_EXPIRING_LOGIN_AGAIN")
        return {"openai-codex":entry}
    except (OSError,KeyError,TypeError,ValueError):
        raise AgentError("PRIVATE_PI_CODEX_OAUTH_REQUIRED") from None


@contextmanager
def codex_proxy(path,deadline,max_connections=24):
    """Forward only exact HTTPS CONNECT destinations over a private Unix socket."""
    lock=Lock()
    stats={"connections":0,"denied":0,"bytes":0}
    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            self.connection.settimeout(8)
            try:
                target=connect_target(self.rfile.readline(1025))
                total=0
                while True:
                    line=self.rfile.readline(8193)
                    total+=len(line)
                    if not line or total>16384:
                        raise AgentError("REMOTE_CONNECT_DENIED")
                    if line in (b"\r\n",b"\n"):
                        break
                with lock:
                    if stats["connections"]>=max_connections or time.time()>=deadline:
                        raise AgentError("REMOTE_CONNECTION_BUDGET")
                    stats["connections"]+=1
                with socket.create_connection((target,443),timeout=8) as upstream:
                    upstream.settimeout(8)
                    self.connection.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                    with selectors.DefaultSelector() as sel:
                        sel.register(self.connection,selectors.EVENT_READ,upstream)
                        sel.register(upstream,selectors.EVENT_READ,self.connection)
                        while time.time()<deadline:
                            for key,_ in sel.select(timeout=min(1,max(0,deadline-time.time()))):
                                chunk=key.fileobj.recv(65536)
                                if not chunk:
                                    return
                                with lock:
                                    stats["bytes"]+=len(chunk)
                                    if stats["bytes"]>MAX_BYTES:
                                        return
                                key.data.sendall(chunk)
            except AgentError:
                with lock:
                    stats["denied"]+=1
                try:
                    self.connection.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                except OSError:
                    pass
            except OSError:
                return
    class Server(socketserver.ThreadingUnixStreamServer):
        daemon_threads=True
        def handle_error(self,request,client_address):
            return
    with Server(str(path),Handler) as server:
        path.chmod(0o600)
        thread=Thread(target=server.serve_forever,kwargs={"poll_interval":0.05},daemon=True)
        thread.start()
        try:
            yield stats
        finally:
            server.shutdown()
            thread.join()
