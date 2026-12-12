import { expect, test } from "bun:test"
import { DiffRenderable, ScrollBoxRenderable, type Renderable } from "@opentui/core"
import { tmpdir } from "./fixture/fixture"
import { createSessionFixture, node, ready, type AppFixture } from "./fixture/session"

function layout(setup: AppFixture) {
  const scroll = node(setup, "msg_panel_11").parent
  if (!(scroll instanceof ScrollBoxRenderable) || !scroll.parent?.parent) throw new Error("Missing session column")
  const column = scroll.parent.parent
  const dock = column.getChildren().at(-1)
  if (!dock) throw new Error("Missing prompt dock")
  return { scroll, column, dock }
}

function horizontal(node: { x: number; width: number }) {
  return [node.x, node.width]
}

test.each([false, true])("live width changes restore uncapped layout with scrollbar %s", async (scrollbar) => {
  await using state = await tmpdir()
  await using setup = await createSessionFixture(state.path, {
    height: 24,
    session: scrollbar ? { scrollbar } : undefined,
    keybinds: { "opencode.settings": "f7" },
  })
  await ready(setup)
  const { scroll, column, dock } = layout(setup)
  const uncapped = [2, scrollbar ? 153 : 156]
  expect(horizontal(column)).toEqual([0, 160])
  expect(horizontal(scroll)).toEqual([2, 156])
  expect(horizontal(scroll.content)).toEqual(uncapped)
  expect(horizontal(dock)).toEqual([2, 156])

  const top = scroll.scrollTop
  expect(top).toBeGreaterThan(0)
  await setup.mockMouse.scroll(column.x, dock.y, "up")
  await setup.flush()
  expect(scroll.scrollTop).toBe(top)

  setup.mockInput.pressKey("F7")
  await setup.waitForFrame((frame) => frame.includes("Settings"))
  await setup.mockInput.typeText("Max width")
  await setup.waitForFrame((frame) => /Max width\s+off/.test(frame))
  setup.mockInput.pressEnter()
  await setup.waitFor(() => setup.config().session?.max_width === 80 && dock.width === 80)
  expect(horizontal(scroll.content)).toEqual([40, 80])
  expect(horizontal(dock)).toEqual([40, 80])

  setup.mockInput.pressArrow("left")
  await setup.waitFor(() => setup.config().session?.max_width === undefined && dock.width === 156)
  expect(setup.config().session).toEqual({ sidebar: "hide", ...(scrollbar ? { scrollbar } : {}) })
  expect(horizontal(scroll.content)).toEqual(uncapped)
  expect(horizontal(dock)).toEqual([2, 156])
  setup.mockInput.pressEscape()
  await setup.waitForFrame((frame) => !frame.includes("Settings"))
  const restoredTop = scroll.scrollTop
  expect(restoredTop).toBeGreaterThan(0)
  await setup.mockMouse.scroll(column.x, dock.y, "up")
  await setup.flush()
  expect(scroll.scrollTop).toBe(restoredTop)
})

test("a 100-cell cap aligns the transcript and dock and stops binding at 80 columns", async () => {
  await using state = await tmpdir()
  await using setup = await createSessionFixture(state.path, { session: { max_width: 100 } })
  await ready(setup)
  const { scroll, dock } = layout(setup)
  expect(horizontal(scroll)).toEqual([2, 156])
  expect(horizontal(scroll.content)).toEqual([30, 100])
  expect(horizontal(dock)).toEqual([30, 100])

  setup.resize(80, 36)
  await setup.waitFor(() => dock.width === 76)
  expect(horizontal(scroll.content)).toEqual([2, 76])
  expect(horizontal(dock)).toEqual([2, 76])
})

test("the capped scrollbar overlays and wheel input in either margin scrolls the transcript", async () => {
  await using state = await tmpdir()
  await using setup = await createSessionFixture(state.path, {
    height: 24,
    session: { max_width: 100, scrollbar: true },
  })
  await ready(setup)
  const { scroll, dock } = layout(setup)
  expect(horizontal(scroll.content)).toEqual([30, 100])
  expect(horizontal(dock)).toEqual([30, 100])
  expect(horizontal(scroll.viewport)).toEqual(horizontal(scroll))
  expect(scroll.verticalScrollBar.visible).toBe(true)
  expect(scroll.verticalScrollBar.x + scroll.verticalScrollBar.width).toBe(scroll.x + scroll.width)

  const bottom = scroll.scrollTop
  scroll.scrollTo(bottom - 2)
  await setup.flush()
  const before = scroll.scrollTop
  expect(before).toBeGreaterThanOrEqual(6)
  expect(before).toBeLessThan(bottom)
  await setup.mockMouse.scroll(scroll.viewport.x + 2, scroll.viewport.y + 1, "up")
  await setup.waitFor(() => scroll.scrollTop < before)
  const afterTranscript = scroll.scrollTop
  expect(afterTranscript).toBe(before - 3)
  await setup.mockMouse.scroll(scroll.x + 2, dock.y + 1, "up")
  await setup.waitFor(() => scroll.scrollTop < afterTranscript)
  expect(scroll.scrollTop).toBe(afterTranscript - 3)
  const jump = node(setup, "session-jump-to-latest")
  expect(jump.x + jump.width).toBe(dock.x + dock.width)
})

function findDiff(root: Renderable): DiffRenderable | undefined {
  if (root instanceof DiffRenderable) return root
  return root.getChildren().map(findDiff).find(Boolean)
}

test("auto edit diffs use the cap only while the permission is docked", async () => {
  await using state = await tmpdir()
  await using setup = await createSessionFixture(state.path, {
    session: { max_width: 100 },
    permission: "edit",
    diffs: { view: "auto" },
  })
  await setup.waitForFrame((frame) => frame.includes("Permission required") && frame.includes("file00.txt"))
  const view = () => findDiff(node(setup, "session.permission"))?.view
  expect(view()).toBe("unified")
  setup.mockInput.pressKey("f", { ctrl: true })
  await setup.waitFor(() => view() === "split")
  setup.mockInput.pressKey("f", { ctrl: true })
  await setup.waitFor(() => view() === "unified")
})

test("the prompt footer fits an 80-cell dock on a 250-cell terminal", async () => {
  await using state = await tmpdir()
  await using setup = await createSessionFixture(state.path, {
    width: 250,
    session: { max_width: 80 },
    assistant: {
      content: [{ type: "text", text: "Ready to continue." }],
      tokens: { input: 2800, output: 200, reasoning: 0, cache: { read: 0, write: 0 } },
      cost: 0.12,
    },
  })
  await ready(setup)
  const { dock } = layout(setup)
  expect(horizontal(dock)).toEqual([85, 80])
  const footer = setup.captureCharFrame().split("\n").slice(dock.y, dock.y + dock.height)
  const status = footer.find((line) => line.includes("commands"))
  expect(status).toContain("3.0K (3%) · $0.12")
  expect(status?.slice(0, dock.x).trim()).toBe("")
  expect(status?.slice(dock.x + dock.width).trim()).toBe("")
})
