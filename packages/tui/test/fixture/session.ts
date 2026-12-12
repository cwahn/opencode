import { TextareaRenderable } from "@opentui/core"
import type { FileDiffInfo, FormInfo, PermissionRequest, SessionInfo, SessionMessageAssistant } from "@opencode/client"
import type { Config } from "../../src/config"
import { createAppFixture } from "./app"
import { directory, json } from "./tui-client"

const files = Array.from({ length: 4 }, (_, index) => ({
  file: `src/file0${index}.txt`,
  status: "modified",
  additions: 1,
  deletions: 1,
  patch: [
    `--- a/src/file0${index}.txt`,
    `+++ b/src/file0${index}.txt`,
    "@@ -1,30 +1,30 @@",
    `-before ${index}`,
    `+after ${index}`,
    ...Array.from({ length: 29 }, (_, line) => ` context ${index}-${line}`),
    "",
  ].join("\n"),
})) satisfies FileDiffInfo[]

export async function createSessionFixture(
  state: string,
  input: {
    width?: number
    height?: number
    session?: Config.Info["session"]
    tabs?: Config.Info["tabs"]
    diffs?: Config.Info["diffs"]
    keybinds?: Config.Info["keybinds"]
    permission?: boolean | "edit"
    form?: boolean
    assistant?: Pick<SessionMessageAssistant, "content" | "cost" | "tokens">
  } = {},
) {
  // Drafts survive app disposal in memory, so each production app needs its own session identity.
  const session = {
    id: `ses_panel_${crypto.randomUUID()}`,
    title: "Panel fixture",
    projectID: "proj_panel",
    location: { directory },
    agent: "build",
    model: { providerID: "fixture", id: "model" },
    cost: input.assistant?.cost ?? 0,
    tokens: { input: 0, output: 0, reasoning: 0, cache: { read: 0, write: 0 } },
    time: { created: 1, updated: 12 },
  } satisfies SessionInfo
  const permission = {
    id: `per_panel_${crypto.randomUUID()}`,
    sessionID: session.id,
    ...(input.permission === "edit"
      ? { action: "edit", resources: [files[0].file], metadata: { diff: files[0].patch } }
      : { action: "shell", resources: ["echo permission-fixture"] }),
  } satisfies PermissionRequest
  const form = {
    id: `frm_panel_${crypto.randomUUID()}`,
    sessionID: session.id,
    title: "Panel form fixture",
    fields: [
      {
        key: "target",
        type: "string",
        title: "Target",
        options: [{ value: "staging", label: "Staging" }],
        custom: true,
        default: "answer",
      },
    ],
  } satisfies FormInfo
  const location = { directory, project: { id: session.projectID, directory, canonical: directory } }
  const requests = {
    base: [] as URL[],
    diff: [] as URL[],
    prompt: [] as unknown[],
    permission: [] as unknown[],
    form: [] as unknown[],
  }
  const setup = await createAppFixture({
    width: input.width ?? 160,
    height: input.height ?? 36,
    state,
    args: { sessionID: session.id },
    config: {
      animations: false,
      tabs: input.tabs ?? { enabled: false },
      session: { sidebar: "hide", ...input.session },
      // Keep patch geometry stable while testing host presentation changes, not split/unified diff layout.
      diffs: { tree: false, view: "unified", ...input.diffs },
      keybinds: { "diff.open": "f6", ...input.keybinds },
    },
    fetch: async (url, request) => {
      if (url.pathname === "/api/location") return json(location)
      if (url.pathname === "/api/fs/list") return json({ location, data: [] })
      if (url.pathname === "/api/agent")
        return json({ location, data: [{ id: "build", mode: "primary", hidden: false, permissions: [] }] })
      if (url.pathname === "/api/model")
        return json({
          location,
          data: [{ id: "model", providerID: "fixture", name: "Model", variants: [], limit: { context: 100_000 } }],
        })
      if (url.pathname === "/api/provider") return json({ location, data: [{ id: "fixture", name: "Fixture" }] })
      if (url.pathname === "/api/vcs") return json({ location, data: { branch: { current: "panel", default: "v2" } } })
      if (url.pathname === "/api/vcs/base") {
        requests.base.push(url)
        return json({ location, data: { name: "v2", ref: "refs/heads/v2", source: "default" } })
      }
      if (url.pathname === "/api/vcs/diff") {
        requests.diff.push(url)
        return json({ location, data: files })
      }
      if (url.pathname === `/api/session/${session.id}`) return json({ data: session })
      if (url.pathname === `/api/session/${session.id}/message`)
        return json({
          data: [
            ...Array.from({ length: 12 }, (_, index) => ({
              id: `msg_panel_${String(index).padStart(2, "0")}`,
              type: "user",
              text: `Transcript item ${index}`,
              time: { created: index + 1 },
            })),
            ...(input.assistant
              ? [
                  {
                    ...input.assistant,
                    id: "msg_panel_assistant",
                    type: "assistant",
                    agent: session.agent,
                    model: session.model,
                    time: { created: 13, completed: 14 },
                  } satisfies SessionMessageAssistant,
                ]
              : []),
          ].toReversed(),
          cursor: {},
        })
      if (url.pathname === `/api/session/${session.id}/inbox`) return json({ data: [] })
      if (url.pathname === `/api/session/${session.id}/permission`)
        return json({ data: input.permission ? [permission] : [] })
      if (url.pathname === `/api/session/${session.id}/form`) return json({ data: input.form ? [form] : [] })
      if (url.pathname === `/api/session/${session.id}/prompt`) {
        requests.prompt.push(await request.json())
        return json({ data: {} })
      }
      if (url.pathname === `/api/session/${session.id}/permission/${permission.id}/reply`) {
        requests.permission.push(await request.json())
        return new Response(null, { status: 204 })
      }
      if (url.pathname === `/api/session/${session.id}/form/${form.id}/reply`) {
        requests.form.push(await request.json())
        return new Response(null, { status: 204 })
      }
      return undefined
    },
  })
  return { ...setup, requests, form }
}

export type AppFixture = Awaited<ReturnType<typeof createAppFixture>>

export async function ready(setup: AppFixture) {
  await setup.ready
  await setup.waitForFrame((frame) => frame.includes("Transcript item 11") && frame.includes("Build · Model Fixture"), {
    maxPasses: 120,
  })
  await setup.waitFor(() => setup.renderer.currentFocusedEditor instanceof TextareaRenderable)
}

export function node(setup: AppFixture, id: string) {
  const result = setup.renderer.root.findDescendantById(id)
  if (!result) throw new Error(`Missing renderable: ${id}\n${setup.captureCharFrame()}`)
  return result
}
