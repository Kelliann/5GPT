import React from "react";
import { createRoot } from "react-dom/client";
import { BotAvatar } from "bot-avatars";

const avatarDefinitions = {
  orchestrator: { type: "star", seed: 0.18, label: "Orchestrateur" },
  specialist: { type: "clover", seed: 0.72, label: "Spécialiste Docker" },
};
const stateLabels = {
  default: "au repos",
  working: "en train de travailler",
  sleeping: "en pause",
};
const avatarRoots = {};
const avatarStates = { orchestrator: "default", specialist: "default" };

function renderAvatar(role) {
  const definition = avatarDefinitions[role];
  const state = avatarStates[role];
  avatarRoots[role].render(
    React.createElement(BotAvatar, {
      type: definition.type,
      face: "mouth",
      size: 56,
      seed: definition.seed,
      state,
      "aria-label": `${definition.label}, ${stateLabels[state]}`,
    }),
  );
}

for (const role of Object.keys(avatarDefinitions)) {
  const mount = document.getElementById(`bot-avatar-${role}`);
  if (!mount) throw new Error(`Missing BotAvatar mount for ${role}.`);
  avatarRoots[role] = createRoot(mount);
  renderAvatar(role);
}

window.setChatAvatarState = (role, state) => {
  if (!avatarRoots[role] || !stateLabels[state]) {
    throw new Error(`Invalid BotAvatar state update for ${role}.`);
  }
  avatarStates[role] = state;
  renderAvatar(role);
};
