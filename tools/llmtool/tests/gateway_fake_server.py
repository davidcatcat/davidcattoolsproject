"""Loopback chat completions for llmtool's gateway route tests."""

import json
import socketserver
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def tool_call(name: str, **args) -> dict:
    return {
        'id': f'call_{name}_{time.monotonic_ns()}',
        'type': 'function',
        'function': {'name': name, 'arguments': json.dumps(args)},
    }


def reply(*calls: dict, model='fake-served-model', usage=(10, 5)) -> dict:
    message = {'role': 'assistant', 'content': None, 'tool_calls': list(calls)}
    body = {
        'id': 'x', 'object': 'chat.completion', 'model': model,
        'choices': [{'index': 0, 'message': message, 'finish_reason': 'tool_calls'}],
    }
    if usage is not None:
        body['usage'] = {'prompt_tokens': usage[0], 'completion_tokens': usage[1]}
    return body


class _LoopbackServer(ThreadingHTTPServer):
    def server_bind(self):
        # HTTPServer.server_bind calls getfqdn even for a numeric address.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address


class FakeServer:
    """Record POSTs and return scripted replies in order."""

    def __init__(self):
        self.script: list[dict] = []
        self.requests: list[dict] = []
        self.headers: list[dict] = []
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers['Content-Length'])
                fixture.headers.append(dict(self.headers))
                fixture.requests.append(json.loads(self.rfile.read(length)))
                response = (fixture.script.pop(0) if fixture.script else
                            reply(tool_call('finish', summary='auto')))
                data = json.dumps(response).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.httpd = _LoopbackServer(('127.0.0.1', 0), Handler)
        self.port = self.httpd.server_port
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
