import { NodeServices } from "@effect/platform-node"
import { LayerNode } from "@opencode/util/effect/layer-node"
import { EffectFlock } from "@opencode/util/effect-flock"
import { Global } from "@opencode/util/global"
import { AppProcess } from "@opencode/util/process"
import { expect, spyOn } from "bun:test"
import { Effect, FileSystem, Layer } from "effect"
import path from "node:path"
import { refuseNetwork, testEffect } from "../../core/test/lib/effect"
import { Updater } from "../src/services/updater"
import { OPENCODE_VERSION } from "../src/version"

const it = testEffect(NodeServices.layer)
const unix = process.platform === "win32" ? it.live.skip : it.live
const latest = "2.5.2"
const version = `${latest}+cwahn`
const url = "https://example.test/build/12"
const status = (state: string) => ({
  protocol: 1,
  state,
  latest: state === "idle" ? null : latest,
  version: state === "ready" || state === "failed" ? version : null,
  message: state === "failed" || state === "error" ? "Build failed" : null,
  url: state === "idle" ? null : url,
})

function fixture(output?: string, options: { installExit?: number; statusExit?: number; executable?: boolean } = {}) {
  return Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem
    const root = yield* fs.makeTempDirectoryScoped({ prefix: "opencode-provider-" })
    const global = Global.make({
      home: root,
      config: path.join(root, "config"),
      cache: path.join(root, "cache"),
      state: path.join(root, "state"),
      data: path.join(root, "data"),
      tmp: root,
      bin: root,
      log: root,
      repos: root,
    })
    const provider = path.join(root, "update provider")
    const setConfig = (name: string, text: string) => fs.writeFileString(path.join(global.config, name), text)
    yield* fs.makeDirectory(global.config)
    yield* setConfig("config.json", '{"update_provider":"~/not the provider","update":"disable"}')
    yield* setConfig("opencode.json", '{"update_provider":"~/update provider","update":"auto"}')
    yield* setConfig(
      "opencode.jsonc",
      '{ // An invalid provider does not override the earlier path\n "update_provider":42,"update":"notify",\n}',
    )
    if (output !== undefined) {
      yield* fs.writeFileString(
        provider,
        [
          "#!/bin/sh",
          'case "$1" in',
          `status) printf '%s\\n' '${output}'; exit ${options.statusExit ?? 0} ;;`,
          `install) printf 'provider refused installation\\n' >&2; exit ${options.installExit ?? 0} ;;`,
          "*) exit 99 ;;",
          "esac",
        ].join("\n"),
      )
      yield* fs.chmod(provider, options.executable === false ? 0o600 : 0o700)
    }
    const requests: string[] = []
    yield* Effect.acquireRelease(
      Effect.sync(() => spyOn(globalThis, "fetch").mockImplementation(refuseNetwork(requests))),
      (spy) => Effect.sync(() => spy.mockRestore()),
    )
    const commands: string[][] = []
    const updater = yield* Effect.gen(function* () {
      const process = yield* AppProcess.Service
      return yield* Updater.Service.pipe(
        Effect.provide(Updater.layer),
        Effect.provideService(AppProcess.Service, {
          ...process,
          run: (command, options) => {
            if (command._tag !== "StandardCommand" || command.command !== provider)
              return Effect.die("A configured provider must never invoke the stock installer or package manager")
            commands.push([...command.args.map(String)])
            expect(options?.timeout).toBe(command.args[0] === "status" ? "20 seconds" : "5 minutes")
            return process.run(command, options)
          },
        }),
      )
    }).pipe(
      Effect.provide(LayerNode.compile(AppProcess.node)),
      Effect.provide(
        LayerNode.compile(EffectFlock.node, {
          replacements: [Global.node.replace(Layer.succeed(Global.Service, global))],
        }),
      ),
      Effect.provideService(Global.Service, global),
    )
    yield* Effect.addFinalizer(() => Effect.sync(() => expect(requests).toEqual([])))
    return { updater, commands, setConfig }
  })
}

const statusArgs = ["status", "--json", "--current", OPENCODE_VERSION]
const unavailable = (message: string) => ({ type: "unavailable", message: `${message}\n${url}` }) as const
const available = { type: "available", version, recheck: true } as const
const installed = { type: "installed", version } as const
const building = unavailable(`v${latest} is out; the patched build is in progress`)
const failed = unavailable("Build failed")

for (const [state, scheduled, checked] of [
  ["ready", available, available],
  ["building", undefined, building],
  ["failed", available, failed],
  ["error", undefined, failed],
  ["idle", undefined, undefined],
] as const) {
  unix(`maps ${state} in scheduled, dialog, and manual upgrade checks`, () =>
    Effect.gen(function* () {
      const { updater, commands, setConfig } = yield* fixture(JSON.stringify(status(state)))
      if (state === "failed") yield* setConfig("opencode.jsonc", '{"update":"auto"}')
      const installTargets: string[] = []
      expect(yield* updater.run((target) => installTargets.push(target))).toEqual(scheduled)
      expect(installTargets).toEqual([])
      expect(yield* updater.check()).toEqual(checked)
      const result = updater.latest("curl")
      if (checked?.type === "unavailable") expect((yield* Effect.flip(result)).message).toBe(checked.message)
      else expect(yield* result).toBe(state === "ready" ? version : OPENCODE_VERSION)
      expect(commands).toEqual([statusArgs, statusArgs, statusArgs])
    }),
  )
}

