/**
 * Composer reference chips + @-mention sources extracted verbatim from
 * ChatDialog (LF-F7, move-only): the chip builder, the attached-chips memo,
 * the file/section/param mention-source memo and the match/accept handlers.
 * State stays in the dialog and is passed in; memo bodies and dependency
 * arrays are unchanged.
 */
import { useCallback, useMemo } from 'react';
import { useChatReferenceStore } from '../stores/chatReferenceStore';
import { mentionMatches, nodeToReference, referenceLabel, type ChatReference, type MentionSource } from '../utils/chatReferences';
import type { ChatReferenceChip } from '../components/dialogs/ChatInputBar';
import type { ConfigFile } from '../types/config';

interface UseChatMentionsParams {
  activeFile: string;
  configFiles: Record<string, ConfigFile>;
  loadedConfigFilenames: string[];
  pinnedReferences: ChatReference[];
  previewReference: ChatReference | null;
  selectionReference: ChatReference | null;
}

export function useChatMentions({
  activeFile,
  configFiles,
  loadedConfigFilenames,
  pinnedReferences,
  previewReference,
  selectionReference,
}: UseChatMentionsParams) {
  // ── Composer reference chips ────────────────────────────────────
  // Three sources, in a fixed order: pinned (sent), the single transient
  // preview (NOT sent until `+` promotes it), and the live editor selection
  // (sent). The chip carries the reference and nothing else — the severity
  // badge that used to ride along was noise on a pill whose whole job is
  // "this is what I am pointing at" (Cliff, 2026-10-04).
  const chipFor = useCallback(
    (reference: ChatReference, role: ChatReferenceChip['role']): ChatReferenceChip => ({
      id: reference.id,
      label: referenceLabel(reference),
      kind: reference.kind,
      role,
    }),
    [],
  );
  
  const attachedReferenceChips = useMemo<ChatReferenceChip[]>(() => {
    const chips = pinnedReferences.map((reference) => chipFor(reference, 'pinned'));
    if (previewReference) chips.push(chipFor(previewReference, 'preview'));
    if (selectionReference) chips.push(chipFor(selectionReference, 'selection'));
    return chips;
  }, [pinnedReferences, previewReference, selectionReference, chipFor]);
  
  // ── @-mention sources ───────────────────────────────────────────
  // Project files first, then the active file's sections and their params —
  // the three things a Klipper question is ever about.
  const mentionSources = useMemo<MentionSource[]>(() => {
    const sources: MentionSource[] = loadedConfigFilenames.map((file) => ({
      kind: 'file' as const,
      file,
      label: file,
    }));
    const active = activeFile ? configFiles[activeFile] : undefined;
    if (activeFile && active) {
      for (const section of active.sections) {
        sources.push({
          kind: 'section',
          file: activeFile,
          label: section.full_header,
          section: section.full_header,
          line: section.line_number,
        });
        for (const param of section.params) {
          sources.push({
            kind: 'param',
            file: activeFile,
            label: param.key,
            section: section.full_header,
          });
        }
      }
    }
    return sources;
  }, [loadedConfigFilenames, configFiles, activeFile]);
  
  const mentionSourceMatches = useCallback(
    (query: string) => mentionMatches(query, mentionSources),
    [mentionSources],
  );
  
  const acceptMention = useCallback((source: MentionSource) => {
    const reference = nodeToReference({
      kind: source.kind,
      id: `${source.kind}:${source.file}:${source.label}`,
      label: source.label,
      file: source.file,
      section: source.section,
      line: source.line,
    });
    if (reference) useChatReferenceStore.getState().addPinned(reference);
  }, []);

  return { attachedReferenceChips, mentionSourceMatches, acceptMention };
}
