# opencode — local build

Unofficial macOS (arm64) build of [OpenCode](https://github.com/anomalyco/opencode): each upstream release plus the changes below.

## Modifications

- **`session.max_width`**: caps and centers the conversation (transcript and prompt) at N terminal cells; unset keeps the upstream layout.
- **Faster resize redraw**: the TUI redraws 16 ms after a terminal resize instead of OpenTUI's 100 ms default.
- **Update provider (`update_provider`)**: `/update` and `opencode upgrade` install this patched build instead of the stock release, and fail rather than fall back to stock.
- **Prompt edge on translucent terminals**: fills the prompt's bottom edge with background cells instead of half-block glyphs, which translucent terminals draw opaque.
- **Dialog backdrop on transparent themes**: dims the content behind a dialog instead of painting an opaque scrim, so terminal transparency shows through.
- **Patient service health check**: a client waits 20 s per probe, not 2 s, before it replaces an unresponsive background service, so an overloaded machine doesn't cut off running sessions.
- **Plugin link handlers**: TUI plugins can claim non-HTTP(S) links clicked in the transcript; HTTP(S) links still open in the browser as before.
- **Server memory**: the project lookup cache no longer keeps whole model requests outside Git repositories ([anomalyco/opencode#77528](https://github.com/anomalyco/opencode/pull/77528)).
- **Subagent transcripts**: a window drops a subagent's transcript after five idle minutes and reloads it when opened ([anomalyco/opencode#77213](https://github.com/anomalyco/opencode/pull/77213), merged after v2.7.0).
- **Transcripts of unopened sessions**: a window drops what background events built for sessions it never opened, and loads the full history when you open one.

## How it works

- `carry/series/` holds the patches; `carry/BASE` is the release they were made against.
- `.github/workflows/local-build.yml` applies them to an upstream release, runs the tests, builds `opencode v<version>+cwahn` for macOS on a Linux runner, and attests the binary.
- `carry/opencode-rebuild` is the local update provider. OpenCode's own update check calls it. It starts a build here when a new release appears, retries when GitHub cannot run it or a download fails, verifies the result, and installs it only when you run `/update`.

`session.max_width` is proposed upstream in [anomalyco/opencode#25142](https://github.com/anomalyco/opencode/issues/25142).
