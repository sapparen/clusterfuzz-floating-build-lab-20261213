#!/usr/bin/env python3
import argparse
import http.server
import pathlib

parser = argparse.ArgumentParser()
parser.add_argument("--root", required=True)
args = parser.parse_args()
root = pathlib.Path(args.root)


class Handler(http.server.SimpleHTTPRequestHandler):
  def __init__(self, *handler_args, **handler_kwargs):
    super().__init__(*handler_args, directory=str(root), **handler_kwargs)

  def do_POST(self):
    if self.path != "/legacy/":
      self.send_error(404)
      return
    length = int(self.headers.get("Content-Length", "0"))
    data = self.rfile.read(length)
    upload = root / "published-artifact.whl"
    upload.write_bytes(data)
    (root / "received-token.txt").write_text(self.headers.get("X-PyPI-Token", "") + "\n")
    self.send_response(200)
    self.end_headers()
    self.wfile.write(b"published\n")


http.server.ThreadingHTTPServer(("127.0.0.1", 18080), Handler).serve_forever()
