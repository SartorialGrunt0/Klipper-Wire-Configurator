import { useEffect, useRef } from 'react';
import { useNativeStore } from '../../stores/nativeStore';

/** Param names that should show a device picker */
export const DEVICE_PARAM_MAP: Record<string, 'usb_serial' | 'can' | 'uart'> = {
  serial: 'usb_serial',
  canbus_uuid: 'can',
  canbus_interface: 'can',
};

export default function DevicePicker({
  paramKey,
  currentValue,
  onSelect,
  commType,
}: {
  paramKey: string;
  currentValue: string;
  onSelect: (value: string) => void;
  commType?: string;
}) {
  const { devices, devicesLoading, refreshDevices, canbusQuery, canbusQueryLoading, queryCanbusUuids } = useNativeStore();

  // One automatic attempt per mount. Do NOT remove the latch: a failed
  // refreshDevices (backend down, device scan error) sets devicesLoading back
  // to false while leaving devices null — exactly the state this effect
  // watches — so React would re-run it forever. The old `isNative` gate used
  // to make that unreachable; nothing gates it any more.
  const autoRefreshDone = useRef(false);
  useEffect(() => {
    if (autoRefreshDone.current) return;
    if (!devices && !devicesLoading) {
      autoRefreshDone.current = true;
      refreshDevices();
    }
  }, [devices, devicesLoading, refreshDevices]);

  const deviceType = DEVICE_PARAM_MAP[paramKey];
  if (!deviceType) return null;

  if (!devices) {
    // A failed scan leaves devices null forever (the latch above means nothing
    // retries on its own), and hiding the row reads as "this field has no
    // picker". Offer the manual path — refreshDevices() is not latch-gated.
    if (autoRefreshDone.current) {
      return (
        <div className="mt-1">
          <button
            onClick={() => refreshDevices()}
            disabled={devicesLoading}
            className="w-full px-2 py-1 rounded text-[10px] bg-[var(--color-bg-tertiary)] border border-[var(--color-bg-tertiary)] text-[var(--color-text-secondary)] hover:border-[var(--color-accent)] focus:outline-none focus:ring-1 focus:ring-[var(--color-accent)] transition-colors"
          >
            {devicesLoading ? 'Scanning devices…' : 'Device scan failed — Retry'}
          </button>
        </div>
      );
    }
    return null;
  }

  // For serial param: show USB or UART devices depending on comm type
  if (paramKey === 'serial') {
    if (commType === 'uart') {
      // Show UART devices when comm type is UART
      if (devices.uart.length === 0) return null;
      return (
        <div className="mt-1">
          <select
            value=""
            onChange={(e) => { if (e.target.value) onSelect(e.target.value); }}
            className="w-full px-2 py-1 rounded text-[10px] bg-[var(--color-bg-tertiary)] border border-[var(--color-bg-tertiary)] text-[var(--color-text-secondary)] focus:outline-none focus:ring-1 focus:ring-[var(--color-accent)]"
          >
            <option value="">Select UART device...</option>
            {devices.uart.map((d) => (
              <option key={d.path} value={d.path}>
                {d.description} ({d.path})
              </option>
            ))}
          </select>
        </div>
      );
    }
    // Default: show USB serial devices
    if (devices.usb_serial.length === 0) return null;
    return (
      <div className="mt-1">
        <select
          value=""
          onChange={(e) => { if (e.target.value) onSelect(e.target.value); }}
          className="w-full px-2 py-1 rounded text-[10px] bg-[var(--color-bg-tertiary)] border border-[var(--color-bg-tertiary)] text-[var(--color-text-secondary)] focus:outline-none focus:ring-1 focus:ring-[var(--color-accent)]"
        >
          <option value="">Select detected device...</option>
          {devices.usb_serial.map((d) => (
            <option key={d.by_id} value={d.by_id}>
              {d.description}
            </option>
          ))}
        </select>
      </div>
    );
  }

  if (deviceType === 'can') {
    if (paramKey === 'canbus_interface') {
      if (devices.can.length === 0) return null;
      return (
        <div className="mt-1">
          <select
            value=""
            onChange={(e) => { if (e.target.value) onSelect(e.target.value); }}
            className="w-full px-2 py-1 rounded text-[10px] bg-[var(--color-bg-tertiary)] border border-[var(--color-bg-tertiary)] text-[var(--color-text-secondary)] focus:outline-none focus:ring-1 focus:ring-[var(--color-accent)]"
          >
            <option value="">Select CAN interface...</option>
            {devices.can.map((d) => (
              <option key={d.name} value={d.name}>
                {d.name} ({d.state}{d.bitrate ? `, ${d.bitrate / 1000}kbps` : ''})
              </option>
            ))}
          </select>
        </div>
      );
    }
    // canbus_uuid — show auto-detected UUIDs
    if (paramKey === 'canbus_uuid') {
      return (
        <div className="mt-1 space-y-1">
          <button
            onClick={() => queryCanbusUuids('can0')}
            disabled={canbusQueryLoading}
            className="w-full px-2 py-1 rounded text-[10px] bg-[var(--color-bg-tertiary)] border border-[var(--color-bg-tertiary)] text-[var(--color-text-secondary)] hover:border-[var(--color-accent)] focus:outline-none focus:ring-1 focus:ring-[var(--color-accent)] transition-colors"
          >
            {canbusQueryLoading ? 'Scanning CAN bus...' : 'Detect CAN bus UUIDs'}
          </button>
          {canbusQuery?.error && (
            <p className="text-[10px] text-[var(--color-danger-text)]">
              ⚠ {canbusQuery.error}
            </p>
          )}
          {canbusQuery && canbusQuery.uuids.length > 0 && (
            <select
              value=""
              onChange={(e) => { if (e.target.value) onSelect(e.target.value); }}
              className="w-full px-2 py-1 rounded text-[10px] bg-[var(--color-bg-tertiary)] border border-[var(--color-bg-tertiary)] text-[var(--color-text-secondary)] focus:outline-none focus:ring-1 focus:ring-[var(--color-accent)]"
            >
              <option value="">Select detected UUID...</option>
              {canbusQuery.uuids.map((uuid) => (
                <option key={uuid} value={uuid}>
                  {uuid}
                </option>
              ))}
            </select>
          )}
          {canbusQuery && canbusQuery.uuids.length === 0 && !canbusQuery.error && (
            <p className="text-[10px] text-[var(--color-text-secondary)] italic">
              No CAN bus devices found on {canbusQuery.interface}
            </p>
          )}
        </div>
      );
    }
    return null;
  }

  if (deviceType === 'uart') {
    if (devices.uart.length === 0) return null;
    return (
      <div className="mt-1">
        <select
          value=""
          onChange={(e) => { if (e.target.value) onSelect(e.target.value); }}
          className="w-full px-2 py-1 rounded text-[10px] bg-[var(--color-bg-tertiary)] border border-[var(--color-bg-tertiary)] text-[var(--color-text-secondary)] focus:outline-none focus:ring-1 focus:ring-[var(--color-accent)]"
        >
          <option value="">Select UART device...</option>
          {devices.uart.map((d) => (
            <option key={d.path} value={d.path}>
              {d.description} ({d.path})
            </option>
          ))}
        </select>
      </div>
    );
  }

  return null;
}
