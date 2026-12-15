'use strict';

// Use the pinned physical routes, even when a display is renamed or removed.
// Older servers provide just the top-level session and frame counts.
function playbackSelection(status, layout, ids, target) {
  const live = ['waiting', 'starting', 'playing', 'pausing', 'stopping'];
  const sessions = status?.sessions ?? (live.includes(status?.state) ? [status] : []);
  const same = row => (row.target_id === undefined || row.target_id === target) &&
    row.display_ids?.length === ids.length && ids.every((id, i) => row.display_ids[i] === id) &&
    (!row.device_ids || !layout?.outputs || (row.device_ids.length === layout.outputs.length &&
      layout.outputs.every(o => row.device_ids.includes(o.device_id))));
  const match = sessions.find(same);
  const conflicts = sessions.filter(row => {
    const devices = row.device_ids ?? Object.keys(row.frames ?? {});
    return devices.length ? layout?.outputs?.some(o => devices.includes(o.device_id)) :
      row.display_ids.some(id => ids.includes(id));
  });
  const recent = status?.recent ?? (status ? [status] : []);
  const ended = recent.find(same);
  return { sessions, match, conflicts, failure: ended?.state === 'failed' ? ended : null };
}
