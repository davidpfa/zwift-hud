import { HudSocket, apiPost } from "./ws.js";
import {
  renderTelemetryWidget,
  renderGroupsWidget,
  renderNearbyWidget,
  renderLiveGraphWidget,
  renderDraftElevationWidget,
  renderLapsAndMmp,
  renderChatFeedWidget,
} from "./widgets.js";

function getDefaultLayout() {
  const W = Math.max(960, window.innerWidth || 1920);
  const H = Math.max(640, window.innerHeight || 1080);
  return {
    groups: { x: 18, y: 140, w: 248, h: Math.min(540, Math.max(360, H - 360)), visible: true },
    nearby: { x: 280, y: 220, w: 420, h: Math.min(450, Math.max(240, H - 430)), visible: true },
    telemetry: { x: 18, y: H - 190, w: 560, h: 172, visible: true },
    graph: { x: 594, y: H - 190, w: Math.max(340, Math.min(560, W - 994)), h: 172, visible: true },
    draft_elev: { x: W - 398, y: H - 372, w: 380, h: 168, visible: true },
    chat: { x: W - 398, y: H - 190, w: 380, h: 172, visible: true },
    laps: { x: W - 398, y: 260, w: 380, h: 220, visible: false },
  };
}

let currentLayout = getDefaultLayout();
let currentScale = 1.0;
let layoutInitialized = false;

function applyLayout(layout) {
  const defaults = getDefaultLayout();
  for (const [id, def] of Object.entries(defaults)) {
    let raw = layout?.[id];
    if (id === "groups" && raw && raw.w > 380 && raw.h < 200) {
      raw = null;
    }
    const spec = { ...def, ...(raw || {}) };
    currentLayout[id] = spec;
    const el = document.getElementById(`widget-${id}`);
    if (!el) continue;
    el.style.left = `${spec.x}px`;
    el.style.top = `${spec.y}px`;
    el.style.width = `${spec.w}px`;
    el.style.height = `${spec.h}px`;
    el.classList.toggle("hidden", spec.visible === false);

    const toggleBtn = document.querySelector(`[data-toggle-widget="${id}"]`);
    if (toggleBtn) {
      toggleBtn.classList.toggle("active", spec.visible !== false);
    }
  }
}

function saveLayoutToServer() {
  try {
    localStorage.setItem("zwift_hud_layout_v3", JSON.stringify(currentLayout));
  } catch {}
  apiPost("/api/config", { layout: currentLayout }).catch(() => {});
}

function updateScaleLabel() {
  const el = document.getElementById("scale-label");
  if (el) el.textContent = `${Math.round(currentScale * 100)}%`;
}

function setEditMode(edit) {
  document.body.classList.toggle("edit-mode", !!edit);
}

window.setOverlayEditMode = setEditMode;

function initDragAndResize() {
  document.querySelectorAll(".hud-widget").forEach((el) => {
    const id = el.dataset.widgetId;
    const header = el.querySelector(".widget-header");
    const resizer = el.querySelector(".resize-handle");

    if (header) {
      header.addEventListener("pointerdown", (ev) => {
        if (!document.body.classList.contains("edit-mode")) return;
        if (ev.target.closest("button")) return;
        ev.preventDefault();
        header.setPointerCapture(ev.pointerId);
        const startX = ev.clientX;
        const startY = ev.clientY;
        const origX = currentLayout[id].x;
        const origY = currentLayout[id].y;
        const maxX = Math.max(0, window.innerWidth - currentLayout[id].w);
        const maxY = Math.max(0, window.innerHeight - currentLayout[id].h);

        const onMove = (m) => {
          currentLayout[id].x = Math.min(maxX, Math.max(0, Math.round(origX + (m.clientX - startX))));
          currentLayout[id].y = Math.min(maxY, Math.max(0, Math.round(origY + (m.clientY - startY))));
          el.style.left = `${currentLayout[id].x}px`;
          el.style.top = `${currentLayout[id].y}px`;
        };
        const onUp = () => {
          header.removeEventListener("pointermove", onMove);
          header.removeEventListener("pointerup", onUp);
          saveLayoutToServer();
        };
        header.addEventListener("pointermove", onMove);
        header.addEventListener("pointerup", onUp);
      });
    }

    if (resizer) {
      resizer.addEventListener("pointerdown", (ev) => {
        if (!document.body.classList.contains("edit-mode")) return;
        ev.preventDefault();
        resizer.setPointerCapture(ev.pointerId);
        const startX = ev.clientX;
        const startY = ev.clientY;
        const origW = currentLayout[id].w;
        const origH = currentLayout[id].h;

        const onMove = (m) => {
          currentLayout[id].w = Math.max(200, Math.round(origW + (m.clientX - startX)));
          currentLayout[id].h = Math.max(96, Math.round(origH + (m.clientY - startY)));
          el.style.width = `${currentLayout[id].w}px`;
          el.style.height = `${currentLayout[id].h}px`;
        };
        const onUp = () => {
          resizer.removeEventListener("pointermove", onMove);
          resizer.removeEventListener("pointerup", onUp);
          saveLayoutToServer();
        };
        resizer.addEventListener("pointermove", onMove);
        resizer.addEventListener("pointerup", onUp);
      });
    }
  });
}

