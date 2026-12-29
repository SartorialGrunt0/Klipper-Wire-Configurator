import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { commToggleOps, type CommType, type ParamLike } from '../commToggleParams';

/**
 * Pure decision logic behind the Communication Link panel's comm-type toggle
 * (SettingsPanel onClick, #76 fix 3). The panel applies each returned key
 * through its existing `toggleParamCommented` call, and that store action
 * flips EVERY param sharing the key (configStore.ts:478-483) — so `applyType`
 * mirrors exactly what the UI does: compute the ops from the click-time
 * snapshot, then toggle all params of each op key in order.
 */
const P = (key: string, commented = false): ParamLike => ({ key, is_commented_out: commented });

function applyType(params: ParamLike[], type: CommType): ParamLike[] {
  const next = params.map((p) => ({ ...p }));
  for (const key of commToggleOps(next, type)) {
    for (const p of next) if (p.key === key) p.is_commented_out = !p.is_commented_out;
  }
  return next;
}

const activeKeys = (params: ParamLike[]) =>
  params.filter((p) => !p.is_commented_out).map((p) => p.key).sort();

describe('commToggleOps — comm-type toggle param ops (#76)', () => {
  it('C1 to CAN comments serial, baud AND restart_method (order-independent)', () => {
    const usb = [P('serial'), P('baud'), P('restart_method'), P('canbus_uuid', true), P('_comment_')];
    const ops = commToggleOps(usb, 'canbus');
    for (const key of ['serial', 'baud', 'restart_method', 'canbus_uuid']) expect(ops).toContain(key);
    expect(ops).not.toContain('_comment_');
    const applied = applyType(usb, 'canbus');
    for (const key of ['serial', 'baud', 'restart_method']) {
      expect(applied.filter((p) => p.key === key).every((p) => p.is_commented_out), key).toBe(true);
    }
    expect(applied.find((p) => p.key === 'canbus_uuid')?.is_commented_out).toBe(false);
    // the _comment_ marker is never an op and never flips
    expect(applied.find((p) => p.key === '_comment_')?.is_commented_out).toBe(false);
    // params-array order never changes the resulting state
    const permuted = [P('restart_method'), P('_comment_'), P('baud'), P('canbus_uuid', true), P('serial')];
    expect(applyType(permuted, 'canbus')).toEqual([
      P('restart_method', true), P('_comment_'), P('baud', true), P('canbus_uuid'), P('serial', true),
    ]);
  });

  it('C2 back to USB restores the commented serial+baud and restart_method (shipped all-restore semantics)', () => {
    const can = [P('canbus_uuid'), P('canbus_interface'), P('serial', true), P('baud', true), P('restart_method', true)];
    const applied = applyType(can, 'usb');
    // EVERY commented serial/baud comes back (the shipped code restores all of
    // them when none is active — its inline "first one only" comment is stale).
    expect(activeKeys(applied)).toEqual(['restart_method', 'serial', 'baud'].sort());
    // canbus lines go quiet on the way back to the serial family
    expect(applied.filter((p) => p.key.startsWith('canbus_')).every((p) => p.is_commented_out)).toBe(true);
  });

  it('C3 USB->CAN->USB round-trip lands exactly on the original param states', () => {
    const usbHealthy = [P('serial'), P('baud'), P('restart_method'), P('canbus_uuid', true)];
    const canState = applyType(usbHealthy, 'canbus');
    // the CAN leg must truly comment restart_method (a CAN MCU with an active
    // restart_method startup-fails, #76) — not just leave it untouched
    expect(canState.find((p) => p.key === 'restart_method')?.is_commented_out).toBe(true);
    expect(canState.find((p) => p.key === 'serial')?.is_commented_out).toBe(true);
    expect(canState.find((p) => p.key === 'canbus_uuid')?.is_commented_out).toBe(false);
    expect(applyType(canState, 'usb')).toEqual(usbHealthy);
  });

  it('C4 CAN->CAN is a no-op', () => {
    const can = [P('canbus_uuid'), P('canbus_interface'), P('serial', true), P('baud', true), P('restart_method', true)];
    expect(commToggleOps(can, 'canbus')).toEqual([]);
    expect(applyType(can, 'canbus')).toEqual(can);
  });

  it('C5 healthy USB->USB is a no-op (restart_method untouched — legal for serial MCUs)', () => {
    const usbHealthy = [P('serial'), P('baud'), P('restart_method'), P('canbus_uuid', true)];
    expect(commToggleOps(usbHealthy, 'usb')).toEqual([]);
    expect(applyType(usbHealthy, 'uart')).toEqual(usbHealthy);
  });

  it('C6 params-array order never matters (restart_method listed before serial still restores)', () => {
    // restart_method FIRST: its restore verdict must still see the serial
    // decisions even though the serial lines are decided after it in the array.
    const rmFirst = [P('restart_method', true), P('serial', true), P('baud', true), P('canbus_uuid'), P('canbus_interface')];
    const rmLast = [P('canbus_uuid'), P('canbus_interface'), P('serial', true), P('baud', true), P('restart_method', true)];
    expect([...commToggleOps(rmFirst, 'usb')].sort()).toEqual([...commToggleOps(rmLast, 'usb')].sort());
    expect(activeKeys(applyType(rmFirst, 'usb'))).toEqual(['restart_method', 'serial', 'baud'].sort());
    expect(activeKeys(applyType(rmLast, 'usb'))).toEqual(['restart_method', 'serial', 'baud'].sort());
    // same per-key result from any starting order (array order itself is preserved)
    const byKey = (ps: ParamLike[]) => [...ps].sort((a, b) => a.key.localeCompare(b.key));
    expect(byKey(applyType(rmFirst, 'usb'))).toEqual(byKey(applyType(rmLast, 'usb')));
  });

  it('clicking the ALREADY-ACTIVE type yields zero toggle ops (A8 early-return predicate)', () => {
    // The pure half of the A8 law: an unchanged family (canbus→canbus,
    // serial→uart/usb) has nothing to toggle, which is what makes the
    // SettingsPanel early return a faithful no-op. The EARLY RETURN itself is
    // call-site code no jsdom test can invoke here — it is pinned by the
    // source lock below, not by this predicate's fixtures.
    const canActive = [P('canbus_uuid'), P('canbus_interface'), P('serial', true), P('baud', true)];
    expect(commToggleOps(canActive, 'canbus')).toEqual([]);
    expect(applyType(canActive, 'canbus')).toEqual(canActive);
    const serialActive = [P('serial'), P('canbus_uuid', true)];
    expect(commToggleOps(serialActive, 'uart')).toEqual([]);
    expect(commToggleOps(serialActive, 'usb')).toEqual([]);
  });

  it('SettingsPanel early-returns on the already-active type BEFORE pushHistory (A8 source lock)', () => {
    // No jsdom here, so the click path is locked at the source level (house
    // pattern): the guard must sit BEFORE pushHistory — a dropped guard arms
    // undo for a click that changes nothing (undo-history pollution).
    const src = readFileSync(
      new URL('../../components/SettingsPanel.tsx', import.meta.url), 'utf8',
    );
    const lock = /if \(type === commType\) return;[\s\S]{0,120}?useGraphStore\.getState\(\)\.pushHistory\(\)/;
    expect(lock.test(src)).toBe(true);
    // Self-test the detector: a pushHistory without the early return fails.
    expect(lock.test('useGraphStore.getState().pushHistory(); updateEdgeData();')).toBe(false);
  });
});
