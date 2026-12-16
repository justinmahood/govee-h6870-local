'use strict';

const tree = 'display:tree', space = 'space:holiday', upper = 'device:upper';
const strands = ['upper', 'lower'];
const group = {id: space, name: 'Holiday lights', member_ids: [...strands, 'lamp']};
const targets = {primary: [tree, 'device:lamp'], spaces: [group], revision: 'v1'};
const idle = {mode: 'idle', actions: []};
const wave = {mode: 'direct', owner_target_id: tree, playback_id: 'original', phase: 'playing',
  effect: 'Wave · 1 m/s', actions: ['stop', 'edit'], device_ids: strands, guard: 'original'};
const music = {mode: 'external', controller: 'sendspin', effect: 'Bass Pulse', owner_target_id: space,
  control_session_id: 'audio', actions: ['take_control'], guard: 'group', device_ids: group.member_ids};
const ddp = {...music, controller: 'ddp', owner_target_id: upper, control_session_id: 'frames',
  device_ids: ['upper'], effect: null};

function snapshot(run, visitor) {
  const live_displays = group.member_ids.map(local_id => {
    const id = 'device:' + local_id;
    const playing = run?.device_ids.includes(local_id);
    const direct = playing ? {...run, actions: [], guard: null} : idle;
    const external = visitor?.device_ids.includes(local_id);
    const source = external ? {kind: visitor.controller, target_id: visitor.owner_target_id,
      session_id: visitor.control_session_id, effect_id: visitor.effect} :
      playing ? {kind: 'playback', target_id: run.owner_target_id, session_id: run.playback_id,
        effect_id: run.effect} : {kind: 'direct', target_id: id};
    return {id, local_id, kind: 'device', name: local_id, mode: external ? 'music' : playing ? 'effect' : 'off',
      source, control: external ? visitor : direct};
  });
  live_displays.push({kind: 'assembly', id: tree, name: 'MEGATREE', member_ids: strands,
    control: visitor ? {...visitor, actions: [], guard: null} : run || idle});
  return {type: 'snapshot', live_displays, light_targets: targets, active_runs: run ? [run] : [],
    external_controls: visitor ? [visitor] : []};
}

module.exports = {tree, space, upper, strands, group, targets, wave, music, ddp, snapshot};
