# blender-mcp compatible socket server for Blender, including the -=S=- iPad port.
# Listens on 127.0.0.1:9876 only. Anything that connects can run Python inside Blender.
import base64
import io
import json
import os
import queue
import socket
import tempfile
import threading
import traceback
from contextlib import redirect_stdout

import bpy
import mathutils

bl_info = {
    "name": "Blender MCP (iPad)",
    "author": "BlenderAPI",
    "version": (1, 0, 0),
    "blender": (4, 0, 0),
    "location": "3D View > Sidebar > MCP",
    "description": "Socket server for blender-mcp on 127.0.0.1:9876",
    "category": "Interface",
}

HOST, PORT = "127.0.0.1", 9876
MAX_REQUEST = 1_000_000

jobs = queue.Queue()  # socket threads -> Blender's main thread
listener = None


def writable_dir():
    """First folder we can really write to. iPadOS sandboxes the app, so no /tmp."""
    for get in (lambda: bpy.app.tempdir,
                lambda: bpy.utils.user_resource("CONFIG", path="mcp_tmp", create=True),
                tempfile.gettempdir):
        try:
            path = get()
            with tempfile.TemporaryFile(dir=path):
                return path
        except Exception:
            continue
    raise RuntimeError("No writable folder found")


# ---- commands (main thread only) ----

def get_scene_info():
    scene = bpy.context.scene
    objects = list(scene.objects)
    return {
        "name": scene.name,
        "object_count": len(objects),
        "materials_count": len(bpy.data.materials),
        "objects": [{"name": o.name, "type": o.type,
                     "location": [round(v, 3) for v in o.location]} for o in objects[:100]],
    }


def get_object_info(name):
    o = bpy.data.objects.get(name)
    if not o:
        raise ValueError(f"Object not found: {name}")
    info = {
        "name": o.name,
        "type": o.type,
        "location": list(o.location),
        "rotation": list(o.rotation_euler),
        "scale": list(o.scale),
        "dimensions": list(o.dimensions),
        "visible": o.visible_get(),
        "materials": [s.material.name for s in o.material_slots if s.material],
    }
    if o.type == "MESH":
        corners = [o.matrix_world @ mathutils.Vector(c) for c in o.bound_box]
        info["world_bounding_box"] = [[min(c[i] for c in corners) for i in range(3)],
                                      [max(c[i] for c in corners) for i in range(3)]]
        info["mesh"] = {"vertices": len(o.data.vertices), "edges": len(o.data.edges),
                        "polygons": len(o.data.polygons)}
    return info


def find_view3d():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                region = next((r for r in area.regions if r.type == "WINDOW"), None)
                if region:
                    return window, area, region
    raise RuntimeError("Open a 3D View first")


def get_viewport_screenshot(max_size=800, filepath=None, format="png"):
    window, area, region = find_view3d()
    own_file = not filepath
    if own_file:
        filepath = os.path.join(writable_dir(), "mcp_viewport.png")
    with bpy.context.temp_override(window=window, area=area, region=region):
        try:
            bpy.ops.screen.screenshot_area(filepath=filepath)
        except Exception:
            # Fall back to an OpenGL render of the viewport
            render = bpy.context.scene.render
            old = render.filepath, render.image_settings.file_format
            render.filepath, render.image_settings.file_format = filepath, "PNG"
            try:
                bpy.ops.render.opengl(write_still=True, view_context=True)
            finally:
                render.filepath, render.image_settings.file_format = old

    image = bpy.data.images.load(filepath)
    try:
        width, height = image.size
        if max(width, height) > max_size:
            ratio = max_size / max(width, height)
            width, height = max(1, int(width * ratio)), max(1, int(height * ratio))
            image.scale(width, height)
            image.file_format = format.upper()
            image.save()
    finally:
        bpy.data.images.remove(image)

    with open(filepath, "rb") as f:
        data = base64.b64encode(f.read()).decode("ascii")
    if own_file:
        os.remove(filepath)
    # "data" lets a bridge in another app see the image without reading our sandbox
    return {"success": True, "width": width, "height": height, "filepath": filepath,
            "format": format, "data": data}


def execute_code(code):
    output = io.StringIO()
    with redirect_stdout(output):
        exec(code, {"bpy": bpy, "mathutils": mathutils})
    return {"executed": True, "result": output.getvalue()[-20000:]}


COMMANDS = {
    "get_scene_info": get_scene_info,
    "get_object_info": get_object_info,
    "get_viewport_screenshot": get_viewport_screenshot,
    "execute_code": execute_code,
}


def handle(command):
    try:
        func = COMMANDS.get(command.get("type"))
        if not func:
            raise ValueError(f"Unknown command: {command.get('type')}")
        return {"status": "success", "result": func(**(command.get("params") or {}))}
    except BaseException as e:  # includes SystemExit from user code
        traceback.print_exc()
        return {"status": "error", "message": f"{type(e).__name__}: {e}"}


def pump():
    """Runs on Blender's main thread, the only place bpy is safe to use."""
    while not jobs.empty():
        command, done, box = jobs.get()
        box.append(handle(command))
        done.set()
    return 0.1 if listener else None


# ---- socket server (background threads) ----

def serve_client(conn):
    buffer = b""
    with conn:
        while listener:
            chunk = conn.recv(65536)
            if not chunk:
                return
            buffer += chunk
            if len(buffer) > MAX_REQUEST:
                return
            try:
                command = json.loads(buffer.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue  # not all of it has arrived yet
            buffer = b""
            if not isinstance(command, dict):
                return
            done, box = threading.Event(), []
            jobs.put((command, done, box))
            while not done.wait(0.5):
                if not listener:
                    return
            conn.sendall(json.dumps(box[0]).encode("utf-8"))


def accept_loop(sock):
    while True:
        try:
            conn, _ = sock.accept()
        except OSError:
            return  # stopped
        threading.Thread(target=serve_client, args=(conn,), daemon=True).start()


def start_server():
    global listener
    if listener:
        return
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((HOST, PORT))
    sock.listen(4)
    listener = sock
    threading.Thread(target=accept_loop, args=(sock,), daemon=True).start()
    if not bpy.app.timers.is_registered(pump):
        bpy.app.timers.register(pump, persistent=True)


def stop_server():
    global listener
    if listener:
        sock, listener = listener, None
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        sock.close()


# ---- UI ----

class MCP_OT_toggle(bpy.types.Operator):
    bl_idname = "mcp.toggle_server"
    bl_label = "Start or stop MCP server"

    def execute(self, context):
        try:
            stop_server() if listener else start_server()
        except OSError as e:
            self.report({"ERROR"}, f"Could not start: {e}")
            return {"CANCELLED"}
        return {"FINISHED"}


class MCP_PT_panel(bpy.types.Panel):
    bl_label = "Blender MCP"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MCP"

    def draw(self, context):
        layout = self.layout
        layout.label(text=f"Running on {HOST}:{PORT}" if listener else "Stopped")
        layout.operator(MCP_OT_toggle.bl_idname, text="Stop server" if listener else "Start server")


def register():
    bpy.utils.register_class(MCP_OT_toggle)
    bpy.utils.register_class(MCP_PT_panel)


def unregister():
    stop_server()
    bpy.utils.unregister_class(MCP_PT_panel)
    bpy.utils.unregister_class(MCP_OT_toggle)


if __name__ == "__main__":
    register()
    start_server()
