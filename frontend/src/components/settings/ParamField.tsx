import type { ConfigParam, ParamSchema } from '../../types/config';
import DevicePicker, { DEVICE_PARAM_MAP } from './DevicePicker';

export default function ParamField({
  param,
  schema,
  pinConflict,
  onChange,
  onCommit,
  onRemove,
  isMcuParam,
  commType,
}: {
  param: ConfigParam;
  schema?: ParamSchema;
  pinConflict?: string | null;
  onChange: (value: string) => void;
  onCommit?: () => void;
  onRemove: () => void;
  isMcuParam?: boolean;
  commType?: string;
}) {
  const isRequired = schema?.required ?? false;
  const hasError = isRequired && !param.value.trim();
  const hasWarning = !!pinConflict;
  const inputBorderClass = hasError
    ? 'border-[var(--color-error)]'
    : hasWarning
      ? 'border-[var(--color-warning)]'
      : 'border-[var(--color-bg-tertiary)]';

  return (
    <div className="group">
      <div className="flex items-center justify-between mb-1">
        <label className="text-xs font-medium text-[var(--color-text-secondary)] flex items-center gap-1">
          {param.key}
          {isRequired && <span className="text-[var(--color-danger-text)]">*</span>}
          {schema?.unit && (
            <span className="text-[10px] opacity-50">({schema.unit})</span>
          )}
        </label>
        {!isRequired && (
          <button
            onClick={onRemove}
            className="opacity-0 group-hover:opacity-100 text-[10px] text-[var(--color-danger-text)] hover:text-[var(--color-danger-text-soft)] transition-opacity"
          >
            ✕
          </button>
        )}
      </div>

      {/* Render appropriate input based on type */}
      {schema?.type === 'enum' && schema.enum_values.length > 0 ? (
        <select
          value={param.value}
          onChange={(e) => onChange(e.target.value)}
          onBlur={onCommit}
          className={`w-full px-2 py-1.5 rounded text-xs bg-[var(--color-bg-primary)] border text-[var(--color-text-primary)] focus:outline-none focus:ring-1 focus:ring-[var(--color-accent)] ${inputBorderClass}`}
        >
          <option value="">-- Select --</option>
          {schema.enum_values.map((v) => (
            <option key={v} value={v}>
              {v}
            </option>
          ))}
        </select>
      ) : schema?.type === 'bool' ? (
        <select
          value={param.value.toLowerCase()}
          onChange={(e) => onChange(e.target.value)}
          onBlur={onCommit}
          className="w-full px-2 py-1.5 rounded text-xs bg-[var(--color-bg-primary)] border border-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] focus:outline-none focus:ring-1 focus:ring-[var(--color-accent)]"
        >
          <option value="true">True</option>
          <option value="false">False</option>
        </select>
      ) : schema?.type === 'multi_line' ? (
        <textarea
          value={param.value}
          onChange={(e) => onChange(e.target.value)}
          onBlur={onCommit}
          rows={4}
          className={`w-full px-2 py-1.5 rounded text-xs font-mono bg-[var(--color-bg-primary)] border text-[var(--color-text-primary)] focus:outline-none focus:ring-1 focus:ring-[var(--color-accent)] resize-y ${inputBorderClass}`}
        />
      ) : (
        <input
          type="text"
          value={param.value}
          onChange={(e) => onChange(e.target.value)}
          onBlur={onCommit}
          placeholder={schema?.default || ''}
          className={`w-full px-2 py-1.5 rounded text-xs bg-[var(--color-bg-primary)] border text-[var(--color-text-primary)] focus:outline-none focus:ring-1 focus:ring-[var(--color-accent)] ${inputBorderClass}`}
        />
      )}

      {/* Description tooltip */}
      {schema?.description && (
        <p className="text-[10px] text-[var(--color-text-secondary)] opacity-50 mt-0.5">
          {schema.description}
          {schema.default && ` (default: ${schema.default})`}
        </p>
      )}

      {/* Pin conflict warning */}
      {pinConflict && (
        <p className="text-[10px] text-[var(--color-warning-text)] mt-0.5">
          ⚠ {pinConflict}
        </p>
      )}

      {/* Device picker for MCU serial/CAN/UART params */}
      {isMcuParam && param.key in DEVICE_PARAM_MAP && (
        <DevicePicker paramKey={param.key} currentValue={param.value} onSelect={onChange} commType={commType} />
      )}
    </div>
  );
}
