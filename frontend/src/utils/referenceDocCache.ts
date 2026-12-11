// Module-level cache for the Klipper config reference document.
//
// The dialog remounts on every open, and its load effect would otherwise
// refetch (~216 KB) and re-serve the whole docset each time. The doc is
// static for the lifetime of the page session (installed docs change only
// when Klipper itself updates, which restarts the app), so one cached
// result per session is honest. `resetReferenceDocCache` exists for tests.

export interface ReferenceDoc {
  content: string;
  /** 'installed' = docs shipped with the user's Klipper checkout;
   *  'bundled' = the mirror packaged with KWC. */
  source: 'installed' | 'bundled';
}

let cached: ReferenceDoc | null = null;
let inflight: Promise<ReferenceDoc> | null = null;

export async function loadReferenceDoc(
  loader: () => Promise<ReferenceDoc>,
): Promise<ReferenceDoc> {
  if (cached) return cached;
  if (inflight) return inflight;
  inflight = loader().then(
    (doc) => {
      cached = doc;
      inflight = null;
      return doc;
    },
    (err) => {
      // A failed load must not stick: the next open retries from scratch.
      inflight = null;
      throw err;
    },
  );
  return inflight;
}

export function resetReferenceDocCache(): void {
  cached = null;
  inflight = null;
}
