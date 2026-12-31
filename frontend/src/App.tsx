import { FormEvent, useState } from "react";

interface ChatMessage {
  id: string;
  role: "user" | "agent";
  text: string;
  author?: string;
  isHitlPrompt?: boolean;
}

interface StreamChunk {
  type: "text" | "hitl" | "status" | "error";
  author?: string;
  text?: string;
  interrupt_id?: string;
  session_id?: string;
}

const DEMO_USERS = [
  { id: "demo_alice", label: "Alice Chen (SFO · Vegetarian · Boutique)" },
  { id: "demo_bob", label: "Bob Patel (JFK · Fast-paced · Modern)" },
];

const SAMPLE_PROMPTS = [
  "Plan a 4-day trip to Tokyo and Kyoto for 2 adults from 2026-05-10 to 2026-05-14 under $3000.",
  "Plan a 2-night weekend getaway to Lisbon from 2026-07-10 to 2026-07-12 under $1200.",
  "What is the weather like in Kyoto from 2026-05-10 to 2026-05-14?",
  "Show my traveler profile and saved trips.",
];

export default function App() {
  const [userId, setUserId] = useState<string>("demo_alice");
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [input, setInput] = useState<string>("");
  const [loading, setLoading] = useState<boolean>(false);
  const [activeNode, setActiveNode] = useState<string | null>(null);
  const [pendingHitl, setPendingHitl] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([
    {
      id: "welcome",
      role: "agent",
      author: "travel_planner",
      text: "Welcome! Choose a traveler profile above and ask me to plan a multi-city trip, answer travel questions, or view your saved itineraries.",
    },
  ]);

  function startNewSession(nextUserId?: string) {
    const targetUser = nextUserId ?? userId;
    setSessionId(null);
    setPendingHitl(null);
    setActiveNode(null);
    setMessages([
      {
        id: `session-${Date.now()}`,
        role: "agent",
        author: "travel_planner",
        text: `Started a fresh session for ${targetUser}. Long-term preferences remain recalled via Vertex AI Memory Bank & your MCP profile.`,
      },
    ]);
  }

  async function sendMessage(text: string) {
    const trimmed = text.trim();
    if (!trimmed || loading) return;

    const userMsg: ChatMessage = {
      id: `u-${Date.now()}`,
      role: "user",
      text: trimmed,
    };
    setMessages((prev) => [...prev, userMsg]);
    setInput("");
    setLoading(true);
    setPendingHitl(null);

    try {
      const response = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          user_id: userId,
          session_id: sessionId,
          message: trimmed,
        }),
      });

      if (!response.ok || !response.body) {
        throw new Error(`Request failed (${response.status})`);
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });

        const lines = buffer.split("\n");
        buffer = lines.pop() ?? "";

        for (const rawLine of lines) {
          const line = rawLine.trim();
          if (!line.startsWith("data:")) continue;
          const payloadStr = line.slice(5).trim();
          if (!payloadStr || payloadStr === "[DONE]") continue;

          const chunk: StreamChunk = JSON.parse(payloadStr);
          if (chunk.session_id) {
            setSessionId(chunk.session_id);
          }
          if (chunk.author) {
            setActiveNode(chunk.author);
          }
          if (chunk.type === "hitl" && chunk.text) {
            setPendingHitl(chunk.interrupt_id ?? "approve_itinerary");
            setMessages((prev) => [
              ...prev,
              {
                id: `hitl-${Date.now()}-${Math.random()}`,
                role: "agent",
                author: chunk.author ?? "approval_checkpoint",
                text: chunk.text ?? "",
                isHitlPrompt: true,
              },
            ]);
          } else if (chunk.type === "text" && chunk.text) {
            setMessages((prev) => [
              ...prev,
              {
                id: `a-${Date.now()}-${Math.random()}`,
                role: "agent",
                author: chunk.author ?? "travel_planner",
                text: chunk.text ?? "",
              },
            ]);
          } else if (chunk.type === "error" && chunk.text) {
            setMessages((prev) => [
              ...prev,
              {
                id: `err-${Date.now()}`,
                role: "agent",
                author: "system",
                text: `Error: ${chunk.text}`,
              },
            ]);
          }
        }
      }
    } catch (err) {
      const errText = err instanceof Error ? err.message : "Unknown error";
      setMessages((prev) => [
        ...prev,
        {
          id: `err-${Date.now()}`,
          role: "agent",
          author: "system",
          text: `Could not reach the agent backend: ${errText}`,
        },
      ]);
    } finally {
      setLoading(false);
      setActiveNode(null);
    }
  }

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    void sendMessage(input);
  }

  return (
    <div className="app-shell">
      <header className="header">
        <div>
          <h1>Travel Planner Agent</h1>
          <p>ADK 2.0 Graph Workflow · Vertex AI Memory Bank · SQLite MCP Server</p>
        </div>
        <div className="controls">
          <label htmlFor="user-select">Traveler</label>
          <select
            id="user-select"
            value={userId}
            onChange={(e) => {
              const next = e.target.value;
              setUserId(next);
              startNewSession(next);
            }}
            disabled={loading}
          >
            {DEMO_USERS.map((u) => (
              <option key={u.id} value={u.id}>
                {u.label}
              </option>
            ))}
          </select>
          <button
            type="button"
            className="btn"
            onClick={() => startNewSession()}
            disabled={loading}
          >
            New Session
          </button>
        </div>
      </header>

      <div className="chips">
        {SAMPLE_PROMPTS.map((prompt) => (
          <button
            key={prompt}
            type="button"
            className="chip"
            onClick={() => void sendMessage(prompt)}
            disabled={loading}
          >
            {prompt}
          </button>
        ))}
      </div>

      <main className="chat-log">
        {messages.map((m) => (
          <div key={m.id} className={`msg ${m.role}`}>
            <div className="msg-meta">
              <span>{m.role === "user" ? userId : "Agent"}</span>
              {m.author && <span className="node-pill">{m.author}</span>}
            </div>
            <div>{m.text}</div>
          </div>
        ))}
        {loading && (
          <div className="msg agent">
            <div className="msg-meta">
              <span>Working…</span>
              {activeNode && <span className="node-pill">{activeNode}</span>}
            </div>
            <div>Running ADK 2.0 workflow nodes…</div>
          </div>
        )}
      </main>

      {pendingHitl && !loading && (
        <section className="hitl-banner" aria-label="Human-in-the-loop approval">
          <div>
            <strong>Approval Required:</strong> Confirm before saving this itinerary to your
            SQLite MCP traveler profile.
          </div>
          <div className="hitl-actions">
            <button
              type="button"
              className="btn btn-approve"
              onClick={() => void sendMessage("approve")}
            >
              Approve &amp; Save
            </button>
            <button
              type="button"
              className="btn btn-cancel"
              onClick={() => void sendMessage("cancel")}
            >
              Cancel
            </button>
          </div>
        </section>
      )}

      <form className="composer" onSubmit={handleSubmit}>
        <input
          type="text"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="Ask to plan a trip, check weather, or view saved itineraries..."
          disabled={loading}
        />
        <button type="submit" className="btn btn-primary" disabled={loading || !input.trim()}>
          Send
        </button>
      </form>
    </div>
  );
}
