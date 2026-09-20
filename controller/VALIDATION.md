# v0.1.0 verification

- Core protocol/preflight/run-state suite: 52 checks passed (`test-results.txt`).
- Original firmware host-side reproductions: 6 defects confirmed (`../review/reproduction-results.txt`); these are defect demonstrations, not passing firmware acceptance tests.
- Native macOS UI smoke test: connected the built-in simulator, generated a first-layer file, passed preflight (104 commands), started the job, reached heat stability, paused at 4/104, resumed and reached 104/104 with heater-off completion. No hardware was connected.
- Windows x64: self-contained compressed single-file build produced a PE32+ GUI executable. No physical Windows runtime/USB validation has been performed.
- macOS arm64: self-contained application bundle, ad-hoc signature verified. Not notarized.
- Both distribution ZIPs were checked for integrity. SHA-256 checksums accompany the GitHub Release.
- Original `main/` firmware is unchanged. Existing firmware thermal protection and motion issues remain applicable.
