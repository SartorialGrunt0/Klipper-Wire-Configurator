import type { ConfigParam, ParamSchema } from '../types/config';

/**
 * Required params of a fresh section as PRESENT-BUT-EMPTY params (#74).
 *
 * The add-menu hands the new section real fields at click time so the
 * validator reports "Empty value for 'sensor_pin'" ANCHORED TO A LINE instead
 * of a location-less "missing" finding: a param that exists in the model
 * reaches a line, a param that is merely absent cannot.
 *
 * Values are deliberately `''` — do NOT default-fill. A schema default that
 * is silently written into the config is a value the user never chose, and it
 * hides the very finding materialization exists to surface.
 *
 * Intentionally pure: schema in, params out. Callers (AddMenu) own the
 * section payload; the file-text half of #74 ships separately in T10.
 */
export function requiredEmptyParams(
  schema: { params?: ParamSchema[] } | undefined,
): ConfigParam[] {
  return (schema?.params ?? [])
    .filter((p) => p.required)
    .map((p) => ({
      key: p.name,
      value: '',
      is_commented_out: false,
      comment: '',
    }));
}
