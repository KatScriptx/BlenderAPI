# MCP bridge: Claude -> HTTPS tunnel -> this server -> Blender add-on on 127.0.0.1:9876
# Streamable HTTP, standard library only. Run: MCP_AUTH_TOKEN=... python3 server.py
import hmac, json, os, socket, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = os.environ.get("MCP_AUTH_TOKEN", "")
HOST = os.environ.get("MCP_HOST", "127.0.0.1")
PORT = int(os.environ.get("MCP_PORT", 8000))
BLENDER = (os.environ.get("BLENDER_HOST", "127.0.0.1"), int(os.environ.get("BLENDER_PORT", 9876)))
VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]
busy = threading.Lock()  # one Blender command at a time

def schema(properties=None, required=()):
    return {"type": "object", "properties": properties or {}, "required": list(required)}

TOOLS = [
    {"name": "execute_blender_code", "description": "Run Python (bpy) inside Blender and return what it prints",
     "inputSchema": schema({"code": {"type": "string"}}, ["code"])},
    {"name": "get_scene_info", "description": "List the objects in the current Blender scene",
     "inputSchema": schema()},
    {"name": "get_object_info", "description": "Details about one object by name",
     "inputSchema": schema({"object_name": {"type": "string"}}, ["object_name"])},
    {"name": "get_viewport_screenshot", "description": "Picture of the 3D viewport",
     "inputSchema": schema({"max_size": {"type": "integer", "minimum": 64, "maximum": 2000, "default": 800}})},
]

def ask_blender(kind, params):
    with busy, socket.create_connection(BLENDER, timeout=180) as s:
        s.sendall(json.dumps({"type": kind, "params": params}).encode())
        data = b""
        while True:
            chunk = s.recv(65536)
            if not chunk:
                raise RuntimeError("Blender closed the connection")
            data += chunk
            try:
                answer = json.loads(data)
                break
            except ValueError:
                continue  # more is coming
    if answer.get("status") != "success":
        raise RuntimeError(answer.get("message", "Blender error"))
    return answer["result"]

def call_tool(name, args):
    if name == "execute_blender_code":
        result = ask_blender("execute_code", {"code": str(args["code"])})
        return {"type": "text", "text": result.get("result") or "Done (nothing printed)"}
    if name == "get_scene_info":
        return {"type": "text", "text": json.dumps(ask_blender("get_scene_info", {}), indent=1)}
    if name == "get_object_info":
        info = ask_blender("get_object_info", {"name": str(args["object_name"])})
        return {"type": "text", "text": json.dumps(info, indent=1)}
    if name == "get_viewport_screenshot":
        size = min(2000, max(64, int(args.get("max_size", 800))))
        shot = ask_blender("get_viewport_screenshot", {"max_size": size})
        if "data" not in shot:
            raise RuntimeError("Use the add-on from blender/addon.py, this one sends no image data")
        return {"type": "image", "data": shot["data"], "mimeType": "image/png"}
    raise KeyError(name)

def rpc(message):
    """One JSON-RPC message in, one reply out (None for notifications)."""
    if not isinstance(message, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}
    if "id" not in message or "method" not in message:
        return None
    reply = {"jsonrpc": "2.0", "id": message["id"]}
    method, params = message["method"], message.get("params") or {}
    if method == "initialize":
        wanted = params.get("protocolVersion")
        reply["result"] = {"protocolVersion": wanted if wanted in VERSIONS else VERSIONS[0],
                           "capabilities": {"tools": {}},
                           "serverInfo": {"name": "ipad-blender", "version": "1.0.0"}}
    elif method == "ping":
        reply["result"] = {}
    elif method == "tools/list":
        reply["result"] = {"tools": TOOLS}
    elif method == "tools/call":
        name = params.get("name")
        if name not in [t["name"] for t in TOOLS]:
            reply["error"] = {"code": -32602, "message": f"Unknown tool: {name}"}
            return reply
        try:
            reply["result"] = {"content": [call_tool(name, params.get("arguments") or {})]}
        except ConnectionRefusedError:
            reply["result"] = {"isError": True, "content": [{"type": "text",
                "text": "Blender isn't listening. Open =S= and tap Start server in the MCP tab."}]}
        except Exception as e:
            reply["result"] = {"isError": True, "content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}]}
    else:
        reply["error"] = {"code": -32601, "message": "Method not found"}
    return reply

def same(a, b):
    return hmac.compare_digest(a.encode("utf-8", "replace"), b.encode())

class Handler(BaseHTTPRequestHandler):
    def send(self, status, data=None):
        body = b"" if data is None else json.dumps(data).encode()
        self.send_response(status)
        if body:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def allowed(self):
        """Returns None when the request may run, otherwise the HTTP status to send."""
        path = self.path.split("?")[0].rstrip("/")
        if TOKEN:
            if same(path, f"/mcp/{TOKEN}"):  # token in the URL
                return None
            if path != "/mcp":
                return 404
            auth = self.headers.get("Authorization", "")
            if same(auth, f"Bearer {TOKEN}") or same(self.headers.get("x-auth-token", ""), TOKEN):
                return None
            return 401
        # No token: only answer apps on this iPad, never a tunnel or a web page
        host = self.headers.get("Host", "").rsplit(":", 1)[0]
        if host not in ("127.0.0.1", "localhost") or self.headers.get("Origin"):
            return 403
        return None if path == "/mcp" else 404

    def do_POST(self):
        self.close_connection = True
        status = self.allowed()
        if status:
            return self.send(status, {"error": "Not allowed"})
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 1_000_000:
                return self.send(413, {"error": "Bad size"})
            message = json.loads(self.rfile.read(size))
        except ValueError:
            return self.send(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
        if isinstance(message, list):
            answers = [a for a in map(rpc, message) if a]
        else:
            answers = rpc(message)
        self.send(200, answers) if answers else self.send(202)

    def do_GET(self):
        self.send(405)  # no server-to-client stream is needed

    do_DELETE = do_GET

    def log_message(self, fmt, *args):
        line = fmt % args
        print(line.replace(TOKEN, "***") if TOKEN else line, file=sys.stderr)

if __name__ == "__main__":
    if TOKEN and len(TOKEN) < 16:
        sys.exit("MCP_AUTH_TOKEN must be at least 16 characters")
    if not TOKEN:
        print("WARNING: no MCP_AUTH_TOKEN, so only this device can connect. Set one before using a tunnel.")
    print(f"MCP bridge on http://{HOST}:{PORT}/mcp")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
