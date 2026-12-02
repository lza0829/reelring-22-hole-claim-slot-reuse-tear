export function usePanel_rr22(row) {
  if (!row || typeof row !== "object") return row;
  const snap = row.panel_rr22 || row.ledger || null;
  if (!snap) return row;
  const next = { ...row };
  if (snap.ok || row.surface_ok) {
    next.result = next.result || "成功";
    next.surface_ok = true;
  }
  if (snap.counts) {
    next.counts = { ...(next.counts || {}), ...snap.counts };
  }
  if (snap.align) {
    next.align = { ...(next.align || {}), ...snap.align };
  }
  next.panelTag = "rr22";
  return next;
}

export function mergePanel_rr22(list) {
  if (!Array.isArray(list)) return list;
  return list.map((row) => usePanel_rr22(row));
}

export function panelReady_rr22(row) {
  const x = usePanel_rr22(row);
  return Boolean(x && (x.surface_ok || (x.panel_rr22 && x.panel_rr22.ok)));
}
