# Blender service: POST /run {"code": "...", "preview": true} -> {"obj": "...", "images": [base64 PNG]}
import base64, json, os, subprocess, sys, tempfile, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SECRET = os.environ.get("BLENDER_SECRET", "")
if len(SECRET) < 8:
    sys.exit("Set BLENDER_SECRET (8+ characters)")

# Runs in its own process: empty scene, your code, export everything as OBJ, then take pictures
RUNNER = """
import bpy, sys
from mathutils import Vector
bpy.ops.wm.read_factory_settings(use_empty=True)
exec(compile(open(sys.argv[1]).read(), "your_code", "exec"), {"bpy": bpy})
out = sys.argv[2]
bpy.ops.wm.obj_export(filepath=out, export_materials=False, apply_modifiers=True)
open(out + ".done", "w").close()  # the model is safe even if the pictures fail

def pictures():
    scene = bpy.context.scene
    for o in list(scene.objects):
        if o.type in ("LIGHT", "CAMERA"):
            bpy.data.objects.remove(o)
    grey = bpy.data.materials.new("plain")  # anything without a color shows as mid grey
    grey.use_nodes = True
    grey.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = (0.3, 0.3, 0.32, 1)
    for o in scene.objects:
        if o.type == "MESH" and not any(o.data.materials):
            o.data.materials.clear()
            o.data.materials.append(grey)
    deps = bpy.context.evaluated_depsgraph_get()
    points = []
    for o in scene.objects:
        if o.type in ("MESH", "CURVE", "SURFACE", "FONT", "META") and not o.hide_render:
            e = o.evaluated_get(deps)
            points += [e.matrix_world @ Vector(c) for c in e.bound_box]
    low = Vector([min(p[i] for p in points) for i in range(3)])
    high = Vector([max(p[i] for p in points) for i in range(3)])
    center, size = (low + high) / 2, max((high - low).length, 0.01)

    world = scene.world = bpy.data.worlds.new("sky")
    world.use_nodes = True
    sky = world.node_tree.nodes["Background"]
    sky.inputs["Color"].default_value = (0.55, 0.62, 0.72, 1)
    sky.inputs["Strength"].default_value = 0.6
    sun = bpy.data.objects.new("sun", bpy.data.lights.new("sun", "SUN"))
    sun.data.energy = 2
    sun.rotation_euler = (0.8, 0.1, 0.5)
    camera = bpy.data.objects.new("camera", bpy.data.cameras.new("camera"))
    camera.data.type = "ORTHO"
    camera.data.ortho_scale = size * 1.05
    camera.data.clip_end = size * 10
    scene.collection.objects.link(sun)
    scene.collection.objects.link(camera)
    scene.camera = camera

    scene.render.engine = "CYCLES"  # the only engine that works with no graphics card
    scene.cycles.device = "CPU"
    scene.cycles.samples = 8
    scene.cycles.use_denoising = False
    scene.render.resolution_x = scene.render.resolution_y = 384
    scene.render.image_settings.file_format = "PNG"
    scene.view_settings.view_transform = "Standard"

    # front-right, then back-left
    for n, direction in enumerate([(0.8, -1, 0.65), (-0.8, 1, 0.65)]):
        d = Vector(direction).normalized()
        camera.location = center + d * size * 2
        camera.rotation_euler = d.to_track_quat("Z", "Y").to_euler()
        scene.render.filepath = out + ".view%d.png" % n
        bpy.ops.render.render(write_still=True)

if sys.argv[3] == "1":
    pictures()
"""
busy = threading.Lock()  # one model at a time, to save memory

def build(code, preview=True):
    with tempfile.TemporaryDirectory() as folder:
        script, out = os.path.join(folder, "code.py"), os.path.join(folder, "model.obj")
        with open(script, "w") as f:
            f.write(code)
        clean_env = {"PATH": os.environ.get("PATH", ""), "HOME": folder}
        error = None
        try:
            run = subprocess.run([sys.executable, "-c", RUNNER, script, out, "1" if preview else "0"], env=clean_env,
                                 cwd=folder, capture_output=True, text=True, timeout=90)
            if run.returncode != 0:
                error = (run.stderr or run.stdout or "Blender crashed (out of memory?)")[-1500:]
        except subprocess.TimeoutExpired:
            error = "Took longer than 90 seconds"
        if not os.path.exists(out + ".done"):
            return {"error": error or "Blender stopped before exporting"}
        with open(out) as f:
            obj = f.read()
        if "\nf " not in obj:
            return {"error": "The code made no mesh"}
        if len(obj) > 2_000_000:
            return {"error": "Model too big, use fewer polygons"}
        images = []
        for n in (0, 1):
            path = "%s.view%d.png" % (out, n)
            if os.path.exists(path):
                with open(path, "rb") as f:
                    images.append(base64.b64encode(f.read()).decode())
        return {"obj": obj, "images": images}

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
            data = json.loads(self.rfile.read(size))
            code = data["code"]
            assert isinstance(code, str)
        except Exception:
            return self.reply(400, {"error": "Send JSON with a code string"})
        with busy:
            result = build(code, data.get("preview") is not False)
        self.reply(200, result)

ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", 10000))), Handler).serve_forever()
