'use strict';

// Read a single snapshot. Never derive scope or permission from the effect,
// the fact that a source is streaming, or matching physical outputs alone.
function takeControlRequest(control, target) {
  if (control?.mode !== 'external' || control.owner_target_id !== target ||
      !control.actions?.includes('take_control') || !control.guard || !control.control_session_id) return null;
  return { target_id: target, control_session_id: control.control_session_id, if_control: control.guard };
}

function externalLabel(control) {
  if (control.execution === 'external_frames') return 'DDP / Art-Net';
  if (control.one_way) return control.controller === 'wled_audiosync' ? 'WLED AudioSync' : 'Sendspin';
  return 'Music Assistant · ' + control.effect;
}

function takeControlMessage(result) {
  if (result.error) return result.error;
  if (result.local === 'degraded') return 'Couldn’t restore ' + result.failed_members.join(', ') + '.';
  if (result.departure === 'unconfirmed') return 'You have control. Couldn’t confirm departure from Music Assistant.';
  if (result.departure === 'confirmed') return 'You have control. The lights left the Music Assistant group.';
  return 'You have control.';
}
