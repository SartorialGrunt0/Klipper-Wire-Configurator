/**
 * FileSidebar — the text view's left-hand file surface: the shared
 * navigation tree plus the file-management overlays (context menu, delete
 * confirm, rename dialog, Add Configuration dialog). Presentational: every
 * piece of state, handler and motion hook is owned by TextEditor and handed
 * in as a prop — this file only renders (LF-F5 move-only split; the JSX is
 * byte-identical to the region it was extracted from).
 */
import type { MouseEvent, RefObject } from 'react';
import ConfigTree from './ConfigTree';
import Modal, { DialogHeader } from './Modal';
import { CategoryChip } from './CategoryChip';
import { useChatReferenceStore } from '../stores/chatReferenceStore';
import type { DialogMotion } from '../hooks/useDialogMotion';
import type { SeverityVisibility } from '../utils/validationVisibility';
import type { ValidationResult, ExampleConfig } from '../types/config';

interface FileSidebarProps {
  // ConfigTree
  filenames: string[];
  outlineTexts: Record<string, string>;
  activeFile: string;
  validation: Record<string, ValidationResult>;
  visibility: SeverityVisibility;
  showFileSidebar: boolean;
  handleFileSwitch: (file: string) => void;
  handleFileContextMenu: (event: MouseEvent, file: string) => void;
  requestLineJump: (file: string, line: number) => void;
  previewReferenceId: string | null;
  // context menu
  contextMenuRef: RefObject<HTMLDivElement | null>;
  contextMenuView: { x: number; y: number; file: string } | null;
  contextMenuMotion: DialogMotion;
  handleRenameFile: () => void;
  handleCopyFile: () => void;
  setConfirmDelete: (value: { file: string } | null) => void;
  setContextMenu: (value: { x: number; y: number; file: string } | null) => void;
  // delete confirm
  confirmDeleteView: { file: string } | null;
  confirmDeleteMotion: DialogMotion;
  doDeleteFile: (file: string) => Promise<void>;
  // rename dialog
  renameDialogView: { file: string; value: string } | null;
  renameDialogMotion: DialogMotion;
  setRenameDialog: (value: { file: string; value: string } | null) => void;
  handleRenameConfirm: () => void;
  fileError: string;
  // Add Configuration dialog
  addConfigMotion: DialogMotion;
  setShowAddConfig: (value: boolean) => void;
  addConfigStep: 'choose' | 'blank-name' | 'reference-pick';
  setAddConfigStep: (step: 'choose' | 'blank-name' | 'reference-pick') => void;
  newFileName: string;
  setNewFileName: (value: string) => void;
  handleAddConfigBlank: () => void;
  referenceSearch: string;
  setReferenceSearch: (value: string) => void;
  referenceResults: ExampleConfig[];
  handleAddConfigFromReference: (example: ExampleConfig) => void;
  setFileError: (value: string) => void;
}

