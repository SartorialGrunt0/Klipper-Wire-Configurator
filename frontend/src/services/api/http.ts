/** Shared HTTP plumbing for the split API client modules. */
export const BASE_URL = (import.meta.env.VITE_API_URL as string | undefined) || '/api';

/** HTTP error with the response status attached, so callers can branch on it (e.g. 409). */
export class ApiError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

export async function request<T>(url: string, options?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE_URL}${url}`, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  const text = await res.text();
  if (!res.ok) {
    throw new ApiError(res.status, `API error ${res.status}: ${text}`);
  }

  const contentType = res.headers.get('content-type') || '';
  if (contentType.includes('application/json')) {
    return JSON.parse(text) as T;
  }

  const trimmed = text.trimStart().toLowerCase();
  if (trimmed.startsWith('<!doctype') || trimmed.startsWith('<html')) {
    throw new Error(
      'The frontend received HTML instead of JSON from the backend. '
      + 'This usually means the backend service is older than the frontend bundle or the firmware API route is missing. '
      + 'Update and restart the backend service, then refresh the page.',
    );
  }

  try {
    return JSON.parse(text) as T;
  } catch {
    throw new Error(`Invalid API response from ${url}`);
  }
}

