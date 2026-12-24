/**
 * useEditorFileOps — the text editor's file-management cluster (context
 * menu, rename/copy/delete, Add Configuration), moved verbatim from
 * TextEditor.tsx (LF-F5 move-only split).
 *
 * Move-only contract: both effects and every callback/dep array below are
 * byte-identical to the originals (modulo import/return plumbing). The hook
 * is called at the slot its effects originally occupied (right after the
 * Ctrl+F shortcut effect), so the outside-click listener and the reference
 * search debounce keep their exact place in the component's effect order.
 * The dialog state + motion hooks stay in TextEditor (the useDialogMotion
 * calls are effect-bearing and must not move); the close-while-animating
 * retained payloads live here beside the state they mirror.
 */
import { useCallback, useEffect, useRef } from 'react';
import * as api from '../services/api';
import { useConfigStore } from '../stores/configStore';
import { useGraphStore } from '../stores/graphStore';
import { buildProjectGraph } from '../utils/graphBuilder';
import { restoreLayoutAfterRebuild } from '../utils/layoutPersistence';
import type { ConfigFile, ExampleConfig } from '../types/config';

export interface EditorFileOpsParams {
  configFiles: Record<string, ConfigFile>;
  contextMenu: { x: number; y: number; file: string } | null;
  setContextMenu: (value: { x: number; y: number; file: string } | null) => void;
  renameDialog: { file: string; value: string } | null;
  setRenameDialog: (value: { file: string; value: string } | null) => void;
  confirmDelete: { file: string } | null;
  setActiveFile: (file: string) => void;
  updateConfigFile: (file: string, config: ConfigFile) => void;
  setEditText: (text: string) => void;
  setShowAddConfig: (value: boolean) => void;
  setAddConfigStep: (step: 'choose' | 'blank-name' | 'reference-pick') => void;
  setNewFileName: (value: string) => void;
  setReferenceSearch: (value: string) => void;
  setReferenceResults: (value: ExampleConfig[]) => void;
  setFileError: (value: string) => void;
  renameConfigFile: (from: string, to: string) => void;
  copyConfigFile: (from: string, to: string) => void;
  removeConfigFile: (file: string) => void;
  newFileName: string;
  referenceSearch: string;
  addConfigStep: 'choose' | 'blank-name' | 'reference-pick';
}

