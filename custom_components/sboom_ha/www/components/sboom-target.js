/** Never omit a lost selector. Legacy requests without one may use the first speaker. */
export function targetFields(entryId, pairId) {
  if (pairId != null) {
    return entryId == null && typeof pairId === "string" && /^[0-9a-f]{24}$/.test(pairId)
      ? { pair_id: pairId } : null;
  }
  return typeof entryId === "string" && entryId.trim() ? { entry_id: entryId } : null;
}

export function channelLabel(channel) {
  return { left: "Левый канал", right: "Правый канал" }[String(channel).toLowerCase()] || "Канал неизвестен";
}
