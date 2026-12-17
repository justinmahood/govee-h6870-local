'use strict';

async function readCurrent(path, signal) {
  const response = await fetch('./api/' + path, {signal, cache: 'no-store'});
  if (!response.ok) throw new Error('Failed to load ' + path);
  return response.json();
}

// One event stream. A new event invalidates both halves of an in-flight
// read, including when recovery replaces the snapshot on the same socket.
function followCurrent(state, render) {
  const url = new URL('./ws', location.href);
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
  const changes = new Set(['snapshot', 'live_display_update', 'live_displays_update',
    'displays_update', 'spaces_update', 'space_playback_update', 'command_completed']);
  let socket, retry, refresh, deadline, pending, stopped = false, backoff = 500;

  function cancelRefresh() {
    clearTimeout(refresh);
    pending?.abort();
    pending = null;
  }

  async function reconcile(snapshot) {
    const request = new AbortController();
    pending = request;
    const timer = setTimeout(() => request.abort(), 8000);
    try {
      const [info, playback] = await Promise.all([
        snapshot ? null : readCurrent('info', request.signal),
        readCurrent('playback', request.signal),
      ]);
      if (pending !== request) return;
      state.reconcile(info, playback);
      render();
    } catch {
      if (pending === request) {
        request.abort();
        refresh = setTimeout(() => reconcile(false), 2000);
      }
    } finally {
      clearTimeout(timer);
      if (pending === request) pending = null;
    }
  }

  function connect() {
    const current = new WebSocket(url.href);
    socket = current;
    deadline = setTimeout(() => current.close(), 12000);
    current.onmessage = message => {
      if (socket !== current) return;
      let event;
      try { event = JSON.parse(message.data); } catch { current.close(); return; }
      if (!changes.has(event.type) && !event.light_targets) return;
      const snapshot = event.type === 'snapshot';
      if (snapshot) {
        clearTimeout(deadline);
        backoff = 500;
      } else if (!state.connected) return;
      cancelRefresh();
      state.receive(event);
      render(snapshot || event.type === 'displays_update' || event.type === 'spaces_update');
      refresh = setTimeout(() => reconcile(snapshot), 100);
    };
    current.onclose = () => {
      if (socket !== current) return;
      socket = null;
      clearTimeout(deadline);
      cancelRefresh();
      state.disconnect();
      render();
      if (!stopped) {
        retry = setTimeout(connect, backoff);
        backoff = Math.min(backoff * 2, 10000);
      }
    };
  }

  connect();
  const stop = () => {
    stopped = true;
    clearTimeout(retry);
    clearTimeout(deadline);
    cancelRefresh();
    socket?.close();
    socket = null;
    state.disconnect();
  };
  // A command can settle without a socket event (including a stale guard).
  stop.refresh = () => {
    if (!state.connected || stopped) return;
    cancelRefresh();
    state.invalidate();
    render();
    reconcile(false);
  };
  return stop;
}