export function useEditorFileOps(params: EditorFileOpsParams) {
  const {
    configFiles,
    contextMenu,
    setContextMenu,
    renameDialog,
    setRenameDialog,
    confirmDelete,
    setActiveFile,
    updateConfigFile,
    setEditText,
    setShowAddConfig,
    setAddConfigStep,
    setNewFileName,
    setReferenceSearch,
    setReferenceResults,
    setFileError,
    renameConfigFile,
    copyConfigFile,
    removeConfigFile,
    newFileName,
    referenceSearch,
    addConfigStep,
  } = params;

  // Close context menu on outside click
  useEffect(() => {
    if (!contextMenu) return;
    const handler = () => setContextMenu(null);
    window.addEventListener('click', handler);
    return () => window.removeEventListener('click', handler);
  }, [contextMenu]);

  // Ensure filename ends with .cfg
  const ensureCfgExtension = (name: string) => {
    const trimmed = name.trim();
    if (!trimmed) return '';
    return trimmed.endsWith('.cfg') ? trimmed : `${trimmed}.cfg`;
  };

  // Check for duplicate file name
  const isDuplicateFileName = (name: string, excludeOriginal?: string) => {
    const target = name.toLowerCase();
    return Object.keys(configFiles).some((fn) => fn.toLowerCase() === target && fn !== excludeOriginal);
  };

  // File context menu handlers
  const handleFileContextMenu = (e: React.MouseEvent, file: string) => {
    e.preventDefault();
    setContextMenu({ x: e.clientX, y: e.clientY, file });
  };

  const handleRenameFile = () => {
    if (!contextMenu) return;
    if (contextMenu.file === 'printer.cfg') return; // Cannot rename printer.cfg
    setRenameDialog({ file: contextMenu.file, value: contextMenu.file.replace(/\.cfg$/, '') });
    setFileError('');
    setContextMenu(null);
  };

  const handleRenameConfirm = async () => {
    if (!renameDialog) return;
    const newName = ensureCfgExtension(renameDialog.value);
    if (!newName) return;
    if (newName === renameDialog.file) {
      setRenameDialog(null);
      return;
    }
    if (isDuplicateFileName(newName, renameDialog.file)) {
      setFileError(`"${newName}" already exists. Choose a different name.`);
      return;
    }
    renameConfigFile(renameDialog.file, newName);
    // Update graph nodes referencing this file
    const graphState = useGraphStore.getState();
    for (const node of graphState.nodes) {
      const d = node.data as Record<string, unknown>;
      if (d.configFile === renameDialog.file) {
        graphState.updateNodeData(node.id, { configFile: newName } as Partial<typeof node.data>);
      }
    }
    setRenameDialog(null);
    setFileError('');
  };

  const handleCopyFile = async () => {
    if (!contextMenu) return;
    const base = contextMenu.file.replace(/\.cfg$/, '');
    let copyName = `${base}_copy.cfg`;
    let counter = 1;
    while (isDuplicateFileName(copyName)) {
      counter++;
      copyName = `${base}_copy${counter}.cfg`;
    }
    copyConfigFile(contextMenu.file, copyName);
    setActiveFile(copyName);
    setContextMenu(null);
  };

  const doDeleteFile = useCallback(async (fileToDelete: string) => {
    // Remove graph nodes associated with this file
    const graphState = useGraphStore.getState();
    const nodesToRemove = graphState.nodes.filter(
      (n) => (n.data as Record<string, unknown>).configFile === fileToDelete,
    );
    for (const n of nodesToRemove) {
      graphState.removeNode(n.id);
    }
    removeConfigFile(fileToDelete);
    // Switch to another file — the config→text effect re-exports the new file
    const remaining = Object.keys(useConfigStore.getState().configFiles);
    if (remaining.length > 0) {
      setActiveFile(remaining[0]);
    }
  }, [removeConfigFile, setActiveFile]);

  // Add Configuration handlers
  const handleAddConfigBlank = () => {
    const name = ensureCfgExtension(newFileName);
    if (!name) return;
    if (isDuplicateFileName(name)) {
      setFileError(`"${name}" already exists. Choose a different name.`);
      return;
    }
    updateConfigFile(name, {
      filename: name,
      sections: [],
      includes: [],
      header_comments: [],
    });
    setActiveFile(name);
    setEditText('');
    setShowAddConfig(false);
    setAddConfigStep('choose');
    setNewFileName('');
    setFileError('');
  };

  // Load reference list for Add Configuration
  useEffect(() => {
    if (addConfigStep !== 'reference-pick') return;
    const timer = setTimeout(() => {
      const query = referenceSearch.trim();
      (query ? api.searchExamples(query) : api.listExamples())
        .then((res) => {
          const list = (res as { results?: ExampleConfig[] }).results
            || (res as { examples: ExampleConfig[] }).examples || [];
          setReferenceResults(list);
        })
        .catch(() => setReferenceResults([]));
    }, 200);
    return () => clearTimeout(timer);
  }, [referenceSearch, addConfigStep]);

  // Validation shown for a file: the store validation — text edits apply to
  // the model on every successful parse, so the store is always current.

  const handleAddConfigFromReference = async (example: ExampleConfig) => {
    try {
      const res = await api.getExample(example.filename);
      let name = example.filename;
      // Ensure unique filename
      if (isDuplicateFileName(name)) {
        const base = name.replace(/\.cfg$/, '');
        let counter = 1;
        name = `${base}_${counter}.cfg`;
        while (isDuplicateFileName(name)) {
          counter++;
          name = `${base}_${counter}.cfg`;
        }
      }
      updateConfigFile(name, {
        filename: name,
        sections: res.config.sections,
        includes: res.config.includes || [],
        header_comments: res.config.header_comments || [],
      });
      setActiveFile(name);

      // Full rebuild over ALL config files (mirrors the import path).
      // The previous code did clearGraph() + syncGraphWithConfig(name) —
      // a single-file sync that can only add sections to EXISTING hardware
      // nodes, so after clearGraph() deleted them nothing could be
      // recreated and the canvas went empty.
      const configStore = useConfigStore.getState();
      const graphStore = useGraphStore.getState();
      graphStore.clearGraph();
      buildProjectGraph(configStore.configFiles, graphStore, configStore.schemas, configStore.validation);
      // The rebuild renumbers node ids — re-apply the saved layout so the
      // new file appears in the user's existing arrangement instead of
      // resetting every card to auto-arranged.
      await restoreLayoutAfterRebuild(useGraphStore.getState);
    } catch (err) {
      console.error('Failed to load reference config:', err);
    }
    setShowAddConfig(false);
    setAddConfigStep('choose');
    setReferenceSearch('');
    setReferenceResults([]);
  };

  // PR #50 A3: close handlers null these payloads while the exit animation still
  // needs them — render reads a retained copy, so a dying panel keeps its content.
  const retainedContextMenu = useRef(contextMenu);
  if (contextMenu) retainedContextMenu.current = contextMenu;
  const contextMenuView = contextMenu ?? retainedContextMenu.current;
  // PR #50 A3: close handlers null these payloads while the exit animation still
  // needs them — render reads a retained copy, so a dying panel keeps its content.
  const retainedConfirmDelete = useRef(confirmDelete);
  if (confirmDelete) retainedConfirmDelete.current = confirmDelete;
  const confirmDeleteView = confirmDelete ?? retainedConfirmDelete.current;
  // PR #50 A3: close handlers null these payloads while the exit animation still
  // needs them — render reads a retained copy, so a dying panel keeps its content.
  const retainedRenameDialog = useRef(renameDialog);
  if (renameDialog) retainedRenameDialog.current = renameDialog;
  const renameDialogView = renameDialog ?? retainedRenameDialog.current;

  return {
    contextMenuView,
    confirmDeleteView,
    renameDialogView,
    handleFileContextMenu,
    handleRenameFile,
    handleRenameConfirm,
    handleCopyFile,
    doDeleteFile,
    handleAddConfigBlank,
    handleAddConfigFromReference,
  };
}
