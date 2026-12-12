'use strict';

// One status per strand or group. Only the latest request for a target
// may update its controls, even after deleting and recreating that target.
function createLightCommands({ post, selected, showError, restoreControls }) {
  const statuses = new Map();

  function updateTargets(bases) {
    const active = new Set(bases);
    for (const base of statuses.keys()) {
      if (!active.has(base)) statuses.delete(base);
    }
    showError(statuses.get(selected())?.error || '');
  }

  async function send(data, base = selected()) {
    if (!base) return;
    const status = { error: statuses.get(base)?.error };
    statuses.set(base, status);
    try {
      const result = await post(`${base}/command`, data);
      status.error = result.error;
    } catch {
      status.error = 'The lighting engine did not return a valid response. Check the connection and try again.';
    }
    if (statuses.get(base) !== status || base !== selected()) return;
    showError(status.error || '');
    if (status.error) restoreControls();
  }

  return { send, updateTargets };
}
