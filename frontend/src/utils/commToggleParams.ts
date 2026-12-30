import type { ConfigParam, CommunicationType } from '../types/config';

export type ParamLike = Pick<ConfigParam, 'key' | 'is_commented_out'>;
export type CommType = CommunicationType;

/** Pure ops for the Communication Link panel: which MCU param keys to toggle-comment on a comm-type
 *  switch (#76 fix 3 = restart_method joins the CAN-commented set; everything else replicates the
 *  SHIPPED SettingsPanel loop, extracted so it is testable without jsdom).
 *  Note: the loop's own comment at SettingsPanel.tsx:900-903 says "restore the FIRST commented one";
 *  the shipped code restores EVERY commented serial/baud when none is active — replicate the CODE,
 *  not the comment (changing which serials reactivate is a behavior change this task does not make).
 *  Two passes because restart_method's restore depends on serial-family liveness AFTER pass 1. */
export function commToggleOps(params: ParamLike[], type: CommType): string[] {
  const wantCan = type === 'canbus';
  const wantSerial = !wantCan;
  const serialInactive = (ps: ParamLike[]) =>
    !ps.some((p) => (p.key === 'serial' || p.key === 'baud') && !p.is_commented_out);
  const ops: string[] = [];
  let restoredSerialLine = false;
  for (const p of params) {
    if (p.key === '_comment_') continue;
    if (p.key === 'canbus_uuid' || p.key === 'canbus_interface') {
      if (wantCan && p.is_commented_out) ops.push(p.key);
      else if (wantSerial && !p.is_commented_out) ops.push(p.key);
    } else if (p.key === 'serial' || p.key === 'baud') {
      if (wantCan && !p.is_commented_out) ops.push(p.key);
      else if (wantSerial && serialInactive(params) && p.is_commented_out) { ops.push(p.key); restoredSerialLine = true; }
    }
  }
  for (const p of params) {          // pass 2: RM verdict AFTER serial decisions
    if (p.key !== 'restart_method') continue;
    if (wantCan && !p.is_commented_out) ops.push(p.key);
    else if (wantSerial && p.is_commented_out && (!serialInactive(params) || restoredSerialLine)) ops.push(p.key);
  }
  return ops;
}
