# Cloudflare build validation trigger

This documentation-only file triggers a Cloudflare build from `feature/analysis-engine-port`.

The configured deploy command uses `uv run pywrangler deploy --dry-run`, so this run is intended to validate packaging without publishing a Worker deployment.
