import React, { useState } from "react";
import { api } from "../api.js";

export default function AskBox({ suggestions, events = null, cutoffDay = 3 }) {
  const [question, setQuestion] = useState("");
  const [reply, setReply] = useState(null);
  const [busy, setBusy] = useState(false);

  async function ask(text) {
    if (!text.trim()) return;
    setQuestion(text);
    setBusy(true);
    try {
      const res = await api.ask({ question: text, events, cutoff_day: cutoffDay });
      setReply(res.answer);
    } catch (err) {
      setReply(err.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card">
      <h2>Ask about this plan</h2>
      <form
        className="inline-row"
        onSubmit={(e) => {
          e.preventDefault();
          ask(question);
        }}
      >
        <input
          aria-label="Question"
          placeholder="Type a question"
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
        />
        <button className="btn" disabled={busy}>
          {busy ? "Thinking…" : "Ask"}
        </button>
      </form>
      <div className="chips">
        {suggestions.map((s) => (
          <button key={s} type="button" className="chip" disabled={busy} onClick={() => ask(s)}>
            {s}
          </button>
        ))}
      </div>
      {reply && <p className="answer">{reply}</p>}
    </section>
  );
}
