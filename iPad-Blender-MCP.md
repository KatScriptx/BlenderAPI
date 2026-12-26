# Claude + Blender on an iPad

`Claude app -> HTTPS tunnel -> mcp_bridge/server.py -> 127.0.0.1:9876 -> =S= add-on`

`app.py` and the `Dockerfile` (the Render service) are separate and unchanged.

## Before you start
- =S= is an unofficial public beta. TestFlight needs an M1 or newer iPad (iPad mini: A17 Pro).
- **iPadOS pauses apps you switch away from.** =S= and a-Shell must both stay on screen while
  Claude works (Stage Manager or Split View). If calls time out, this is the first thing to check.
- A free Claude plan allows **one** custom connector. If you already have one, you have to swap it.

## 1. Blender add-on
1. Save `blender/addon.py` to the Files app.
2. In =S=: Preferences > Get Extensions > menu > Install from Disk, then pick `addon.py`.
   Enable **Blender MCP (iPad)**. If only `.zip` is accepted, compress the file in Files first.
3. In the 3D View sidebar, open the **MCP** tab and tap **Start server**.

## 2. Bridge and tunnel (a-Shell)
1. Copy `mcp_bridge/server.py` into a-Shell's folder.
2. Make a long random token once and keep it private:
   `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`
3. Start the bridge:
   ```
   export MCP_AUTH_TOKEN=paste-your-token
   python3 server.py
   ```
4. In a second a-Shell window, open a tunnel:
   ```
   ssh -R 80:127.0.0.1:8000 nokey@localhost.run
   ```
   It prints an `https://....lhr.life` address. Free addresses change, so update the connector
   when that happens.

Neither `cloudflared` nor Tailscale Funnel can be started on iPadOS (no iPad build of
`cloudflared`, and Funnel needs the Tailscale command line). If you run the bridge through
either one from a computer on your network, the steps are the same.

## 3. Connector
Add it at claude.ai > Customize > Connectors > Add custom connector (Safari works). It then
shows up in the Claude iPad app.

- **If you see "Request headers":** URL `https://ADDRESS/mcp`, authentication **No sign-in**,
  header `authorization` with value `Bearer YOUR_TOKEN`.
- **If you don't (the option is in beta):** URL `https://ADDRESS/mcp/YOUR_TOKEN`, no sign-in.
  The token is then part of the address, so don't screenshot or share it.

Then ask Claude: "What's in my Blender scene?"

## Safety
Anyone with the token can run Python inside Blender on your iPad. Stop the tunnel when you're
done, and change the token if it leaks.

## Settings
| Variable | Default |
| --- | --- |
| `MCP_AUTH_TOKEN` | empty (local connections only) |
| `MCP_PORT` | `8000` |
| `BLENDER_PORT` | `9876` |
