/**
 * HTTP client for the backend API — public barrel.
 *
 * This is the ONLY frontend module that talks to the KWC backend over fetch.
 * One documented exception: ConfigReferenceDialog fetches the bundled static
 * docs asset `/reference/docs/Config_Reference.md` directly when the backend
 * is unreachable — that is a static-asset read, not an API call.
 *
 * Split by surface: http (BASE_URL/ApiError/request), config (parse/validate/
 * export/generate/examples/schema/acknowledgements), native (host status,
 * files, apply, klipper, flash, layout), ai (chat, providers, history,
 * printer memory, macro designer log). Import from this barrel; dynamic
 * `import('../services/api')` resolves here too.
 */
export * from './http';
export * from './config';
export * from './native';
export * from './ai';
