// Module-level cache for the Klipper config reference document.
//
// The dialog remounts on every open, and its load effect would otherwise
// refetch (~216 KB) and re-serve the whole docset each time. The cache
// lifetime is the page session — the ONLY invalidation is a page reload.
// That is accepted, display-only staleness (review round-1 B-01): after a
// Klipper-only update (Mainsail/KIAUH restart klippy/moonraker, NOT this
// service or an already-open tab) the session keeps showing the pre-update
// docset until reload, while the endpoint, validator, and MCP tools all
// read the fresh files off disk. A freshness seam (e.g. a backend boot
// marker on the reference response) is the known follow-up if it ever
// bites. `resetReferenceDocCache` exists for tests.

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
