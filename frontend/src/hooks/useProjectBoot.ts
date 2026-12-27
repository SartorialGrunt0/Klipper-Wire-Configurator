import { useEffect, useRef } from 'react';
import * as api from '../services/api';
import { loadProjectIntoStores } from '../services/graphSync';
import { buildProjectGraph } from '../utils/graphBuilder';
import { useConfigStore } from '../stores/configStore';
import { useGraphStore } from '../stores/graphStore';
import { useNativeStore } from '../stores/nativeStore';
import { useMacroDesignerStore } from '../stores/macroDesignerStore';
import { isBackupConfigFilename } from '../utils/backupFiles';
import {
  applySavedNodePositions,
  applySavedEdgeLayout,
  readSavedLayout,
} from '../utils/layoutPersistence';
import type { MacroDesignerPersistedState } from '../types/macroDesigner';

/**
 * Project boot — the single startup effect moved verbatim from App.tsx
 * (LF-F8a, post D-13 consolidation): read the config from the printer
 * host, build the graph, restore the saved layout. NO logic changes here;
 * the effect is registered at the same position in App's hook order so
 * boot effect sequencing is untouched. `layoutReadBlocked` is returned
 * because App's layout autosave still has to honor it.
 */
export function useProjectBoot() {
  // Startup: read the config from the printer host, build the graph, restore
  // the saved layout. ONE unconditional path — there is no mode to branch on:
  // the backend boots on every OS (off the printer host these reads simply
  // find nothing, and main._warn_off_host says so at boot).
  // Re-reading on every page refresh is what clears unapplied changes.
  const startupLoaded = useRef(false);
  // Set when the layout read FAILED (as opposed to found nothing): the
  // autosave below must not POST the auto-arranged graph over a layout we
  // failed to read. Cleared by the next successful read (page reload).
  const layoutReadBlocked = useRef(false);
  useEffect(() => {
    // StrictMode mounts effects twice; buildProjectGraph is additive, so a
    // second run would duplicate every card. One shot per app instance.
    //
    // The ref is the ONLY guard. Do NOT add a `cancelled` flag here: StrictMode
    // runs setup -> cleanup -> setup on the same fiber with refs preserved, so
    // the first run would set the ref, its own cleanup would cancel it, and the
    // second run would bail on the ref — the startup read would then never
    // complete (empty workspace on every dev page load).
    if (startupLoaded.current) return;
    startupLoaded.current = true;

    (async () => {
      try {
        await useNativeStore.getState().loadConfigPath();
        const { configPath } = useNativeStore.getState();

        // List config files from the default path
        const listing = await api.listNativeConfigFiles(configPath);
        const cfgFiles = listing.files;
        if (cfgFiles.length === 0) {
          useConfigStore.getState().setStartupPhase('empty');
          return;
        }

        // Auto-select .cfg files, skip non-klipper and backup files
        const filenames = cfgFiles
          .filter((f) => {
            if (isBackupConfigFilename(f.name)) return false;
            const name = f.name.toLowerCase();
            return !(
              name === 'moonraker.conf' || name === 'crowsnest.conf' ||
              name === 'klipperscreen.conf' || name === 'sonar.conf' ||
              name.endsWith('.bak') || name.endsWith('.old')
            );
          })
          .map((f) => f.name);

        if (filenames.length === 0) {
          useConfigStore.getState().setStartupPhase('empty');
          return;
        }

        // Ensure schemas are loaded — fetched CONCURRENTLY with the config
        // read below; the two have no dependency on each other. Awaiting the
        // whole chain one-by-one added a wasted round trip to every refresh.
        let schemas = useConfigStore.getState().schemas;
        const schemasPromise =
          Object.keys(schemas).length === 0
            ? api.getSchema().catch(() => null)
            : Promise.resolve(null);

        // Read config files from the host
        const result = await api.readNativeConfigFiles(filenames, configPath);

        const schemaResult = await schemasPromise;
        if (schemaResult) {
          useConfigStore.getState().setSchemas(schemaResult.schemas);
          schemas = schemaResult.schemas;
        }

        const configStore = useConfigStore.getState();
        const { allConfigs, allValidations } = loadProjectIntoStores(result);

        // Build graph from config
        const graphStore = useGraphStore.getState();
        buildProjectGraph(allConfigs, graphStore, schemas, allValidations);

        // Restore graph positions from the saved layout (content-keyed with
        // exact-id fallback — see utils/layoutPersistence)
        const outcome = await readSavedLayout();
        if (outcome.status === 'error') {
          // The host HAS a layout we could not read. Without this block the
          // debounced autosave 3 s later would POST the auto-arranged graph
          // over it — silent, irreversible loss on a transient failure.
          layoutReadBlocked.current = true;
          console.error('Saved-layout read failed; layout autosave disabled for this page load');
        }
        const layout = outcome.status === 'ok' ? outcome.layout : null;
        if (layout) {
          if (layout.macroDesigner) {
            useMacroDesignerStore.getState().hydratePersistedState(layout.macroDesigner as MacroDesignerPersistedState);
          }
          const gs = useGraphStore.getState();
          gs.setNodes(applySavedNodePositions(gs.nodes, layout.graphNodes));
          // Restore edge routing: custom bend points + which side of each
          // node the line connects to. Without this, a refresh resets every
          // trace to default top/bottom routing even though card positions
          // survived.
          gs.setEdges(applySavedEdgeLayout(gs.edges, layout.graphEdges, gs.nodes, layout.graphNodes));
        }

        configStore.markClean();
        // The graph exists and is laid out — drop the loading indicator.
        configStore.setStartupPhase('ready');
      } catch (err) {
        // Startup read failed — throw away whatever landed. The store mutates
        // incrementally above, so a mid-way throw leaves configs populated
        // with no graph — and setConfigFile never marks dirty, so the
        // half-state reads as CLEAN, which is worse than empty.
        console.error('Startup config read failed:', err);
        useConfigStore.getState().clearAll();
        useGraphStore.getState().clearGraph();
        // 'empty', not 'loading': the retry is a page refresh, and a spinner
        // with no retry path reads as a hang.
        useConfigStore.getState().setStartupPhase('empty');
      }
    })();
  }, []);

  return { layoutReadBlocked };
}