function FileSidebar(props: FileSidebarProps) {
  const {
    filenames,
    outlineTexts,
    activeFile,
    validation,
    visibility,
    showFileSidebar,
    handleFileSwitch,
    handleFileContextMenu,
    requestLineJump,
    previewReferenceId,
    contextMenuRef,
    contextMenuView,
    contextMenuMotion,
    handleRenameFile,
    handleCopyFile,
    setConfirmDelete,
    setContextMenu,
    confirmDeleteView,
    confirmDeleteMotion,
    doDeleteFile,
    renameDialogView,
    renameDialogMotion,
    setRenameDialog,
    handleRenameConfirm,
    fileError,
    addConfigMotion,
    setShowAddConfig,
    addConfigStep,
    setAddConfigStep,
    newFileName,
    setNewFileName,
    handleAddConfigBlank,
    referenceSearch,
    setReferenceSearch,
    referenceResults,
    handleAddConfigFromReference,
    setFileError,
  } = props;
  return (
    <>
      {/* One navigation tree: folder (when present) -> file -> section -> param.
          Replaces the old files sidebar + right-hand sections sidebar. */}
      <ConfigTree
        filenames={filenames}
        texts={outlineTexts}
        activeFile={activeFile}
        validation={validation}
        visibility={visibility}
        collapsed={!showFileSidebar}
        onSelectFile={handleFileSwitch}
        onFileContextMenu={handleFileContextMenu}
        // Route through the store's one-shot jump: the tree shows every file's
        // sections, so a row's line only makes sense in ITS file. The consume
        // effect switches files and waits for the async export before jumping
        // (a bare jumpToLine would land the line in the CURRENT file —
        // Cliff, 2026-10-10).
        onJumpToLine={requestLineJump}
        onAddConfig={() => { setShowAddConfig(true); setAddConfigStep('choose'); setFileError(''); }}
        onReferenceNode={(reference) => useChatReferenceStore.getState().setPreview(reference)}
        previewReferenceId={previewReferenceId}
      />

      {/* File context menu */}
      {contextMenuView && contextMenuMotion.mounted && (
        <div
          ref={contextMenuRef}
          className="kl-menu fixed z-50 bg-[var(--color-bg-secondary)] border border-[var(--color-bg-tertiary)] rounded-lg shadow-xl py-1 min-w-[140px]"
          style={{ left: contextMenuView.x, top: contextMenuView.y, ...contextMenuMotion.vars }}
          data-phase={contextMenuMotion.phase}
          inert={contextMenuMotion.phase === 'closing'}
          onClick={(e) => e.stopPropagation()}
        >
          <button
            onClick={handleRenameFile}
            disabled={contextMenuView.file === 'printer.cfg'}
            className="w-full text-left px-3 py-1.5 text-xs hover:bg-[var(--color-bg-tertiary)] transition-colors disabled:opacity-30 disabled:cursor-not-allowed"
          >
            Rename
          </button>
          <button
            onClick={handleCopyFile}
            className="w-full text-left px-3 py-1.5 text-xs hover:bg-[var(--color-bg-tertiary)] transition-colors"
          >
            Duplicate
          </button>
          <div className="h-px bg-[var(--color-bg-tertiary)] my-1" />
          <button
            onClick={() => {
              if (contextMenuView.file === 'printer.cfg') return;
              setConfirmDelete({ file: contextMenuView.file });
              setContextMenu(null);
            }}
            disabled={contextMenuView.file === 'printer.cfg'}
            className="w-full text-left px-3 py-1.5 text-xs text-[var(--color-danger-text)] hover:bg-[var(--color-bg-tertiary)] transition-colors disabled:opacity-30 disabled:cursor-not-allowed"
          >
            Delete
          </button>
        </div>
      )}

      {/* Delete confirmation dialog */}
      {confirmDeleteView && confirmDeleteMotion.mounted && (
        <Modal
      motion={confirmDeleteMotion}
          onClose={() => setConfirmDelete(null)}
          label="Delete File"
          backdropClassName="fixed inset-0 z-50 flex items-center justify-center bg-black/40"
          panelClassName="bg-[var(--color-bg-secondary)] rounded-xl border border-[var(--color-bg-tertiary)] shadow-2xl p-5 w-80"
        >
            <h3 className="text-sm font-semibold text-[var(--color-text-primary)] mb-2">Delete File</h3>
            <p className="text-xs text-[var(--color-text-secondary)] mb-4">
              Delete <span className="font-mono text-[var(--color-text-primary)]">{confirmDeleteView.file}</span> and its graph nodes? This can&apos;t be undone.
            </p>
            <div className="flex justify-end gap-2">
              <button onClick={() => setConfirmDelete(null)} className="px-3 py-1.5 rounded text-xs bg-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] hover:bg-[var(--color-bg-primary)] transition-colors">Cancel</button>
              <button
                onClick={() => {
                  const file = confirmDeleteView.file;
                  setConfirmDelete(null);
                  void doDeleteFile(file);
                }}
                className="px-3 py-1.5 rounded text-xs bg-[var(--color-error)] text-[var(--color-on-error)] hover:opacity-90 transition-opacity"
              >
                Delete
              </button>
            </div>
          
        </Modal>
      )}

      {/* Rename dialog */}
      {renameDialogView && renameDialogMotion.mounted && (
        <Modal
      motion={renameDialogMotion}
          onClose={() => { setRenameDialog(null); setFileError(''); }}
          label="Rename File"
          backdropClassName="fixed inset-0 z-50 flex items-center justify-center bg-black/40"
          panelClassName="bg-[var(--color-bg-secondary)] rounded-xl border border-[var(--color-bg-tertiary)] shadow-2xl p-5 w-80"
        >
            <h3 className="text-sm font-semibold text-[var(--color-text-primary)] mb-3">Rename File</h3>
            <div className="flex items-center gap-1">
              <input
                type="text"
                value={renameDialogView.value}
                onChange={(e) => { setRenameDialog({ ...renameDialogView, value: e.target.value }); setFileError(''); }}
                onKeyDown={(e) => { if (e.key === 'Enter') handleRenameConfirm(); if (e.key === 'Escape') { setRenameDialog(null); setFileError(''); } }}
                className="flex-1 px-2 py-1.5 rounded text-sm bg-[var(--color-bg-primary)] border border-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] focus:outline-none focus:border-[var(--color-accent)]"
                autoFocus
              />
              <span className="text-xs text-[var(--color-text-secondary)]">.cfg</span>
            </div>
            {fileError && <p className="text-xs text-[var(--color-danger-text)] mt-2">{fileError}</p>}
            <div className="flex justify-end gap-2 mt-4">
              <button onClick={() => { setRenameDialog(null); setFileError(''); }} className="px-3 py-1.5 rounded text-xs bg-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] hover:bg-[var(--color-bg-primary)] transition-colors">Cancel</button>
              <button onClick={handleRenameConfirm} className="px-3 py-1.5 rounded text-xs bg-[var(--color-accent)] text-[var(--color-on-accent)]">Rename</button>
            </div>
          
        </Modal>
      )}

      {/* Add Configuration dialog */}
      {addConfigMotion.mounted && (
        <Modal
      motion={addConfigMotion}
          onClose={() => { setShowAddConfig(false); setAddConfigStep('choose'); setNewFileName(''); setFileError(''); setReferenceSearch(''); }}
          label="Add Configuration"
          backdropClassName="fixed inset-0 z-50 flex items-center justify-center bg-black/40"
          panelClassName="bg-[var(--color-bg-secondary)] rounded-xl border border-[var(--color-bg-tertiary)] shadow-2xl w-[480px] max-h-[70vh] overflow-hidden"
        >
            <DialogHeader
              title="Add Configuration"
              onClose={() => { setShowAddConfig(false); setAddConfigStep('choose'); setNewFileName(''); setFileError(''); setReferenceSearch(''); }}
              className="flex items-center justify-between px-5 py-4 border-b border-[var(--color-bg-tertiary)]"
              titleAs="h3"
              titleClassName="text-sm font-semibold text-[var(--color-text-primary)]"
            />

            <div className="p-5 overflow-y-auto max-h-[calc(70vh-65px)]">
              {addConfigStep === 'choose' && (
                <div className="grid grid-cols-2 gap-3">
                  <button
                    onClick={() => { setAddConfigStep('blank-name'); setFileError(''); }}
                    className="flex flex-col items-center gap-2 p-5 rounded-lg border border-[var(--color-bg-tertiary)] hover:border-[var(--color-accent)] hover:bg-[var(--color-bg-primary)] transition-all"
                  >
                    <svg width="28" height="28" viewBox="0 0 24 24" fill="none" className="text-[var(--color-text-secondary)]">
                      <rect x="4" y="4" width="16" height="16" rx="2" stroke="currentColor" strokeWidth="1.5"/>
                      <path d="M12 8v8M8 12h8" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"/>
                    </svg>
                    <span className="text-xs font-medium text-[var(--color-text-primary)]">Blank</span>
                    <span className="text-[10px] text-[var(--color-text-secondary)]">Empty config file</span>
                  </button>
                  <button
                    onClick={() => { setAddConfigStep('reference-pick'); setReferenceSearch(''); }}
                    className="flex flex-col items-center gap-2 p-5 rounded-lg border border-[var(--color-bg-tertiary)] hover:border-[var(--color-accent)] hover:bg-[var(--color-bg-primary)] transition-all"
                  >
                    <svg width="28" height="28" viewBox="0 0 24 24" fill="none" className="text-[var(--color-accent)]">
                      <path d="M14 2H6a2 2 0 00-2 2v16a2 2 0 002 2h12a2 2 0 002-2V8z" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round"/>
                      <path d="M14 2v6h6" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round"/>
                    </svg>
                    <span className="text-xs font-medium text-[var(--color-text-primary)]">From Reference</span>
                    <span className="text-[10px] text-[var(--color-text-secondary)]">Pick from templates</span>
                  </button>
                </div>
              )}

              {addConfigStep === 'blank-name' && (
                <div>
                  <button
                    onClick={() => setAddConfigStep('choose')}
                    className="text-xs text-[var(--color-accent)] hover:text-[var(--color-accent-hover)] mb-3"
                  >
                    &larr; Back
                  </button>
                  <label className="text-xs text-[var(--color-text-secondary)] mb-2 block">File name</label>
                  <div className="flex items-center gap-1">
                    <input
                      type="text"
                      value={newFileName}
                      onChange={(e) => { setNewFileName(e.target.value); setFileError(''); }}
                      onKeyDown={(e) => { if (e.key === 'Enter') handleAddConfigBlank(); }}
                      placeholder="e.g. macros"
                      className="flex-1 px-3 py-2 rounded-lg text-sm bg-[var(--color-bg-primary)] border border-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] focus:outline-none focus:ring-1 focus:ring-[var(--color-accent)]"
                      autoFocus
                    />
                    <span className="text-xs text-[var(--color-text-secondary)]">.cfg</span>
                  </div>
                  {fileError && <p className="text-xs text-[var(--color-danger-text)] mt-2">{fileError}</p>}
                  <button
                    onClick={handleAddConfigBlank}
                    disabled={!newFileName.trim()}
                    className="mt-4 w-full py-2 rounded-lg text-sm font-semibold bg-[var(--color-accent)] text-[var(--color-on-accent)] hover:bg-[var(--color-accent-hover)] transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
                  >
                    Create
                  </button>
                </div>
              )}

              {addConfigStep === 'reference-pick' && (
                <div>
                  <button
                    onClick={() => setAddConfigStep('choose')}
                    className="text-xs text-[var(--color-accent)] hover:text-[var(--color-accent-hover)] mb-3"
                  >
                    &larr; Back
                  </button>
                  <input
                    type="text"
                    placeholder="Search reference configs..."
                    value={referenceSearch}
                    onChange={(e) => setReferenceSearch(e.target.value)}
                    className="w-full px-3 py-2 rounded-lg text-sm bg-[var(--color-bg-primary)] border border-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] focus:outline-none focus:ring-1 focus:ring-[var(--color-accent)] mb-3"
                    autoFocus
                  />
                  <div className="space-y-1 max-h-60 overflow-y-auto">
                    {referenceResults.map((ex) => (
                      <button
                        key={ex.filename}
                        onClick={() => handleAddConfigFromReference(ex)}
                        className="flex items-center justify-between w-full p-2.5 rounded-lg text-left transition-all border border-transparent hover:border-[var(--color-accent)] hover:bg-[var(--color-bg-primary)]"
                      >
                        <div className="min-w-0">
                          <div className="text-xs font-medium text-[var(--color-text-primary)] truncate">{ex.name}</div>
                          <div className="text-[10px] text-[var(--color-text-secondary)] truncate">{ex.filename}</div>
                        </div>
                        <CategoryChip category={ex.category} className="ml-2 shrink-0" />
                      </button>
                    ))}
                    {referenceResults.length === 0 && referenceSearch && (
                      <p className="text-xs text-[var(--color-text-secondary)] text-center py-4">No matching configs found</p>
                    )}
                    {referenceResults.length === 0 && !referenceSearch && (
                      <p className="text-xs text-[var(--color-text-secondary)] text-center py-4">Type to search reference configs...</p>
                    )}
                  </div>
                </div>
              )}
            </div>
          
        </Modal>
      )}
    </>
  );
}

export default FileSidebar;
