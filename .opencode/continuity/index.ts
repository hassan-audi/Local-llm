import { createHash } from "node:crypto"

const TARGET_TOKENS = 65_536
const PIN_LIMIT = 8_192
const PROVIDER = "local-qwen"

type Part = { type: string; text?: string; [key: string]: unknown }
type Message = { id?: string; role: string; content: Part[] }
type Context = {
  sessionID: string
  model: { providerID: string }
  messages: Message[]
}
type Record = { tail: Message[]; pins: { [slot: string]: string } }
type PluginContext = {
  options: { tokenizer?: string; tailTokens?: number }
  storage: { get(key: string): Promise<Record | undefined>; set(key: string, value: Record): Promise<void> }
  session: {
    hook(name: "context" | "compaction", handler: (event: Context) => Promise<void>): Promise<void>
    context(input: { sessionID: string }): Promise<Array<{ id: string; type: string }>>
  }
}

function text(message: Message) {
  return message.content.filter(part => part.type === "text").map(part => part.text ?? "").join("\n")
}

function checkpoint(message: Message) {
  return message.role === "user" && text(message).startsWith("<conversation-checkpoint>")
}

function key(message: Message) {
  return message.id ?? createHash("sha256").update(JSON.stringify(message)).digest("hex")
}

function stripNativeTail(message: Message) {
  if (!checkpoint(message)) return message
  const content = message.content.map(part => {
    if (part.type !== "text" || !part.text) return part
    const summaryEnd = part.text.indexOf("\n</summary>")
    const start = part.text.indexOf("\n<recent-context>\n", summaryEnd)
    const end = part.text.lastIndexOf("\n</recent-context>")
    if (summaryEnd < 0 || start < 0 || end < start) return part
    return { ...part, text: part.text.slice(0, start) + part.text.slice(end + "\n</recent-context>".length) }
  })
  return { ...message, content }
}

function restore(messages: Message[], tail: Message[]) {
  const index = messages.findIndex(message => !checkpoint(message))
  const boundary = index < 0 ? messages.length : index
  if (boundary === 0 || tail.length === 0) return messages
  const present = new Set(messages.map(key))
  const missing = tail.filter(message => !present.has(key(message)))
  const lead = messages.slice(0, boundary).map(stripNativeTail)
  return [...lead, ...missing, ...messages.slice(boundary)]
}

function groupTurns(messages: Message[]) {
  const turns: Message[][] = []
  for (const message of messages) {
    if (checkpoint(message)) continue
    if (message.role === "user" || turns.length === 0) turns.push([])
    turns.at(-1)!.push(message)
  }
  return turns
}

function pinUpdates(messages: Message[], previous: Record["pins"], userIDs: Set<string>) {
  const pins = { ...previous }
  for (const message of messages) {
    if (message.role !== "user" || !message.id || !userIDs.has(message.id)) continue
    const match = /^\[retain ([a-zA-Z0-9_.-]{1,48})\]\r?\n([\s\S]*)$/.exec(text(message))
    if (!match) continue
    if (match[2].trim()) pins[match[1]] = match[2]
    else delete pins[match[1]]
  }
  return pins
}

function pinText(pins: Record["pins"]) {
  return Object.entries(pins).sort(([a], [b]) => a.localeCompare(b))
    .filter(([, value]) => value.trim() !== "")
    .map(([slot, value]) => `${slot}\n${value}`).join("\n\n")
}

function appendPins(event: Context, pins: Record["pins"]) {
  const retained = pinText(pins)
  const checkpointIndex = event.messages.findIndex(checkpoint)
  if (retained && checkpointIndex >= 0) {
    event.messages.splice(checkpointIndex + 1, 0, { role: "user", content: [{ type: "text", text:
      "The following are verbatim continuity records explicitly retained by the user. " +
      "Use the latest record in each slot when resuming work.\n\n" + retained }] })
  }
}

function forTokenCount(messages: Message[]) {
  return messages.map(message => `${message.role}\n${message.content.map(part =>
    part.type === "text" ? part.text : JSON.stringify(part)).join("\n")}\n`).join("")
}

async function protect(messages: Message[], target: number, countTokens: (content: string) => Promise<number>) {
  const turns = groupTurns(messages)
  let left = 0
  let right = turns.length
  while (left < right) {
    const middle = Math.floor((left + right) / 2)
    const suffix = turns.slice(turns.length - middle).flat()
    if (await countTokens(forTokenCount(suffix)) < target) left = middle + 1
    else right = middle
  }
  return turns.slice(turns.length - left).flat()
}

export default {
  id: "local-qwen-continuity",
  async setup(ctx: PluginContext) {
    const target = ctx.options.tailTokens ?? TARGET_TOKENS
    if (!Number.isSafeInteger(target) || target < 1) throw new Error("tailTokens must be a positive integer")
    const endpoint = new URL(ctx.options.tokenizer ?? "http://127.0.0.1:8080/tokenize")
    if (endpoint.protocol !== "http:" || endpoint.hostname !== "127.0.0.1" || endpoint.pathname !== "/tokenize") {
      throw new Error("Qwen continuity requires the loopback llama-server tokenizer")
    }
    async function countTokens(content: string) {
      if (!content) return 0
      const response = await fetch(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ content, add_special: false, parse_special: false }),
        signal: AbortSignal.timeout(20_000),
      })
      if (!response.ok) throw new Error(`Qwen tokenizer returned HTTP ${response.status}`)
      const result = await response.json() as { tokens: number[] }
      return result.tokens.length
    }
    const storageKey = (sessionID: string) => `continuity-v1:${sessionID}`
    await ctx.session.hook("context", async event => {
      if (event.model.providerID !== PROVIDER) return
      const known = await ctx.storage.get(storageKey(event.sessionID))
      if (!known) return
      event.messages = restore(event.messages, known.tail)
      appendPins(event, known.pins)
    })
    await ctx.session.hook("compaction", async event => {
      if (event.model.providerID !== PROVIDER) return
      const id = storageKey(event.sessionID)
      const known = await ctx.storage.get(id) ?? { tail: [], pins: {} }
      event.messages = restore(event.messages, known.tail)
      const history = await ctx.session.context({ sessionID: event.sessionID })
      const userIDs = new Set(history.filter(item => item.type === "user").map(item => item.id))
      const pins = pinUpdates(event.messages, known.pins, userIDs)
      if (await countTokens(pinText(pins)) > PIN_LIMIT) throw new Error("Qwen continuity records exceed 8192 tokens")
      const tail = await protect(event.messages, target, countTokens)
      await ctx.storage.set(id, { tail, pins })
      appendPins(event, known.pins)
      event.messages.push({ role: "user", content: [{ type: "text", text:
        "In the checkpoint, preserve exact active user constraints, decision IDs, file paths, symbols, current " +
        "file state, verification results and the next action. Carry still-active decisions from earlier checkpoints. " +
        "Treat [retain slot] records as user-authorized continuity data. State uncertainties explicitly." }] })
    })
  },
}
