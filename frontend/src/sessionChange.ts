export const sessionChangeKey = 'fttc-session-change';

export function notifySessionChange() {
  try {
    localStorage.setItem(sessionChangeKey, crypto.randomUUID());
  } catch {
    if (typeof BroadcastChannel === 'function') {
      const channel = new BroadcastChannel(sessionChangeKey);
      channel.postMessage('changed');
      channel.close();
    }
  }
}
