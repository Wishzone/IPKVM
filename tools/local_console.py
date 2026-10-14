#!/usr/bin/env python3
"""Loopback TCP entry for browser Keyboard Lock; forwards HTTP/MJPEG/WebSocket unchanged."""
import argparse
import select
import socket
import socketserver
import threading


class Relay(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class Connection(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            with socket.create_connection(self.server.upstream, timeout=5) as upstream:
                upstream.settimeout(10)
                self.request.settimeout(10)
                peers = {self.request: upstream, upstream: self.request}
                while not self.server.stopping.is_set():
                    ready, _, _ = select.select(list(peers), [], [], 1)
                    for source in ready:
                        data = source.recv(65536)
                        if not data:
                            return
                        peers[source].sendall(data)
        except (OSError, ValueError):
            pass


def main():
    parser = argparse.ArgumentParser(description='NanoPC IPKVM local browser entry')
    parser.add_argument('--host', default='192.168.1.200')
    parser.add_argument('--port', default=8090, type=int)
    parser.add_argument('--local-port', default=8091, type=int)
    args = parser.parse_args()
    with Relay(('127.0.0.1', args.local_port), Connection) as server:
        server.upstream = (args.host, args.port)
        server.stopping = threading.Event()
        print(f'IPKVM: http://127.0.0.1:{args.local_port}/ -> {args.host}:{args.port}', flush=True)
        try:
            server.serve_forever(poll_interval=0.5)
        except KeyboardInterrupt:
            pass
        finally:
            server.stopping.set()


if __name__ == '__main__':
    main()
