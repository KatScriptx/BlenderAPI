# Blender service: POST /run {"code": "..."} -> {"obj": "..."}
import json, os, subprocess, sys, tempfile, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SECRET = os.environ.get("BLENDER_SECRET", "")
if len(SECRET) < 8:
    sys.exit("Set BLENDER_SECRET (8+ characters)")

# Runs in its own process: empty scene, your code, then export everything as OBJ
RUNNER = """
import bpy, sys
bpy.ops.wm.read_factory_settings(use_empty=True)
exec(compile(open(sys.argv[1]).read(), "your_code", "exec"), {"bpy": bpy})
bpy.ops.wm.obj_export(filepath=sys.argv[2], export_materials=False, apply_modifiers=True)
"""
busy = threading.Lock()  # one model at a time, to save memory

def build(code):
    with tempfile.TemporaryDirectory() as folder:
        script, out = os.path.join(folder, "code.py"), os.path.join(folder, "model.obj")
        with open(script, "w") as f:
            f.write(code)
        clean_env = {"PATH": os.environ.get("PATH", ""), "HOME": folder}
        try:
            run = subprocess.run([sys.executable, "-c", RUNNER, script, out], env=clean_env,
                                 cwd=folder, capture_output=True, text=True, timeout=90)
        except subprocess.TimeoutExpired:
            return {"error": "Took longer than 90 seconds"}
        if run.returncode != 0 or not os.path.exists(out):
            return {"error": (run.stderr or run.stdout or "Blender crashed (out of memory?)")[-1500:]}
        with open(out) as f:
            obj = f.read()
        if "\nf " not in obj:
            return {"error": "The code made no mesh"}
        if len(obj) > 2_000_000:
            return {"error": "Model too big, use fewer polygons"}
        return {"obj": obj}

class Handler(BaseHTTPRequestHandler):
    def reply(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.reply(200, {"ok": True})

    def do_POST(self):
        if self.path != "/run" or self.headers.get("x-secret") != SECRET:
            return self.reply(404, {"error": "Not found"})
        try:
            size = int(self.headers.get("Content-Length", 0))
            assert 0 < size <= 100_000
            code = json.loads(self.rfile.read(size))["code"]
            assert isinstance(code, str)
        except Exception:
            return self.reply(400, {"error": "Send JSON with a code string"})
        with busy:
            result = build(code)
        self.reply(200, result)

ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", 10000))), Handler).serve_forever()
