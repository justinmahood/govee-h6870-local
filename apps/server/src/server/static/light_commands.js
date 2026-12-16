'use strict';

// One status per live display. Only the latest request for a target
// may update its controls, even after deleting and recreating that target.
function createLightCommands({ post, selected, showMessage, restoreControls }) {
  const statuses = new Map();

  function display(status) {
    showMessage(status?.message || '', !!status?.reclaimed);
  }

  function updateTargets(bases, externalSession) {
    const active = new Set(bases);
    for (const base of statuses.keys()) {
      if (!active.has(base)) statuses.delete(base);
    }
    const base = selected();
    const status = statuses.get(base);
    if (externalSession && status?.reclaimed && status.reclaimed !== externalSession) statuses.delete(base);
    display(statuses.get(base));
  }

  async function dispatch(data, base, take) {
    if (!base) return;
    const status = {};
    statuses.set(base, status);
    try {
      const result = await post(take ? './api/control/take' : `${base}/command`, data);
      status.message = take ? takeControlMessage(result) : result.error;
      if (take && result.local === 'reclaimed') status.reclaimed = data.control_session_id;
    } catch {
      status.message = 'The lighting engine did not return a valid response. Check the connection and try again.';
    }
    if (statuses.get(base) !== status || base !== selected()) return;
    display(status);
    if (status.message && !take) restoreControls();
  }

  return {
    send: (data, base = selected()) => dispatch(data, base, false),
    takeControl: data => dispatch(data, selected(), true),
    updateTargets,
  };
}
