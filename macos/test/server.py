import hashlib, http.server, json, os, sys, urllib.parse
STATE = sys.argv[1]
class H(http.server.BaseHTTPRequestHandler):
    def out(self, body, code=200):
        body = body if isinstance(body, bytes) else body.encode()
        self.send_response(code); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        state = json.load(open(STATE)); path = urllib.parse.urlparse(self.path)
        print("GET", self.path, flush=True)
        if path.path == "/sync/manifest":
            if state.get("old"): return self.out("mode\tkeep\nRex/2026-12-01 10.00.00 5.jpg\tphoto/5\nend\t1\n")
            if state["mode"] == "upload": return self.out("mode\tupload\nend\t0\n")
            rows = [f"{p['date']} {hashlib.sha256(p['id'].encode()).hexdigest()[:12]}.jpg\t{p['item']}\t{p.get('size', len(p['id']) * 1000)}" for p in state["photos"]]
            return self.out("\n".join([f"mode\t{state['mode']}\tflat", *rows, f"end\t{len(rows)}"]) + "\n")
        if path.path.startswith("/sync/file/"):
            item = path.path.removeprefix("/sync/file/")
            name = next(p["id"] for p in state["photos"] if p["item"] == item)
            return self.out(f"http://127.0.0.1:8099/blob/{name}")
        if path.path.startswith("/blob/"): return self.out(path.path.removeprefix("/blob/").encode() * 1000)
        self.out("", 404)
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
        print("POST", self.path, body[:200], flush=True)
        if self.path == "/sync/mode":
            state = json.load(open(STATE)); state["mode"] = urllib.parse.parse_qs(body)["mode"][0]; json.dump(state, open(STATE, "w"))
            return self.out(json.dumps({"mode": state["mode"]}))
        self.out("{}")
    def log_message(self, *a): pass
http.server.ThreadingHTTPServer(("127.0.0.1", 8099), H).serve_forever()