unix("accepts a different build suffix with multiple identifiers", () =>
  Effect.gen(function* () {
    const other = `${latest}+team-preview.007`
    const { updater, commands } = yield* fixture(JSON.stringify({ ...status("ready"), version: other }))
    expect(yield* updater.run()).toEqual({ ...available, version: other })
    expect(yield* updater.check()).toEqual({ ...available, version: other })
    expect(yield* updater.latest("curl")).toBe(other)
    expect(commands).toEqual([statusArgs, statusArgs, statusArgs])
  }),
)

unix("a failed build notifies with the provider version even without a latest release", () =>
  Effect.gen(function* () {
    const { updater, commands, setConfig } = yield* fixture(JSON.stringify({ ...status("failed"), latest: null }))
    yield* setConfig("opencode.jsonc", '{"update":"auto"}')
    expect(yield* updater.run()).toEqual(available)
    expect(commands).toEqual([statusArgs])
  }),
)

unix("a failed build without a provider version does not notify", () =>
  Effect.gen(function* () {
    const { updater, commands } = yield* fixture(JSON.stringify({ ...status("failed"), version: null }))
    expect(yield* updater.run()).toBeUndefined()
    expect(yield* updater.check()).toEqual(failed)
    expect(commands).toEqual([statusArgs, statusArgs])
  }),
)

unix("a building status includes provider text before the URL", () =>
  Effect.gen(function* () {
    const message = "download failed; retrying at 14:05"
    const { updater, commands } = yield* fixture(JSON.stringify({ ...status("building"), message }))
    const expected = unavailable(`v${latest} is out; the patched build is in progress (${message})`)
    expect(yield* updater.run()).toBeUndefined()
    expect(yield* updater.check()).toEqual(expected)
    expect((yield* updater.latest("curl").pipe(Effect.flip)).message).toBe(expected.message)
    expect(commands).toEqual([statusArgs, statusArgs, statusArgs])
  }),
)

unix("auto installs a ready build and remembers it for the restart prompt", () =>
  Effect.gen(function* () {
    const { updater, commands, setConfig } = yield* fixture(JSON.stringify(status("ready")))
    yield* setConfig("opencode.jsonc", '{"update":"auto"}')
    const installTargets: string[] = []
    expect(yield* updater.run((target) => installTargets.push(target))).toEqual(installed)
    expect(installTargets).toEqual([version])
    expect(yield* updater.check()).toEqual(installed)
    expect(yield* updater.run()).toBeUndefined()
    expect(commands).toEqual([statusArgs, ["install", version], statusArgs, statusArgs])
  }),
)

unix("manual install overrides curl and maps the provider's stderr to UpgradeError", () =>
  Effect.gen(function* () {
    const { updater, commands } = yield* fixture(JSON.stringify(status("ready")), { installExit: 1 })
    const error = yield* updater.upgrade("curl", `v${version}`).pipe(Effect.flip)
    expect(error).toBeInstanceOf(Updater.UpgradeError)
    expect(error).toMatchObject({
      title: "The update provider could not install OpenCode",
      detail: "provider refused installation",
      retry: expect.stringContaining("opencode upgrade"),
    })
    expect(yield* updater.check()).toEqual(available)
    expect(commands).toEqual([["install", version], statusArgs])
  }),
)

unix("apply installs through the provider without package manager detection", () =>
  Effect.gen(function* () {
    const { updater, commands } = yield* fixture(JSON.stringify(status("ready")))
    yield* updater.apply(version)
    expect(yield* updater.check()).toEqual(installed)
    expect(commands).toEqual([["install", version], statusArgs])
  }),
)

for (const [name, output, options] of [
  ["missing provider", undefined, {}],
  ["non-executable provider", JSON.stringify(status("ready")), { executable: false }],
  ["bad JSON", "not json", {}],
  ["multiple objects", `${JSON.stringify(status("ready"))}\n{}`, {}],
  ["wrong protocol", JSON.stringify({ ...status("ready"), protocol: 2 }), {}],
  ["stock version without a build suffix", JSON.stringify({ ...status("ready"), version: latest }), {}],
  ["empty build identifier", JSON.stringify({ ...status("ready"), version: `${version}..preview` }), {}],
  ["nonzero status", JSON.stringify(status("ready")), { statusExit: 1 }],
] as const) {
  unix(`${name} fails closed`, () =>
    Effect.gen(function* () {
      const { updater, commands, setConfig } = yield* fixture(output, options)
      yield* setConfig("opencode.jsonc", '{"update":"auto"}')
      expect(yield* updater.run()).toBeUndefined()
      expect(yield* updater.check().pipe(Effect.flip)).toBeInstanceOf(Error)
      expect(yield* updater.latest("curl").pipe(Effect.flip)).toBeInstanceOf(Error)
      expect(commands).toEqual([statusArgs, statusArgs, statusArgs])
    }),
  )
}
