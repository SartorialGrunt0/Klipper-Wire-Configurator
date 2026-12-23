import { useEffect, useRef, useState } from 'react';
import { useConfigStore } from '../stores/configStore';
import { useAiStore } from '../stores/aiStore';
import { useUiStore } from '../stores/uiStore';
import { useMediaQuery, WIDE_VIEWPORT_QUERY } from '../hooks/useMediaQuery';
import { useValidationSettingsStore, useVisibility } from '../stores/validationSettingsStore';
import { readTheme, setTheme, THEME_LABELS, type ThemeId } from '../utils/theme';
import { getSaveButtonClass } from '../utils/saveButtonClass';
import { chatStatusActive, chatStatusButtonClass, chatStatusTitle } from '../utils/chatStatusDisplay';
import { filterValidationMap } from '../utils/validationVisibility';
import type { PendingAiChatRequest } from '../types/ai';
import ImportDialog from './dialogs/ImportDialog';
import ExportDialog from './dialogs/ExportDialog';
import DiffDialog from './dialogs/DiffDialog';
import OpenFromPiDialog from './dialogs/OpenFromPiDialog';
import { ChatBubbleIcon } from './icons';
import ApplyDialog from './dialogs/ApplyDialog';
import RevertDialog from './dialogs/RevertDialog';
import ChatDialog from './dialogs/ChatDialog';
import FlashWizardDialog from './flash-wizard/FlashWizardDialog';
import AcknowledgementsDialog from './dialogs/AcknowledgementsDialog';
import ApiAccessDialog from './dialogs/ApiAccessDialog';
import { useDialogMotion } from '../hooks/useDialogMotion';
import { MOTION } from '../utils/motion';
import * as api from '../services/api';
import { useWizardStore } from '../stores/wizardStore';
import {
  firmwareCandidateValuesFromScans,
  firmwareToolbarSeverity,
  getFirmwareStatusButtonClass,
} from '../utils/flashFirmware';

interface ToolbarProps {
  showTextView: boolean;
  onToggleTextView: () => void;
  /** Force the text view open (not a toggle) — used by the save dialog when
   *  a validation finding is clicked so the editor can consume the jump. */
  onShowTextView?: () => void;
  onToggleAddMenu?: () => void;
  onOpenMacroDesigner?: () => void;
}

type ToolbarItemId =
  | 'import'
  | 'openFromPi'
  | 'export'
  | 'save'
  | 'revert'
  | 'diff'
  | 'aiChat'
  | 'flash'
  | 'component'
  | 'macro';

type ToolbarHiddenState = Record<ToolbarItemId, boolean>;

const TOOLBAR_VISIBILITY_STORAGE_KEY = 'kwc.toolbar.hiddenItems';

const defaultHiddenItems: ToolbarHiddenState = {
  import: false,
  openFromPi: false,
  export: false,
  save: false,
  revert: false,
  diff: false,
  aiChat: false,
  flash: false,
  component: false,
  macro: false,
};

// Single source of truth for the hideable top-bar items. `Record<ToolbarItemId, …>`
// forces every union member to appear exactly once (missing OR extra fails tsc),
// and the checkbox menu is DERIVED from this map — the toolbar button text and the
// settings-menu label are the same string by construction, so they cannot drift.
const TOOLBAR_ITEM_LABELS: Record<ToolbarItemId, string> = {
  import: 'Import',
  openFromPi: 'Open',
  export: 'Export',
  save: 'Save',
  revert: 'Revert',
  diff: 'Diff',
  aiChat: 'AI Chat',
  flash: 'Flash',
  component: 'Component',
  macro: 'Macro',
};

const toolbarVisibilityOptions: Array<{ id: ToolbarItemId; label: string }> = (
  Object.keys(TOOLBAR_ITEM_LABELS) as ToolbarItemId[]
).map((id) => ({ id, label: TOOLBAR_ITEM_LABELS[id] }));

