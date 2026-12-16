'use strict';

// Read a single snapshot. Never derive scope or permission from the effect,
// the fact that a source is streaming, or matching physical outputs alone.
function takeControlRequest(control, target) {
  if (control?.mode !== 'external' || control.owner_target_id !== target ||
      !control.actions?.includes('take_control') || !control.guard || !control.control_session_id) return null;
  return { target_id: target, control_session_id: control.control_session_id, if_control: control.guard };
}

function externalLabel(control) {
  return control.execution === 'external_frames' ? 'DDP / Art-Net' : 'Music Assistant · ' + control.effect;
}

function takeControlMessage(result) {
  if (result.error) return result.error;
  if (result.departure === 'unconfirmed') return 'You have control. Couldn’t confirm departure from Music Assistant.';
  return 'You have control.';
}
