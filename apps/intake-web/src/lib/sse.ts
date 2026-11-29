/** Minimal parser for the agent's server-sent events (POST + streamed body). */

export type IntakeEvent =
  | { type: "delta"; text: string }
  | { type: "blocked"; message_key: string }
  | { type: "document"; key: string; label: string; reason: string }
  | { type: "done"; summary_ready: boolean }
  | { type: "error"; message_key: string };

export class SseParser {
  private buffer = "";

  /** Feed a decoded chunk; returns the complete events it contained. */
  feed(chunk: string): IntakeEvent[] {
    this.buffer += chunk;
    const events: IntakeEvent[] = [];
    let boundary = this.buffer.indexOf("\n\n");
    while (boundary !== -1) {
      const block = this.buffer.slice(0, boundary);
      this.buffer = this.buffer.slice(boundary + 2);
      for (const line of block.split("\n")) {
        if (!line.startsWith("data: ")) continue;
        try {
          events.push(JSON.parse(line.slice(6)) as IntakeEvent);
        } catch {
          // ignore malformed lines
        }
      }
      boundary = this.buffer.indexOf("\n\n");
    }
    return events;
  }
}
