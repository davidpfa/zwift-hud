export class HudSocket {
  constructor(onState, onOverlayMode) {
    this.onState = onState;
    this.onOverlayMode = onOverlayMode;
    this.ws = null;
    this.retryMs = 800;
    this.lastState = null;
  }

  connect() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${proto}//${location.host}/ws`;
    this.ws = new WebSocket(url);

    this.ws.addEventListener("open", () => {
      this.retryMs = 800;
    });

    this.ws.addEventListener("message", (ev) => {
      let msg;
      try {
        msg = JSON.parse(ev.data);
      } catch {
        return;
      }
      if (msg.type === "overlay_mode" && this.onOverlayMode) {
        this.onOverlayMode(!!msg.edit);
        return;
      }
      if (msg.type === "state") {
        this.lastState = msg;
        if (this.onOverlayMode && typeof msg.overlay_edit === "boolean") {
          this.onOverlayMode(msg.overlay_edit);
        }
        if (this.onState) {
          this.onState(msg);
        }
      }
    });

    this.ws.addEventListener("close", () => {
      setTimeout(() => this.connect(), this.retryMs);
      this.retryMs = Math.min(5000, this.retryMs * 1.4);
    });

    this.ws.addEventListener("error", () => {
      try {
        this.ws.close();
      } catch {}
    });
  }

  sendAction(action, extra = {}) {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify({ action, ...extra }));
    }
  }
}

export async function apiPost(path, body = {}) {
  const resp = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return resp.json();
}

export async function apiGet(path) {
  const resp = await fetch(path);
  return resp.json();
}
