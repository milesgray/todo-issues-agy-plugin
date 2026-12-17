import { useEffect, useState } from 'react';

/**
 * Local controlled value mirroring a server value. Re-syncs whenever the
 * server value (or the owning key, e.g. issue id) changes.
 */
export default function useDraft(serverValue, key) {
  const [draft, setDraft] = useState(serverValue);
  useEffect(() => {
    setDraft(serverValue);
  }, [serverValue, key]);
  return [draft, setDraft];
}
