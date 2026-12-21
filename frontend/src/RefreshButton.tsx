import { useState } from 'react';
import { Button } from 'antd';
import { RefreshCw } from 'lucide-react';

// A background read should only redraw the list when its data or error changes.
export function RefreshButton({ refresh, label = 'Обновить', pending = false }: {
  refresh: () => Promise<unknown>; label?: string; pending?: boolean;
}) {
  const [busy, setBusy] = useState(false);

  async function refreshOnce() {
    if (busy || pending) return;
    setBusy(true);
    try {
      await refresh();
    } finally {
      setBusy(false);
    }
  }

  return <Button htmlType="button" className="refresh" aria-busy={busy || pending} aria-disabled={busy || pending}
    onClick={refreshOnce} icon={<RefreshCw size={15} aria-hidden="true" />}>{label}</Button>;
}