function loadHiddenItems(): ToolbarHiddenState {
  if (typeof window === 'undefined') {
    return { ...defaultHiddenItems };
  }

  try {
    const raw = window.localStorage.getItem(TOOLBAR_VISIBILITY_STORAGE_KEY);
    if (!raw) {
      return { ...defaultHiddenItems };
    }

    const parsed = JSON.parse(raw) as Partial<Record<ToolbarItemId, unknown>>;
    const hidden: ToolbarHiddenState = { ...defaultHiddenItems };
    for (const id of Object.keys(TOOLBAR_ITEM_LABELS) as ToolbarItemId[]) {
      hidden[id] = parsed[id] === true;
    }
    return hidden;
  } catch {
    return { ...defaultHiddenItems };
  }
}

export default function Toolbar({
  showTextView,
  onToggleTextView,
  onShowTextView,
  onToggleAddMenu,
  onOpenMacroDesigner,
}: ToolbarProps) {
  const [showImport, setShowImport] = useState(false);
  const [showExport, setShowExport] = useState(false);
  const [showDiff, setShowDiff] = useState(false);
  const [showOpenFromPi, setShowOpenFromPi] = useState(false);
  const [showApply, setShowApply] = useState(false);
  const [showRevert, setShowRevert] = useState(false);
  const [showChat, setShowChat] = useState(false);
  const [pendingAiRequest, setPendingAiRequest] = useState<PendingAiChatRequest | null>(null);
  const [hiddenItems, setHiddenItems] = useState<ToolbarHiddenState>(() => loadHiddenItems());
  const [showVisibilityMenu, setShowVisibilityMenu] = useState(false);
  const visibilityMenuMotion = useDialogMotion(showVisibilityMenu, { enterMs: MOTION.menuMs });
  const [visibilityMenuPosition, setVisibilityMenuPosition] = useState({ top: 0, left: 0 });
  const [showAcknowledgements, setShowAcknowledgements] = useState(false);
  const [showApiAccess, setShowApiAccess] = useState(false);
  const validationSettings = useValidationSettingsStore();
  const visibility = useVisibility();
  const aiConfigured = useAiStore((s) => s.isConfigured());
  const chatStatus = useAiStore((s) => s.chatStatus);
  // The docked panel is reachable only from the text view, only with AI
  // configured, and only when the column won't squeeze the editor past
  // usefulness. Anywhere else the Chat control keeps its old meaning.
  const showChatDock = useUiStore((s) => s.showChatDock);
  const setShowChatDock = useUiStore((s) => s.setShowChatDock);
  const requestComposerFocus = useUiStore((s) => s.requestComposerFocus);
  const saveDialogNonce = useUiStore((s) => s.saveDialogNonce);
  const wideViewport = useMediaQuery(WIDE_VIEWPORT_QUERY);
  const dockUsable = showTextView && wideViewport && aiConfigured;
  const [showFlash, setShowFlash] = useState(false);
  // Enter/exit motion for the conditionally-mounted dialogs below.
  const importDlg = useDialogMotion(showImport);
  const exportDlg = useDialogMotion(showExport);
  const diffDlg = useDialogMotion(showDiff);
  const openFromPiDlg = useDialogMotion(showOpenFromPi);
  const applyDlg = useDialogMotion(showApply);
  const revertDlg = useDialogMotion(showRevert);
  const firmwareDlg = useDialogMotion(showFlash);
  const ackDlg = useDialogMotion(showAcknowledgements);
  const apiAccessDlg = useDialogMotion(showApiAccess);
  const hasOriginals = Object.keys(useConfigStore((s) => s.originalTexts)).length > 0;
  const hasConfig = Object.keys(useConfigStore((s) => s.configFiles)).length > 0;
  const isConfigDirty = useConfigStore((s) => s.isDirty);
  const validation = useConfigStore((s) => s.validation);
  const hasTextParseError = Object.keys(useConfigStore((s) => s.textParseErrors)).length > 0;
  const hasPendingChanges = isConfigDirty;
  const settingsButtonRef = useRef<HTMLButtonElement | null>(null);
  // Color theme (utils/theme). Mirrors the dock-fold pattern: browser-side
  // localStorage — the theme describes the person's display, not the host.
  const [theme, setThemeState] = useState<ThemeId>(() => readTheme());
  const settingsMenuRef = useRef<HTMLDivElement | null>(null);

  const showImportButton = !hiddenItems.import;
  const showOpenFromPiButton = !hiddenItems.openFromPi;
  const showExportButton = !hiddenItems.export;
  const showSaveButton = hasConfig && !hiddenItems.save;
  const showRevertButton = hasPendingChanges && hasOriginals && !hiddenItems.revert;
  const showDiffButton = hasOriginals && !hiddenItems.diff;
  const showAiChatButton = !hiddenItems.aiChat;
  const showFlashButton = !hiddenItems.flash;

  // Firmware-version status on the toolbar's Flash button, in the Save
  // button's vocabulary (grey = nothing to report OR everything up to
  // date — up-to-date deliberately paints neutral, not the actionable
  // dirty-green; yellow =
  // warning, red = a board is not on the host's Klipper). One boot probe:
  // a passive device scan (canbus_query/lsusb — no flashtool, so the
  // CLEAR_NODE_ID law stays satisfied) feeds detected candidates to the
  // per-target status route; the wizard slice drives the tint from then
  // on, so opening the wizard keeps the button in step with it.
  const firmwareSeverity = useWizardStore((s) =>
    firmwareToolbarSeverity(s.firmwareStatus.klipper.payload, s.firmwareStatus.katapult.payload),
  );
  useEffect(() => {
    if (!showFlashButton) return;
    let cancelled = false;
    void (async () => {
      const scans = await Promise.all([
        api.scanNativeFlashDevices('klipper', undefined, true).catch(() => null),
        api.scanNativeFlashDevices('katapult', undefined, true).catch(() => null),
      ]);
      if (cancelled) return;
      const candidates = firmwareCandidateValuesFromScans(scans);
      const store = useWizardStore.getState();
      await Promise.allSettled([
        store.fetchFirmwareStatus('klipper', candidates),
        store.fetchFirmwareStatus('katapult', candidates),
      ]);
    })();
    return () => {
      cancelled = true;
    };
  }, [showFlashButton]);
  const showComponentButton = Boolean(onToggleAddMenu) && !hiddenItems.component;
  const showMacroButton = Boolean(onOpenMacroDesigner) && !hiddenItems.macro;

  const showFileGroup = showImportButton || showOpenFromPiButton;
  const showProjectGroup =
    showExportButton || showSaveButton || showRevertButton || showDiffButton;
  const showAiGroup = showAiChatButton || showFlashButton;
  const showBuilderGroup = showComponentButton || showMacroButton;

  // Ctrl/Cmd+S asks the toolbar to open the Save dialog — the same action as
  // clicking Save. Honors the button's own visibility: with no config loaded
  // (or Save hidden in the settings menu) the chord does nothing rather than
  // opening a dialog the user couldn't have clicked.
  useEffect(() => {
    if (saveDialogNonce === 0) return;
    if (!showSaveButton) return;
    setShowApply(true);
  }, [saveDialogNonce, showSaveButton]);
  const showAnyOptionalGroup =
    showFileGroup || showProjectGroup || showAiGroup || showBuilderGroup;
  const hasHiddenItems = Object.values(hiddenItems).some(Boolean);

  const queueAiAnalyzeRequest = (prompt: string) => {
    const requestId = typeof window !== 'undefined' && window.crypto && 'randomUUID' in window.crypto
      ? window.crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(16).slice(2)}`;

    setPendingAiRequest({
      id: requestId,
      prompt,
      hiddenFromUser: true,
    });
    // Same rule as the Chat button: in the text view the request lands in the
    // panel; anywhere else it opens the modal.
    if (dockUsable) setShowChatDock(true);
    else setShowChat(true);
  };

  /**
   * One Chat control per surface. In the text view it means "the panel":
   * folded → fold it out; already out → put the caret in the composer.
   * Everywhere else it is the modal it has always been.
   */
  const handleOpenChat = () => {
    if (dockUsable) {
      if (showChatDock) requestComposerFocus();
      else setShowChatDock(true);
      return;
    }
    setShowChat(true);
  };

  const updateVisibilityMenuPosition = () => {
    const rect = settingsButtonRef.current?.getBoundingClientRect();
    if (!rect || typeof window === 'undefined') {
      return;
    }

    const menuWidth = 240;
    setVisibilityMenuPosition({
      top: rect.bottom + 8,
      left: Math.max(16, Math.min(rect.right - menuWidth, window.innerWidth - menuWidth - 16)),
    });
  };

  useEffect(() => {
    if (typeof window === 'undefined') {
      return;
    }
    window.localStorage.setItem(TOOLBAR_VISIBILITY_STORAGE_KEY, JSON.stringify(hiddenItems));
  }, [hiddenItems]);

  useEffect(() => {
    if (!showVisibilityMenu) {
      return undefined;
    }

    updateVisibilityMenuPosition();

    const handlePointerDown = (event: MouseEvent) => {
      const target = event.target as Node;
      if (settingsMenuRef.current?.contains(target) || settingsButtonRef.current?.contains(target)) {
        return;
      }
      setShowVisibilityMenu(false);
    };

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setShowVisibilityMenu(false);
      }
    };

    const handleViewportChange = () => {
      updateVisibilityMenuPosition();
    };

    document.addEventListener('mousedown', handlePointerDown);
    document.addEventListener('keydown', handleKeyDown);
    window.addEventListener('resize', handleViewportChange);
    window.addEventListener('scroll', handleViewportChange, true);

    return () => {
      document.removeEventListener('mousedown', handlePointerDown);
      document.removeEventListener('keydown', handleKeyDown);
      window.removeEventListener('resize', handleViewportChange);
      window.removeEventListener('scroll', handleViewportChange, true);
    };
  }, [showVisibilityMenu]);

  const toggleToolbarItem = (itemId: ToolbarItemId) => {
    setHiddenItems((state) => ({
      ...state,
      [itemId]: !state[itemId],
    }));
  };

  const resetHiddenItems = () => {
    setHiddenItems({ ...defaultHiddenItems });
  };

  const toggleVisibilityMenu = () => {
    if (showVisibilityMenu) {
      setShowVisibilityMenu(false);
      return;
    }

    updateVisibilityMenuPosition();
    setShowVisibilityMenu(true);
  };

  // Compute Save button color based on dirty state, validation, and whether
  // any file's text currently fails to parse (shared with the Apply/Save
  // dialog so both always agree). Findings the user hid via Settings >
  // Validation don't color the button either (parse-fail still does —
  // data-loss guard, not a finding).
  const saveButtonClass = getSaveButtonClass(isConfigDirty, filterValidationMap(validation, visibility), hasTextParseError);
  return (
    <div className="flex items-center gap-2 min-w-max">
      {/* Import */}
      {showImportButton && (
        <button
          onClick={() => setShowImport(true)}
          className="flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-medium bg-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] hover:bg-[var(--color-accent)] hover:text-[var(--color-on-accent)] transition-colors"
        >
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
            <path d="M2 10v3a1 1 0 001 1h10a1 1 0 001-1v-3M8 2v9M5 8l3 3 3-3" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"/>
          </svg>
          {TOOLBAR_ITEM_LABELS.import}
        </button>
      )}

      {/* Open from Host */}
      {showOpenFromPiButton && (
        <button
          onClick={() => setShowOpenFromPi(true)}
          className="flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-medium bg-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] hover:bg-[var(--color-accent)] hover:text-[var(--color-on-accent)] transition-colors"
        >
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
            <path d="M2 4a1 1 0 011-1h3l1.5 1.5h5.5a1 1 0 011 1V12a1 1 0 01-1 1H3a1 1 0 01-1-1V4z" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"/>
          </svg>
          {TOOLBAR_ITEM_LABELS.openFromPi}
        </button>
      )}

      {/* Divider */}
      {showFileGroup && (showProjectGroup || showAiGroup || showBuilderGroup) && (
        <div className="w-px h-5 bg-[var(--color-bg-tertiary)]" />
      )}

      {/* Export */}
      {showExportButton && (
        <button
          onClick={() => setShowExport(true)}
          className="flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-medium bg-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] hover:bg-[var(--color-accent)] hover:text-[var(--color-on-accent)] transition-colors"
        >
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
            <path d="M2 10v3a1 1 0 001 1h10a1 1 0 001-1v-3M8 11V2M5 5l3-3 3 3" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"/>
          </svg>
          {TOOLBAR_ITEM_LABELS.export}
        </button>
      )}

      {/* Save to Host */}
      {showSaveButton && (
        <button
          onClick={() => setShowApply(true)}
          title="Save to Host (Ctrl+S)"
          className={`flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-medium transition-colors ${saveButtonClass}`}
        >
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
            <path d="M3 8l3.5 3.5L13 4" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"/>
          </svg>
          {TOOLBAR_ITEM_LABELS.save}
        </button>
      )}

      {/* Revert Changes (only when originals exist) */}
      {showRevertButton && (
        <button
          onClick={() => setShowRevert(true)}
          className="flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-medium bg-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] hover:bg-[var(--color-accent)] hover:text-[var(--color-on-accent)] transition-colors"
        >
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
            <path d="M3 6h7a3 3 0 010 6H8" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"/>
            <path d="M6 3L3 6l3 3" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"/>
          </svg>
          {TOOLBAR_ITEM_LABELS.revert}
        </button>
      )}

      {/* Diff */}
      {showDiffButton && (
        <button
          onClick={() => setShowDiff(true)}
          className="flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-medium bg-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] hover:bg-[var(--color-accent)] hover:text-[var(--color-on-accent)] transition-colors"
        >
          {/* Two nodes with converging arrows: comparing two versions of the config.
              16px box + strokeWidth 1.3 => 1.3px rendered stroke, matching the 14px/1.5
              neighbors exactly (they shrink 1.5 -> 1.31 at their smaller box). */}
          <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
            <circle cx="4.2" cy="4.2" r="1.8" stroke="currentColor" strokeWidth="1.3"/>
            <circle cx="11.8" cy="11.8" r="1.8" stroke="currentColor" strokeWidth="1.3"/>
            <path d="M4.2 6.0v5.8h4.2" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" strokeLinejoin="round"/>
            <path d="M6.7 9.6l2.2 2.2-2.2 2.2" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" strokeLinejoin="round"/>
            <path d="M11.8 10.0V4.2H7.6" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" strokeLinejoin="round"/>
            <path d="M9.3 2l-2.2 2.2 2.2 2.2" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" strokeLinejoin="round"/>
          </svg>
          {TOOLBAR_ITEM_LABELS.diff}
        </button>
      )}

      {/* Divider */}
      {showProjectGroup && (showAiGroup || showBuilderGroup) && (
        <div className="w-px h-5 bg-[var(--color-bg-tertiary)]" />
      )}

      {/* AI Chat */}
      {showAiChatButton && (
        <button
          onClick={handleOpenChat}
          className={`flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-medium transition-colors ${
            chatStatusActive(chatStatus)
              ? chatStatusButtonClass(chatStatus)
              : 'bg-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] hover:bg-[var(--color-accent)] hover:text-[var(--color-on-accent)]'
          }`}
          title={chatStatusTitle(chatStatus, 'AI Chat')}
        >
          <ChatBubbleIcon />
          {TOOLBAR_ITEM_LABELS.aiChat}
        </button>
      )}

      {/* Flash */}
      {showFlashButton && (
        <button
          onClick={() => setShowFlash(true)}
          className={`flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition-colors ${getFirmwareStatusButtonClass(firmwareSeverity)}`}
        >
          {/* Firmware flash: lightning bolt. The previous glyph (staggered wire
              traces) read as a near-duplicate of the Text View toggle's
              three-lines icon at 14px; the bolt is firmware-flash vocabulary
              and the only diagonal silhouette in the toolbar. */}
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden>
            <path d="M9 2L4.5 9.5h3L7 14l4.5-7.5h-3L9 2z" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"/>
          </svg>
          {TOOLBAR_ITEM_LABELS.flash}
        </button>
      )}

      {/* Divider */}
      {showAiGroup && showBuilderGroup && (
        <div className="w-px h-5 bg-[var(--color-bg-tertiary)]" />
      )}
      
      {/* + Component */}
      {showComponentButton && (
        <button
          onClick={onToggleAddMenu}
          className="flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-medium bg-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] hover:bg-[var(--color-accent)] hover:text-[var(--color-on-accent)] transition-colors"
        >
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
            <path d="M8 3v10M3 8h10" stroke="currentColor" strokeWidth="2" strokeLinecap="round"/>
          </svg>
          {TOOLBAR_ITEM_LABELS.component}
        </button>
      )}

      {showMacroButton && (
        <button
          onClick={onOpenMacroDesigner}
          className="flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-medium bg-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] hover:bg-[var(--color-accent)] hover:text-[var(--color-on-accent)] transition-colors"
        >
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
            <path d="M8 3v10M3 8h10" stroke="currentColor" strokeWidth="2" strokeLinecap="round"/>
          </svg>
          {TOOLBAR_ITEM_LABELS.macro}
        </button>
      )}

      {/* Divider */}
      {showAnyOptionalGroup && <div className="w-px h-5 bg-[var(--color-bg-tertiary)]" />}

      {/* Toggle text/graph view */}
      <button
        onClick={onToggleTextView}
        className={`flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-medium transition-colors ${
          showTextView
            ? 'bg-[var(--color-accent)] text-[var(--color-on-accent)]'
            : 'bg-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] hover:bg-[var(--color-accent)] hover:text-[var(--color-on-accent)]'
        }`}
      >
        {showTextView ? (
          <>
            <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
              <circle cx="4" cy="4" r="2" stroke="currentColor" strokeWidth="1.5"/>
              <circle cx="12" cy="12" r="2" stroke="currentColor" strokeWidth="1.5"/>
              <path d="M6 4h4l-4 8h4" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"/>
            </svg>
            Graph View
          </>
        ) : (
          <>
            <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
              <path d="M3 4h10M3 8h7M3 12h10" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"/>
            </svg>
            Text View
          </>
        )}
      </button>

      <button
        ref={settingsButtonRef}
        type="button"
        onClick={toggleVisibilityMenu}
        aria-label="Settings"
        aria-haspopup="dialog"
        aria-expanded={showVisibilityMenu}
        className={`flex items-center justify-center p-1.5 rounded-md transition-colors ${
          showVisibilityMenu
            ? 'bg-[var(--color-accent)] text-[var(--color-on-accent)]'
            : 'bg-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] hover:bg-[var(--color-accent)] hover:text-[var(--color-on-accent)]'
        }`}
      >
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none">
          <circle cx="12" cy="12" r="3" stroke="currentColor" strokeWidth="1.5"/>
          <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-2 2 2 2 0 0 1-2-2v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83 0 2 2 0 0 1 0-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1-2-2 2 2 0 0 1 2-2h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 2.83 0l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 2-2 2 2 0 0 1 2 2v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 0 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 2 2 2 2 0 0 1-2 2h-.09a1.65 1.65 0 0 0-1.51 1z" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"/>
        </svg>
      </button>

      {visibilityMenuMotion.mounted && (
        <div
          ref={settingsMenuRef}
          className="kl-menu fixed z-50 w-60 max-h-[calc(100vh-64px)] overflow-y-auto rounded-xl border border-[var(--color-bg-tertiary)] bg-[var(--color-bg-secondary)] shadow-2xl shadow-black/30"
          style={{ top: visibilityMenuPosition.top, left: visibilityMenuPosition.left, ...visibilityMenuMotion.vars }}
          data-phase={visibilityMenuMotion.phase}
          inert={visibilityMenuMotion.phase === 'closing'}
        >
          <div className="px-3 py-2 border-b border-[var(--color-bg-tertiary)]">
            <p className="text-xs font-semibold text-[var(--color-text-primary)]">Settings</p>
          </div>

          {/* Appearance: color theme + top bar item visibility (theme: utils/theme.ts + index.css) */}
          <div className="p-2">
            <p className="px-2 pt-1 text-[11px] font-semibold text-[var(--color-text-secondary)] uppercase tracking-wide">
              Appearance
            </p>
            <div className="flex gap-1 px-1 pt-1">
              {(Object.keys(THEME_LABELS) as ThemeId[]).map((id) => (
                <button
                  key={id}
                  type="button"
                  aria-pressed={theme === id}
                  onClick={() => { setTheme(id); setThemeState(id); }}
                  className={`flex-1 px-2 py-1.5 rounded-lg text-xs font-medium transition-colors ${
                    theme === id
                      ? 'bg-[var(--color-accent)] text-[var(--color-on-accent)]'
                      : 'border border-[var(--color-bg-tertiary)] text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-primary)] hover:text-[var(--color-text-primary)]'
                  }`}
                >
                  {THEME_LABELS[id]}
                </button>
              ))}
            </div>
            <div className="flex items-center justify-between gap-2 px-2 pt-2">
              <p className="text-[11px] font-semibold text-[var(--color-text-secondary)] uppercase tracking-wide">
                Top bar items
              </p>
              {hasHiddenItems && (
                <button
                  type="button"
                  onClick={resetHiddenItems}
                  className="text-[11px] px-2 py-1 rounded bg-[var(--color-bg-primary)] text-[var(--color-text-secondary)] hover:text-[var(--color-text-primary)] transition-colors"
                >
                  Reset
                </button>
              )}
            </div>
            <div className="mt-1 space-y-1">
              {toolbarVisibilityOptions.map((item) => {
                const isVisible = !hiddenItems[item.id];

                return (
                  <label
                    key={item.id}
                    className="flex items-center justify-between gap-3 px-2 py-1.5 rounded-lg cursor-pointer hover:bg-[var(--color-bg-primary)] transition-colors"
                  >
                    <span className="text-xs text-[var(--color-text-primary)]">{item.label}</span>
                    <span
                      className={`flex h-4 w-4 items-center justify-center rounded border transition-colors ${
                        isVisible
                          ? 'border-[var(--color-accent)] bg-[var(--color-accent)] text-[var(--color-on-accent)]'
                          : 'border-[var(--color-bg-tertiary)] bg-[var(--color-bg-primary)] text-transparent'
                      }`}
                    >
                      <svg width="10" height="10" viewBox="0 0 10 10" fill="none">
                        <path d="M2 5.25L4.1 7.35 8 3.45" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
                      </svg>
                    </span>
                    <input
                      type="checkbox"
                      className="sr-only"
                      checked={isVisible}
                      onChange={() => toggleToolbarItem(item.id)}
                    />
                  </label>
                );
              })}
            </div>
          </div>

          {/* Validation display settings */}
          <div className="border-t border-[var(--color-bg-tertiary)] p-2 space-y-1">
            <p className="px-2 pt-1 text-[11px] font-semibold text-[var(--color-text-secondary)] uppercase tracking-wide">
              Validation
            </p>
            <label className="flex items-center justify-between gap-3 px-2 py-1.5 rounded-lg cursor-pointer hover:bg-[var(--color-bg-primary)] transition-colors">
              <span className="text-xs text-[var(--color-text-primary)]">Config validation</span>
              {/* Enable toggle (slider) — distinct from the severity checkboxes */}
              <span
                role="switch"
                aria-checked={validationSettings.enabled}
                className={`relative inline-flex h-4.5 w-8 shrink-0 items-center rounded-full border transition-colors ${
                  validationSettings.enabled
                    ? 'border-[var(--color-accent)] bg-[var(--color-accent)]'
                    : 'border-[var(--color-bg-tertiary)] bg-[var(--color-bg-primary)]'
                }`}
              >
                <span
                  className={`inline-block h-3 w-3 transform rounded-full shadow transition-transform ${
                    validationSettings.enabled ? 'translate-x-4' : 'translate-x-0.5'
                  }`}
                  style={{ backgroundColor: validationSettings.enabled ? 'var(--color-bg-primary)' : 'var(--color-text-secondary)' }}
                />
              </span>
              <input
                type="checkbox"
                className="sr-only"
                checked={validationSettings.enabled}
                onChange={(e) => validationSettings.setEnabled(e.target.checked)}
              />
            </label>
            {validationSettings.enabled && (
              <>
                {([
                  { label: 'Info', value: validationSettings.showInfo, set: validationSettings.setShowInfo },
                  { label: 'Warnings', value: validationSettings.showWarning, set: validationSettings.setShowWarning },
                  { label: 'Errors', value: validationSettings.showError, set: validationSettings.setShowError },
                ] as Array<{ label: string; value: boolean; set: (v: boolean) => void }>).map((item) => (
                  <label
                    key={item.label}
                    className="flex items-center justify-between gap-3 px-2 py-1.5 rounded-lg cursor-pointer hover:bg-[var(--color-bg-primary)] transition-colors"
                  >
                    <span className="text-xs text-[var(--color-text-primary)]">{item.label}</span>
                    <span
                      className={`flex h-4 w-4 items-center justify-center rounded border transition-colors ${
                        item.value
                          ? 'border-[var(--color-accent)] bg-[var(--color-accent)] text-[var(--color-on-accent)]'
                          : 'border-[var(--color-bg-tertiary)] bg-[var(--color-bg-primary)] text-transparent'
                      }`}
                    >
                      <svg width="10" height="10" viewBox="0 0 10 10" fill="none">
                        <path d="M2 5.25L4.1 7.35 8 3.45" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
                      </svg>
                    </span>
                    <input
                      type="checkbox"
                      className="sr-only"
                      checked={item.value}
                      onChange={(e) => item.set(e.target.checked)}
                    />
                  </label>
                ))}
                <button
                  type="button"
                  onClick={() => {
                    setShowVisibilityMenu(false);
                    setShowAcknowledgements(true);
                  }}
                  className="mt-1 w-full flex items-center justify-center gap-1.5 px-2 py-1.5 rounded-lg text-xs font-medium bg-[var(--color-warning)] text-[var(--color-on-warning)] hover:opacity-90 transition-opacity"
                >
                  <svg width="12" height="12" viewBox="0 0 16 16" fill="none">
                    <path d="M8 1.5L15 14H1L8 1.5z" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" />
                    <path d="M8 6.5v3.5M8 12v.5" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
                  </svg>
                  Acknowledgements
                </button>
              </>
            )}
          </div>

          {/* Security (feature/security-work): server-side API tokens */}
          <div className="border-t border-[var(--color-bg-tertiary)] p-2">
            <p className="px-2 pt-1 text-[11px] font-semibold text-[var(--color-text-secondary)] uppercase tracking-wide">
              Security
            </p>
            <button
              type="button"
              onClick={() => {
                setShowVisibilityMenu(false);
                setShowApiAccess(true);
              }}
              className="mt-1 w-full flex items-center justify-center gap-1.5 px-2 py-1.5 rounded-lg text-xs font-medium border border-[var(--color-bg-tertiary)] text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-primary)] hover:text-[var(--color-text-primary)] transition-colors"
            >
              Manage Keys
            </button>
          </div>
        </div>
      )}

      {/* Dialogs */}
      {importDlg.mounted && <ImportDialog motion={importDlg} onClose={() => setShowImport(false)} />}
      {exportDlg.mounted && <ExportDialog motion={exportDlg} onClose={() => setShowExport(false)} onShowTextView={onShowTextView} />}
      {diffDlg.mounted && <DiffDialog motion={diffDlg} onClose={() => setShowDiff(false)} />}
      {openFromPiDlg.mounted && <OpenFromPiDialog motion={openFromPiDlg} onClose={() => setShowOpenFromPi(false)} />}
      {applyDlg.mounted && (
        <ApplyDialog
          motion={applyDlg}
          onClose={() => setShowApply(false)}
          canAnalyzeWithAi={aiConfigured && showAiChatButton}
          onAnalyzeWithAi={queueAiAnalyzeRequest}
          onShowTextView={onShowTextView}
        />
      )}
      {firmwareDlg.mounted && <FlashWizardDialog motion={firmwareDlg} onClose={() => setShowFlash(false)} />}
      {revertDlg.mounted && <RevertDialog motion={revertDlg} onClose={() => setShowRevert(false)} />}
      {ackDlg.mounted && <AcknowledgementsDialog motion={ackDlg} onClose={() => setShowAcknowledgements(false)} />}
      {apiAccessDlg.mounted && <ApiAccessDialog motion={apiAccessDlg} onClose={() => setShowApiAccess(false)} />}
      {/* ChatDialog stays mounted when closed so an in-flight request keeps
          running; `open` hides/shows the overlay. In the text view the same
          instance renders as the docked column instead of an overlay. */}
      <ChatDialog
        open={showChat}
        variant={dockUsable ? 'dock' : 'modal'}
        onShowTextView={onShowTextView}
        onClose={() => {
          setShowChat(false);
          setPendingAiRequest(null);
        }}
        pendingRequest={pendingAiRequest}
        onPendingRequestHandled={() => setPendingAiRequest(null)}
      />
    </div>
  );
}