document.querySelectorAll("[data-toggle-widget]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const id = btn.dataset.toggleWidget;
    currentLayout[id].visible = !(currentLayout[id].visible !== false);
    applyLayout(currentLayout);
    saveLayoutToServer();
  });
});

document.getElementById("btn-reset-layout")?.addEventListener("click", () => {
  const defs = getDefaultLayout();
  applyLayout(defs);
  saveLayoutToServer();
});

document.getElementById("btn-lock-overlay")?.addEventListener("click", () => {
  apiPost("/api/overlay/edit", { edit: false }).catch(() => {});
  setEditMode(false);
});

document.getElementById("btn-event-filter")?.addEventListener("click", (ev) => {
  const active = ev.currentTarget.classList.toggle("active");
  apiPost("/api/config", { event_only: active }).catch(() => {});
});

document.getElementById("btn-lap-overlay")?.addEventListener("click", () => {
  apiPost("/api/lap", {}).catch(() => {});
});

document.getElementById("btn-scale-down")?.addEventListener("click", () => {
  currentScale = Math.max(0.6, Math.round((currentScale - 0.1) * 100) / 100);
  updateScaleLabel();
  apiPost("/api/config", { hud_scale: currentScale }).catch(() => {});
});

document.getElementById("btn-scale-up")?.addEventListener("click", () => {
  currentScale = Math.min(2.2, Math.round((currentScale + 0.1) * 100) / 100);
  updateScaleLabel();
  apiPost("/api/config", { hud_scale: currentScale }).catch(() => {});
});

initDragAndResize();

try {
  const cached = JSON.parse(localStorage.getItem("zwift_hud_layout_v3") || "null");
  if (cached) applyLayout(cached);
  else applyLayout(getDefaultLayout());
} catch {
  applyLayout(getDefaultLayout());
}

const telemetryBody = document.querySelector("#widget-telemetry .widget-body");
const groupsBody = document.querySelector("#widget-groups .widget-body");
const groupsHeaderBadge = document.getElementById("groups-header-badge");
const nearbyBody = document.querySelector("#widget-nearby .widget-body");
const graphBody = document.querySelector("#widget-graph .widget-body");
const draftElevBody = document.querySelector("#widget-draft_elev .widget-body");
const lapsBody = document.querySelector("#widget-laps .widget-body");
const chatBody = document.querySelector("#widget-chat .widget-body");

const sock = new HudSocket(
  (state) => {
    if (!layoutInitialized && state.layout) {
      // Only adopt server layout if it includes v2 edge widgets, otherwise keep fresh edge defaults
      if (state.layout.graph && state.layout.draft_elev) {
        applyLayout(state.layout);
      } else {
        const merged = { ...getDefaultLayout(), ...state.layout };
        applyLayout(merged);
      }
      layoutInitialized = true;
    }
    if (typeof state.hud_scale === "number") {
      currentScale = state.hud_scale;
      updateScaleLabel();
    }
    const evBtn = document.getElementById("btn-event-filter");
    if (evBtn) evBtn.classList.toggle("active", !!state.event_only);
    const modeBadge = document.getElementById("overlay-mode-badge");
    if (modeBadge) {
      const mode = state.sources?.mode;
      const relay = state.sources?.relay || {};
      if (mode === "demo") {
        modeBadge.textContent = "DEMO";
        modeBadge.style.color = "#fbbf24";
      } else if (state.rider?.world) {
        modeBadge.textContent = state.rider.world;
        modeBadge.style.color = "#6ee7b7";
      } else {
        modeBadge.textContent = relay.state || "Live";
        modeBadge.style.color = "";
      }
    }
    renderTelemetryWidget(telemetryBody, state);
    renderGroupsWidget(groupsBody, state, groupsHeaderBadge);
    renderNearbyWidget(nearbyBody, state);
    renderLiveGraphWidget(graphBody, state);
    renderDraftElevationWidget(draftElevBody, state);
    renderLapsAndMmp(lapsBody, state);
    renderChatFeedWidget(chatBody, state);
  },
  (edit) => setEditMode(edit)
);
sock.connect();
