import { HudSocket, apiGet, apiPost } from "./ws.js";
import {
  renderTelemetryWidget,
  renderGroupsWidget,
  renderNearbyWidget,
  renderLiveGraphWidget,
  renderDraftElevationWidget,
  renderLapsAndMmp,
  renderChatFeedWidget,
} from "./widgets.js";

const telemetryBody = document.getElementById("dash-telemetry");
const groupsBody = document.getElementById("dash-groups");
const groupsHeaderBadge = document.getElementById("dash-groups-badge");
const nearbyBody = document.getElementById("dash-nearby");
const graphBody = document.getElementById("dash-graph");
const draftElevBody = document.getElementById("dash-draft-elev");
const chatBody = document.getElementById("dash-chat");
const lapsBody = document.getElementById("dash-laps");
const statusBadge = document.getElementById("dash-status");
const worldBadge = document.getElementById("dash-world");
const settingsDrawer = document.getElementById("settings-drawer");

let editState = false;

function updateBadges(state) {
  const relay = state.sources?.relay || {};
  const mode = state.sources?.mode || "live";
  if (statusBadge) {
    const label = mode === "demo"
      ? "DEMO PACK"
      : `Relay: ${relay.state || "idle"}${relay.detail ? ` (${relay.detail})` : ""}`;
    statusBadge.textContent = label;
    statusBadge.classList.toggle("ok", mode === "demo" || relay.state === "connected");
  }
  if (worldBadge) {
    worldBadge.textContent = state.rider?.world ? `World: ${state.rider.world}` : "World: --";
  }
  const evBtn = document.getElementById("dash-event-filter");
  if (evBtn) evBtn.classList.toggle("active", !!state.event_only);
}

async function loadSettingsForm() {
  const cfg = await apiGet("/api/config");
  const setVal = (id, val) => {
    const el = document.getElementById(id);
    if (el) el.value = val ?? "";
  };
  setVal("cfg-ftp", cfg.ftp);
  setVal("cfg-weight", cfg.weight_kg);
  setVal("cfg-cp", cfg.cp);
  setVal("cfg-wprime", cfg.w_prime);
  setVal("cfg-hud-scale", Math.round((cfg.hud_scale ?? 1.0) * 100));
  setVal("cfg-trainer-ip", cfg.trainer_ip);
  setVal("cfg-gap-thresh", cfg.group_gap_threshold_s);
  setVal("cfg-main-user", cfg.zwift_main_username);
  setVal("cfg-main-id", cfg.zwift_main_rider_id);
  setVal("cfg-mon-user", cfg.zwift_monitor_username);

  const mainPw = document.getElementById("cfg-main-pass");
  if (mainPw) mainPw.placeholder = cfg.has_main_password ? "(saved — leave blank to keep)" : "Main Zwift password";
  const monPw = document.getElementById("cfg-mon-pass");
  if (monPw) monPw.placeholder = cfg.has_monitor_password ? "(saved — leave blank to keep)" : "Monitor Zwift password";
}

document.getElementById("btn-toggle-settings")?.addEventListener("click", async () => {
  const hidden = settingsDrawer.classList.toggle("hidden");
  if (!hidden) {
    await loadSettingsForm();
  }
});

document.getElementById("settings-form")?.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const val = (id) => document.getElementById(id)?.value ?? "";
  const scalePct = Number(val("cfg-hud-scale")) || 100;
  const patch = {
    ftp: Number(val("cfg-ftp")) || 250,
    weight_kg: Number(val("cfg-weight")) || 75,
    cp: Number(val("cfg-cp")) || 250,
    w_prime: Number(val("cfg-wprime")) || 20000,
    hud_scale: Math.max(0.6, Math.min(2.5, scalePct / 100)),
    trainer_ip: val("cfg-trainer-ip").trim(),
    group_gap_threshold_s: Number(val("cfg-gap-thresh")) || 1.8,
    zwift_main_username: val("cfg-main-user").trim(),
    zwift_main_rider_id: val("cfg-main-id").trim() ? Number(val("cfg-main-id")) : null,
    zwift_monitor_username: val("cfg-mon-user").trim(),
  };
  const mainPass = val("cfg-main-pass");
  if (mainPass) patch.zwift_main_password = mainPass;
  const monPass = val("cfg-mon-pass");
  if (monPass) patch.zwift_monitor_password = monPass;

  await apiPost("/api/config", patch);
  const saveMsg = document.getElementById("cfg-save-status");
  if (saveMsg) {
    saveMsg.textContent = "Saved!";
    setTimeout(() => (saveMsg.textContent = ""), 2500);
  }
  await loadSettingsForm();
});

document.getElementById("btn-lap")?.addEventListener("click", () => {
  apiPost("/api/lap", {}).catch(() => {});
});

document.getElementById("btn-overlay-edit")?.addEventListener("click", async () => {
  const res = await apiPost("/api/overlay/edit", { edit: !editState });
  editState = !!res.edit;
  const btn = document.getElementById("btn-overlay-edit");
  if (btn) btn.textContent = editState ? "Lock Overlay" : "Unlock Overlay Layout";
});

document.getElementById("dash-event-filter")?.addEventListener("click", (ev) => {
  const active = ev.currentTarget.classList.toggle("active");
  apiPost("/api/config", { event_only: active }).catch(() => {});
});

const sock = new HudSocket(
  (state) => {
    updateBadges(state);
    renderTelemetryWidget(telemetryBody, state);
    renderGroupsWidget(groupsBody, state, groupsHeaderBadge);
    renderNearbyWidget(nearbyBody, state);
    renderLiveGraphWidget(graphBody, state);
    renderDraftElevationWidget(draftElevBody, state);
    renderLapsAndMmp(lapsBody, state);
    renderChatFeedWidget(chatBody, state);
  },
  (edit) => {
    editState = !!edit;
    const btn = document.getElementById("btn-overlay-edit");
    if (btn) btn.textContent = editState ? "Lock Overlay" : "Unlock Overlay Layout";
  }
);
sock.connect();
