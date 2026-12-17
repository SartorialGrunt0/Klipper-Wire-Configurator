/**
 * FlashFieldEditor — the menuconfig field editor lifted VERBATIM from
 * FirmwareDialog's left panel (guided-wizard extraction; the dialog was
 * retired on the same branch, so this is the single source). Grouped
 * sections, bool/choice/tristate/string controls, lazy HelpPopover —
 * markup identical to the original, callbacks injected.
 */
import type { NativeFlashField } from '../../services/api';
import { groupedFields } from '../../utils/flashPanel';
import HelpPopover from './HelpPopover';

export default function FlashFieldEditor({
  fields,
  onFieldChange,
  onFieldBlur,
  fetchFieldHelp,
  emptyMessage = 'No visible menuconfig options are available for the current selection.',
}: {
  fields: NativeFlashField[];
  onFieldChange: (fieldId: string, value: string, previewImmediately: boolean) => void;
  onFieldBlur: () => void;
  fetchFieldHelp: (fieldId: string) => Promise<string>;
  emptyMessage?: string;
}) {
  const fieldGroups = groupedFields(fields);
  if (fieldGroups.size === 0) {
    return (
      <div className="rounded-xl border border-[var(--color-bg-tertiary)] p-4 text-sm text-[var(--color-text-secondary)]">
        {emptyMessage}
      </div>
    );
  }
  return (
    <div className="space-y-4">
      {Array.from(fieldGroups.entries()).map(([groupName, groupFields]) => (
        <section key={groupName} className="overflow-hidden rounded-xl border border-[var(--color-bg-tertiary)]">
          <div className="border-b border-[var(--color-bg-tertiary)] bg-[var(--color-bg-primary)]/70 px-4 py-3">
            <h3 className="text-sm font-semibold text-[var(--color-text-primary)]">{groupName}</h3>
          </div>
          <div className="divide-y divide-[var(--color-bg-tertiary)]">
            {groupFields.map((field) => (
              <div key={field.id} className="space-y-2 px-4 py-3">
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2">
                      <p className="text-sm font-medium text-[var(--color-text-primary)]">{field.prompt}</p>
                      <HelpPopover text={field.help} lazyFetch={() => fetchFieldHelp(field.id)} />
                    </div>
                    {field.symbol && (
                      <p className="mt-1 text-[10px] font-mono text-[var(--color-text-secondary)]">{field.symbol}</p>
                    )}
                  </div>

                  {field.kind === 'bool' ? (
                    <label className="inline-flex shrink-0 cursor-pointer items-center gap-2 text-xs text-[var(--color-text-secondary)]">
                      <input
                        type="checkbox"
                        checked={field.value === 'y'}
                        onChange={(event) => onFieldChange(field.id, event.target.checked ? 'y' : 'n', true)}
                        className="rounded"
                      />
                      {field.value === 'y' ? 'Enabled' : 'Disabled'}
                    </label>
                  ) : field.kind === 'choice' ? (
                    <select
                      value={field.value}
                      onChange={(event) => onFieldChange(field.id, event.target.value, true)}
                      className="w-64 shrink-0 rounded-md border border-[var(--color-bg-tertiary)] bg-[var(--color-bg-primary)] px-2 py-1.5 text-xs text-[var(--color-text-primary)]"
                    >
                      <option value="">Select an option</option>
                      {(field.options || []).map((option) => (
                        <option key={option.symbol} value={option.symbol}>
                          {option.prompt}
                        </option>
                      ))}
                    </select>
                  ) : field.kind === 'tristate' ? (
                    <select
                      value={field.value}
                      onChange={(event) => onFieldChange(field.id, event.target.value, true)}
                      className="w-28 shrink-0 rounded-md border border-[var(--color-bg-tertiary)] bg-[var(--color-bg-primary)] px-2 py-1.5 text-xs text-[var(--color-text-primary)]"
                    >
                      {(field.assignable.length > 0 ? field.assignable : ['n', 'm', 'y']).map((value) => (
                        <option key={value} value={value}>
                          {value}
                        </option>
                      ))}
                    </select>
                  ) : (
                    <input
                      type="text"
                      value={field.value}
                      onChange={(event) => onFieldChange(field.id, event.target.value, false)}
                      onBlur={onFieldBlur}
                      onKeyDown={(event) => {
                        if (event.key === 'Enter') {
                          event.currentTarget.blur();
                        }
                      }}
                      className="w-64 shrink-0 rounded-md border border-[var(--color-bg-tertiary)] bg-[var(--color-bg-primary)] px-2 py-1.5 text-xs font-mono text-[var(--color-text-primary)]"
                    />
                  )}
                </div>
              </div>
            ))}
          </div>
        </section>
      ))}
    </div>
  );
}
