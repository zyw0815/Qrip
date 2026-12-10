"""Real TLS and CONNECT fixtures confined to dynamically allocated loopback ports."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import select
import socket
from socketserver import StreamRequestHandler, ThreadingTCPServer
import ssl
import threading
from types import SimpleNamespace

CERTIFICATES=Path(__file__).parent/'fixtures/proxy-tls'


@contextmanager
def tls_proxy_fixture():
    hits=[]
    class Https(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(('https',self.path))
            self.send_response(200);self.send_header('Content-Length','2');self.end_headers();self.wfile.write(b'OK')
        def log_message(self,*_args):pass
    https=ThreadingHTTPServer(('127.0.0.1',0),Https)
    context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(CERTIFICATES/'cert.pem'),str(CERTIFICATES/'key.pem'))
    https.socket=context.wrap_socket(https.socket,server_side=True)
    class Connect(StreamRequestHandler):
        def handle(self):
            self.connection.settimeout(3)
            line=self.rfile.readline(8192).decode('ascii','replace').strip()
            while True:
                header=self.rfile.readline(8192)
                if header in (b'\r\n',b'\n',b''):break
            parts=line.split()
            allowed={f'{host}:{https.server_port}' for host in ('localhost','127.0.0.1','qrip-proxy.invalid','wrong-host.invalid')}
            if len(parts)!=3 or parts[0]!='CONNECT' or parts[1] not in allowed:
                self.wfile.write(b'HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n');return
            hits.append(('connect',parts[1]))
            with socket.create_connection(('127.0.0.1',https.server_port),timeout=3) as upstream:
                self.wfile.write(b'HTTP/1.1 200 Connection established\r\n\r\n');self.wfile.flush()
                peers={self.connection:upstream,upstream:self.connection}
                try:
                    while True:
                        ready,_,_=select.select(list(peers),[],[],3)
                        if not ready:return
                        for source in ready:
                            data=source.recv(65536)
                            if not data:return
                            peers[source].sendall(data)
                except (OSError,TimeoutError):pass
    class Server(ThreadingTCPServer):
        daemon_threads=True
    proxy=Server(('127.0.0.1',0),Connect)
    threads=[threading.Thread(target=s.serve_forever,kwargs={'poll_interval':.01},daemon=True) for s in (https,proxy)]
    for thread in threads:thread.start()
    try:
        yield SimpleNamespace(cert=str(CERTIFICATES/'cert.pem'),proxy=f'http://127.0.0.1:{proxy.server_address[1]}',
            direct=f'https://localhost:{https.server_port}/probe',remote=f'https://qrip-proxy.invalid:{https.server_port}/probe',
            wrong_host=f'https://wrong-host.invalid:{https.server_port}/probe',hits=hits)
    finally:
        for server in (proxy,https):server.shutdown();server.server_close()
        for thread in threads:thread.join(timeout=5)
