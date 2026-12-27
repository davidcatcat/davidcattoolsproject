"""Threading HTTP server for tests that binds without using a host name."""

import socketserver
from http.server import ThreadingHTTPServer


class LocalHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer that binds without looking up the address name."""

    def server_bind(self):
        # HTTPServer.server_bind also looks up the host name, which can use the
        # network.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]
